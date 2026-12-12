# StockFarm

面向个人研究者的本地 A 股行情与量化模拟平台。

**开发进度** · 已支持 SQLite 自动初始化、BaoStock 沪深 A 股元数据同步、日 K 回补、进程管理和个股看板。实时行情仍在开发中。

## 首期计划

- **元数据** · 首次启动同步证券列表和交易日历，之后定时更新，可手动刷新。
- **[个股看板](http://localhost:5173/#/stock)** · 按名称或代码搜索，也可从证券列表点击代码进入。查看本地收盘行情、蜡烛图、均线及成交量。周、月、年 K 基于已回补的日线聚合，缺失日期不会自动补齐。
- **实时看板** · 腾讯财经提供秒级关注池及全市场轮询报价。批量大小和请求频率均可配置。
- **历史回补** · 支持增量补缺与全量刷新，独立进程处理长任务。[进程管理 → 日 K 回补](http://localhost:5173/#/daily)通过 BaoStock 按交易日下载沪深 A 股，已提交的日期支持跨重启续传。

后续计划覆盖统计分析、量化因子、策略回测、模拟交易和 AI 策略评估。详见[产品需求与验收条件](docs/requirements.md)和[架构设计](docs/architecture.md)。

## 仓库结构

| 路径 | 职责 | 技术选型 |
| --- | --- | --- |
| [source/backend](source/backend/README.md) | 数据采集、存储、后台任务与 API | Python 3.12、uv、FastAPI、SQLite |
| [source/frontend](source/frontend) | 自选行情、个股详情与 K 线 | Vue 3、TypeScript、Vite、KLineChart |
| [docs](docs) | 产品需求与架构决策 | Markdown、Mermaid |

## 准备开发环境

安装 uv 和 Node.js 22.12+（含 npm），在仓库根目录执行以下命令。两条命令只安装依赖。

```sh
uv sync --locked --project source/backend
npm ci --prefix source/frontend
```

后端虚拟环境位于 `source/backend/.venv`。前后端分别维护锁文件。变更依赖和提交代码前请阅读[贡献指南](CONTRIBUTING.md)。

## 启动后端

在仓库根目录运行以下命令。首次启动会在 `data/` 建库并后台下载元数据。设置 `STOCKFARM_METADATA_AUTO=0` 可关闭自动下载。

```sh
uv run --locked --directory source/backend uvicorn stockfarm.main:app --reload
```

访问[健康检查](http://127.0.0.1:8000/api/health)确认服务已启动。数据目录配置、测试命令和一期验收条件见[后端 README](source/backend/README.md)。

## 打开进程管理页面

保持后端运行，在另一个终端从仓库根目录启动 Vue 开发服务。

```sh
npm run dev --prefix source/frontend
```

打开 [进程管理](http://localhost:5173/)，可手动同步元数据、查看阶段进度、展开日志或终止下载。开发服务将 `/api` 转发至本机 8000 端口。取消边界与记录保留规则见[后端说明](source/backend/README.md#进程管理)。

## 项目边界

StockFarm 用于研究和模拟。行情可能延迟或缺失，使用数据前请核对供应商的使用与再分发条款。请勿提交密钥、个人交易记录或未获授权的行情数据。
