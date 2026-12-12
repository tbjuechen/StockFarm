# StockFarm

StockFarm 是一个本地运行的沪深 A 股研究工具。通过 BaoStock 同步证券资料和不复权日 K，在浏览器中查看个股图表、检查数据覆盖、管理下载任务。

**个股看板支持腾讯行情和分时图。** 行情随看板心跳更新，日 K 仍从本地读取。量化因子、策略回测、模拟盘与 AI 策略仍在规划中。详见[需求与验收条件](docs/requirements.md)。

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
5. 点击**分时**查看分钟价格和成交量，无需先同步日 K。个股另有成交均价线。

## 回补全市场数据

在[进程管理 → 日 K 回补](http://localhost:5173/#/daily)中选择日期范围、下载方式和更新模式。首次打开默认选择全部历史，试用时建议先选较短区间。

| 需求 | 选项 | 提交方式 |
| --- | --- | --- |
| 补齐几个交易日 | 按交易日 | 每次下载一个交易日的全市场数据，校验后逐日提交 |
| 下载较长区间 | 按股票 | 每只股票一次区间查询，每 10 只提交一次，正常结束时提交尾批 |
| 仅查看一只股票 | 个股看板 → 同步该股 | 只更新所选股票，不标记全市场完成 |

- **增量**跳过已完成的数据。取消或重启后，用原区间重新发起增量任务即可续传。**全量**会重新请求选定范围，适合修订已有数据。
- 在[交易日历](http://localhost:5173/#/calendar)查看日 K 覆盖和停牌数量。在进程管理展开任务行，可查看下载、入库进度、预计剩余时间和平均 QPS，点击“日志”查看明细。
- 下载 Worker 默认 1。使用 [BaoStock 公共服务](https://www.baostock.com/blacklist)时保持单连接，注意每日请求额度。自动同步时间、配置和取消行为见[后端指南](source/backend/README.md)。

## 开发与贡献

| 入口 | 内容 |
| --- | --- |
| [后端指南](source/backend/README.md) | Python、uv、FastAPI、SQLite、API 与离线测试 |
| [前端指南](source/frontend/README.md) | Vue 3、TypeScript、Vite、KLineChart 与页面验证 |
| [架构设计](docs/architecture.md) | 进程边界、提交与恢复、数据单位和迁移 |
| [贡献指南](CONTRIBUTING.md) | 依赖、验证与 Git 提交约定 |

StockFarm 用于研究和模拟。行情可能延迟或缺失，使用数据前请核对供应商的使用与再分发条款。请勿提交密钥、个人交易记录或未获授权的行情数据。
