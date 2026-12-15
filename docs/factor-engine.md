# StockFarm 日频因子引擎设计

**定稿 · 2026-12-15 · 基于 `3548e9f`**。本文整合前期评审结论，形成可直接指导实施与原型压测的日频因子引擎设计，尚未实现。文中的接口、目录、参数和性能目标均为拟议规范，其中存储布局参数与延迟目标须经基准测试确认。现有能力见[产品需求](requirements.md)、[数据源说明](data-sources.md)和[架构设计](architecture.md)。

## 1. 用户要完成什么

用户在完成本地 BaoStock 历史日线回补后，可以在浏览器输入公式，试算验证后点击「注册并计算」。系统保存公式和依赖版本，自动排队计算本地沪深 A 股历史数据并落盘。用户可以查某只股票的历史序列、查某天的市场排名，也可以在下一条公式中引用它。后续每天收盘完成日 K 增量更新后，后台因子计算服务自动按依赖顺序补算当日结果。

一个因子在一个交易日给一只股票产生一个数值或空值。下面三行分别注册，左列是标识，右列是编辑器输入。

| 标识 | 公式 | 解释 |
| --- | --- | --- |
| `volume_ratio_5` | `volume / MA(volume, 5)` | 当日成交量相对含当日在内的五日均量 |
| `momentum_20` | `RET(adj_close, 20)` | 后复权收盘价相对 20 个交易日前的变化率 |
| `score` | `0.6 * RANK(momentum_20) + 0.4 * RANK(volume_ratio_5)` | 分别在当日有效样本内排名，再加权 |

**前置门禁（历史回补就绪）**：编辑公式与语法校验随时可用；因子试算、注册计算与每日自动增量要求本地已完成 BaoStock 连续历史日线回补（`daily_imports.fields_complete = 1` 且与 `meta.status_imports` 匹配，默认从最早可用开放日至最近已完成开放日零缺口，亦支持在设置中显式配置连续有效起点）。未就绪时，界面展示缺失交易日并引导至日 K 回补，计算类接口返回 409。盘中或收盘后、当日增量尚未完成前，因子服务继续正常对外提供截至上一个已完成开放日的结果，增量完成后自动补齐当日。

### 关键架构决策

| 编号 | 采用规则 | 说明与后续演进 |
| --- | --- | --- |
| D1 | 窗口按交易所开放日计数，停牌占位为空，严格要求完整窗口 | 语义干净，避免把跨长期停牌的旧 K 线拼成均线；复牌后长窗口会连续为空。若需“最近 N 根有效 K 线”，后续另设算子 |
| D2 | 坚持连续历史回补门禁，仅计算全市场完整核对的交易日 | 首版不做“部分样本试算”和“跳过中间缺口打洞发布”，保持状态机简洁；`readiness` 细分返回 `latest_available`、`complete_through`、`gaps` |
| D3 | 首版复权价格只使用经连续核对的 BaoStock 后复权数据 | 同步暴露 `adj_open`、`adj_high`、`adj_low`、`adj_close`。Qlib 复权与通达信无停牌表适配记入第 8 节 TODO |
| D4 | 引用固定到具体公式版本，改公式时由用户选择升级哪些下游 | 避免已有组合静默漂移；补齐无引用删除、查看并批量升级旧版下游的维护闭环 |
| D5 | `factors.db` 管元数据 + 每版本独立 SQLite 存 2D Tile 压缩矩阵；永久 `slot_id` 固定列 | 以逻辑 `security_id` 分配永久递增 `slot_id`（只追加、退市不回收），保证历史年份 Tile 与年份覆盖块永久可复用；先以合成基准对比 32/64/128 桶宽与按月列式方案 |
| D6 | `daily.db` / `metadata.db` 同事务 `change_log` + 常驻事件驱动 `FactorWorker` | 既避免全表哈希开销，又根治崩溃丢回调、无 `updated_at` 漏判及自动元数据同步误触发全量重算 |

**本期边界**包括日频量价、有限窗口、全市场截面、试算、注册、全量计算、每日自动增量、查询、删除归档与恢复。暂缓财报、估值、历史行业、分钟因子、可执行脚本、策略回测、收益评价，以及历史代码变更沿革治理。第一版结果表达按当前本地数据回算的历史，不能证明当时就能看到相同结果。

## 2. 从编辑到查询

在[前端路由](../source/frontend/src/App.vue)增加「因子研究」。顶部展示因子服务就绪状态（`latest_available`、`complete_through`、缺失日期 `gaps` 及自动更新状态）。管理页列出标识、当前版本、依赖、最近计算日、有效数与应有数、数据是否过期、最近任务及操作（查看、发新版、重算、删除/归档）。编辑页分为公式、字段与算子目录、试算结果三部分，窄屏按该顺序排列。

1. **编辑与校验（不受回补门禁拦截）**。填写中文名称、唯一标识、公式和自动更新开关（默认开启）。目录显示单位、来源、参数、示例及已发布的因子版本。输入时补全，服务端校验后标出错误位置、依赖树和需要回看多少天。
2. **试算（需门禁就绪）**。选择一只股票和日期区间，或一个交易日的市场截面。返回数值、真实回看范围、参与排名数、缺失原因和输入游标。不含截面算子的单股试算仅读取目标证券；含 `RANK` / `ZSCORE` 时先算完整截面再筛选单股。试算不注册、不落结果库、不启动下载。
3. **注册并计算（需门禁就绪）**。展示依赖版本与预计范围，点击后跳转任务详情。关闭浏览器不影响计算。正式注册默认覆盖本地全部已就绪历史。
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

### 3.1 就绪门禁、证券身份与股票池

- **就绪门禁**：要求 `metadata.db` 存在完整交易日历与沪深 A 股证券资料，且 `daily.db` 在目标有效区间 `[ready_start, ready_end]` 内，所有上海开放日均满足 `daily_imports.fields_complete = 1` 且与 `meta.status_imports` 的 `run_id` 对齐。日历内部缺日或出现回补断层时，门禁返回未就绪并列出具体缺口 `gaps`。
- **证券身份解耦（预留扩展层）**：因子引擎内部使用逻辑主键 `security_id` 标识证券，因子结果与永久矩阵列号 `slot_id` 均绑定到 `security_id` 而非直接硬编码 `symbol`。首版 `security_id` 与 `metadata.db/instruments` 中的沪深 A 股记录保持 **1:1 映射**（展示和查询按标准 `symbol` 返回）；未来接入历史代码沿革表 `security_codes` 时无需推翻底层存储布局（见第 8 节 TODO-1）。
- 使用上海时区和本地两市共用开放日历，日期保存为 `YYYYMMDD` 整数。
- 每天按[证券资料](../source/backend/stockfarm/services/metadata/snapshot.py)选择沪深 A 股，满足 `list_date <= d` 且退市日为空或 `d < delist_date`。纳入当时上市、今天已退市的股票，保留 ST，排除指数。上市日期未知的证券单列警告。
- 读取 `bars_1d.is_final = 1` 的正式不复权行，排除腾讯暂算 K 线。已确认停牌以 `daily_suspensions` 或 `instrument_status.is_trading = 0` 判断；价格与停牌冲突时记录异常并置空。引擎只在计算中补齐日历格子，不向行情库写占位行。原始下载完整度仍走[全市场核对](../source/backend/stockfarm/storage/repositories/bars/stocks.py)，因子引擎无权推进下载检查点。
- 每日记录上市数 U、确认停牌数 S、应有数 E = U − S、正式有效行情数 B、有效结果数 V。行情覆盖率为 B/E，因子有效率为 V/E，分母为零显示「无样本」。停牌、字段缺失、复权未核对、窗口不足、算术异常等分别统计。停牌当日即使 `REF` 能取到历史值也不输出数值。
- 若某开放日因异常导致 B < E（存在既无正式日 K 又无停牌记录的应有证券），阻断该日及之后的发布并提示修复对应日期回补，不将残缺截面静默发布。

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

## 4. 版本、每日计算服务与同事务增量

```mermaid
flowchart LR
  UI[公式编辑器 / 管理页] --> API[校验与注册 API]
  API --> C[(factors.db\n元数据与永久 slot_id)]
  MS[MetadataScheduler\n每日增量 / 回补完成唤醒] --> FW[FactorWorker\n常驻队列与每日自动计算]
  M[(metadata.db\n含同事务 change_log)] --> FW
  D[(daily.db\n含同事务 change_log)] --> FW
  C --> FW
  FW --> W[因子计算子进程]
  M --> W
  D --> W
  W --> T[(data/factors/version.db\n2D Tile 压缩矩阵)]
  W --> P[校验新 Tile]
  P --> FW
  FW --> C
  Q[结果查询] --> C
  Q --> T
```

### 4.1 三种标识

| 标识 | 何时变化 | 用途 |
| --- | --- | --- |
| `version_id` | 公式、绑定的上游版本或算子语义改变 | 定义“算什么” |
| `input_cursor` | `daily.db` 或 `metadata.db` 的 `(db_instance_id, change_seq)` 前进 | 标明“消费到了哪一批已提交行情与元数据” |
| `release_id` | 一次结果成功发布 | 固定“读哪组 Tile 与年份覆盖映射” |

注册时解析每个引用，固定到具体的已发布版本。按依赖顺序计算，拒绝自引用、通过旧版形成的标识环和未知标识，错误返回完整路径。试算显示绑定清单，注册时若上游默认版本已变化，返回 409 要求重新确认。下游同时记录所用上游的 `release_id`。

新版本首次发布成功后才切换该因子的默认指针。已有下游继续引用旧版，用户可在详情页查看受影响下游并一键创建升级后的新版本。被自动更新的下游所依赖的旧版本仍会随每日增量更新；关闭上游独立更新或准备删除时，界面明确列出仍依赖该旧版的下游清单。

### 4.2 常驻每日计算服务（`FactorWorker`）与触发机制

**不另设独立的“每日定时钟”**，而是由随 FastAPI `lifespan` 启动的常驻服务 **`FactorWorker`**（挂在 `app.state.factors`，支持 `STOCKFARM_FACTOR_AUTO=0` 用于测试隔离）统一承接队列消费与每日自动增量：

1. **每日自动增量（事件驱动唤醒）**：StockFarm 已在[调度器](../source/backend/stockfarm/workers/metadata/scheduler.py)中提供收盘后定时日 K 增量与手动「每日增量」。每当影响日线或元数据的任务结束（包括取消或部分提交）时，调度器唤醒 `FactorWorker` 读取两库 `change_log` 新记录；若门禁就绪且存在影响因子的变更，自动找出开启 `auto_update = 1`（及其依赖的旧版本）的落后因子，按依赖拓扑序入队。
2. **手动与注册触发**：用户点击「注册并计算」、手动重算或重试时，写入 `factor_jobs` 并立即唤醒 `FactorWorker`。
3. **启动自动追赶**：服务重启后，`FactorWorker` 直接对比各因子已发布的 `input_cursor` 与两库当前 `change_log` 位置，自动追赶未消费的已提交变更，不依赖上次关闭前回调是否发出。

### 4.3 同事务变更日志、互斥与恢复

采用库内同事务变更日志驱动增量，既无全表排序哈希的重启负担，又彻底避免崩溃丢回调与无 `updated_at` 表（如[交易日历](../source/backend/stockfarm/storage/migrations/001/metadata.sql)）漏判：

- **写入端（同事务落日志）**：在 `daily.db` 和 `metadata.db` 各新增本库元数据（含唯一 `db_instance_id`）和 `change_log` 表，记录单调递增 `seq`、操作批次、数据集、证券/日期范围和变更类型（增改、删、停牌更正、复权更新、全量替换）。**与业务写入在同一 SQLite 事务内按批合并提交**，覆盖取消与崩溃后遗留的已提交批次。各库独立记录，不假设跨 WAL 文件原子共提交。
- **限制无效重算**：[自动元数据同步](../source/backend/stockfarm/workers/metadata/scheduler.py)在写库前比对实际影响因子计算的字段（`list_date`、`delist_date`、`trading_calendar`、`instrument_status.is_trading`）。仅股票名称、抓取时间或未引用行业字段变化时，不写入触发因子重算的变更记录。
- **写算互斥（保护行情优先）**：全市场日 K 回补、元数据刷新和离线 `.sfk` 导入启动时，暂停调度新的因子任务。对于[离线写入](../source/backend/stockfarm/storage/writers/offline.py)导入（需切回 `DELETE` 日志模式并获取 `BEGIN EXCLUSIVE`），接入[应用入口](../source/backend/stockfarm/main.py)的 `market_available` 路由拦截，并在导入前先中止或等待正在读取行情库的因子计算与试算子进程退出。
- **读取端与乐观发布复核**：计算开算前确认无活动行情写入者并读取双库当前 `input_cursor`；发布前在与写入准入共用的事件循环锁下复核门禁与 `input_cursor` 未变。若已变化，放弃本次发布并合并新变更重排。每个因子版本在成功切换发布清单的事务中推进自身的消费游标；自动更新关闭期间保留欠账；`change_log` 被截断时保守全量重建。
- **离线替换与外部改库**：全库导入、替换或恢复时切换目标库 `db_instance_id`，写入前持久化待核对标记，完成后重建并清除。未通过 StockFarm 登记的外部手动改库提供人工触发全量核对入口。

### 4.4 计算计划、批量复用与增量重算范围

1. **单遍滑动窗口扫描**：后端按依赖图拓扑排序，合并相同子表达式，计算节点所需总回看天数 `L`。全量或跨年计算时，计算子进程按时间正序**单遍读取** `daily.db`（每次只增量加载 1 个自然月进入内存滑动窗口缓冲区，淘汰超出 `L` 天的旧月份，并线性传递每只证券的复权乘数与连续核对状态），避免按月重复回扫 SQLite。
2. **批量共享与单股剪枝**：每日增量等批量任务可共享同一 `input_cursor` 下的行情加载与公共子表达式，仍按单因子版本独立发布；相同 `input_cursor` 下直接复用上游已发布矩阵；不含截面算子的单股试算仅读取目标证券。
3. **资源控制**：第一版同时只运行一个正式因子计算子进程，限制计算线程数和内存；API 主进程只做校验、调度、元数据库发布和分页响应。
4. **增量传播规则**（加减均按开放日序号，多路径取并集，实际落盘按受影响自然年重写该年 Tile）：

| 输入变化 | 安全的重算范围 |
| --- | --- |
| 日常新增 1 个开放日 | 追加当天输出（加载前 `L` 个开放日），仅更新当年 Tile，历史年份零改写 |
| 区间 [a,b] 价格/成交量修订 | 逐点保持 `[a,b]`，`REF(x,n)` 影响 `[a+n,b+n]`，`RET` 取并集，滚动窗口 n 扩展到 `[a,b+n−1]` |
| 截面算子或股票池变更 | 受影响日期扩展至全部证券，继续向下游传播 |
| 停牌状态更正 | 将当日输出屏蔽变化视为每个节点的输入变化 |
| 复权事件或核对状态变更 | 从最早受影响日到本地末日，沿所有使用复权的路径传播 |
| 离线全量替换、`db_instance_id` 切换或日志截断 | 全量重建，清理失效年份映射 |

## 5. 持久化、永久列分库存储与故障恢复

### 5.1 元数据库与 2D Tile 结果分库

沿用 `STOCKFARM_DATA_DIR`。新增轻量元数据库 `factors.db`（纳入全局 schema 迁移），结果数据按公式版本独立存放于 `data/factors/<version_id>.db`（由因子引擎管理内部 schema 版本，原始行情库保持只读）。

**1. `factors.db` 逻辑表（始终维持 MB 级）**

| 表 | 关键字段与约束 |
| --- | --- |
| `factors` | 唯一标识 `key`、中文名、默认版本 `default_version_id`、自动更新开关 `auto_update`、归档时间 `archived_at` |
| `factor_versions`、`factor_dependencies` | 因子内版本号唯一，原文、规范化 AST、语义版本、定义摘要、上游版本外键。已注册定义不可变 |
| `security_slots` | `security_id`（主键）、永久单调递增的 `slot_id`（从 0 起）、对应 `instrument_id` 与标准 `symbol`。**新增只追加，退市不回收，永不重排** |
| `factor_jobs` | 请求幂等键、目标版本、任务类型（全量/增量/修复）、状态、计划区间、关联 `run_id`、错误诊断 |
| `factor_releases` | `release_id`、`version_id`、`input_cursor`（双库 `db_instance_id` 与 `change_seq`）、精确上游 `release_id` 映射、覆盖区间 `[start_date, end_date]`、`run_id`、引擎版本、是否当前发布 |
| `coverage_years`、`release_coverage` | 覆盖统计按**不可变年份块**存储（U、S、E、B、V 与缺失原因计数），新发布仅引用未变年份块，不整段复制 20 年明细 |

**2. `data/factors/<version_id>.db`（2D Tile 压缩矩阵分库）**

建库时设置 `PRAGMA page_size = 32768`、`PRAGMA journal_mode = WAL`、`PRAGMA auto_vacuum = INCREMENTAL`、`PRAGMA synchronous = NORMAL`。

- **固定列二维分块策略**：设桶宽为 `W`（候选值 32/64/128，默认原型 64），每只证券的桶号固定为 `slot_id // W`，列号固定为 `slot_id % W`。时间轴按 **1 个自然年（约 245 个开放日）** 分块。未用列填空，新上市证券在上市前为空。
  - 每个 Tile 存 `float64` 数值矩阵（无效值以 `NaN` 占位）与同维度 `uint8` 元信息矩阵（低 5 位存缺失原因码，`0` 表示有效；高 3 位存质量标记），经 **Zstd** 压缩后存为 BLOB。
  - **禁止按最新代码重新排序分桶**：新股上市（即使代码排序靠前）只追加到末尾新槽位，历史已封存年份的所有 Tile 摘要和列偏移完全不变。
- **核心表结构**：
  - `release_years(release_id, year, dates_blob, dates_sha256)`：该发布号在某年的有序开放日 `Int32` 数组与摘要。
  - `tiles(tile_id, year, bucket_id, layout_version, bucket_width, rows, cols, dates_sha256, slots_sha256, values_zstd, meta_zstd, sha256)`：自描述不可变压缩块，读取历史文件按其原布局解码，布局不兼容时重新编码。
  - `release_tiles(release_id, year, bucket_id, tile_id)`：发布号到块的映射表。
- **核心优势**：
  - **单股与单日双快**：查单股 20 年只需读 1 个桶的 20 个 Tile；查单日截面只需读当年 1 年的若干桶；解压后即连续内存矩阵，几乎零解析开销。
  - **增量零复制复用**：日常新增 1 天仅重写当年新 Tile，历史年份在 `release_tiles` 中直接复用原 `tile_id`。
  - **零碎片空间回收**：删除废弃因子或旧版本直接 `unlink` 删除 `<version_id>.db`；单版本内部清理过期 release 的无引用 `tile_id` 后执行 `PRAGMA incremental_vacuum`。
  - **精简依赖**：核心运行仅需 `polars`（或 `numpy`）与 `zstandard`，**无需将 `pyarrow` 打入核心运行依赖**。

### 5.2 注册、发布事务与故障恢复

**注册事务**在 `factors.db` 内原子写入版本、依赖边和待执行 `factor_jobs`，提交后返回 202。相同 `Idempotency-Key` 与请求体返回原任务，键相同内容不同返回 409。

任务状态机：`queued` → `running` → `committing` → `succeeded` / `failed` / `cancelled`；上游尚未完成或失败时进入 `blocked`，上游就绪后自动唤醒。若数据充足但全部结果因除零等算术异常为空，任务失败并提示检查公式。

**结果发布与现有进程管理集成**：
- 复用[进程管理器](../source/backend/stockfarm/services/processes/manager.py)的日志展示与取消入口，新增因子任务分支。**计算子进程只往 `<version_id>.db` 写入尚未被任何发布引用的新 `tiles` 并在退出前校验摘要，不直接切换发布指针**；主进程发布时直接在事件循环内将 `run.state` 原子切为 `committing` 并执行发布事务，无需复用原有给子进程写库用的 `SF_EVENT commit` 管道握手。
- **发布两步提交**：
  1. 子进程完成新年份 Tile 写入与校验后返回新 `tile_id` 清单及新年份覆盖统计。
  2. 主进程执行第 4.3 节复核后，先在 `<version_id>.db` 写入新 `release_years` 与 `release_tiles`（仍不可见），再在 `factors.db` 单事务内写入 `coverage_years`、`release_coverage`、`factor_releases`、切换当前发布指针并更新 `factor_jobs = succeeded`。任一步失败均不影响旧发布指针。
- **重启恢复与现有代码集成注意点**：
  - 扩展[历史恢复逻辑](../source/backend/stockfarm/storage/repositories/processes.py)（`History.recover`），除通过 `factors.db/factor_releases.run_id` 确认 `system.db/process_runs` 最终状态外，**同步修复 `factors.db/factor_jobs` 中遗留在 `running`/`committing` 的记录**（已有对应发布则置 `succeeded`，否则置 `failed` 或重新入队）。
  - **收紧 `History.metadata_result()` 过滤条件**：现有实现使用 `datasets[0] <> 'bars_1d'` 反选 BaoStock 元数据结果，落地前必须改为显式白名单匹配元数据 dataset，避免因子任务记录污染数据源状态页。
- **安全回收与删库防并发读**：回收时保护候选任务、活跃查询、分页游标和下游仍引用的 `release_id`。删除 `<version_id>.db` 前先在主进程标记下线阻止新读者并等待已有只读连接关闭；若删除中途进程中断，重启时根据待删记录继续清理。

| 场景 | 可见结果与恢复规则 |
| --- | --- |
| 取消排队或运行中任务 | 保留旧发布不切换；未引用的孤立 Tile 由 GC 回收。进入 `committing` 后取消返回 409 |
| 进程崩溃、磁盘满或文件损坏 | 保留上次发布；重启清理孤立 Tile，按 `change_log` 游标重跑受影响年份 |
| `<version_id>.db` 丢失或校验失败 | 标记该发布损坏，阻止下游继续读取，提供重建入口 |
| 删除无下游引用的因子或版本 | 先在 `factors.db` 事务内移除元数据并记待删文件，待读者退出后删除 `<version_id>.db`（含 `-wal`/`-shm`） |

首版默认每版本保留当前发布与前一次发布，以及仍被下游或活跃查询引用的 `release_id`。

### 5.3 迁移与离线兼容

按[建库模块](../source/backend/stockfarm/storage/backends/sqlite/__init__.py)约定追加迁移，基线为 011，若无其他迁移则使用 012：
- 新增 `factors.db`（登记 `FIRST_VERSION`、`TABLES`，不含动态生成的 `<version_id>.db`）；
- 在 `daily.db` 和 `metadata.db` 追加同事务 `change_log` 表与库实例元数据表，更新[迁移测试](../source/backend/tests/test_storage.py)。

现有[离线恢复](../source/backend/stockfarm/offline.py)接受 8、9、10 和当前版本 11。由于 012 往 `daily.db` 与 `metadata.db` 新增了表，**实施时须同步修改[离线包校验](../source/backend/stockfarm/offline.py)与[离线导入](../source/backend/stockfarm/storage/writers/offline.py)**：
- 按 `.sfk` 清单中的 `schema` 版本校验对应版本的预期表集合，保留对 8/9/10/11 旧包的完整兼容；
- `.sfk` 仍只携带市场库，不打包因子定义或结果库；
- 覆盖导入时**禁止把来源库的 `change_log` 消费位置复制到目标库**，须切换目标库 `db_instance_id` 并保留本机因子定义，随后触发门禁校验与全量重算。

## 6. HTTP 契约草案

| 方法与路径 | 返回与行为 |
| --- | --- |
| `GET /api/factors/readiness` | 返回门禁状态、`latest_available`、`complete_through`、`gaps` 与原因，以及自动更新状态 |
| `GET /api/factors/catalog` | 字段、算子签名、单位、口径、可引用版本与限制，供补全使用 |
| `POST /api/factors/validate` | 语法与语义校验（不受门禁拦截），返回依赖绑定、回看天数、是否需要截面、警告和定义摘要 |
| `POST /api/factors/preview` | 试算接口（需门禁就绪），返回样本、真实回看范围、截面样本数、缺失原因与 `input_cursor` |
| `POST /api/factors` | 新建并排队（需门禁就绪）。请求头携带 `Idempotency-Key`，返回 202 |
| `GET /api/factors`、`GET /api/factors/{key}` | 分页列表、版本、上下游（含停留在旧版的下游）、当前发布、过期原因与最近任务 |
| `POST /api/factors/{key}/versions` | 指定原版本和新定义，创建候选版本。原版本已变化时返回 409 |
| `POST /api/factors/{key}/upgrade-dependents` | 将选定的停留在旧版的下游因子批量创建升级版本并排队计算 |
| `PATCH /api/factors/{key}` | 修改显示名、自动更新策略或归档状态，不修改已注册公式 |
| `DELETE /api/factors/{key}`、`DELETE /api/factors/{key}/versions/{version_id}` | 删除无下游引用且无活动任务的因子或旧版本，排空读者后回收结果分库；存在引用时返回 409 并列出依赖方 |
| `POST /api/factors/{key}/jobs` | 按版本请求增量、续算或全量重算 |
| `GET /api/factors/jobs/{id}`、`POST /api/factors/jobs/{id}/cancel` | 查询状态、阻塞原因与 `run_id`；取消未进入 `committing` 的任务 |
| `GET /api/factors/{key}/values` | 传 `symbol,start,end` 查序列，或传 `day` 查截面（单页最多 500 行，游标固定 `release_id`） |
| `POST /api/factors/maintenance/reconcile` | 手动触发行情库核对（用于未登记的外部改库后强制重算） |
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

## 7. 交付顺序、验收与压测

| 阶段 | 可审查的交付 | 必须通过的检查 |
| --- | --- | --- |
| F1 语义、门禁与试算 | `readiness` 门禁、字段目录、解析器、逐格参考实现、试算 API | 第 2 节样例逐格一致。覆盖除零、`LOG` 非正、`amount` 空值、常数截面、并列、上市退市、跨年窗口、停牌复牌（含 `REF(REF)` 屏蔽边界）、复权核对与未来事件。验证单股无截面剪枝与 500 天试算上限 |
| F2 永久列分库、变更日志与全量 | `security_slots`、2D Tile 分库原型、双库 `change_log`、`FactorWorker`、单遍滑动窗口计算与查询 API | 插入排序靠前的新代码、退市、跨年追加后，未受影响历史块摘要及逐股查询不变；注册重试幂等、循环依赖报路径；删除无引用版本安全排空读者并释放磁盘；修复 `metadata_result()` 白名单；迁移 012 与 8/9/10/11 旧 `.sfk` 包均兼容 |
| F3 每日自动增量、批量共享与恢复 | 日 K 变更消费、批量共享加载、离线互斥、取消与双库恢复 | 在行情已提交但回调未发出时强退重启，增量与从空库全算逐格一致；无业务字段变化的自动元数据同步触发零次重算；历史单日修订准确传播且未变年份 Tile 零复制复用；注入并发离线导入、取消与 `committing` 前后崩溃 |
| F4 前端与联调 | 因子研究页、门禁引导、编辑试算、旧版批量升级、删除与曲线/截面视图 | 浏览器验证从门禁提示、注册计算到查询、删除、旧版升级和窄屏布局。检查前端无重复换算 |

使用临时目录和离线合成数据，参考实现按证券和日期逐格求值，独立于向量化实现。键、空值位置、原因、排名和覆盖必须一致，其他浮点数绝对与相对误差各不超过 `1e-10`。重点回归现有[行情回补](../source/backend/tests/test_daily.py)、[取消与恢复](../source/backend/tests/test_processes.py)、[调度](../source/backend/tests/test_schedule.py)、[数据源健康](../source/backend/tests/test_source_health.py)和[离线迁移](../source/backend/tests/test_offline.py)。

**存储原型与容量压测计划**。按 5,500 只股票 × 5,000 个开放日（2,750 万格/因子）在 16 GB 内存、SSD 基准机上做合成压测，**优先验证增量与参考实现逐格一致，再用实测数据确定默认布局**（所有压缩率、延迟和体积估算均视为待测假设）：
- 对比 **32 / 64 / 128 列 2D Tile 分库** 与 **按月列式文件原型**；
- 分别测量 **1、10、100 个因子** 的全量计算与单日追加增量，记录冷热查询 P95（单日截面首页、单股 20 年序列）、峰值内存、磁盘写入量、WAL 峰值和 GC 回收后占用（含年份覆盖与历史发布）。
- 候选验收线：单因子全量计算峰值内存 < 4 GB、每日单日自动增量 < 15 秒、热缓存截面与单股长序列 P95 < 100 ms。

## 8. 后续扩展 TODO

以下能力暂不纳入首版，设计中已预留扩展点：

- **TODO-1（历史代码沿革与跨码拼接）**：依托首版已解耦的 `security_id -> slot_id` 身份层，后续接入明确有证据来源的 `security_codes(security_id, symbol, valid_from, valid_to, evidence, mapping_version)` 映射表，支持新旧代码去重、补录依据留痕以及换码前后复权乘数基准衔接核对。
- **TODO-2（Qlib 复权口径适配）**：为通过「一键初始化（通达信 + Qlib）」建库的用户开放经基线校验的 Qlib 后复权口径（记录 `adj_source = baostock | qlib`），解除对 BaoStock 全历史复权核对的强依赖。
- **TODO-3（通达信无历史停牌表兼容）**：针对仅导入通达信历史量价、缺少 `daily_suspensions`/`instrument_status` 历史停牌证明的场景，在门禁与覆盖统计中区分「未核对停牌源」与「已核对交易日缺行情」。
- **TODO-4（扩展算子与外部导出）**：评估补充按有效 K 线计数的滚动算子（如 `VALID_MA`）、带初始值定义的递归算子（`EMA`），以及面向外部 Notebook/DuckDB 的 Parquet/CSV 批量导出命令。
