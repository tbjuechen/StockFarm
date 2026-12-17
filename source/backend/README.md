# StockFarm 后端

一期目标是让用户从空目录启动服务，自动获得 A 股证券列表，在看板上查看腾讯报价，并按需补齐历史日线。

**当前进度** · 服务启动时自动初始化 SQLite，并在后台同步沪深 A 股元数据，支持日 K 回补、单股同步、行情查询和进程监控。腾讯分时已接入个股看板。

## 本地启动

使用 uv 管理 Python 3.12 和依赖。以下命令均在 `source/backend/` 执行。

```sh
uv sync --locked
uv run --locked uvicorn stockfarm.main:app --reload
```

在另一个终端确认启动结果，也可以打开 [Swagger UI](http://127.0.0.1:8000/docs)。

```sh
curl http://127.0.0.1:8000/api/health
# {"status":"ok"}
```

健康检查只表示 API 已完成启动。首次下载在后台执行，读取证券列表前请检查同步状态。当前按单个 Uvicorn worker 部署，多进程会重复调度。

## 下载元数据

默认在首次启动和错过刷新时间时自动同步。已有快照在更新期间可继续查询。上海时间每天 08:30、18:00 刷新，自动模式下失败 15 分钟后重试。设置 `STOCKFARM_METADATA_AUTO=0` 可关闭启动和定时下载，保留手动刷新。

```sh
# 查看运行状态、最近一次错误和最近成功版本
curl http://127.0.0.1:8000/api/metadata/status

# 手动提交任务，返回 202。已有任务排队或下载时返回 409
curl -X POST http://127.0.0.1:8000/api/metadata/refresh

# 仅同步日历和证券资料
curl -X POST http://127.0.0.1:8000/api/metadata/refresh \
  -H 'Content-Type: application/json' \
  -d '{"datasets":["trading_calendar","instruments"]}'

# 查询在市证券，可用 include_delisted=true 包含退市记录
curl 'http://127.0.0.1:8000/api/metadata/instruments?limit=10&offset=0'
```

手动同步弹窗默认全选。可选 `trading_calendar`（交易日历）、`instruments`（证券资料）、`instrument_status`（交易状态）和 `industries`（行业分类）。无请求体时同步全部，空选会被拒绝。行业和交易状态需要本地证券资料，交易状态还需要覆盖当天的日历。缺少依赖时接口返回 422，提示需要一并勾选的项目。自动调度仍同步全部，单项更新不会推迟下一次全量刷新。

状态中的 `snapshot` 为 null 表示还没有成功版本。`running` 表示任务已排队或正在执行，`error` 保存本次进程最近的失败信息。失败后若仍有快照，请核对其 `trade_date` 和 `synced_at`（Unix 毫秒）。`counts.trading_calendar` 按沪深两地分别计数，`counts.industries` 为有行业信息的证券数。

下载包含上市和退市的沪深 A 股、代码映射、行业、从 1990-12-19 至当天的交易日历，以及最近已发布交易日的交易状态。若最新交易日没有返回记录，尝试前一个交易日。暂停交易的证券仍会出现在列表里。历史每日交易状态和 ST 标记随日 K 回补获取。暂未接入北交所。

## 日 K 回补

打开[补日 K](http://localhost:5173/#/daily)，优先导入可信的 `.sfk`。在线回补先同步日历和证券资料，再选择 BaoStock。通达信仅供量价预览。上海时间 18:00 后可选当天，实际发布以供应商返回为准。

### 组合任务与 Qlib

- `POST /api/daily/pipeline/bootstrap` 按需同步元数据、增量导入通达信历史量价、同步 Qlib。
- `POST /api/daily/pipeline/update` 按需同步元数据、用单个 BaoStock Worker 核对上海时间 18 点截止规则下最近一个交易日。已完成的个股交易日直接跳过，仍会检查 7 只宽基的缺口。定时日更复用该流程。两个 HTTP 入口均返回 202 与任务 ID，已有数据任务时返回 409。
- 单独回补在 `POST /api/daily/plan` 和 `POST /api/daily/backfill` 使用 `source: "qlib"`、`start`、`end` 和 `mode`。计划数表示待扫描的交易日，文件与股票匹配、复用数在执行时确定。全量模式重新校验全包并替换选定范围内匹配股票的 Qlib 记录。

默认从 [investment_data Releases](https://github.com/xu-duqing/investment_data/releases) 读取最新日期版本。也可设置 `STOCKFARM_QLIB_DIR` 指向以 `YYYY-MM-DD` 命名的本地版本目录，内含同版本的 `qlib_bin.tar.gz` 和 `daily_basic_qlib_features.tar.gz`。已有匹配基线时可提供 `qlib_bin_delta.tar.gz` 和 `daily_basic_qlib_features_delta.tar.gz`。离线目录缺少所需文件时任务失败，不联网补包。元数据和通达信使用各自的来源配置。

初次同步下载全包。之后相同版本复用缓存，升级时尝试应用最新版本的配套增量。增量缺失、跨版本或校验失败时回退到配套全包，可能重新下载并扫描全部历史。压缩包与二进制缓存保存在数据目录的 `qlib/` 下，不自动清理。请按数据提供方的使用条件获取和使用文件。

### 通达信整包

向 `POST /api/daily/plan` 和 `POST /api/daily/backfill` 传入 `source: "tdx"`、`start`、`end` 和 `mode`。单进程从[通达信个人行情数据](https://www.tdx.com.cn/article/vipdata.html)下载整个 ZIP，按所选日期导入本地已知沪深 A 股。请遵守数据提供方的使用条件。也可以在启动后端前设置 `STOCKFARM_TDX_ZIP` 指向已有 ZIP 的绝对路径，直接离线导入。

下载缓存为数据目录下的 `hsjday.zip`。服务器确认 ETag 未变化时复用缓存。下载中断后重新下载，导入中断后可重新执行增量任务。每 10 只股票申请一次提交许可，最后提交尾批。增量仅插入缺失记录，全量允许更新已有通达信记录。两种模式均跳过完整检查点日期和已确认停牌，不覆盖其他来源。

整包只提供量价。成交额来自单精度浮点元，转为分后仍受源精度限制。交易日历单列整包数量。复权、估值和交易状态待 BaoStock 回补，整包任务完成不代表所有上市及退市证券的历史均已覆盖。

### BaoStock

使用 `source: "baostock"` 或省略该字段。股票日 K 和稀疏复权事件在同一个 `daily.db` 事务中提交。按天先查全市场日 K，再查当天除权记录。按股先取一只股票指定区间全部日 K，再取同股同区间的因子。复权查询成功但无记录时仍记为已检查。上证指数只查日 K。

| BaoStock 字段 | 存储约定 |
| --- | --- |
| date、code | 交易日和经证券映射解析的 ID |
| open、high、low、close、preclose | 价格放大 10,000 倍，缺失或为零的前收记为空 |
| volume、amount、turn | 股、分、换手率小数 |
| adjustflag、tradestatus、isST | 复权口径、交易状态和 ST 标记，原始行情口径为 3 |
| pctChg | 保留涨跌幅百分数，1 代表 1% |
| peTTM、pbMRQ、psTTM、pcfNcfTTM | 估值倍数，保留负值和零，空值为 NULL |

停牌及无成交量和成交额的记录按源字段名保存到 `daily_suspensions`，不生成 K 线。复权因子存入 `adjustment_factors`。升级到 SQLite 版本 5 后，原有价格仍可读。旧检查点未覆盖全部字段和因子，增量任务会重新请求这些记录。同步单股不会推进全市场检查点。



```sh
# GET /api/daily/bounds 查询本地可选首末交易日
# 先预览，将 plan 换成 backfill 后提交同一请求，返回 202 和任务 id
curl -X POST http://127.0.0.1:8000/api/daily/plan \
  -H 'Content-Type: application/json' \
  -d '{"start":"2026-12-01","end":"2026-12-11","mode":"incremental","strategy":"day","workers":1}'
```

- `incremental` 从新到旧填补未提交的交易日。中断或重启后手动重新提交原区间即可续传，无需保持网页打开。
- `full` 重新获取区间内每个交易日，校验通过才覆盖当天。重复全量会从头开始。若中断前部分日期已有旧版本，增量会跳过这些日期，需要全量刷新剩余区间才能替换旧版本。
- `strategy=day` 按交易日下载全市场数据，适合补少数日期。按最近日期优先派发，哪个交易日先返回就先校验提交。
- `strategy=stock` 按股票下载，每只股票在所选区间内只创建一个任务，SDK 自动翻页不增加任务数。每满 10 只通过校验的股票直接提交正式库，正常结束时提交不足 10 只的尾批。中断后按股票增量回补，已具备所需行情和交易状态的股票会被跳过。下载结束后核对交易日覆盖。
- `workers` 是下载进程数，默认 1。每个进程独立登录。使用 [BaoStock 公共服务](https://www.baostock.com/blacklist) 时保持 1，仅在授权支持并发的环境中调高。可用环境变量 `STOCKFARM_BAOSTOCK_API_KEY` 向下载进程传入密钥。服务端不按 QPS 限速，也不自动核算供应商每日额度。
- 进程详情按已处理股票数或交易日显示进度。预计剩余时间按当前阶段的平均速度估算。平均 QPS 统计下载阶段内日 K 与复权因子请求次数（含分页，不含登录和退出）除以下载阶段秒数。按股票模式还会显示已入库股票数和写入速度，速度按已提交的股票交易日记录数除以累计事务时间计算。
- 通达信、Qlib、BaoStock 的独立回补可并行下载，共享一个按批次排队的写库进程。同一来源同时只运行一个任务。元数据、组合任务与其他数据任务互斥。冲突或没有待补日期时返回 409。网络错误会停止任务。单日校验失败保留旧数据，日志记录具体日期。
- 在进程管理查看已提交天数、日 K 条数、停牌数、失败天数及逐日日志。取消会终止子进程，保留已提交的数据。在[交易日历](http://localhost:5173/#/calendar)中切换交易所，查看每日的日 K 覆盖情况和停牌数量。

## 个股看板

- 个股看板的“刷新”读取本地行情。“同步该股”调用 `POST /api/daily/sync/{symbol}`，按本地交易日历和上市区间下载这一只股票的全部不复权日 K 与因子。任务由进程管理托管，返回 202 和运行 ID。成功后自动更新看板，不会将单股结果标记为全市场已完成。
- `GET /api/daily/search?q=600006` 按名称、代码或市场前缀查询，最多返回 12 个候选。
- `GET /api/daily/bars/600006.SH` 返回证券信息、按交易日期升序排列的已确认日 K、除权事件 `factors` 和复权可用标记 `adjustment_ready`。`factor_source` 为 `baostock`、`qlib` 或空。价格、成交额、总市值和流通市值单位为元，成交量单位为股，换手率为小数。证券不存在返回 404，尚未回补返回空数组。
- [个股看板](http://localhost:5173/#/stock)默认打开上证指数（`000001.SH`）。表头优先显示腾讯报价与行情时间，缺少有效快照时回退到本地日 K，切换图表周期不改变表头。周线按周一至周日聚合，月线及年线按自然月和自然年聚合，横轴使用该周期最后一根可用日线的日期。均线仅在数据量足够时显示。

## 进程管理

[管理器](stockfarm/services/processes/manager.py) 仅跟踪本服务创建的任务，目前已接入元数据下载与日 K 回补。每次执行分配独立的运行 ID。PID 仅供展示，取消请求无法指定任意系统进程。下载时每收到一页就上报进度。校验、写入和提交按阶段展示。

| 请求 | 行为 |
| --- | --- |
| `GET /api/processes` | 返回最近 100 条记录，包含历史任务 |
| `GET /api/processes/history?scope=all&limit=20&offset=0` | 分页查询，scope 支持 all、active、finished |
| `GET /api/processes/{id}` | 返回状态、阶段、耗时相关时间戳和完整日志 |
| `POST /api/processes/{id}/cancel` | 202 已接收，继续查询直至已取消。409 表示已结束或进入提交阶段。404 表示记录不存在 |

元数据列表和详情的 `transfers` 按阶段编号记录累计原始条数、页数、最新日期或证券代码、开始时间、最近收页时间及完成时间。每页最多 500 条。原始记录包含尚未筛选的指数、基金等，接收条数与最终入库的股票数量可能不同。

交易日历根据请求起止日期计算总量，收到两页后按平均速率估计本阶段剩余时间。证券资料、交易状态和行业分类在下载完之前总量未知（`total=null`）。各阶段平均速率包含网络等待时间。连续 10 秒未收到新页时，页面高亮等待时长，停止显示预计剩余时间。取消后保留已接收的页数与条数，未提交的数据不会进入业务表。

前端每秒查询进程列表。每次自动或手动任务的选项、进度、结果和日志写入 system.db，重启后仍可分页查询。历史记录不自动清理。未完成任务在启动时按运行 ID 核对提交结果。请使用单个 API worker，仅绑定本机。

元数据任务取消会直接停止正在下载或写库的子进程，等待退出后才显示已取消。取消不会触发失败重试，仍可手动重新下载，自动模式下会在下一个调度时间重新检查。进入提交阶段后无法取消。若提交期间异常退出，界面显示待核对，请检查元数据版本。

### 性能看板

进程管理每秒请求一次 `GET /api/processes/history?performance=true`。多个页面共用采样结果，不单独启动监控进程，也不保存性能历史。首次打开或间隔超过 5 秒时，速率和 CPU 等待第二次采样。

- 系统显示整机 CPU 和内存使用率。网络显示整机所有接口的收发速率，包含回环流量。
- StockFarm 汇总后端及采样时存活的子孙进程。默认常驻进程包括 API、共享写库、全市场和实时采集进程。`GET /api/processes/history?performance=true` 通过 `resident` 返回常驻进程 PID、写库忙闲和订阅状态。CPU 以整机逻辑核总算力为分母，内存为常驻内存 RSS 之和，共享页可能重复计算。短于采样间隔的进程可能漏计。
- SQLite 读统计每秒返回结果集的查询次数，写统计每秒受影响的行数，包括进程管理自身的读写及回滚前的变更。采集进程通过进度事件上报，批量入库时可能出现峰值。两项指标反映应用层负载，无法直接换算为磁盘吞吐量。

## 首次启动与重启

[FastAPI 启动入口](stockfarm/main.py) 在接收请求前调用 [SQLite 初始化模块](stockfarm/storage/backends/sqlite/__init__.py)。每个文件独立检查 `PRAGMA user_version`，无需手动设置首次运行标志。

| 检查结果 | 启动行为 |
| --- | --- |
| 目录不存在、缺少数据库或库为空 | 建目录并为缺失的库创建表和索引。新建的库为空，历史记录需另行恢复。 |
| 版本与当前代码一致 | 检查预期表，保留已有数据，跳过迁移脚本。 |
| 版本较旧 | 依次执行该库尚未应用的迁移。 |
| 版本过新、非空库没有版本、缺表或迁移失败 | 停止启动并报告错误。迁移失败时回滚当前库，修复后可重启。 |

默认目录为仓库根目录下的 `data/`。设置环境变量 `STOCKFARM_DATA_DIR` 可切换到独立测试目录，相对路径从仓库根目录解析。请勿将测试目录指向需保留的业务数据。

| 文件 | 内容 |
| --- | --- |
| `metadata.db` | 证券资料、代码映射、交易日历、交易状态、数据源及同步版本 |
| `daily.db` | 不复权日 K、估值、停牌原始字段、复权因子与回补检查点 |
| `factors.db` | 因子版本、证券列、任务、发布、按月覆盖清单、诊断缓存及来源/自定义算子配置 |
| `factors/<version_id>.db` | 按需创建，每个公式版本独立存放按月压缩的结果 |
| `factors/_market.db` | 派生行情列式面板缓存，空闲时默认自动预热核心 8 列，配合 `_market.lock` 共享只读快照 |
| `system.db` | 进程历史与日志、同步任务、检查点、缺口与错误 |
| `user.db` | 自选分组、自选股与中证指数成分快照 |
| `financial.db` | 东方财富 F10 报表、主要指标与导入记录 |
| `intraday.db` | 全市场与实时采集共用的分钟序列及最新报价 |

查看 [数据库迁移](stockfarm/storage/migrations)。如需单独初始化数据库，可运行 `uv run --locked python -m stockfarm.storage`。

## 一期计划 · 0.1

需求编号对应[产品需求](../../docs/requirements.md)。

| 阶段 | 状态 | 验收条件 |
| --- | --- | --- |
| 01 · 启动与存储 | 已完成 | 空目录按迁移初始化上表中的数据库。重启保留数据，异常版本阻止启动，健康检查可访问。 |
| 02 · 元数据 M1–M2 | 已完成（沪深） | 首次同步交易日历、证券和交易状态。重启可用本地有效版本，手动或定时刷新失败时保留旧数据。 |
| 03 · 全市场行情 Q3–Q4 | 已实现 | 按动态证券列表分批请求腾讯。5,500 只按每批 500 只分为 11 批。源时间倒退、超时或缺行时保留有效值并标记异常。 |
| 04 · 秒级池与看板 Q1–Q2 | 部分实现 | 合并可见页面、自选和主要指数订阅，按证券去重、按来源撤销。涨跌榜订阅尚未接入。API 返回快照、行情时间和采集状态。 |
| 05 · 历史回补 H1–H3 | 已实现 | 按日或按股票回补，支持全量、增量、取消和续传。 |
| 06 · 个股看板 S1–S3 | 已实现 | 搜索股票、查询本地日 K、单独同步一只股票并自动刷新图表。 |
| 07 · 进程管理 P1–P2 | 已实现 | 查看进度、日志与历史记录，按需采集系统、进程树和 SQLite 指标。 |

### 实现约定

- **元数据** · 单独判断是否已有有效元数据版本。首次同步失败后仍需重试。
- **看板心跳** · `POST /api/intraday/{symbol}/heartbeat?version=...` 订阅本地在市股票或上证指数。返回 `version`、`snapshot`、`source` 和 `error`。尚未收到数据或版本未变时快照为空；来源独立于数据版本。可见页面每秒续期，6 秒无心跳后退出临时订阅。API 仅读取 intraday.db。
- **全市场批采** · API 启动时默认拉起独立子进程（`stockfarm.workers.realtime.market`，不占用 API 事件循环，崩溃自动重启；测试环境可设 `STOCKFARM_MARKET_AUTO=0` 关闭）。开市期间以独立的 1 QPS 节拍轮转沪深在市 A 股，每批最多 500 只，在 `qt.gtimg.cn` 和 `web.sqt.gtimg.cn` 之间轮询负载均衡。全市场任务另以每秒最多一次的速度补齐当日缺失分钟。状态（含 PID）通过 `GET /api/processes/history?performance=true` 的 `resident.market` 返回，进程页置顶显示；实时采集进程（`resident.priority`）与其节点、QPS 互相独立。分时采样按证券、交易日和分钟写入 `intraday.db` 的 `minute_quotes`，最近报价保存在 `latest_quotes`。
- **休市控制** · 进程管理置顶栏通过 `POST /api/intraday/override?enabled=true` 临时开启休市全市场批采，传 `false` 恢复暂停。每 10 秒一批，开盘或重启后自动清除手动设置。
- **实时调度** · 两路采集分别在独立子进程内通过 asyncio 调度。秒级池默认最多 500 只，每秒一轮。全市场默认每批 500 只、每秒一批。腾讯总目标为 2 QPS，这些值为当前默认配置。
- **回补** · 独立进程按交易日或股票批次写入行情，按日核对覆盖。增量模式检查首次运行前、停机期间和尾部的缺口。全量模式重新获取指定区间，校验通过后覆盖。日 K 来源为 BaoStock，秒级快照缺失单独记录。

## 日频因子服务

默认依赖 BaoStock 正式日线及状态批次。已导入通达信正式不复权日 K 和同基线 Qlib 数据时，可在启动前设置 `STOCKFARM_FACTOR_SOURCE=qlib`。先同步证券资料和交易日历，按需用 `STOCKFARM_FACTOR_START=YYYYMMDD` 限定起点。切换来源后重启并更新因子发布，再按股票池补充诊断。此模式依赖本地导入更新，日历就绪只表示各交易日有匹配数据，个股缺失不推断为停牌。

Qlib 模式的复权价为原价乘当日因子，除以该证券同基线首个有效因子。复权依据不足或换码衔接未经核实时保留空值。两种来源的绝对价格基准可能不同。

[因子 API](stockfarm/api/factors.py)挂载于 `/api/factors`。可先访问 `GET /api/factors/readiness` 核对行情范围，`POST /api/factors/validate` 校验表达式，注册时传入校验返回的 `bindings` 和唯一的 `Idempotency-Key` 请求头。HTTP 202 表示已入队。查询已发布结果时使用 `GET /api/factors/{key}/values`，翻页时带上首次返回的 `release_id`。

- `STOCKFARM_FACTOR_AUTO=0` 暂停自动追赶。手动排队和已登记任务仍执行。
- `STOCKFARM_FACTOR_CACHE_AUTO=0` 关闭空闲时后台自动预热核心 8 列行情面板缓存（`factors/_market.db`）。
- `STOCKFARM_FACTOR_WORKERS` 覆盖常驻计算 Worker 池大小（上限为 `min(16, CPU 逻辑核数)`）；未设置时读取 `data/factor_pool.json` 或回退默认 `min(4, cpu_count // 2)`，也可在运行期通过 `PUT /api/factors/benchmark/pool` 实时调节。
- `STOCKFARM_FACTOR_START=YYYYMMDD` 设置开放日历的起算下界。更改后重新核对范围。在此之前上市且无法核实历史复权的证券，后复权值保留为空。
- `POST /api/factors/catalog/operators/debug` 在内存中对系统或未保存的自定义算子源码执行单股历史试算并输出编译/读数/计算耗时与吞吐；`GET /api/factors/benchmark/status`、`POST /api/factors/benchmark/run` 与 `POST /api/factors/benchmark/cancel` 提供 Worker 负载观测与轻/中/重三档模板隔离压测（支持 `use_cache=false` 强制直读对比）。
- `POST /api/factors/maintenance/gc` 预览回收量，加 `?execute=true` 执行。外部手工修订行情后，调用 `POST /api/factors/maintenance/reconcile` 排队全量核对所有版本。

[因子引擎说明](../../docs/factor-engine.md)记录当前实现、任务状态机、分片时序、压测入口和限制。策略回测、模拟盘和 AI 策略留到后续阶段。进程边界与数据口径见[架构设计](../../docs/architecture.md)。

## 开发检查

```sh
uv run --locked pytest -q
uv run --locked ruff check stockfarm tests
uv run --locked ruff format --check stockfarm tests
```

测试使用临时数据库，不需要行情网络连接。提交规范见[贡献指南](../../CONTRIBUTING.md)。


### 数据源状态

`GET /api/metadata/sources/health` 返回六个来源的状态、说明、时间戳和检测耗时。自动检查共享 5 分钟缓存，`?refresh=true` 重新检测网络和本地文件，并发请求合并。BaoStock 读取最近元数据任务结果，不额外登录，耗时为空。详见[检测方式与字段覆盖](../../docs/data-sources.md)。

### 东方财富 F10 财务数据

先同步证券资料。平台不会自动发起财务任务。

- `GET /api/financial/status` 返回当前年份、每年表数、已提交批次、匹配行数和最后提交时间。
- `POST /api/financial/backfill` 例如 `{"start":1990,"end":2026,"full":false,"qps":2,"workers":3}`。报告年度不超过当年，全任务共享 0.2–20 QPS，下载线程 1–16。默认 2 QPS、3 个线程。返回 202 和进程 ID，沿用进程管理查看及取消。
- `GET /api/financial/reports/600000.SH?period=20250930` 返回可选报告期及该期各表最新版本，省略 period 默认最新报告期。fields 沿用来源单位，缺项不补零。

### 定时增量

后端默认每 30 秒按上海时间检查计划。交易日 18:30 起通过 BaoStock 按日增量更新当天日 K，每天 21:00 起通过东方财富 F10 刷新当年和上一年财报（2 QPS、3 个下载线程）。两项任务可并行，沿用各自的写入进程。设置 `STOCKFARM_INCREMENTAL_AUTO=0` 可关闭这两项定时任务。

当日启动晚于计划时间、元数据尚未就绪或来源被占用时，当天条件满足后补触发。进程历史标记为「定时」，每项每天只触发一次，失败或取消后需手动重试。跨日不补跑遗漏日期。

在进程管理的「定时增量」中分别设置开关和北京时间。保存后立即重查计划，并持久化至 `data/schedule.json`。

## 开发验证

后端最低支持 Python 3.11，根目录 `.python-version` 默认使用 3.12。锁文件为 3.11 保留兼容的 NumPy 分支。常规回归使用临时数据库与离线样本，命令见[贡献指南](../../CONTRIBUTING.md)。CI 仅在推送 `v*` 标签时运行，使用 Python 3.12 执行后端测试和 Ruff 检查，并完成前端测试、构建及前后端打包。

### 因子库配置

[因子库 JSON](../../docs/factor-library.md)说明默认 10 个因子和 10 个衍生字段、导入导出接口、来源配置及事务语义。系统算子实现保留在代码中，自定义算子可随 JSON 迁移。
