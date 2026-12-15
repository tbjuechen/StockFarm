# StockFarm 日频因子引擎设计

**评审稿 v2 · 2026-12-15 · 基于 `3548e9f`**。本文提出修订后的日频因子引擎设计，尚未实现。文中的接口、目录、参数和性能目标均为提案。现有能力见[产品需求](requirements.md)、[数据源说明](data-sources.md)和[架构设计](architecture.md)。

后续评审见 [v3 修订建议](factor-engine-v3.md)，重点讨论历史代码变更、全市场去重、增量恢复和矩阵列映射。

## 1. 用户要完成什么

用户在完成本地 BaoStock 历史日线回补后，可以在浏览器输入公式，试算验证后点击「注册并计算」。系统保存公式和依赖版本，自动排队计算本地沪深 A 股历史数据并落盘。用户可以查某只股票的历史序列、查某天的市场排名，也可以在下一条公式中引用它。后续每天收盘完成日 K 增量更新后，后台因子计算服务自动按依赖顺序补算当日结果。

一个因子在一个交易日给一只股票产生一个数值或空值。下面三行分别注册，左列是标识，右列是编辑器输入。

| 标识 | 公式 | 解释 |
| --- | --- | --- |
| `volume_ratio_5` | `volume / MA(volume, 5)` | 当日成交量相对含当日在内的五日均量 |
| `momentum_20` | `RET(adj_close, 20)` | 后复权收盘价相对 20 个交易日前的变化率 |
| `score` | `0.6 * RANK(momentum_20) + 0.4 * RANK(volume_ratio_5)` | 分别在当日有效样本内排名，再加权 |

**前置门禁（历史回补就绪）**：因子试算、注册计算与自动增量要求本地已完成 BaoStock 全历史连续日线回补（`daily_imports.fields_complete = 1` 且与 `meta.status_imports` 匹配，从最早可用开放日到最近一个已完成开放日之间零缺口）。未就绪时，界面展示缺失交易日并引导至日 K 回补，接口仅允许查看定义与语法校验，拒绝试算和计算。每日盘中或收盘后、当日增量尚未跑完前，因子服务继续正常对外提供截至上一个已完成开放日的结果，等增量完成后自动补齐当日。

### 关键架构决策（已定稿）

| 编号 | 采用规则 | 说明与后续演进 |
| --- | --- | --- |
| D1 | 窗口按交易所开放日计数，停牌占位为空，严格要求完整窗口 | 语义干净，避免把跨长期停牌的旧 K 线拼成均线；复牌后长窗口会连续为空。若需“最近 N 根有效 K 线”，后续另设算子 |
| D2 | 依托历史回补就绪门禁，仅计算全市场完整核对的交易日 | 缺行情不再是常态，无需向全链路透传「部分样本」标记；遇到未完成或异常缺口日期直接阻断，不产出残缺截面 |
| D3 | 首版复权价格只使用经连续核对的 BaoStock 后复权数据 | 同步暴露 `adj_open`、`adj_high`、`adj_low`、`adj_close`。Qlib 复权口径与通达信无停牌表适配记入第 8 节 TODO |
| D4 | 引用固定到具体公式版本，改公式时由用户选择升级哪些下游 | 避免已有组合静默漂移；补齐无引用删除、查看并批量升级旧版下游的维护闭环 |
| D5 | `factors.db` 管元数据 + 每版本独立 SQLite 存 2D Tile 压缩矩阵 BLOB | 兼顾单股序列与单日截面双快、增量零复制复用历史年份、删版本直接删单文件，且无需引入 Parquet/PyArrow 依赖；需要外部研究时按需导出 |

**本期边界**包括日频量价、有限窗口、全市场截面、试算、注册、回补、每日自动增量、查询、删除归档与恢复。暂缓财报、估值、历史行业、分钟因子、可执行脚本、策略回测和收益评价。当前财报无法完整还原首次采集前的修订，行业仅有最新值。第一版结果表达按当前本地数据回算的历史，不能证明当时就能看到相同结果。

## 2. 从编辑到查询

在[前端路由](../source/frontend/src/App.vue)增加「因子研究」。顶部显示当前因子服务就绪状态（已就绪至哪一天、自动更新状态或待补齐提示）。管理页列出标识、当前版本、依赖、最近计算日、有效数与应有数、数据是否过期、最近任务及操作（查看、发新版、重算、删除/归档）。编辑页分为公式、字段与算子目录、试算结果三部分，窄屏按该顺序排列。

1. **编辑**。填写中文名称、唯一标识、公式和自动更新开关，默认开启。目录显示单位、来源、参数、示例及已发布的因子版本。输入时补全，服务端校验后标出错误位置、依赖树和需要回看多少天。
2. **试算**。选择一只股票和日期区间，或一个交易日的市场截面。返回数值、参与排名数、缺失原因和数据截止日。不含截面算子的单股试算只读取该股数据；含 `RANK` / `ZSCORE` 时先算完整截面再筛选单股。试算不注册、不落结果库、不启动下载。
3. **注册并计算**。展示依赖版本与预计范围。点击后跳转任务详情。关闭浏览器不影响计算。正式注册默认覆盖本地全部已就绪历史。
4. **查看与维护**。详情页可切换个股曲线、按日排序的截面和依赖图。可重试、取消、开关自动更新、发布新版本、查看并一键升级停留在旧版的下游，以及删除/归档无下游引用的因子或旧版本。新版就绪前保留旧版查询并清楚标注。禁止把空值画成零或跨缺口连线。

### 可手算的验收样例

下面用未复权的合成价格演示 `r = RET(close, 1)` 和 `p = RANK(r)`。四只股票均在上市区间内，D1 至 D3 是连续开放日。

| 股票 | D1 收盘 | D2 收盘 | D3 收盘 | D3 的 r | D3 的 p |
| --- | ---: | ---: | ---: | ---: | ---: |
| 甲 | 10 | 10 | 11 | 0.10 | 0.75 |
| 乙 | 20 | 20 | 22 | 0.10 | 0.75 |
| 丙 | 10 | 10 | 9 | -0.10 | 0 |
| 丁 | 10 | 停牌 | 12 | 空 | 空 |

D3 应有 4 只，有效 3 只。甲乙占第 2、3 名，平均名次为 2.5，百分位为 `(2.5 - 1) / (3 - 1) = 0.75`。若后来更正丁的 D2 收盘为 10，丁的收益率为 0.20，排名为 1，甲乙都变为 0.5。**仅更正一只股票，也可能需要重算其他股票的历史值。**

## 3. 输入数据与计算契约

### 3.1 就绪门禁、日历与股票池

- **就绪门禁**：要求 `metadata.db` 存在完整交易日历与沪深 A 股证券资料，且 `daily.db` 在最早已完成开放日至最近已完成开放日 `[ready_start, ready_end]` 内，所有上海开放日均满足 `daily_imports.fields_complete = 1` 且与 `meta.status_imports` 的 `run_id` 对齐。日历内部缺日或出现回补断层时，门禁返回未就绪并列出缺口日期。
- 使用上海时区和本地两市共用开放日历，日期保存为 `YYYYMMDD` 整数。
- 每天按[证券资料](../source/backend/stockfarm/services/metadata/snapshot.py)选择沪深 A 股，满足 `list_date <= d` 且退市日为空或 `d < delist_date`。纳入当时上市、今天已退市的股票，保留 ST，排除指数。上市日期未知的证券单列警告。
- 读取 `bars_1d.is_final = 1` 的正式不复权行，排除腾讯暂算 K 线。已确认停牌以 `daily_suspensions` 或 `instrument_status.is_trading = 0` 判断；价格与停牌冲突时记录异常并置空。引擎只在计算中补齐日历格子，不向行情库写占位行。
- 每日记录上市数 U、确认停牌数 S、应有数 E = U − S、正式有效行情数 B、有效结果数 V。行情覆盖率为 B/E，因子有效率为 V/E，分母为零显示「无样本」。停牌、字段缺失、复权未核对、窗口不足、算术异常等分别统计。停牌当日即使 `REF` 能取到历史值也不输出数值。
- 若某开放日因异常导致 B < E（存在既无正式日 K 又无停牌记录的应有股票），记录数据异常并阻断该日及之后的发布，提示用户修复对应日期回补，不将残缺截面静默发布。

### 3.2 字段和复权

| 首版字段 | 来源与换算 |
| --- | --- |
| `open`、`high`、`low`、`close` | `daily.db/bars_1d` 对应整数除以 10,000，单位元，保持原价 |
| `adj_open`、`adj_high`、`adj_low`、`adj_close` | 原价乘截至 d 最后一个已生效事件的 `back_adjust_factor`（含事件日） |
| `volume`、`amount` | 成交量用股，成交额由分除以 100 得元。真实零值保留；`amount` 允许为 NULL，缺失时记独立原因码 `FIELD_MISSING` |

复权核对参考[日线查询](../source/backend/stockfarm/storage/repositories/bars/daily.py)和[图表换算](../source/frontend/src/api/stocks.ts)。逐股从其上市后首个本地开放日至 **d 当日** 核对正式日 K 或停牌记录的 `factors_checked = 1`（处理极少数 `list_date` 落在休市日或早于本地日历起点的老股边界）。连续核对完整且尚无事件时乘数为 1；缺一段则从缺口起返回 `ADJUSTMENT_UNVERIFIED`。不使用未来事件、最后交易日的前复权锚点或未核对的原价替代。价格和成交额仅在数据访问层换算一次。

### 3.3 公式语言 v1

公式只有一个表达式。名称按小写规范化，标识匹配 `[a-z][a-z0-9_]{0,63}`，不能与字段、函数、保留路由名（`catalog`、`validate`、`preview`、`jobs`、`readiness`、`maintenance`）或已有因子重名。数值常量为有限十进制数。按括号、函数调用、一元正负、乘除、加减顺序求值，同级二元运算左结合。常量可广播，根表达式必须依赖至少一列数据。结果为可空 Float64，收益率用小数，界面负责百分比显示。

| 表达式 | 对开放日 t 的定义 | 额外回看天数 |
| --- | --- | ---: |
| `ABS(x)`、`LOG(x)` | 逐点绝对值、自然对数（`x <= 0` 记算术异常转空） | 0 |
| `REF(x,n)` | 取 t−n 的值，严格按开放日定位 | n |
| `RET(x,n)` | `x / REF(x,n) - 1`，仅要求两个端点有效 | n |
| `SUM(x,n)`、`MA(x,n)`、`MIN(x,n)`、`MAX(x,n)` | 区间 [t−n+1, t] 内全部 n 项有效时计算 | n−1 |
| `STD(x,n)` | 同上，使用总体标准差，除数为 n | n−1 |
| `RANK(x)` | 同日升序平均名次从 1 起，结果为 `(名次-1)/(N-1)`，N=1 时取 0.5，N=0 全空 | 0 |
| `ZSCORE(x)` | 同日减均值再除以总体标准差，标准差为零或 N<2 则为空 | 0 |

空值参与普通算术则结果为空，除零和非有限结果（`NaN`/`Inf`）转空并记录原因；**在进入 `RANK`、`ZSCORE` 和滚动窗口前，必须显式将 `NaN`/`Inf` 规整为 `null`**（防止计算库把 `NaN` 参与排序）。截面排除空值并在原位置保留空。先按日历对齐再移位，上市前不得借用其他股票的记录。

**停牌空值屏蔽与内联等价性**：每个 AST 节点均对当日停牌/无有效行情的证券执行空值屏蔽，从而保证内联公式与引用已落盘因子结果完全一致。需注意其推论：若某股在 D2 停牌、D3 复牌，则 D3 上 `REF(REF(close, 1), 1)` 因 D2 内层结果被屏蔽而为空，而 `REF(close, 2)` 为 D1 收盘价——两者不等价属于预期行为，文档与单测显式覆盖。

解析器只接受上述语法，生成带源码位置的 AST，由后端映射到白名单算子。禁止 `eval`、属性访问、任意 SQL、文件路径和负向历史引用。初始限制：4 KiB 公式、256 个语法节点、32 层深度、整数常量窗口 1 至 1,250、展开依赖后最多 4,096 个节点和 2,500 天回看。**试算单独收紧限制**：最多 60 个输出日、500 天回看上限、一个并发槽和 15 秒预算，超时终止试算子进程。递归算子 EMA 暂缓。

## 4. 版本、每日计算服务与调度

```mermaid
flowchart LR
  UI[公式编辑器 / 管理页] --> API[校验与注册 API]
  API --> C[(factors.db)]
  MS[MetadataScheduler\n每日增量 / 回补完成事件] --> FW[FactorWorker\n常驻队列与每日自动计算服务]
  C --> FW
  FW --> W[因子计算子进程]
  M[(metadata.db)] --> W
  D[(daily.db)] --> W
  W --> T[(data/factors/version.db\n2D Tile 压缩矩阵)]
  W --> P[校验完成]
  P --> FW
  FW --> C
  Q[结果查询] --> C
  Q --> T
```

### 4.1 三种标识

| 标识 | 何时变化 | 用途 |
| --- | --- | --- |
| `version_id` | 公式、绑定的上游版本或算子语义改变 | 定义“算什么” |
| `input_epoch` | 任一行情/元数据写入提交影响因子输入 | 标明“基于哪一代行情” |
| `release_id` | 一次结果成功发布 | 固定“读哪组 Tile 映射” |

注册时解析每个引用，固定到具体的已发布版本。按依赖顺序计算，拒绝自引用、通过旧版形成的标识环和未知标识，错误返回完整路径。试算显示绑定清单，注册时若上游默认版本已变化，返回 409 要求重新确认。下游同时记录所用上游的 `release_id`。

新版本首次发布成功后才切换该因子的默认指针。已有下游继续引用旧版，用户可在详情页查看受影响下游并一键创建升级后的新版本。被自动更新的下游所依赖的旧版本仍会随每日增量更新；关闭上游独立更新或准备删除时，界面明确列出仍依赖该旧版的下游清单。

### 4.2 常驻每日计算服务（`FactorWorker`）与触发机制

**不另设独立的“每日定时钟”**，而是由随 FastAPI `lifespan` 启动的常驻服务 **`FactorWorker`**（挂在 `app.state.factors`，支持 `STOCKFARM_FACTOR_AUTO=0` 用于测试隔离）统一承接队列消费与每日自动增量：

1. **每日自动增量（事件驱动）**：StockFarm 已在[调度器](../source/backend/stockfarm/workers/metadata/scheduler.py)中提供收盘后定时日 K 增量与手动「每日增量」。每当影响日线或元数据的任务完成时，调度器回调 `FactorWorker.on_market_updated(changed_range)`：
   - 递增 `input_epoch` 并持久化脏区间；
   - 若就绪门禁通过，自动找出所有开启 `auto_update = 1`（及其依赖的旧版本）且落后于 `ready_end` 或落入脏区间的因子，按依赖拓扑序生成增量任务并入队。
2. **手动与注册触发**：用户点击「注册并计算」、手动重算或重试时，写入 `factor_jobs` 并立即唤醒 `FactorWorker`。
3. **启动兜底**：服务重启后，`FactorWorker` 执行轻量指纹检查；若发现最新已完成交易日领先于已开启自动更新因子的最新发布日（例如上次日 K 刚补完即关机），自动排队补齐。

### 4.3 互斥与轻量一致性（替代重哈希协议）

依托「完成历史回补才可用」的前置前提，不再对 6 张行情表做全量排序加密摘要，也不在回补期间强行并发算因子：

- **写算互斥（保护行情优先）**：全市场日 K 回补、元数据刷新和离线 `.sfk` 导入启动时，暂停调度新的因子任务。对于[离线写入](../source/backend/stockfarm/storage/writers/offline.py)导入（需要将 `daily.db`/`metadata.db` 切回 `DELETE` 模式并获取 `BEGIN EXCLUSIVE`），接入[应用入口](../source/backend/stockfarm/main.py)的 `market_available` 路由拦截，并在导入前先中止/等待正在读取行情库的因子计算与试算子进程退出。
- **在线脏范围记录**：日 K 每日增量、区间回补、单股修复或元数据更新完成时，将受影响的来源与日期区间 `[min_date, max_date]`（元数据/离线替换记为全范围）和递增后的 `input_epoch` 持久化到 `factors.db`。
- **发布前乐观校验**：计算启动时记录 `start_epoch`；计算完成准备切指针时，主进程在事件循环内确认“当前无活动行情写入者、就绪门禁仍通过且 `input_epoch == start_epoch`”。若已变化，放弃本次发布，合并最新脏区间后自动重排。
- **启动轻量指纹校验**：`factors.db` 缓存上次同步时 `daily.db`/`metadata.db` 的轻量指纹（`bars_1d`/`daily_suspensions`/`adjustment_factors`/`instruments`/`trading_calendar` 的行数与 `MAX(updated_at)`、`metadata_versions` 最新版本），并由命令行 `offline.py import` 写入离线变更标记。启动时几毫秒即可判断是否发生停服期间的库变更；若指纹不一致，保守标记因子需全量核对重算。

### 4.4 计算计划与增量重算范围

1. **单遍滑动窗口扫描**：后端按依赖图拓扑排序，合并相同子表达式，计算节点所需总回看天数 `L`。全量或跨年计算时，计算子进程按时间正序**单遍读取** `daily.db`（每次只增量加载 1 个自然月进入内存滑动窗口缓冲区，淘汰超出 `L` 天的旧月份，并线性传递每只股票的复权乘数与连续核对状态），避免按月重复回扫 SQLite。
2. **复用与剪枝**：相同 `input_epoch` 下直接复用上游已发布的 Tile 矩阵；不含截面算子的单股试算仅读取目标股票，不扫描全市场。
3. **资源控制**：第一版同时只运行一个正式因子计算子进程，限制计算线程数和内存；API 主进程只做校验、调度、元数据库发布和分页响应。
4. **增量传播规则**（加减均按开放日序号，多路径取并集，实际落盘按受影响自然年重写该年 Tile）：

| 输入变化 | 安全的重算范围 |
| --- | --- |
| 日常新增 1 个开放日 | 追加当天输出（加载前 `L` 个开放日），仅更新当年 Tile，历史年份零改写 |
| 区间 [a,b] 价格/成交量修订 | 逐点保持 `[a,b]`，`REF(x,n)` 影响 `[a+n,b+n]`，`RET` 取并集，滚动窗口 n 扩展到 `[a,b+n−1]` |
| 截面算子或股票池变更 | 受影响日期扩展至全部股票，继续向下游传播 |
| 停牌状态更正 | 将当日输出屏蔽变化视为每个节点的输入变化 |
| 复权事件或核对状态变更 | 从最早受影响日到本地末日，沿所有使用复权的路径传播 |
| 离线全量替换或指纹失配 | 全量重建，清理失效年份映射 |

## 5. 持久化、分库存储与故障恢复

### 5.1 元数据库与 2D Tile 结果分库

沿用 `STOCKFARM_DATA_DIR`。新增轻量元数据库 `factors.db`（纳入全局 schema 迁移），结果数据按公式版本独立存放于 `data/factors/<version_id>.db`（由因子引擎管理内部 schema 版本，原始行情库保持只读）。

**1. `factors.db` 逻辑表（始终维持 MB 级）**

| 表 | 关键字段与约束 |
| --- | --- |
| `factors` | 唯一标识 `key`、中文名、默认版本 `default_version_id`、自动更新开关 `auto_update`、归档时间 `archived_at` |
| `factor_versions`、`factor_dependencies` | 因子内版本号唯一，原文、规范化 AST、语义版本、定义摘要、上游版本外键。已注册定义不可变 |
| `input_state`、`dirty_ranges` | 单调 `input_epoch`、行情库轻量指纹、待处理脏区间队列、离线变更标记 |
| `factor_jobs` | 请求幂等键、目标版本、任务类型（全量/增量/修复）、状态、计划区间、关联 `run_id`、错误诊断 |
| `factor_releases` | `release_id`、`version_id`、`input_epoch`、精确上游 `release_id` 映射、覆盖区间 `[start_date, end_date]`、`run_id`、引擎版本、是否当前发布 |
| `factor_coverage` | 按 `(release_id, trade_date)` 保存 U、S、E、B、V 与各类缺失原因计数 |

**2. `data/factors/<version_id>.db`（2D Tile 压缩矩阵分库）**

建库时设置 `PRAGMA page_size = 32768`、`PRAGMA journal_mode = WAL`、`PRAGMA auto_vacuum = INCREMENTAL`、`PRAGMA synchronous = NORMAL`。

- **二维分块策略**：按 **`1 个自然年（约 245 个开放日）× 64 只股票（按标准 `symbol` 确定性分桶）`** 切块。
  - 每个 Tile 约 `245 × 64 = 15,680` 格：`float64` 数值矩阵（无效值用 `NaN` 占位）约 125 KB + `uint8` 元信息矩阵（低 5 位存缺失原因码，`0` 表示有效；高 3 位存质量标记）约 15 KB，经 **Zstd** 压缩后约 **60–80 KB**。
  - 单因子 20 年 × 86 个桶 ≈ **1,720 个 Tile**，单库总大小约 **120–150 MB**。
- **核心表结构**：
  - `release_years(release_id, year, dates_blob)`：该发布号在某年的有序开放日 `Int32` 数组。
  - `release_buckets(release_id, bucket_id, symbols_json)`：该发布号在某桶内的有序 `symbol` 列表（自描述，不依赖本地易变的 `instrument_id`）。
  - `tiles(tile_id, year, bucket_id, rows, cols, values_zstd, meta_zstd, sha256)`：不可变压缩矩阵块。
  - `release_tiles(release_id, year, bucket_id, tile_id)`：发布号到块的映射表。
- **为什么这样存？**
  - **单股 20 年查询**：定位 1 个桶，只查 20 个 Tile（共 ~1.5 MB），解压后直接零拷贝切片该股所在列，**< 10 ms**。
  - **单日截面排名**：定位当年 86 个桶，读 ~6 MB，解压后只取该日一行 5,500 个数排序，**< 20 ms**。
  - **每日增量零复制复用**：新增今天 1 天时，历史 19 年在 `release_tiles` 中直接复用原 `tile_id`，仅写入当年 86 个新 Tile（~6 MB）。
  - **零碎片释放空间**：删除废弃因子或清理旧版本时，直接 `unlink` 删除对应的 `<version_id>.db` 文件，无需对大库做 `VACUUM`。单版本内部清理过期 release 的无引用 `tile_id` 后执行 `PRAGMA incremental_vacuum`。
  - **精简依赖**：核心运行仅需 `polars`（或 `numpy`）与 `zstandard`，**无需将 `pyarrow` 打入核心运行依赖**（如需给外部 DuckDB/Notebook 使用，提供按需导出 Parquet/CSV 接口或 CLI）。

### 5.2 注册、发布事务与故障恢复

**注册事务**在 `factors.db` 内原子写入版本、依赖边和待执行 `factor_jobs`，提交后返回 202。相同 `Idempotency-Key` 与请求体返回原任务，键相同内容不同返回 409。

任务状态机：`queued` → `running` → `committing` → `succeeded` / `failed` / `cancelled`；上游尚未完成或失败时进入 `blocked`，上游就绪后自动唤醒。若数据充足但全部结果因除零等算术异常为空，任务失败并提示检查公式。

**结果发布与现有进程管理集成**：
- 复用[进程管理器](../source/backend/stockfarm/services/processes/manager.py)的日志展示与取消入口，新增因子任务分支。**计算子进程只往 `<version_id>.db` 写入尚未被任何发布引用的新 `tiles` 并在退出前校验摘要，不直接切换发布指针**；因此主进程发布时直接在事件循环内将 `run.state` 原子切为 `committing` 并执行发布事务，无需复用原有给子进程写库用的 `SF_EVENT commit` 管道握手。
- **发布两步提交**：
  1. 子进程完成新年份 Tile 写入与校验后返回新 `tile_id` 清单及覆盖统计。
  2. 主进程执行第 4.3 节乐观校验后，先在 `<version_id>.db` 写入新 `release_years` / `release_buckets` / `release_tiles`（仍不可见），再在 `factors.db` 单事务内写入 `factor_releases`、`factor_coverage`、切换当前发布指针并更新 `factor_jobs = succeeded`。任一步失败均不影响旧发布指针。
- **重启恢复与代码集成注意点**：
  - 扩展[历史恢复逻辑](../source/backend/stockfarm/storage/repositories/processes.py)（`History.recover`），除通过 `factors.db/factor_releases.run_id` 确认 `system.db/process_runs` 最终状态外，**同步修复 `factors.db/factor_jobs` 中遗留在 `running`/`committing` 的记录**（已有对应发布则置 `succeeded`，否则置 `failed` 或重新入队）。
  - **收紧 `History.metadata_result()` 过滤条件**：现有实现使用 `datasets[0] <> 'bars_1d'` 反选 BaoStock 元数据结果，落地前必须改为显式白名单匹配元数据 dataset，避免因子任务记录污染数据源状态页。

| 场景 | 可见结果与恢复规则 |
| --- | --- |
| 取消排队或运行中任务 | 保留旧发布不切换；已写入但未引用的孤立 Tile 由后台清理回收。进入 `committing` 后取消返回 409 |
| 进程崩溃、磁盘满或文件损坏 | 保留上次发布；重启清理孤立 Tile，重跑受影响年份 |
| `<version_id>.db` 丢失或校验失败 | 标记该发布损坏，阻止下游继续读取，提供重建入口 |
| 删除无下游引用的因子或版本 | 先在 `factors.db` 事务内移除元数据引用，再删除对应 `<version_id>.db`（含 `-wal`/`-shm`） |

首版默认每版本保留当前发布与前一次发布，以及仍被下游或活跃查询引用的 `release_id`。

### 5.3 迁移与离线兼容

按[建库模块](../source/backend/stockfarm/storage/backends/sqlite/__init__.py)约定追加迁移，基线为 011，若无其他迁移则使用 012。为既有各库提供同名 SQL，在 `FIRST_VERSION`、`TABLES` 中登记 `factors`（仅 `factors.db`，不含动态的 `<version_id>.db`），更新[迁移测试](../source/backend/tests/test_storage.py)。

现有[离线恢复](../source/backend/stockfarm/offline.py)接受 8、9、10 和当前版本 11，升级时保留 11 兼容。`.sfk` 仍只携带原有市场库，不打包因子定义或结果库。命令行或网页覆盖导入 `.sfk` 后保留本机定义，写入离线变更标记，由服务启动或导入完成后触发门禁检查与重算。

## 6. HTTP 契约草案

| 方法与路径 | 返回与行为 |
| --- | --- |
| `GET /api/factors/readiness` | 返回历史回补门禁状态、就绪区间 `[ready_start, ready_end]`、缺失交易日与自动更新状态 |
| `GET /api/factors/catalog` | 字段、算子签名、单位、口径、可引用版本与限制，供补全使用 |
| `POST /api/factors/validate` | 语法与语义校验，返回依赖绑定、回看天数、是否需要全市场截面、警告和定义摘要 |
| `POST /api/factors/preview` | 试算接口（需门禁就绪），输入公式与日期、可选代码，返回样本、覆盖与 `input_epoch` |
| `POST /api/factors` | 新建并排队（需门禁就绪）。请求头携带 `Idempotency-Key`，返回 202 |
| `GET /api/factors`、`GET /api/factors/{key}` | 分页列表、版本、上下游（含停留在旧版的下游）、当前发布、过期原因与最近任务 |
| `POST /api/factors/{key}/versions` | 指定原版本和新定义，创建候选版本。原版本已变化时返回 409 |
| `POST /api/factors/{key}/upgrade-dependents` | 将选定的停留在旧版的下游因子批量创建升级版本并排队计算 |
| `PATCH /api/factors/{key}` | 修改显示名、自动更新策略或归档状态，不修改已注册公式 |
| `DELETE /api/factors/{key}`、`DELETE /api/factors/{key}/versions/{version_id}` | 删除无下游引用且无活动任务的因子或旧版本，并回收对应结果分库文件；存在引用时返回 409 并列出依赖方 |
| `POST /api/factors/{key}/jobs` | 按版本请求增量、续算或全量重算 |
| `GET /api/factors/jobs/{id}`、`POST /api/factors/jobs/{id}/cancel` | 查询状态、阻塞原因与 `run_id`；取消未进入 `committing` 的任务 |
| `GET /api/factors/{key}/values` | 传 `symbol,start,end` 查序列，或传 `day` 查截面（单页最多 500 行，游标固定 `release_id`） |
| `POST /api/factors/maintenance/gc` | 预览或执行无引用 Tile 与过期旧版本分库回收，返回可释放/已释放空间 |

注册请求示例（`bindings` 来自校验响应，ID 均为虚构值）：

```json
{
  "key": "score",
  "name": "量价综合排名",
  "formula": "0.6 * RANK(momentum_20) + 0.4 * RANK(volume_ratio_5)",
  "bindings": {"momentum_20": "v17", "volume_ratio_5": "v21"},
  "auto_update": true
}
```

```json
{"key": "score", "version_id": "v22", "job_id": "j31", "state": "queued", "run_id": null}
```

语法、参数和未知字段返回 422，错误体包含稳定错误码、消息和源码区间（从零开始，按 Unicode 码点，左闭右开），例如 `REF(close,-1)` 返回 `INVALID_WINDOW` 和 `[10,12)`。门禁未就绪、离线导入中或版本冲突返回 409，未知资源返回 404，试算繁忙返回 429。前端不得自行解释或执行公式。

## 7. 交付顺序与验收

| 阶段 | 可审查的交付 | 必须通过的检查 |
| --- | --- | --- |
| F1 门禁、语义与试算 | 就绪门禁、字段目录、解析器、参考计算、试算 API | 第 2 节样例逐格一致。覆盖除零、`LOG` 非正、`amount` 空值、常数截面、并列、上市退市、跨年窗口、停牌复牌（含 `REF(REF)` 屏蔽边界）、复权核对与未来事件。验证单股无截面剪枝与 500 天试算上限 |
| F2 注册、分库与全量 | 版本图、2D Tile 分库、`FactorWorker`、单遍滑动窗口计算与查询 API | 注册重试幂等，循环依赖报路径。单股试算与正式截面一致。旧版引用稳定，删除无引用版本可释放磁盘，修复 `metadata_result()` 白名单，迁移 012 与旧 `.sfk` 兼容 |
| F3 每日自动增量与恢复 | 日 K 完成事件挂钩、脏区间传播、离线互斥、取消与双库恢复 | 对合成样本验证每日追加 1 日与历史单日修订结果和全量从空库重算逐格一致，确认历史年份 Tile 零复制复用。注入并发离线导入、取消、重启、`committing` 前后崩溃 |
| F4 前端与联调 | 因子研究页、门禁引导、编辑试算、旧版升级、删除与曲线/截面视图 | 浏览器验证从门禁提示、注册计算到查询、删除、旧版升级和窄屏布局。检查前端无重复换算 |

使用临时目录和离线合成数据，参考实现按证券和日期逐格求值，独立于向量化实现。键、空值位置、原因、排名和覆盖必须一致，其他浮点数绝对与相对误差各不超过 `1e-10`。重点回归现有[行情回补](../source/backend/tests/test_daily.py)、[取消与恢复](../source/backend/tests/test_processes.py)、[调度](../source/backend/tests/test_schedule.py)、[数据源健康](../source/backend/tests/test_source_health.py)和[离线迁移](../source/backend/tests/test_offline.py)。

**容量与基准测试计划**。按 5,500 只股票 × 5,000 个开放日（2,750 万格）估算，单因子 2D Tile 分库约 120–150 MB，100 个因子约 12–15 GB。F2 阶段先在 16 GB 内存、SSD 基准机上对 20 日动量及其排名做合成压测，验证分块尺寸（如 `1年×64股` vs `1年×128股`）与压缩参数（`zstandard` level 1–3）。候选验收线：全量计算峰值内存 < 4 GB、每日单日自动增量 < 15 秒、热缓存单日截面首页 P95 < 100 ms、单股 20 年序列 P95 < 100 ms。

## 8. 后续扩展 TODO

以下能力暂不纳入首版，设计中已预留扩展点：

- **TODO-1（Qlib 复权口径适配）**：为通过「一键初始化（通达信 + Qlib）」建库的用户开放经基线校验的 Qlib 后复权口径（记录 `adj_source = baostock | qlib`），解除对 BaoStock 全历史复权核对的强依赖。
- **TODO-2（通达信无历史停牌表兼容）**：针对仅导入通达信历史量价、缺少 `daily_suspensions`/`instrument_status` 历史停牌证明的场景，在门禁与覆盖统计中区分「未核对停牌源」与「已核对交易日缺行情」。
- **TODO-3（扩展算子与导出）**：评估补充按有效 K 线计数的滚动算子（如 `VALID_MA`）、带初始值定义的递归算子（`EMA`），以及面向外部 Notebook/DuckDB 的 Parquet 批量导出命令。
