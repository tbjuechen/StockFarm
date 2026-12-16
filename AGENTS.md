# StockFarm 仓库协作指南

适用于本仓库。默认用中文与用户沟通，代码沿用所在模块的命名和风格。先查看 `git status --short` 和相关改动，保留用户的未提交工作。

## 从哪里开始

- [README](README.md) 说明启动流程和当前功能。[需求](docs/requirements.md)区分已交付能力和后续规划。[数据源说明](docs/data-sources.md)列出更新入口和存储位置。看板心跳订阅实时采集池，全市场和实时任务共用 `intraday.db`。本地日 K 可从通达信导入或由 BaoStock 同步。
- [后端](source/backend/README.md)使用 uv 管理。入口在 `source/backend/stockfarm/main.py`。HTTP 接口在 `api/`，数据源适配在 `providers/`，业务规则在 `services/`，后台执行在 `workers/`，数据库访问在 `storage/`。
- [前端](source/frontend/README.md)使用 Vue 3、TypeScript 和 Vite。路由和侧栏在 `source/frontend/src/App.vue`，页面在 `views/`，图表与进度组件在 `components/`，请求和数据转换在 `api/`。
- 改动数据结构、调度或事务前，先核对[架构设计](docs/architecture.md)与相关测试。

## 数据与任务

- 正常开发用单个 Uvicorn worker。下载 Worker 属于后台任务，与 API worker 分开配置。
- 测试使用临时数据库和离线样本。手动验证时可设置 `STOCKFARM_DATA_DIR` 指向独立目录，并设置 `STOCKFARM_METADATA_AUTO=0` 关闭自动同步。重启服务前检查进程管理中的活动任务，避免打断用户下载。
- 运行数据位于根目录 `data/`。不要将数据库、真实行情样本、密钥、个人信息或本机工具路径提交到仓库。
- SQLite 中交易日按上海时区存为 `YYYYMMDD`，时间戳为 Unix 毫秒。价格按元放大 10,000 倍，成交额用分，成交量用股，换手率用小数。图表 API 返回元和股，前端避免重复换算。
- 保持回补幂等。停牌只记状态，单股同步不能把全市场标记为完成。取消任务保留已提交批次。修改提交边界时覆盖回滚、重启续传和重复运行测试。
- 升级数据库时追加版本化迁移，保留已发布的 SQL，并同步更新版本与预期表集合。

## 验证

从仓库根目录按改动范围运行。前端首次安装使用 `npm ci --prefix source/frontend`。

本地验证和常规 CI 默认只用 Python 3.12，不重复运行 Python 3.11 环境。涉及 Python 兼容性声明或依赖兼容性时，再按需验证其他版本。

CI 仅在推送 `v*` 标签时运行，在同一个工作流中完成检查和打包。分支推送、PR 和 Release 发布事件均不触发 CI。

```sh
uv run --locked --directory source/backend pytest -q
uv run --locked --directory source/backend ruff check stockfarm tests
uv run --locked --directory source/backend ruff format --check stockfarm tests
npm run build --prefix source/frontend
git diff --check
```

界面改动还要验证相关浏览器交互、空数据和窄屏布局。只改文档时核对链接、命令和实际行为。报告实际执行的验证及未验证事项。

## 提交

遵循[贡献指南](CONTRIBUTING.md)。每完成一个可独立审查的小改动就提交，标题采用简短的英文 Conventional Commits，例如 `fix(backfill): preserve committed rows on cancellation`。只暂存本次相关文件，按需同步测试、文档和锁文件。未经用户要求不推送。
