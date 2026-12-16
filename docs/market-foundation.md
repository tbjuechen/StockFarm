# StockFarm 研究基建设计（M1 · M2）

**实现说明 · 2026-12-16**。M1 与 M2 已交付，本文保留设计依据并记录共享接口。

- **M1**：多宽基基准指数日 K 同步与查询 + 系统数据能力探针（`Capabilities`）；
- **M2**：A 股板块推断、历史涨跌停价计算与统一可交易性掩码（`TradeabilityMask`）。

两项基建定位为上游**单一真相来源（Single Source of Truth）**，供下游并行开发的**单因子评价模块**与**日频回测引擎**共同消费，避免不同模块各算一套基准收益率或涨跌停口径。本文不含单因子评价与回测引擎内部实现。

---

## 1. 现状核验结论（已对照当前代码与本地全量日 K 验证）

为消除实施前的不确定性，已对现行代码及 1990–2026 年本地全量 BaoStock 日 K 口径完成只读核验，结论直接指导 M1/M2 设计：

1. **指数硬编码与 BaoStock 实测现状**：
   - 仅 [services/backfill/daily.py](../source/backend/stockfarm/services/backfill/daily.py)、[storage/repositories/bars/daily.py](../source/backend/stockfarm/storage/repositories/bars/daily.py)、[workers/backfill/daily.py](../source/backend/stockfarm/workers/backfill/daily.py) 和 [workers/backfill/pool.py](../source/backend/stockfarm/workers/backfill/pool.py) 硬编码了单指数 `000001.SH` / `sh.000001`。
   - `save_day` 删除覆盖时已排除所有 `asset_type = 'INDEX'`，`save_batch` 写入空 `statuses` 与空 `factor_sets` 时不会向 `change_log` 写入记录（不会误触发全市场因子重算），离线 `.sfk` 导入按 `symbol` 自动映射 `instrument_id`，前端 [Stock.vue](../source/frontend/src/views/Stock.vue) 已按 `asset_type === "INDEX"` 判定指数展示。
   - **BaoStock 实测结果（2026-12-16 只读探测）**：
     - BaoStock `query_stock_basic()` 实际包含 `type='2'` 的指数元数据，之前未入库是因为 [snapshot.py](../source/backend/stockfarm/services/metadata/snapshot.py) 主动过滤了 `kind != "1"`；
     - 8 只候选宽基中，**7 只**（`000001.SH`、`000300.SH`、`000905.SH`、`000852.SH`、`000016.SH`、`399001.SZ`、`399006.SZ`）在 BaoStock 均有元数据与截至当日的完整日 K；**`000688.SH`（科创 50）在 BaoStock 元数据与日 K 均完全缺失**，不纳入首批 BaoStock 宽基同步清单；
     - 多只指数的 `query_stock_basic.ipoDate` 为官方正式发布日，普遍晚于实际日 K 最早回溯日（如沪深 300 差 3 个月、中证 500 差 2 年、中证 1000 差近 10 年），因此**不应以 `ipoDate` 截断回补起点**；
     - **`000852.SH`（中证 1000）在 BaoStock 缺失 2011 全年（243 个开放日）**，2012-01-04 至今完全连续；多只指数存在 1–27 条历史 OHLC 越界行及少量 `prev_close` 为空。
2. **沪深 A 股代码前缀与 `board` 现状**：
   - 本地沪深 A 股全部落在 `SH: 60 / 688 / 689`（含 `689` 科创板 CDR）与 `SZ: 00 / 30`，无其他前缀；当前 `metadata.db/instruments.board` 均为 `NULL`，可由 `(exchange, code)` 100% 确定性推断。
3. **除权除息日 `prev_close` 口径已核实**：
   - 全量股票 `bars_1d.prev_close` 无空值（仅历史最早 2 条指数行为 `NULL`）；`bars_1d.is_st` 与 `instrument_status.is_st` 无空值。
   - 对 2015–2026 年及 1997–2014 年除权除息日抽检，BaoStock `bars_1d.prev_close` **已是交易所除权除息参考价**（2015–2026 抽样吻合率 100%，1997–2014 吻合率 99.7%），可直接作为涨跌停计算基价，无需用复权因子反推。
4. **涨跌停制度与特例核实**：
   - 按整数分 `ROUND_HALF_UP` 计算后，对 2025 全年 124.8 万条非新股前 5 日 K 线核验：`high > limit_up` 为 **0 条**；`low < limit_down` 仅 **15 条**，且全部属于已退市股票的**退市整理期首日**（按制度不设涨跌幅限制）。
   - 对 2020-08-24 创业板注册制改革前后核验：改革后创业板 `is_st = 1` 股票实际遵循 **20%** 涨跌幅限制（大量突破 5%/10%，零条突破 20%）。
5. **行情面板缓存字段齐全**：
   - M2 所需的 `prev_close`、`is_st`、`open`、`high`、`low`、`close`、`volume`、`amount` 均已包含在 [formula.py](../source/backend/stockfarm/services/factors/formula.py) 的基础字段与 `factors/_market.db` 派生缓存中，M2 无需额外扫原始 `daily.db`。

---

## 2. M1：多宽基基准指数日 K 与能力探针

### 2.1 内置宽基指数清单（BaoStock 实测可用 7 只）

将单常量 `INDEX_SYMBOL` / `INDEX_CODE` 升级为静态注册表 `BENCHMARK_INDICES`（`000001.SH` 仍保持默认看板指数常量 `DEFAULT_INDEX_SYMBOL` 以兼容现有代码与测试）：

| 标准代码 `symbol` | BaoStock 代码 | 名称 | 交易所 | 日 K 起点 `list_date` | BaoStock `ipoDate` | 已知历史边界 |
| --- | --- | --- | --- | ---: | ---: | --- |
| `000001.SH` | `sh.000001` | 上证指数 | SH | `19901219` | `19910715` | 早期少量 OHLC 越界跳过 |
| `000300.SH` | `sh.000300` | 沪深 300 | SH | `20050104` | `20050408` | 2005 年起零缺口、零异常 |
| `000905.SH` | `sh.000905` | 中证 500 | SH | `20050104` | `20070115` | 2005 年起连续（1 条 OHLC 异常跳过） |
| `000852.SH` | `sh.000852` | 中证 1000 | SH | `20050104` | `20141017` | **缺失 2011 全年（243 日）**，2012-01-04 起连续 |
| `000016.SH` | `sh.000016` | 上证 50 | SH | `20040102` | `20040102` | 2004 年起零缺口、零异常 |
| `399001.SZ` | `sz.399001` | 深证成指 | SZ | `19910403` | `19950123` | 早期少量 OHLC 越界跳过与 5 条 `prev_close` 为空 |
| `399006.SZ` | `sz.399006` | 创业板指 | SZ | `20100601` | `20100601` | 2010 年起连续（早期 10 条 OHLC 异常跳过） |

> **关于科创 50（`000688.SH`）**：实测确认 BaoStock 无 `sh.000688` 元数据及日 K，不纳入首批 BaoStock 宽基同步列表。后续如需科创 50 或中证全指，可通过扩展独立指数数据源（如腾讯/东财指数日 K）写入同一张 `bars_1d`，`benchmarks.py` 与下游评价/回测契约无需改动。

### 2.2 宽基元数据补齐策略与存储（零迁移）

**为什么采用“启动静态白名单注册”而不是把 BaoStock `type='2'` 全量导入元数据？**
1. BaoStock `query_stock_basic()` 虽包含 `type='2'` 的全部指数元数据，但全量导入会引入数百只冷门指数，污染搜索列表并干扰元数据同步的“记录数 10% 跌幅”与“交易状态 95% 覆盖率”校验；
2. 实测证实 BaoStock 指数的 `ipoDate` 为发布日而非日 K 起始日（例如中证 1000 `ipoDate` 为 `2014-10-17`，但实际日 K 可回溯至 `2005-01-04`），静态注册表可直接固化真实日 K 起始日 `list_date`；
3. 沿用现有 `000001.SH` 的 `ensure_index()` 机制，重启服务即可自动完成全部宽基元数据注册，无需用户先重跑元数据同步或升级数据库 schema。

具体存储与注册行为：
- **不新增表、不升 schema 版本**：复用 `metadata.db/instruments`（`asset_type='INDEX'`）、`metadata.db/instrument_mappings(source='baostock')` 与 `daily.db/bars_1d`。
- **启动幂等注册**：在 `storage/repositories/bars/daily.py` 将 `ensure_index(root)` 扩展为 `ensure_indices(root)`（保留 `ensure_index` 别名避免破坏现有测试导入）：
  - 对清单内 7 只指数，若 `symbol` 不存在则插入 `instruments`；
  - 若 `data_sources` 已存在 `baostock`（或由 `ensure_indices` 幂等确保存在），同步幂等写入 `instrument_mappings(instrument_id, 'baostock', source_symbol)`；
  - 绝不修改已存在记录的 `id`，确保离线 `.sfk` 包与已有 `000001.SH` 行完全兼容。
- **隔离边界**：所有宽基指数保持 `asset_type = 'INDEX'`，不进入 `daily_imports` / `status_imports` 统计，不生成 `daily_suspensions` 或 `adjustment_factors`，不分配 `factors.db/security_slots`，写入时不写 `change_log`。

### 2.3 指数同步与校验规则

1. **单指数同步（复用现有接口）**：
   - `target_stock(db, symbol)` 对所有 `asset_type = 'INDEX'` 按映射表（或注册表）返回 `StockSpec`；
   - `workers/backfill/pool.py` 的 `fetch()` 将 `job.key == INDEX_CODE` 改为检查是否属于指数代码集合（不请求复权因子）；
   - `workers/backfill/daily.py` 的 `sync_index(db, start, end, symbol=DEFAULT_INDEX_SYMBOL, *, full=False)` 支持任意已注册指数，且单次支持批量同步多只指数（`sync_benchmarks(db, symbols, start, end, mode)`）。
2. **指数校验规则（兼顾上游历史缺口与增量完整性）**：
   - 拒绝空响应、未知代码、非不复权行、非开放日或重复日期；
   - 保留单行 OHLC 异常隔离（跳过并记录日志），允许 `prev_close` 为 `NULL`；
   - **日期覆盖校验**：
     - 全量回补时，允许上游已知历史空窗（如 `000852.SH` 缺失 2011 全年），在任务日志中明确列出缺失年份/天数而不阻断整只指数入库，但强制要求最新截止开放日到达（`max(seen) == max(dates)`）且无异常空响应；
     - 日常增量补齐（请求区间较短，如最近 N 个交易日）仍要求目标开放日全覆盖，发现缺日即报错重试；
     - 同步完成后写入有效日 K，由下游查询层按实际请求区间精确检查缺口（见 2.4 节 `continuous_from` 与 `strict=True`）。
   - 增量模式下，仅同步该指数本地 `MAX(trade_date)` 之后的开放日（无本地数据时从注册 `list_date` 起全量拉取）。
3. **触发入口**：
   - 现有 `POST /api/daily/sync/{symbol}` 自动支持全部 7 只宽基；
   - 新增 `POST /api/daily/sync-benchmarks`（接受可选 `symbols` 与 `mode: "incremental" | "full"`），走现有 BaoStock 调度槽，返回 `202` 与 `run_id`；
   - 在每日增量流程（手动「每日增量」与定时日更）完成全市场股票日 K 后，追加增量刷新本地已有数据的宽基指数（单指数失败只记告警日志，不回滚已提交的股票日 K 检查点）。

### 2.4 共享基准查询契约（Python 服务 + HTTP）

新增模块 `stockfarm/services/market/benchmarks.py`：

```python
class BenchmarkStatus(TypedDict):
    symbol: str
    name: str
    exchange: str
    first_date: int | None
    last_date: int | None
    continuous_from: int | None  # 从该开放日起至 last_date 零缺口（如 000852.SH 为 20120104）
    bar_count: int
    missing_count: int           # [first_date, last_date] 内缺失开放日数（含被跳过的异常行）
    aligned_through: int | None  # 若 last_date >= 股票 complete_through 则返回 complete_through，否则 None

class BenchmarkSeries(NamedTuple):
    symbol: str
    days: np.ndarray            # int32, shape (T,), 与入参 days 对齐
    open: np.ndarray            # float64, 元/点, 缺失为 NaN
    close: np.ndarray           # float64, 元/点, 缺失为 NaN
    ret_close: np.ndarray       # float64, close[t]/close[t-1] - 1, 首日无前值则为 NaN
    ret_open: np.ndarray        # float64, open[t]/open[t-1] - 1, 首日无前值则为 NaN
    missing_days: list[int]     # 区间内缺失的开放日，绝不前向填充
```

- `list_benchmarks(root: Path) -> list[BenchmarkStatus]`
- `load_benchmark(db: sqlite3.Connection, symbol: str, days: Sequence[int], *, strict: bool = True) -> BenchmarkSeries`
  - `strict=True` 时，若 `missing_days` 非空抛出 `BenchmarkCoverageError`（包含缺失日期列表），防止评价或回测悄悄拿前值填充计算失真超额；
  - 首日收益率若需要与前一开放日衔接，允许向前回溯 1 个本地开放日读取 `prev_bar` 计算 `days[0]` 的日度收益（无前一日则为 `NaN`）。
- HTTP 接口：
  - `GET /api/daily/benchmarks`：返回 `list_benchmarks(root)`；
  - `POST /api/daily/sync-benchmarks`：发起宽基同步任务，返回 `{"id": run_id, "symbols": [...]}`（202）。

### 2.5 系统数据能力探针（`Capabilities`，支撑双线路禁用策略）

新增模块 `stockfarm/services/capabilities.py` 与只读接口 `GET /api/capabilities`，供前端、因子评价（M3/M4）和回测引擎（步骤 3）统一判定当前本机数据支持哪些能力：

```json
{
  "daily_ready": true,
  "complete_through": 20261215,
  "ready_start": 19901219,
  "benchmarks": {
    "ready": true,
    "available": ["000001.SH", "000300.SH", "000905.SH", "000852.SH"],
    "aligned": ["000300.SH", "000905.SH"]
  },
  "tradeability": {
    "ready": true,
    "rules_version": 1
  },
  "historical_industries": {
    "ready": false,
    "schemes": [],
    "disabled_reason": "未导入历史时点行业数据，已禁用行业中性化、分行业分析与行业约束"
  },
  "historical_index_members": {
    "ready": false,
    "indices": {},
    "disabled_reason": "指数成分仅包含首次采集后的快照，缺少历史调仓记录"
  },
  "financial_pit": {
    "ready": false,
    "report_count": 0,
    "disabled_reason": "财务数据尚未接入因子/回测 PIT 面板"
  }
}
```

- **契约约定**：
  - M1 阶段 `historical_industries`、`historical_index_members`（历史完整调仓）、`financial_pit` 统一返回 `ready: false` 及中文 `disabled_reason`（若后续线路 B 落地历史行业表且存在有效数据，则自动探测返回 `ready: true` 及各 `scheme` 覆盖区间）。
  - 下游模块（评价与回测）在收到需要历史行业的请求时，必须先检查 `capabilities()["historical_industries"]["ready"]`，未就绪时统一返回 `409 Conflict` 并透传 `disabled_reason`，**禁止降级使用 `instruments.industry` 静态快照**。

---

## 3. M2：A 股板块、涨跌停与可交易性掩码

### 3.1 板块推断与回填

新增模块 `stockfarm/services/market/rules.py`：

```python
Board = Literal["MAIN", "CHINEXT", "STAR"]

def infer_board(exchange: str, code: str) -> Board:
    if exchange == "SH" and code.startswith(("688", "689")):
        return "STAR"
    if exchange == "SZ" and code.startswith("30"):
        return "CHINEXT"
    if (exchange == "SH" and code.startswith("60")) or (
        exchange == "SZ" and code.startswith("00")
    ):
        return "MAIN"
    raise ValueError(f"无法识别板块: {exchange}.{code}")
```

- 在 [services/metadata/snapshot.py](../source/backend/stockfarm/services/metadata/snapshot.py) 规范化 `Instrument` 时写入 `board = infer_board(exchange, code)`，并在元数据入库时填充 `instruments.board`（已有库在下次元数据同步自动回填；M2 计算层在 `board IS NULL` 时直接调用 `infer_board` 兜底，不强制要求先重跑元数据同步）。

### 3.2 历史涨跌幅制度规则

对任意沪深 A 股（`board`、当日 `is_st`、交易日 `d`、上市以来第 `k` 个开放日 `listed_days`，上市首日 `k = 1`，即 `open_day_index(d) - open_day_index(first_open_on_or_after(list_date)) + 1`），确定整数百分比 `(up_pct, down_pct)`；向量化返回值以 `0` 表示无涨跌幅限制，最终价格面板使用 `NaN`。

| 条件（按优先级从上到下匹配） | `up_pct` | `down_pct` | 依据 |
| --- | ---: | ---: | --- |
| `d < 19961216` | `0` | `0` | 1996-12-16 前全市场无涨跌停 |
| `board == "STAR"` 且 `k <= 5` | `0` | `0` | 科创板上市前 5 个交易日无涨跌幅 |
| `board == "STAR"` 且 `k >= 6` | `20` | `20` | 科创板 20%（含 ST） |
| `board == "CHINEXT"` 且 `d >= 20200824` 且 `k <= 5` | `0` | `0` | 创业板注册制上市前 5 日无涨跌幅 |
| `board == "CHINEXT"` 且 `d >= 20200824` 且 `k >= 6` | `20` | `20` | 创业板注册制 20%（含 ST） |
| `board == "MAIN"` 且 `d >= 20230410` 且 `k <= 5` | `0` | `0` | 主板全面注册制上市前 5 日无涨跌幅 |
| `k == 1` 且 `20140101 <= d < 20230410`（主板或 2020-08-24 前创业板） | `44` | `36` | 核准制新股首日 +44% / -36% |
| `k == 1` 且 `d < 20140101` | `0` | `0` | 2014 年前新股首日不设涨跌幅 |
| `is_st == 1` 且 `d >= 19980422`（主板或 2020-08-24 前创业板） | `5` | `5` | ST / \*ST 5% 涨跌幅 |
| 其余情形 | `10` | `10` | 常规 10% 涨跌幅 |

> **关于 `listed_days` 的精确口径**：
> - 按全市场上海开放日历（`trading_calendar`）计算该股自 `list_date` 起经历的开放日序号 `k`（上市首日为 `1`）。若 `list_date` 早于日历起点（如 1990 年老八股），`list_date < calendar[0]` 时视为已满上市初期（`k` 极大），不触发新股规则。
> - 若某股在前 5 日存在停牌，精确制度是“上市后前 5 个**有成交**交易日”；考虑到新股上市前 5 日停牌极罕见，采用按实际上市后开放日计数（或统计累计交易日数），文档与单测保持一致即可。当前实现统一按上市以来的上海开放日数计算制度前 5 日和 `NEW_LISTING`，不累计有效行情天数。上市日晚于请求日期时标记 `OUTSIDE`，上市日等于日历起点时从 `1` 计数。

### 3.3 零误差整数向量化涨跌停价公式

所有价格先转为整数（单位：`0.0001` 元，与 `daily.db/bars_1d` 存储单位完全一致；若输入为 `float64` 元面板，执行 `np.rint(price * 10000.0).astype(np.int64)`）：

$$\text{limit\_up}_{1e4} = \left\lfloor \frac{\text{prev\_close}_{1e4} \times (100 + \text{up\_pct}) + 5000}{10000} \right\rfloor \times 100$$

$$\text{limit\_down}_{1e4} = \left\lfloor \frac{\text{prev\_close}_{1e4} \times (100 - \text{down\_pct}) + 5000}{10000} \right\rfloor \times 100$$

- **数学等价性**：对任意精确到分的 `prev_close`，该公式与 `Decimal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)` **100% 逐点等价**，无浮点精度漂移，且可在 NumPy `int64` 矩阵上一次性向量化计算。
- **特例自洽解除（退市整理期首日 / 恢复上市首日 / 早期股改复牌）**：
  - 实证表明 2025 全年仅有的 15 条突破理论限价记录全部为退市整理期首日（当日制度不设涨跌幅）。
  - 规则：若当日理论上有涨跌停限制，但实际行情满足 `high_1e4 > limit_up_1e4` 或 `low_1e4 < limit_down_1e4`（即当日突破理论限价至少 1 分），自动将该格标记为 **`UNLIMITED_PRICE`（当日无涨跌停特例）**，清除该格的 `limit_up` / `limit_down` 与涨跌停位，避免误把无涨跌幅特例日标成涨跌停不可成交。
  - 若 `prev_close` 缺失或 `<= 0`，亦不生成涨跌停价。

### 3.4 统一可交易性位掩码（`TradeabilityMask`）

新增模块 `stockfarm/services/market/tradeability.py`，对外暴露与因子矩阵同构的 `(T, N)` 矩阵契约（`T` 个开放日 × `N` 个永久 `slot_id`，与 `factors.db/security_slots` 一一对应）：

```python
class TradeFlag(IntFlag):
    OUTSIDE          = 1 << 0   # 未上市或已退市
    SUSPENDED        = 1 << 1   # 已确认停牌（不可买不可卖）
    NO_BAR           = 1 << 2   # 应交易但无正式日 K（异常，阻断交易）
    IS_ST            = 1 << 3   # 当日 ST / *ST
    NEW_LISTING      = 1 << 4   # 上市开放日数 <= new_listing_days（参数化）
    LIMIT_UP_OPEN    = 1 << 5   # 有涨停且 open >= limit_up（开盘买不进）
    LIMIT_DOWN_OPEN  = 1 << 6   # 有跌停且 open <= limit_down（开盘卖不出）
    LIMIT_UP_CLOSE   = 1 << 7   # 有涨停且 close >= limit_up（收盘买不进）
    LIMIT_DOWN_CLOSE = 1 << 8   # 有跌停且 close <= limit_down（收盘卖不出）
    ONE_WORD_UP      = 1 << 9   # LIMIT_UP_OPEN 且 high == low（全天一字涨停）
    ONE_WORD_DOWN    = 1 << 10  # LIMIT_DOWN_OPEN 且 high == low（全天一字跌停）
    UNLIMITED_PRICE  = 1 << 11  # 当日不设涨跌幅（制度免限或行情突破特例）
    LOW_LIQUIDITY    = 1 << 12  # amount < min_amount（参数化，默认 min_amount=0 不置位）
```

对外核心输出结构：

```python
class TradeabilityPanel(NamedTuple):
    days: np.ndarray            # int32, shape (T,)
    slots: dict[str, int]       # 永久证券代码 -> slot_id（与 factors.db 一致）
    flags: np.ndarray           # uint16, shape (T, N), TradeFlag 位掩码
    limit_up: np.ndarray        # float64, shape (T, N), 元; 无限制或无行情为 NaN
    limit_down: np.ndarray      # float64, shape (T, N), 元; 无限制或无行情为 NaN
    listed_days: np.ndarray     # int32, shape (T, N), 上市以来开放日数; 未上市/退市为 0
```

提供两个标准入口，分别满足矩阵批处理（因子评价/向量化回测）与逐日/单股查询（事件驱动回测/诊断）：

1. **全市场面板构建**：
   ```python
   build_tradeability(
       root: Path,
       days: Sequence[int],
       *,
       new_listing_days: int = 60,
       min_amount: float = 0.0,
       slots: dict[str, int] | None = None,
   ) -> TradeabilityPanel
   ```
   - 优先从 `factors/_market.db`（复用 `panel_cache` 锁定只读快照）批量读取所需字段，缓存不可用时自动回退至 `Market` 直接读 `daily.db` + `metadata.db`；
   - 换码证券遵循与因子引擎相同的 [identity.py](../source/backend/stockfarm/services/factors/identity.py) 生效日去重规则，保证列号与因子 Tile 严丝合缝。
2. **常用判定辅助函数（防下游重复写位运算）**：
   - `can_buy(flags, *, price_mode="open", exclude_st=True, exclude_new=True, strict_one_word=False, exclude_low_liq=False) -> np.ndarray[bool]`
   - `can_sell(flags, *, price_mode="open", strict_one_word=False) -> np.ndarray[bool]`
   - 说明：`price_mode="open"` 时买入检查 `LIMIT_UP_OPEN`（或 `strict_one_word=True` 时仅检查 `ONE_WORD_UP`）、卖出检查 `LIMIT_DOWN_OPEN`；`price_mode="close"` 时检查 `LIMIT_UP_CLOSE` / `LIMIT_DOWN_CLOSE`。`OUTSIDE | SUSPENDED | NO_BAR` 恒定不可买、不可卖。

### 3.5 是否回写 `metadata.db/instrument_status.limit_up/limit_down`？

**不回写，坚持纯派生计算。** 原因有三：
1. `daily.db/bars_1d` 已有 1,821 万条现成精确的 `prev_close` 与 `is_st`，无需对 619 MB 的 `metadata.db` 做 1,880 万行重写（避免膨胀 WAL、延长离线 `.sfk` 导入时间和复杂化 `change_log`）；
2. `new_listing_days`、`min_amount` 等参数因策略而异，本身不能写死进数据库；
3. 全整数向量化计算 10 年全市场采用 8 日分块计算，离线合成面板测试低于 500 ms，满足评价与回测的内存及延迟要求。

---

## 4. 实施切分与验收标准

M1 与 M2 均无数据库 schema 变更，完全向下兼容既有 `VERSION = 14` 与 `.sfk` 离线包，可拆分为两个独立、可原子提交的迭代：

| 阶段 | 代码改动范围 | 必须通过的验收检查 |
| --- | --- | --- |
| **M1 · 多宽基基准与能力探针** | `services/market/benchmarks.py`、`services/capabilities.py`、`services/backfill/daily.py`、`storage/repositories/bars/daily.py`、`workers/backfill/{daily,pool}.py`、`workers/metadata/scheduler.py`、`api/daily.py`、`api/metadata.py`（或独立 `api/capabilities.py`）、前端进程管理「同步宽基指数」入口 | 1. 离线单测：7 只宽基幂等注册、单指数与批量同步、上游历史空窗（如中证 1000 缺 2011 年）记日志不阻断而增量缺日拒收、每日增量附带更新失败不回滚股票检查点；<br>2. 严格隔离：同步宽基不写 `change_log`、不影响 `daily_imports` / `security_slots` / 因子门禁；<br>3. `list_benchmarks` 准确计算 `continuous_from` / `missing_count`，`load_benchmark` 严格模式缺日报错、非严格模式返回 `missing_days`、支持 `open/close` 双收益口径；<br>4. `GET /api/capabilities` 准确反映就绪状态与禁用原因；<br>5. 既有 233 项后端测试、前端构建与 `.sfk` 回归全绿 |
| **M2 · 板块、涨跌停与可交易性掩码** | `services/market/rules.py`、`services/market/tradeability.py`、`services/metadata/snapshot.py`（回填 `board`） | 1. 纯函数单测：完整覆盖 1996/1998/2014/2019/2020/2023 六大制度节点、主板/ST/科创板/创业板/689 CDR、整数分公式与 `Decimal.ROUND_HALF_UP` 逐点一致；<br>2. 边界单测：一字涨停/一字跌停、T 字板（`open==limit_up` 但 `low<limit_up`）、退市整理期首日突破限价自动置 `UNLIMITED_PRICE`、`prev_close` 为空、换码证券列对齐、停牌与 `NO_BAR` 拦截；<br>3. `can_buy` / `can_sell` 辅助函数覆盖 `open` / `close` 与 `strict_one_word` 组合；<br>4. 性能冒烟：合成 5,500 股 × 2,500 日面板计算耗时 < 500 ms |
