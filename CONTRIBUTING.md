# 参与 StockFarm

先阅读[首期需求](docs/requirements.md)。涉及数据口径、持久化结构或 API 的变更，请同步更新[架构设计](docs/architecture.md)，在 PR 中注明对应需求编号和验证方式。

## 依赖管理

- 后端在 `source/backend` 下运行 `uv add <package>`，开发依赖使用 `uv add --dev <package>`。一并提交 `pyproject.toml` 和 `uv.lock`。
- 前端在 `source/frontend` 下运行 `npm install <package>`，开发依赖加 `-D`。一并提交 `package.json` 和 `package-lock.json`。
- 行情解析和回补测试使用合成样本。网络连通性验证与离线测试分开执行。

## Git 提交

每次提交只解决一个可独立审查的问题。尽量把实现、对应测试和必要的说明放在同一次提交中。

使用 Conventional Commits。标题采用英文祈使句，格式为 `type(scope): summary`。常用类型包括 `feat`、`fix`、`docs`、`test`、`refactor` 和 `chore`。复杂改动在空行后解释动机、约束或兼容性影响。

```text
fix(quotes): retain the last valid price on partial responses

Tencent may omit a symbol from a batch. Keep its previous timestamp
and mark the quote as stale so the dashboard can show the gap.
```

## 提交前验证

按改动范围执行以下检查，命令从仓库根目录运行。首次安装依赖见[快速开始](README.md#快速开始)。

本地验证和常规 CI 使用 Python 3.12。其他 Python 版本仅在需要核对兼容性时验证。

CI 仅在推送 `v*` 标签时运行，统一执行前后端检查和打包。分支推送、PR 和 Release 发布事件均不触发 CI，日常改动按范围完成本地验证。

```sh
uv run --locked --directory source/backend pytest -q
uv run --locked --directory source/backend ruff check stockfarm tests
uv run --locked --directory source/backend ruff format --check stockfarm tests
npm test --prefix source/frontend
npm run build --prefix source/frontend
git diff --check
```

前端构建包含类型检查。涉及图表、进程或布局的改动，请按[页面验证清单](source/frontend/README.md#验证)记录浏览器测试结果。使用编码助手时，仓库级协作约定见 [AGENTS.md](AGENTS.md)。
