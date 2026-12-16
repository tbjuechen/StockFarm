# 个股因子诊断分支（feat/factor-portfolio）评审整改与优化清单

本文档记录 `feat/factor-portfolio` 分支代码评审后的已落地修复、数据源拓展 TODO 以及待排期的后续优化项。

## 本轮已处理

- **移除 20 日和 60 日持有期**：近 1260 个交易日（60% 训练 / 40% 留出）按持有期非重叠取样时，20 日与 60 日留出观测上限分别为 25 次和 8 次，永远无法达到 40 次评级门槛。已统一收窄为 `1、5、10` 日三种持有期（`backtest.py`、`StockFactors.vue`、测试及文档同步更新）。
- **修复市值 TOP 池过滤与自动推荐门槛**：`diagnosis.py` 中 `top500 / top1000 / top2000` 改为先限定 `exchange IN ('SH', 'SZ')`，再按 `identity()` 规范化并过滤有效 `security_slots` 后取满 `n` 只，避免混入北交所或未入槽证券导致整池被清空；`recommended_pool()` 对内置指数放宽至 95% 匹配率（容忍官方成分偶发微调缺口），市值池仍要求满额匹配。
- **修复诊断补充长时间阻塞并发读取**：将 `FactorWorker.readers` 由独占 `asyncio.Lock` 改为写者优先的读写门控 `ReaderGate`（`workers/factors/scheduler.py`），`GET /{key}/values`、`POST /preview` 与 `POST /diagnosis/stock/{symbol}` 共享读锁互不阻塞，`gc` / `reconcile` / `delete` 及启动清理使用 `exclusive()` 写锁；线程池读取通过 `run_read()` 保证在工作线程真正退出后才归还读许可，避免客户端断开取消导致与 GC 并发冲突；新增 `diagnosis_lock` 串行化并发补充请求。

## 数据源与因子引擎 TODO

- **当前定位**：Qlib 仅用于本地历史初始化，日常增量更新统一走在线接口（目前仅接入 BaoStock，后续可能拓展更多在线行情数据源）。
- **多在线源拓展与 Qlib 增量失效（TODO）**：
  - 若后续接入新的在线数据源，或放开在 `STOCKFARM_FACTOR_SOURCE=qlib` 模式下对 `days[0]` 之后执行 Qlib 复权因子增量更新，需同步修改 `source/backend/stockfarm/services/factors/engine.py`：
    1. 在 Qlib 模式下将依赖 `adj_*` 复权价的因子纳入 `uses_qlib` 判定（目前 `full["qlib"]` 仅检测 `QLIB_FIELDS`，不含 `adj_open / adj_high / adj_low / adj_close`）。
    2. 在 `affected()` 中使 `adjusted and kind == "qlib"`（Qlib 模式）向后全量失效（`right = len(days)`），防止次新股最早 `factor > 0` 锚点变更后残留脏瓦片。
  - 核查 `source/backend/stockfarm/services/factors/market.py` 中 Qlib 模式的 `AND instrument_id IN (?, ...)` 拼接：全市场 5500+ 参数依赖 SQLite 高版本 `SQLITE_MAX_VARIABLE_NUMBER=32766`，在受限构建（上限 999）下会触发异常；同时评估 `Market.__init__` 中设置 `PRAGMA main.mmap_size=4294967296` 的连接级副作用。

## 后续优化清单

### 优先级：中（建议合入前或紧随合入后处理）

1. **衍生因子增量更新轮询兼容 `blocked` 状态**
   - 位置：`source/frontend/src/components/StockFactors.vue`（`fillSources`）
   - 现状：轮询遇到 `state === "blocked"` 直接抛错中止；而存在上游依赖的衍生因子（如 `RANK(momentum_20)`）在等待上游完成时会短暂处于 `blocked`。
   - 建议：改为先批量提交所有 `pending` 任务交由调度器按 DAG 执行，轮询时仅当 `blocked` 且后端错误信息标明上游失败/取消时中止。

2. **修复 4 星质量评级多渲染 1 颗灰星**
   - 位置：`source/frontend/src/components/StockFactors.vue`
   - 现状：`score` 范围为 `0..3`（满分 4 星），灰星写成 `"★".repeat(4 - r.test.score)` 导致总星数为 5 颗，满分「较好」始终显示 `★★★★☆`。
   - 建议：改为 `"★".repeat(3 - r.test.score)`。

3. **清理冗余迁移 `016/financial.sql`**
   - 位置：`source/backend/stockfarm/storage/migrations/016/financial.sql`
   - 现状：重复创建了 `014/financial.sql` 已有的 `financial_by_period` 索引（系合并 `v0.2.3` 时为兼容分支旧开发库保留）。
   - 建议：合入 `main` 前置空或清理，并统一 `015 / 016 / 017` 迁移风格。

4. **修复前端分页与状态提示边界**
   - 位置：`source/frontend/src/components/StockFactors.vue`、`source/backend/stockfarm/services/factors/diagnosis.py`
   - 待改项：
     - 上一页 / 下一页按钮补充 `:disabled="busy || ..."`，防止 `busy` 时点击修改 `page` 被 `load()` 忽略导致页码与表格错位。
     - `report.total` 与实际已缓存条数 `len(rows)` 对齐（或分别返回），避免部分因子缺失时翻页出现无提示空白。
     - 仅补齐相关性（`missing == 0` 且 `pair_gap > 0`）时，后端返回区分字段或前端提示“已补齐因子相关性”，避免显示“本次未重算因子”。
     - 存在缺失项、尚未计算 `composite()` 时，避免观察条显示“本页暂无满足方向和稳定性条件的信号”。
     - 协调「常用公式」下拉框（`source/frontend/src/api/diagnosis.ts`）与后端排除项 `levels`（`MA5`、`MA20`），避免注册后在诊断区静默消失。

5. **GET 阶段 `missing_pairs` 校验缓存归属**
   - 位置：`source/backend/stockfarm/services/factors/portfolio.py`（`load_pairs`）
   - 现状：`load_pairs` 未校验 `diagnosis_results` 的 `members_hash`、`price_id` 与 `release_id`。成员或发布变更后，GET 可能把旧相关性计入已有项而显示 `missing_pairs = 0`（POST 时会被级联删除重算，不致写入脏数据）。
   - 建议：查询 `factor_correlations` 时联表校验两端因子均匹配当前的 `members_hash`、`price_id` 和 `release_id`。

### 优先级：低（体验与架构演进）

6. **减少 `recommended_pool` 重复查库**
   - 位置：`source/backend/stockfarm/services/factors/diagnosis.py`
   - 建议：`recommended_pool()` 与 `universe()` 复用同一 `user.db` 连接，避免 `pool=auto` 在翻页和切换持有期时反复打开 `user.db`（最多 9 次）并多次执行全市场市值排序。

7. **诊断补充任务化**
   - 位置：`source/backend/stockfarm/api/factors.py`、`source/frontend/src/api/factors.ts`、`source/frontend/src/components/StockFactors.vue`
   - 建议：将耗时数分钟的 `POST /diagnosis/stock/{symbol}` 迁入后台任务体系，展示逐因子补充进度并支持取消，移除前端 10 分钟 HTTP 长连接超时。

8. **Sparkline 边界与文档同步**
   - `StockFactors.vue` 近期走势图在仅 1 个有效点或孤立点时 `<path>` 不可见，且 `i * 3` 固定按 60 日宽度排布，可按实际点数自适应横轴并绘制圆点标记。
   - 对齐 `docs/requirements.md` D2 描述：综合评价权重已调整为“质量星数 × 本组同向比例”，信号强度用于相关性筛选排序。
   - 合入 `main` 时重点核对 `source/backend/stockfarm/services/factors/market.py` 与主线新增改动的合并冲突。
