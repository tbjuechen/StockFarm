# StockFarm

面向个人研究者的本地 A 股行情与量化模拟平台。

**开发进度** · 已支持本地 SQLite 初始化。行情采集、历史回补和看板仍在开发中。

## 首期计划

- **元数据** · 首次启动同步证券列表和交易日历，之后定时更新，可手动刷新。
- **实时看板** · 腾讯财经提供秒级关注池及全市场轮询报价。批量大小和请求频率均可配置。
- **历史回补** · 支持增量补缺与全量刷新，独立进程处理长任务。BaoStock 是元数据和历史 K 线的候选来源。

后续计划覆盖统计分析、量化因子、策略回测、模拟交易和 AI 策略评估。详见[产品需求与验收条件](docs/requirements.md)和[架构设计](docs/architecture.md)。

## 仓库结构

| 路径 | 职责 | 技术选型 |
| --- | --- | --- |
| [source/backend](source/backend) | 数据采集、存储、后台任务与 API | Python 3.12、uv、FastAPI、SQLite |
| [source/frontend](source/frontend) | 自选行情、个股详情与 K 线 | Vue 3、TypeScript、Vite、KLineChart |
| [docs](docs) | 产品需求与架构决策 | Markdown、Mermaid |

## 准备开发环境

安装 uv 和 Node.js 22.12+（含 npm），在仓库根目录执行以下命令。两条命令只安装依赖。

```sh
uv sync --locked --project source/backend
npm ci --prefix source/frontend
```

后端虚拟环境位于 `source/backend/.venv`。前后端分别维护锁文件。变更依赖和提交代码前请阅读[贡献指南](CONTRIBUTING.md)。

## 初始化本地数据库

在仓库根目录执行以下命令。初始化无需联网获取行情，可重复运行，已有业务数据会保留。

```sh
uv run --locked --directory source/backend python -m stockfarm.storage
```

默认在 `data/` 创建 `metadata.db`、`daily.db`、`system.db` 和 `user.db`。可在命令末尾添加 `--data-dir data/dev`，或设置环境变量 `STOCKFARM_DATA_DIR`。命令行参数优先，相对路径从仓库根目录解析。请使用 SQLite 3.37 或更高版本以支持 STRICT 表。

运行后端测试：

```sh
uv run --locked --directory source/backend pytest -q
```

## 项目边界

StockFarm 用于研究和模拟。行情可能延迟或缺失，使用数据前请核对供应商的使用与再分发条款。请勿提交密钥、个人交易记录或未获授权的行情数据。
