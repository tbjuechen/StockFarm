# 日频因子引擎设计与实现

**实现基线 · v0.3.0 · 2026-12-17 · schema 18**。本文描述当前代码行为。数据库迁移按版本追加，因子结果库按需创建并自行使用内部 schema 1，派生行情缓存使用内部 schema 2。实现入口见 [因子服务](../source/backend/stockfarm/services/factors)、[调度与计算进程](../source/backend/stockfarm/workers/factors) 和 [SQLite 迁移](../source/backend/stockfarm/storage/migrations)。

## 能力与入口

因子研究支持公式语法高亮与实时校验、依赖拓扑图可视化、限时试算、版本注册、自定义算子管理与单股历史调试、JSON 因子库导入导出、常驻 Worker 池配置与临时性能压测、全量/增量/续算任务、发布结果查询、个股诊断准备与补充，以及垃圾回收。页面和 API 只提供研究及历史评价能力，不执行订单，也不构成策略回测或未来收益预测。

- `GET /api/factors/readiness` 返回来源、连续就绪区间、缺口、输入游标与调度状态。
- `GET /api/factors/catalog` 返回字段、系统与自定义算子、NumPy 白名单、衍生字段及反向引用列表；`POST /api/factors/catalog/operators` 与 `DELETE /api/factors/catalog/operators/{key}` 管理持久化自定义算子；`POST /api/factors/catalog/operators/debug` 在内存中直接编译系统或未保存的自定义算子源码，在单股历史上试算并输出编译/读数/计算耗时与吞吐指标。
- `GET /api/factors/library`、`GET /api/factors/library/defaults`、`POST /api/factors/library/import` 与 `POST /api/factors/library/initialize` 提供 JSON 因子库导出、默认库下载、事务级导入与显式初始化（详见[因子库 JSON](factor-library.md)）。
- `POST /api/factors/validate` 校验公式并解析其字段、依赖、回看范围、截面算子和源码错误区间。
- `POST /api/factors/preview` 试算。最多回看 500 个交易日，单股最多输出 60 日，截面只支持一天，预算 15 秒且同时一个试算。
- `POST /api/factors`、`POST /api/factors/{key}/versions`、`PATCH /api/factors/{key}` 与 `POST /api/factors/{key}/upgrade-dependents` 注册不可变版本、维护来源/自动更新/归档并升级下游依赖（注册需要 `Idempotency-Key`）。新版固定上游版本绑定，已有下游不会静默升级。
- `GET /api/factors/{key}/topology` 返回指定版本的公式 AST 与依赖因子拓扑节点和边（前端用 `@xyflow/vue` 渲染并支持点击跳转与缩放）。
- `GET /api/factors/{key}/values` 读取已发布序列或截面，最多每页 500 项。分页可固定 `release_id`。
- `POST /api/factors/{key}/jobs`、`GET /api/factors/jobs/{job}`、`POST /api/factors/jobs/{job}/cancel` 管理 `incremental`、`full` 或 `resume` 任务并实时返回阶段进度。维护接口 `POST /api/factors/maintenance/gc` 与 `POST /api/factors/maintenance/reconcile` 提供 GC 预览/执行和行情核对重算。
- `GET /api/factors/benchmark/status`、`POST /api/factors/benchmark/run`、`POST /api/factors/benchmark/cancel` 与 `PUT /api/factors/benchmark/pool` 查看 Worker 池实时负载与缓存状态、动态调整常驻 Worker 数、运行/取消轻中重三类复杂度模板压测（支持 1–100 因子副本及关闭缓存强制直读对比）。
- `POST /api/factors/diagnosis/prepare` 与 `GET` / `POST /api/factors/diagnosis/stock/{symbol}` 分别准备预设因子、读取与补充个股诊断。计算口径见[架构设计](architecture.md#个股因子诊断)。

请求字段与错误状态以 [API 实现](../source/backend/stockfarm/api/factors.py) 为准。试算、算子调试与查询不自动生成未发布数据。诊断 GET 也只读取已保存数据，POST 才补充缺失或失效结果。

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

计算执行内核针对长历史矩阵做了四类无损加速：

- **滑动面板复用（`SlidingPanel`）**：同一分片内相邻月份共享回看窗口，保留尾部历史行并只加载当月新增行，避免重复读取重叠预热期。
- **AST 尾部缓冲区裁剪**：按每个子节点的剩余最大回看窗口裁剪前置无效历史行，减少深层嵌套公式的中间矩阵分配与带宽。
- **滑动行增量快路径**：`MA`、`SUM`、`STD`、`COV`、`CORR` 在按月步进时维护前缀/滑动累积状态，避免每个输出行重新构造 3D 滚动视图；`RANK` 采用批量向量化排序与中秩平局处理；停牌/缺失掩码后处理使用原地布尔索引降低临时内存峰值。
- **自定义算子持久化与安全展开**：自定义算子解析 Python 函数语法树，只允许局部赋值、四则运算、系统算子及 NumPy 白名单调用，不执行用户脚本。定义保存在 `factors.db/factor_library_settings`（数据库尚无记录时兼容读取旧 `operators.json`）。注册版本存储展开后的公式，后续编辑算子不会更改已发布版本。

## 版本、调度与任务状态机

`factors.db` 保存证券永久列、因子与公式版本、固定依赖、任务队列、发布清单、月份覆盖、诊断数据以及来源/自定义算子配置。每个公式版本的结果单独保存在 `data/factors/<version_id>.db`，按自然月和 128 列桶保存压缩矩阵及缺失原因。证券 `slot_id` 单调追加，不因排序变化而重排。发布清单引用月份数据块，查询按发布号读取并校验块摘要。

### 因子任务状态机

任务在 `factor_jobs` 中经历如下生命周期。上游依赖尚未发布或处于过期状态时，下游任务保持 `blocked` 并自动等待上游完成；进入 `committing` 后不可取消，服务重启时通过 `recover()` 核对 `factor_releases.run_id` 自动区分已发布与未提交任务。

```mermaid
stateDiagram-v2
  [*] --> queued : 注册版本 / 手动排队 / 行情变更追赶
  queued --> blocked : 存在未发布或过期上游依赖
  blocked --> queued : 上游发布完成并唤醒调度器
  queued --> running : 调度器认领并分配常驻 Worker 槽位
  running --> queued : 检测到行情输入游标漂移 (可重试)
  running --> committing : 所有分片完成且合并入版本分库，申请提交许可
  committing --> succeeded : 复核游标与上游发布通过，原子切换发布指针
  running --> cancelled : 用户取消任务 (提交前终止子进程/丢弃分片)
  queued --> cancelled : 用户取消排队任务
  blocked --> cancelled : 用户取消阻塞任务
  running --> failed : 计算异常 / 校验失败 / 重试耗尽
  committing --> failed : 游标冲突或上游发布失配且不可重试
  committing --> succeeded : 服务重启 recover() 命中已有 factor_releases
  committing --> queued : 服务重启 recover() 未发现发布记录，重新排队
  running --> queued : 服务重启 recover() 回收中断任务
```

### 常驻 Worker 池、动态分片与两阶段发布

日 K 和元数据变更在各自数据库业务事务内登记游标。调度器维护一个按需拉起、空闲 120 秒自动回收的常驻子进程池：

- **并发控制**：默认池大小 `min(4, cpu_count // 2)`，可在 `1` 至 `min(16, cpu_count)` 之间通过 `PUT /api/factors/benchmark/pool` 动态调整并写入 `data/factor_pool.json`；环境变量 `STOCKFARM_FACTOR_WORKERS` 优先级高于配置文件。每个子进程固定 `OPENBLAS_NUM_THREADS=1`、`VECLIB_MAXIMUM_THREADS=1`、`OMP_NUM_THREADS=1`、`MKL_NUM_THREADS=1`，杜绝多进程叠加多线程导致的核争用。
- **动态 6 个月分片**：单个待算任务的脏月份超过 `SHARD_MAX_MONTHS = 6` 个月时，自动切分为按 6 个自然月一组的工作队列，交由多个空闲常驻 Worker 并发抢占执行；单个或少量因子同样可跑满多核。每个 Worker 通过 `SHARD_OPEN` / `SHARD_RUN` / `SESSION_END` 协议在进程内复用市场元信息与只读面板会话，避免重复建连与加载日历。
- **临时分片写盘与分批合并**：各分片写入独立临时 SQLite（`ephemeral=True`，关闭 journal 与 synchronous），完成后由主协调流程调用 `merge_shards` 以每批最多 8 个 `ATTACH` 一次性合入正式 `factors/<version_id>.db`。
- **实时进度回调**：Worker 按 0.25 秒节流向标准输出发送 `SF_EVENT` JSON 行（覆盖 `准备行情缓存`、`计算与校验`、`发布` 三阶段及已处理月份、当前月份），主进程聚合后实时更新任务进度与 Worker 槽位监控面板。
- **两阶段原子发布**：发布许可在主进程串行授权；获得许可后复核行情输入游标与上游发布号，在同一 `factors.db` 事务中写入 `factor_releases` 与 `release_months` 并切换默认发布。失败、取消或游标变化不会破坏上一个成功发布。自动追赶可用 `STOCKFARM_FACTOR_AUTO=0` 暂停，已登记任务仍会执行。

```mermaid
sequenceDiagram
  participant SCH as 因子调度器
  participant W1 as 常驻 Worker #1
  participant W2 as 常驻 Worker #2
  participant MC as _market.db / daily.db
  participant SH as 临时分片 shard_i.db
  participant FDB as factors/{version}.db 与 factors.db

  SCH->>MC: 规划脏月份，按 6 个月切分分片队列
  par 多 Worker 并行抢占分片
    SCH->>W1: SHARD_OPEN (复用市场会话)
    W1-->>SCH: SF_EVENT session_ready
    loop 从队列领取 6 个月分片
      SCH->>W1: SHARD_RUN (months)
      W1->>MC: 读只读缓存快照 (或 IN(256) 批量直读)
      W1->>W1: SlidingPanel + AST 裁剪 + 快路径计算
      W1->>SH: ephemeral 写入压缩月块
      W1-->>SCH: SF_EVENT progress (阶段 / 已算月份)
    end
    SCH->>W1: SESSION_END
  and
    SCH->>W2: SHARD_OPEN -> 循环 SHARD_RUN -> SESSION_END
    W2->>MC: 共享只读缓存快照 (WAL 并发读)
    W2->>SH: 写入其他分片
    W2-->>SCH: SF_EVENT progress
  end
  SCH->>FDB: merge_shards (每批最多 8 个 ATTACH 合入版本分库)
  SCH->>SCH: 串行获取发布许可，切换任务至 committing
  SCH->>MC: 短暂持锁复核输入游标
  SCH->>FDB: 原子事务写入 release_months 并切换当前发布
  SCH->>SH: 清理临时分片目录
```

### 行情面板缓存与直读回退

派生行情面板缓存位于 `data/factors/_market.db`（配合 `factors/_market.lock` 协调文件），用于跨任务共享二进制列式输入并支持只读 `mmap_size` 零拷贝扫描。

- **核心 8 列自动预热**：系统空闲且行情就绪时，调度器默认在后台自动增量预热 `COMMON_FIELDS`（`adj_open`、`adj_high`、`adj_low`、`adj_close`、`volume`、`amount`、`turnover_rate`、`pct_chg`，可通过 `STOCKFARM_FACTOR_CACHE_AUTO=0` 关闭）。
- **并发让渡与按需扩列**：预热期间一旦有正式因子任务、临时压测或行情写入启动，后台预热立即取消未提交临时表并让出锁与 CPU。计算任务需要核心 8 列之外的指标时，同步过程保留已有干净月份与已预热列，仅补齐新增列或脏月份。
- **损坏自动重建与直读快路径**：只有确认缓存格式不兼容或文件损坏时才申请协调文件独占锁自动重建；当缓存未就绪或压测指定 `use_cache=false` 时，回退直读 `daily.db`，按 `bars_1d(instrument_id, trade_date)` 聚类主键以 `IN(256)` 批量扫描，并在会话内缓存复权事件与 `EXCEPT` 缺口核验，显著减少随机回表。

```mermaid
stateDiagram-v2
  [*] --> Cold
  state "冷态 / 无缓存" as Cold
  state "后台自动预热 (核心 8 列)" as Warming
  state "主动让渡 (取消未提交预热，释放锁)" as Yielded
  state "核心就绪 (WAL 共享只读快照)" as Ready
  state "增量追平 / 按需补列 (保留历史干净月)" as Syncing
  state "独占重建 (格式错误或文件损坏)" as Rebuilding

  Cold --> Warming : 系统空闲且行情就绪 (AUTO_CACHE=1)
  Cold --> Syncing : 正式任务或压测触发缓存同步
  Warming --> Yielded : 新到因子任务 / 压测 / 行情写入繁忙
  Yielded --> Cold : 回滚临时表，待再次空闲后继续
  Warming --> Ready : 核心 8 列提交成功
  Ready --> Syncing : 行情游标前进或公式需要额外字段
  Syncing --> Ready : 临时表原子替换并校验 data_version
  Ready --> Rebuilding : 检测到 CacheFormatError 或文件损坏
  Syncing --> Rebuilding : 检测到 CacheFormatError 或文件损坏
  Rebuilding --> Ready : 获取 _market.lock 独占锁并重建完成
```

历史代码变更目前由 [identity.py](../source/backend/stockfarm/services/factors/identity.py) 中有依据的映射处理，尚无通用证券代码沿革表。公式结果按当前可用历史数据回算，不保证历史时点可见性。财务 PIT、历史行业、历史指数成分和策略订单回测尚未接入因子结果管线。

## 验证和性能边界

- **内置压测与算子剖析**：因子研究页的「性能基准」提供轻度（`RET(adj_close, 20)`）、中度（`RANK(MA(adj_close, 20) / MA(adj_close, 60) - 1)`）、重度（`RANK(TS_RANK(CORR(RET(adj_close, 1), volume, 60), 60))`）三套模板，可在真实本地全市场上测试 1–100 因子副本的读/算/写耗时拆解、吞吐、内存与 CPU 峰值，并支持勾选禁用缓存以对比直读性能；「算子管理 → 单股历史调试」提供毫秒级编译/读数/计算耗时与千行/秒吞吐剖析。
- **离线脚本与单测**：后端测试使用临时数据库和离线合成数据。仓库内 `source/backend/benchmarks/factors.py`、`pipeline.py` 与 `batch.py` 可分别测布局原型、端到端单任务和任务批次。它们的数字是特定本机与合成数据的观测，不代表其他硬件或数据规模的固定耗时。
- 常规检查命令见[仓库协作指南](../AGENTS.md#验证)。因子相关测试位于 `source/backend/tests/test_factor_engine.py`、`test_factor_formula.py`、`test_factor_market.py`、`test_factor_panel_cache.py`、`test_factor_worker.py`、`test_factor_library.py`、`test_factor_api.py` 与 `test_stock_diagnosis.py`。不得用仓库根目录的真实运行数据作为测试输入。
