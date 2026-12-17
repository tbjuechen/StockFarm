# StockFarm

StockFarm 是一个本地运行的沪深 A 股研究工具。支持从通达信整包导入日线量价，通过 BaoStock 同步证券资料、不复权日 K 和复权因子，在浏览器中查看个股图表、检查数据覆盖、管理下载任务。

**个股看板支持腾讯行情和分时图。** 行情随看板心跳更新，个股图表在本地日线上追加当日分时暂算的 K 线，使用行情提供的开高低、最新价和累计量额，参与周、月、年 K 聚合。暂算数据仅用于展示，加载同日正式日线后以正式数据为准。模拟盘与 AI 策略仍在规划中。详见[需求与验收条件](docs/requirements.md)。

**策略回测**支持多因子表单、导出 Python 和日频组合复盘。补齐日 K 与宽基指数并发布因子后，从侧栏「策略回测」进入。可将最新完整交易日的选股结果追加到自定义自选组。详见[策略使用指南](docs/backtest.md)。

首次使用请看[新人指南](docs/getting-started.md)，从安装依赖、启动服务到同步第一只股票和全市场补数据。

## 快速开始

准备 Python 3.12、[uv](https://docs.astral.sh/uv/) 和 Node.js 22.12+（含 npm）。以下命令都从仓库根目录执行。

**终端一 · 启动后端**

```sh
uv sync --locked --project source/backend
uv run --locked --directory source/backend uvicorn stockfarm.main:app
```

首次启动会在仓库根目录的 `data/` 初始化 SQLite，并在后台同步元数据。[健康检查](http://127.0.0.1:8000/api/health)成功后即可访问 API。元数据下载进度单独显示在进程管理中。

**终端二 · 启动前端**

```sh
npm ci --prefix source/frontend
npm run dev --prefix source/frontend
```

浏览器打开 Vite 输出的地址。默认端口为 5173，开发服务将 `/api` 转发到本机 8000 端口。

## 查看第一张 K 线图

1. 在[进程管理](http://localhost:5173/#/processes)等待元数据同步完成。若关闭了自动同步，点击“同步元数据”，至少选择交易日历与证券资料。
2. 打开[个股看板](http://localhost:5173/#/stock)，通过名称或代码搜索股票，也可以在[证券列表](http://localhost:5173/#/instruments)点击证券代码。
3. 点击**同步该股**。完成后页面自动加载这只股票上市以来的本地日 K。只想重新读取已保存的数据时，点击“刷新”。
4. 切换日、周、月、年 K，查看均线和成交量。周、月、年 K 由已有日线聚合，缺失的日线会影响结果。表头优先显示腾讯行情与源时间，休市时请留意交易日期。
5. 点击**分时**查看分钟价格和成交量，无需先同步日 K。个股另有成交均价线。看板每秒读取本地分时，全市场任务检查并回补当日缺失分钟。午休和收盘后默认暂停的是全市场批采，可在[进程管理](http://localhost:5173/#/processes)顶部临时开启。

个股日 K 支持切换不复权、前复权、后复权。首次升级会保留原行情。旧数据缺少因子时，点击“同步该股”即可补齐一只股票。全市场可在进程管理中选原区间做增量回补，旧版行情需要重新下载。上证指数只显示原始点位。

## 回补全市场数据

先在[数据源状态](http://localhost:5173/#/sources)查看六个来源的可用性和已有同步记录。各来源提供的字段、限制和异常处理见[数据源说明](docs/data-sources.md)。

在[进程管理](http://localhost:5173/#/processes)点击**一键初始化**。任务按需刷新 BaoStock 元数据，导入通达信历史量价，再用 [Qlib 配套包](https://github.com/xu-duqing/investment_data/releases)补充复权参考和 15 项指标。首次下载和缓存需要数 GB 空间。可用本地文件，配置见[后端指南](source/backend/README.md#组合任务与-qlib)。

收盘数据发布后手动点击**每日增量**，用一个 BaoStock 下载进程核对最近一个开放交易日，完成后结束任务。漏掉多个交易日时，在“日 K 回补”中选择 BaoStock 按交易日补齐指定区间。两种组合任务都保留已提交批次，某一步失败后可单独重试该来源。

在[进程管理 → 日 K 回补](http://localhost:5173/#/daily)中选择数据源、日期和更新模式。首次打开默认选择通达信整包和全部历史。请先同步交易日历和证券资料。

| 需求 | 选项 | 提交方式 |
| --- | --- | --- |
| 首次导入量价 | 通达信整包 | 下载[完整 ZIP](https://www.tdx.com.cn/article/vipdata.html)，每 10 只股票提交一次。缩短日期范围只减少导入量 |
| 仅补充因子与指标 | Qlib 配套包 | 按日历对齐，按股票分批写入，不生成日 K 或交易状态 |
| 补齐几个交易日 | BaoStock 按交易日 | 每次下载一个交易日的全市场数据，校验后逐日提交 |
| 下载较长区间 | BaoStock 按股票 | 每只股票一次区间查询，每 10 只提交一次，正常结束时提交尾批 |
| 仅查看一只股票 | 个股看板 → 同步该股 | 只更新所选股票，不标记全市场完成 |

- 通达信仅导入本地已知沪深 A 股的不复权量价，缺失的股票和日期不推断为停牌。Qlib 各字段的起始日期和覆盖范围不同。需要完整交易状态或核对复权时，选择 BaoStock 增量回补。
- **增量**跳过已完成的数据。取消或重启后，用原区间重新发起增量任务即可续传。**全量**会重新请求选定范围，适合修订已有数据。
- 在[交易日历](http://localhost:5173/#/calendar)查看日 K 覆盖和停牌数量。在进程管理展开任务行，可查看下载、入库进度、预计剩余时间和平均 QPS，点击“日志”查看明细。
- 下载 Worker 默认 1。使用 [BaoStock 公共服务](https://www.baostock.com/blacklist)时保持单连接，注意每日请求额度。自动同步时间、配置和取消行为见[后端指南](source/backend/README.md)。

## 日频因子

[因子研究使用指南](docs/factor-guide.md)介绍如何从成交均价生成截面排名、编写与单股调试自定义 Python 算子、使用性能基准压测，并列出 29 个基础字段和 33 个可用的 NumPy 函数。

在[因子研究](http://localhost:5173/#/factors)输入标识 `momentum_20` 和公式 `RET(adj_close, 20)`，编辑器实时提供语法高亮与行内错误提示；先试算，再点「注册并计算」。长历史任务自动按 6 个月分片由常驻 Worker 池并行计算并实时回报进度，后台空闲时默认自动预热核心 8 列二进制面板缓存（`factors/_market.db`）。发布后，可查看依赖拓扑图、单股序列、全市场截面，或在下一条公式中输入 `RANK(momentum_20)`；顶部入口还提供「性能基准」（实时查看 Worker 负载、调整常驻池并发数并运行轻/中/重模板压测）、「算子管理」（含单股历史调试与吞吐测算）以及「JSON 导入导出」。行情未就绪时仍可编辑和校验公式，按页面提示补齐连续的 BaoStock 日 K 后再计算。

个股看板在 K 线下方展示因子诊断。默认使用 BaoStock。已有通达信正式日线与同基线 Qlib 数据时，可按[后端说明](source/backend/README.md#日频因子服务)切换数据源。在自选分组中刷新沪深300、中证500、中证800、中证1000、上证50的官方成分后即可选用对应股票池。

### 首次使用个股因子诊断

源码不附带行情、成分和已发布的因子结果。首次启动会自动建表。按上文准备好行情，在「因子研究」确认数据就绪。指数池需要先在自选分组刷新成分，市值 TOP 池需要同日 Qlib 总市值。两者都没有时可使用沪深全 A。

打开个股时默认推荐包含该股的最小可用股票池，指数成分匹配率须为 99%–100%，市值池须足额，同规模优先指数。可手动切换或恢复推荐。股票不在所选池内时只显示全池统计。首次补充可能需要数分钟，浏览器最多等待 10 分钟。超时后先刷新查看已保存进度。缺少历史样本时可查看暴露，综合信号需有足够的有效观测。

在个股看板选择股票池，点击「补充因子数据」。行情就绪后系统按 [常用公式配置](source/backend/stockfarm/services/factors/presets.py) 自动注册缺少的 8 项研究指标与回测基准（`adj_open`），复用已发布的同公式因子，保留用户自定义项。首次计算请保持页面打开，等待发布后自动回测，一次保存池内全部股票三种持有期（1、5、10 日）的诊断数据。变更成分或发布新版后再次补充，仅处理缺失或失效项。日常浏览不会触发回测。池内股票等权，个股综合评价先按信号强度筛选绝对秩相关低于 0.5 的因子，再按星级与本组同向比例的乘积加权平均历史超额。点击因子查看公式与各段结果。固定成分回看存在偏差，未扣交易成本。详见[计算口径](docs/architecture.md#个股因子诊断)。

结果按自然月存储。新旧代码按生效日去重，引用固定到具体公式版本。详见[当前实现与验证边界](docs/factor-engine.md)。

## 开发与贡献

| 入口 | 内容 |
| --- | --- |
| [后端指南](source/backend/README.md) | Python、uv、FastAPI、SQLite、API 与离线测试 |
| [前端指南](source/frontend/README.md) | Vue 3、TypeScript、Vite、KLineChart 与页面验证 |
| [架构设计](docs/architecture.md) | 进程边界、提交与恢复、数据单位和迁移 |
| [贡献指南](CONTRIBUTING.md) | 依赖、验证与 Git 提交约定 |

StockFarm 用于研究和模拟。行情可能延迟或缺失，使用数据前请核对供应商的使用与再分发条款。请勿提交密钥、个人交易记录或未获授权的行情数据。

## 离线迁移日 K

### 通过 HTTP 初始化

在[进程管理](http://localhost:5173/#/processes)点击「离线导入」，选择可信的 `.sfk` 文件。默认只初始化空日线库。如需全量替换，勾选「覆盖已有行情」并确认。上传后在任务列表查看进度和日志。

也可打开 [API 文档](http://127.0.0.1:8000/docs)，选择 `POST /api/daily/import`，点击 Try it out，选择可信的 `.sfk` 文件并执行。也可以直接发送二进制请求体。

```sh
curl -f -H 'Content-Type: application/octet-stream' --data-binary @data/market.sfk http://127.0.0.1:8000/api/daily/import
```

默认只初始化空日线库。**加上 `?replace=true` 会全量覆盖已有日线、停牌、因子和指标，不自动备份。** 收到 HTTP 202 表示已受理。用返回的 `id` 查询 `GET /api/processes/{id}`，或在[进程管理](http://localhost:5173/#/processes)中查看进度和错误。只有 `succeeded` 表示成功。任务执行时行情接口暂时返回 409，提交前可以取消。

### 命令行导入导出

从仓库根目录运行。等待下载结束，命令行导入前先停止后端。只使用可信来源的包。默认读写项目的 `data/`，也可设置 `STOCKFARM_DATA_DIR`。

```sh
# 在有数据的电脑上导出
uv run --locked --directory source/backend python -m stockfarm.offline export "$PWD/data/market.sfk"

# 在另一台电脑上，用拷贝来的文件初始化当前项目
uv run --locked --directory source/backend python -m stockfarm.offline import "$PWD/data/market.sfk"
```

已有日线时默认拒绝覆盖。需要全量替换时，在导入命令末尾加 `--replace`。这会清空并重写全部日 K、停牌、复权因子、Qlib 数据和回补完成记录，本机独有的日线数据也会被清除。按标准证券代码匹配本机 ID，保留自选股、任务记录和分时库。成功后按正常方式启动后端。

要在新目录独立查看完整快照，可使用 `restore`，原库保持不变。

```sh
uv run --locked --directory source/backend python -m stockfarm.offline restore "$PWD/data/market.sfk" "$PWD/data/restored"
STOCKFARM_DATA_DIR="$PWD/data/restored" STOCKFARM_METADATA_AUTO=0 uv run --locked --directory source/backend uvicorn stockfarm.main:app
```

如果已有按日下载的 BaoStock Parquet 快照，可直接转换到新目录，再导出为单文件。首次转换需安装可选的 PyArrow 依赖。中断后保持源文件不变，重新运行同一条转换命令即可续传。

```sh
uv run --locked --extra offline --directory source/backend python -m stockfarm.offline parquet "$PWD/data/offline-source" "$PWD/data/converted"
uv run --locked --directory source/backend python -m stockfarm.offline export "$PWD/data/converted.sfk" --data-dir "$PWD/data/converted"
```

[二进制格式、输入目录与校验规则](docs/architecture.md#日-k-离线迁移sfk1)。离线包包含证券资料和日线相关数据，不包含自选股、任务日志或分时快照。导出需预留一个数据库副本和压缩包的空间，恢复需预留两库解压空间。

### 财务报表

在[财务数据](http://localhost:5173/#/reports)按报告期查看本地已入库股票，支持按代码或简称查询。点击股票可按报告期或仅按年报对比，勾选“全部原始字段”查看来源值。个股看板顶部显示本地最新一期摘要，金额保留来源币种。

先更新证券资料，再到「进程管理 → 财务回补」手动启动东方财富 F10。默认选择 1990 年至当年，增量续传，2 QPS、3 个下载线程。仅保存能与本地证券代码匹配的记录。早年覆盖取决于来源披露，缺失项不补零。个股看板下方可按报告期切换三大报表和主要指标，并搜索来源字段。

### 自选股

在[自选股](http://localhost:5173/#/watchlists)新建分组，按代码或简称搜索并添加股票。选择沪深 300、中证 500、中证 800、中证 1000 或上证 50，点击“更新成分”从中证指数下载该组名单。日期筛选显示截至当天最近一次保存的快照，清空日期即可编辑。首次采集前的历史调仓未回补。

### 分时留存

全市场采集运行时，按证券、来源交易日和分钟保存 09:30–11:30、13:00–15:00 内每分钟最后收到的有效报价至 data/intraday.db。同一分钟按来源时间取最新，累计成交量为股，累计成交额接口返回元。停机或没有报价的分钟不补齐。通过 GET /api/intraday/600000.SH/history?day=20261215 查询，省略 day 返回最近有数据的一天。自选股最新视图每 10 秒读取本地报价，历史日期使用日 K。

## 自动打包

[Check and Package StockFarm](.github/workflows/package.yml) 仅在推送 `v*` 标签时检查并分别打包前后端。两端检查和打包都成功后，自动创建对应 GitHub Release，已有 Release 则补充附件。在 Release 的 Assets 区域下载版本压缩包和 `SHA256SUMS` 校验文件。GitHub Actions 的 Artifacts 区域也保留构建产物。

- `stockfarm-v<版本>-frontend.tar.gz` 包含构建后的静态文件。解压至站点根目录，将同域的 `/api/` 请求原样反向代理到后端。
- `stockfarm-v<版本>-backend.tar.gz` 包含 Python 源码、数据库迁移和依赖锁文件。安装 Python 3.12 和 uv 后在解压根目录执行 `uv run --locked --no-dev --directory source/backend uvicorn stockfarm.main:app`。首次运行需下载依赖。升级时可用 `STOCKFARM_DATA_DIR` 指定独立的持久化数据目录。

工作流只发布构建产物，不自动部署到服务器。

## 因子库配置

因子研究页面支持 JSON 导入导出和默认库初始化。默认配置包含 10 个因子与 10 个衍生字段，支持来源标签和自定义算子。格式、接口和系统算子边界见[因子库 JSON](docs/factor-library.md)。
