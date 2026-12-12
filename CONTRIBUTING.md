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
