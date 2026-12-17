# 市场基建设计与实现

**实现基线 · v0.3.x · 2026-12-17 · 数据库 schema 19**。本文记录当前已交付的宽基基准、数据能力探针、历史指数成分与行业区间、日更市值兜底、历史价格限制规则和可交易性面板。它们是数据与计算组件，尚未接入完整策略回测或订单成交模拟。

## 宽基基准

静态注册表位于 [benchmarks.py](../source/backend/stockfarm/services/market/benchmarks.py)，包含七只指数。应用启动时幂等登记，复用 `metadata.db` 的指数证券记录和 `daily.db/bars_1d`，不新增数据库迁移。

| 代码 | BaoStock 代码 | 名称 | 登记的历史起点 |
| --- | --- | --- | ---: |
| `000001.SH` | `sh.000001` | 上证指数 | 19901219 |
| `000300.SH` | `sh.000300` | 沪深 300 | 20050104 |
| `000905.SH` | `sh.000905` | 中证 500 | 20050104 |
| `000852.SH` | `sh.000852` | 中证 1000 | 20050104 |
| `000016.SH` | `sh.000016` | 上证 50 | 20040102 |
| `399001.SZ` | `sz.399001` | 深证成指 | 19910403 |
| `399006.SZ` | `sz.399006` | 创业板指 | 20100601 |

指数日 K 与股票回补状态隔离，不生成股票检查点、复权事件或证券永久列，也不写行情变更游标。单指数同步可使用 `POST /api/daily/sync/{symbol}`。批量同步使用 `POST /api/daily/sync-benchmarks`，可传指数 `symbols` 与 `mode`（`incremental` 或 `full`），返回 202 和任务 ID。全量回补允许上游历史缺口，但要求覆盖区间末端。增量校验请求开放日完整性。BaoStock 市场级日 K 回补与每日增量完成后会自动补齐并增量刷新全部已注册宽基指数，异常只记告警且不覆盖股票任务进度。

`GET /api/daily/benchmarks` 返回每只指数的首末日期、连续区间起点、实际条数、缺失日数及对齐到的股票完成日。只有指数正式不复权行情覆盖股票 `ready_start` 至 `complete_through` 的全部开放日，`aligned_through` 才返回股票完成日，否则为空。该区间外的缺口不影响对齐状态。`load_benchmark(db, symbol, days, strict=True)` 按传入开放日对齐开盘、收盘和收益率，不前向填充缺值。收益率以前一个上海开放日的价格为基准，首日若没有前一开放日数据则为空。严格模式遇到缺行情时抛出 `BenchmarkCoverageError`，包含缺失日期。

## 数据能力探针、历史成分与行业区间

`GET /api/capabilities` 返回元数据、日 K 与宽基对齐、交易规则版本、Qlib 估值、中证最新成分、历史指数成分区间（`index_member_intervals`）、行业归属区间（`industry_membership`，显式区分真 PIT `ready` 与最新快照 `snapshot_available`）以及财务 PIT 状态。历史指数成分可通过 `POST /api/metadata/index-members/import-qlib` 从轻量 Qlib 增量包（约 7 MB）铺底并由 `POST /api/watchlists/refresh-indices` 持续续写；行业分类可通过 `POST /api/metadata/industries/sync-eastmoney` 同步东方财富申万 2021 / 东财三级最新快照，或通过 `POST /api/metadata/industries/import` 导入标准 PIT 行业 CSV。[valuation.py](../source/backend/stockfarm/services/market/valuation.py) 在缺失当日 `qlib_daily` 时自动按 BaoStock 换手率平滑推算 `circ_mv` 并前向承接 `total_share` 推算 `total_mv`。

实现见 [capabilities.py](../source/backend/stockfarm/services/capabilities.py)。返回结构由实际本地数据决定，不能将某个样例响应当成本机数据状态。

## 板块与价格限制规则

[规则实现](../source/backend/stockfarm/services/market/rules.py)按证券交易所和代码前缀推断 `MAIN`、`CHINEXT` 或 `STAR`。元数据同步保存可识别的板块，历史记录缺少板块时计算阶段推断。无法识别的代码抛出错误。

规则版本为 1，输入包括板块、交易日、ST 标志和从上市日以来的上海开放日数。当前代码规则如下。

| 条件 | 涨幅限制 | 跌幅限制 |
| --- | ---: | ---: |
| 1996-12-16 前 | 无 | 无 |
| 科创板上市前 5 个开放日 | 无 | 无 |
| 科创板第 6 个开放日起 | 20% | 20% |
| 创业板 2020-08-24 起，上市前 5 个开放日 | 无 | 无 |
| 创业板 2020-08-24 起，第 6 个开放日起 | 20% | 20% |
| 主板 2023-04-10 起，上市前 5 个开放日 | 无 | 无 |
| 2014-01-01 至 2023-04-09 的主板及改革前创业板新股首日 | 44% | 36% |
| 2014 年前新股首日 | 无 | 无 |
| 1998-04-22 起的主板 ST，创业板改革前 ST | 5% | 5% |
| 其他有涨跌幅限制的情况 | 10% | 10% |

这是当前 `price_limit_percent` 的代码行为。上市年龄按开放日计数，未按有成交日累计。其他边界和历史制度如需扩展，应同时更新实现与测试。

`price_limits` 接收前收盘价（元）及整数百分比，将价格还原到分并以半入规则计算限价。无涨跌幅限制、前收盘缺失或非正时限价为 `NaN`。面板计算时，若有效行情至少超出计算限价一分钱，则标记 `UNLIMITED_PRICE` 并清空该日的限价，作为行情中的无涨跌幅特例处理。

## 可交易性面板

[tradeability.py](../source/backend/stockfarm/services/market/tradeability.py) 提供 `build_tradeability(root, days, *, new_listing_days=60, min_amount=0.0, slots=None)`，返回 `TradeabilityPanel`，包含日期、证券到永久 `slot_id` 的映射、`uint16` 标志、涨跌停价和上市开放日数。请求日期须递增且属于本地开放日历。优先读取有效行情面板缓存，否则直接读取行情库，允许缺行情并标记为 `NO_BAR`。不回写交易状态。

标志位包括未上市/已退市、停牌、无日 K、ST、新股、开盘及收盘涨跌停、一字板、无涨跌幅限制和低流动性。`can_buy` 可选择排除 ST、新股与低流动性证券。`can_sell` 使用对应开盘或收盘跌停标志。`strict_one_word` 在开盘模式下只以一字板标志限制买卖，需结合具体使用场景审慎选择。买卖判定是日线级别过滤条件，不代表实际可成交。

接口与测试见 [面板实现](../source/backend/stockfarm/services/market/tradeability.py) 和 `source/backend/tests/test_tradeability.py`。计算分块限制临时内存，当前未以真实全市场数据做 I/O 压力测试。
