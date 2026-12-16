# 日频因子引擎设计与实现

**实现基线 · 2026-12-16 · schema 17**。本文描述当前代码行为。数据库迁移按版本追加，因子结果库按需创建并自行使用内部 schema 1。实现入口见 [因子服务](../source/backend/stockfarm/services/factors)、[调度器](../source/backend/stockfarm/workers/factors/scheduler.py) 和 [SQLite 迁移](../source/backend/stockfarm/storage/migrations)。

## 能力与入口

因子研究支持公式校验、限时试算、版本注册、依赖管理、全量/增量/续算任务、发布结果查询、诊断数据补充与垃圾回收。页面和 API 只提供研究及历史评价能力，不执行订单，也不构成策略回测或未来收益预测。

- `GET /api/factors/readiness` 返回来源、连续就绪区间、缺口、输入游标与调度状态。
- `GET /api/factors/catalog` 返回字段、算子、NumPy 白名单、衍生算子及依赖引用。
- `POST /api/factors/validate` 校验公式并解析其字段、依赖、回看范围和截面算子。
- `POST /api/factors/preview` 试算。最多回看 500 个交易日，单股最多输出 60 日，截面只支持一天，预算 15 秒且同时一个试算。
- `POST /api/factors` 与 `POST /api/factors/{key}/versions` 注册不可变版本并排队，需要 `Idempotency-Key`。新版固定上游版本绑定，已有下游不会静默升级。
- `GET /api/factors/{key}/values` 读取已发布序列或截面，最多每页 500 项。分页可固定 `release_id`。
- `POST /api/factors/{key}/jobs` 请求 `incremental`、`full` 或 `resume` 任务。维护接口提供 GC 预览/执行和行情核对重算。
- `GET`、`POST /api/factors/diagnosis/stock/{symbol}` 分别读取与补充个股诊断。计算口径见[架构设计](architecture.md#个股因子诊断)。

请求字段与错误状态以 [API 实现](../source/backend/stockfarm/api/factors.py) 为准。试算和查询不自动生成未发布数据。诊断 GET 也只读取已保存数据，POST 才补充缺失或失效结果。

## 数据就绪与字段

默认使用 BaoStock 已确认的正式日 K、交易状态和复权事件。要求本地交易日历、沪深 A 股资料以及配置区间连续完成日 K 与状态批次。可用 `STOCKFARM_FACTOR_START=YYYYMMDD` 设置起点。切换来源需重启服务并重新发布相关因子。

设置 `STOCKFARM_FACTOR_SOURCE=qlib` 时，使用同基线的 Qlib 数据及正式不复权日 K。缺少与基线匹配的指标或复权证据时保留空值。Qlib 模式的日历就绪表示日期有对应记录，不据此把个股缺失推定为停牌。来源实现见 [market.py](../source/backend/stockfarm/services/factors/market.py) 和 [字段注册](../source/backend/stockfarm/services/factors/formula.py)。

行情日期按上海开放日历对齐。股票代码沿革只合并有公告依据的换码关系，按生效日选择唯一来源，原始行情表和下载检查点仍使用原代码。当前规则如下。

| 原代码 | 新代码 | 生效日与依据 |
| --- | --- | --- |
| `000022.SZ` | `001872.SZ` | [招商港口公告](https://static.cninfo.com.cn/finalpage/2018-12-26/1205690369.PDF)，2018-12-26 |
| `000043.SZ` | `001914.SZ` | [招商积余公告](https://static.cninfo.com.cn/finalpage/2019-12-06/1207141416.PDF)，2019-12-16 |
| `300114.SZ` | `302132.SZ` | [中航成飞公告](https://disc.static.szse.cn/download/disc/disk03/finalpage/2025-02-15/cedb693a-f5ee-4463-9682-ea33d406b569.PDF)，2025-02-17 |

不根据简称或价格相似度推断换码。字段单位遵循后端因子面板，价格和金额以元，股本和成交量以股，比例用小数。日 K 可用字段与 Qlib 指标的优先级和缺失处理见 [market.py](../source/backend/stockfarm/services/factors/market.py)。

## 公式计算

公式解析为受限 AST，不使用 `eval`。表达式支持常数、字段、因子引用、四则运算、注册算子和固定参数数量的 NumPy 函数。源码位置随公式错误返回。单公式最多 4 KiB、256 个 AST 节点、32 层嵌套，窗口为 1 至 1250 个开放日。展开依赖后最多 4096 个节点、64 层依赖、2500 日回看。完整白名单由 `GET /api/factors/catalog` 提供。

内置算子包括逐点 `ABS`、`LOG`，截面 `RANK`、`ZSCORE`，位移 `REF`、`RET`、`DELTA`，双序列滚动 `CORR`、`COV`，以及 `TS_RANK`、`DECAY_LINEAR`、`MEDIAN`、`MA`、`SUM`、`MIN`、`MAX`、`STD`。实现与定义见 [builtin.py](../source/backend/stockfarm/services/factors/builtin.py)。滚动算子需要完整窗口，`RET` 要求两端有效。空值按原因传播，除零及非有限计算结果记为算术异常。每个 AST 节点在停牌或无有效行情的当日均被屏蔽，因此嵌套引用与直接跨日引用在停牌边界可能有不同结果。

自定义算子解析 Python 函数语法树，只允许局部赋值、四则运算、系统算子及 NumPy 白名单调用，不执行用户脚本。注册版本存储展开后的公式，后续编辑算子不会更改已发布版本。

## 版本、调度和发布

`factors.db` 保存证券永久列、因子与公式版本、固定依赖、任务队列、发布清单、月份覆盖和诊断数据。每个公式版本的结果单独保存在 `data/factors/<version_id>.db`，按自然月和 128 列桶保存压缩矩阵及缺失原因。证券 `slot_id` 单调追加，不因排序变化而重排。发布清单引用月份数据块，查询按发布号读取并校验块摘要。

日 K 和元数据变更在各自数据库业务事务内登记游标。调度器根据游标和依赖关系安排常驻计算子进程池，默认最多 4 个，可由 `STOCKFARM_FACTOR_WORKERS` 设为 1 至 8。计算库线程数限制为 1。后台可并行执行无依赖冲突的任务，发布阶段检查输入游标与上游发布号，校验通过后原子切换当前发布。失败、取消或输入变化不会替换上一个成功发布。重启时恢复未完成任务，并由空闲期回收未引用结果。自动追赶可用 `STOCKFARM_FACTOR_AUTO=0` 暂停，已登记任务仍会执行。

行情面板缓存用于共享计算输入。读取前核对游标、日期、列宽和字段，缓存不满足条件时从行情库读取。缓存发布使用临时表和事务保持快照一致；只有损坏或版本不兼容才重建。

历史代码变更目前由 [identity.py](../source/backend/stockfarm/services/factors/identity.py) 中有依据的映射处理，尚无通用证券代码沿革表。公式结果按当前可用历史数据回算，不保证历史时点可见性。财务 PIT、历史行业、历史指数成分和策略订单回测尚未接入因子结果管线。

## 验证和性能边界

后端测试使用临时数据库和离线合成数据。仓库内 `source/backend/benchmarks/factors.py`、`pipeline.py` 与 `batch.py` 可分别测布局原型、端到端单任务和任务批次。它们的数字是特定本机与合成数据的观测，不代表真实全市场运行时间。20 年全市场、多因子及长依赖公式的端到端压力测试尚未完成。

常规检查命令见[仓库协作指南](../AGENTS.md#验证)。因子计算单测位于 `source/backend/tests/test_factor_engine.py`、`test_factor_formula.py`、`test_factor_market.py` 与 `test_factor_worker.py`。不得用仓库根目录的真实运行数据作为测试输入。
