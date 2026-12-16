# 个股因子诊断分支（feat/factor-portfolio）评审整改与后续 TODO

本文档记录 `feat/factor-portfolio` 分支代码评审后的已落地整改，以及留待后续架构演进或数据源拓展的 TODO 项。

## 本轮已处理

- **移除 20 日和 60 日持有期**：近 1260 个交易日（60% 训练 / 40% 留出）按持有期非重叠取样时，20 日与 60 日留出观测上限分别为 25 次和 8 次，永远无法达到 40 次评级门槛。已统一收窄为 `1、5、10` 日三种持有期（`backtest.py`、`StockFactors.vue`、测试及文档同步更新）。
- **修复市值 TOP 池过滤与自动推荐门槛**：`diagnosis.py` 中 `top500 / top1000 / top2000` 改为先限定 `exchange IN ('SH', 'SZ')`，再按 `identity()` 规范化并过滤有效 `security_slots` 后取满 `n` 只，避免混入北交所或未入槽证券导致整池被清空；`recommended_pool()` 对内置指数放宽至 95% 匹配率（容忍官方成分偶发微调缺口），市值池仍要求满额匹配；同时复用同一 `user.db` 连接，消除 `pool=auto` 下反复建连查库。
- **修复诊断补充长时间阻塞并发读取**：将 `FactorWorker.readers` 由独占 `asyncio.Lock` 改为写者优先的读写门控 `ReaderGate`（`workers/factors/scheduler.py`），`GET /{key}/values`、`POST /preview` 与 `POST /diagnosis/stock/{symbol}` 共享读锁互不阻塞，`gc` / `reconcile` / `delete` 与启动清理使用 `exclusive()` 写锁；线程池读取通过 `run_read()` 保证在工作线程真正退出后才归还读许可，避免客户端断开取消导致与 GC 并发冲突；新增 `diagnosis_lock` 串行化并发补充请求。
- **校验相关性缓存归属与清理冗余迁移**：`portfolio.py` 的 `load_pairs()` 联表校验两端因子的 `members_hash`、`price_id` 与 `release_id`，使 GET 阶段 `missing_pairs` 在缓存失效时准确反映待补对数，并新增 `cached` 与 `filled_pairs` 返回字段；清空与 `014/financial.sql` 重复的 `016/financial.sql`。
- **修复前端诊断交互与展示细节**：
  - `StockFactors.vue` `fillSources()` 改为批量提交全部 `pending` 任务交由调度器按 DAG 执行，轮询容忍衍生因子正常的 `blocked` 等待态，仅在上游失败/取消或任务失败/取消时中止。
  - 修复 4 星评级灰星数量（`"★".repeat(3 - r.test.score)`），满分「较好」正确显示 `★★★★`。
  - 分页按钮在 `busy` 时禁用，并按 `cached` 数量限制翻页上限，避免部分缺失时翻到空白页或状态错位。
  - 区分仅补齐相关性时的提示文案；未补齐、无 `summary` 时隐藏观察条；在 `Factors.vue` 常用公式下拉项中为 `MA5 / MA20` 标注“仅研究，不参与诊断”。
  - 走势图 Sparkline 按实际点数自适应横轴宽度，并为孤立单点绘制圆点。
- **同步需求文档口径**：更新 `docs/requirements.md` D2 描述，与实际加权公式及相关性筛选排序保持一致。

## 数据源与架构 TODO

1. **多在线数据源拓展与 Qlib 增量失效（TODO）**
   - 当前定位：Qlib 仅用于本地历史初始化，日常增量更新统一走在线接口（目前仅接入 BaoStock，后续可能拓展更多在线行情数据源）。
   - 若未来拓展新的在线数据源，或放开在 `STOCKFARM_FACTOR_SOURCE=qlib` 模式下对 `days[0]` 之后执行 Qlib 复权因子增量更新，需同步修改 `source/backend/stockfarm/services/factors/engine.py`：
     - 在 Qlib 模式下将依赖 `adj_*` 复权价的因子纳入 `uses_qlib` 判定（目前 `full["qlib"]` 仅检测 `QLIB_FIELDS`，不含 `adj_open / adj_high / adj_low / adj_close`）。
     - 在 `affected()` 中使 `adjusted and kind == "qlib"`（Qlib 模式）向后全量失效（`right = len(days)`），防止次新股最早 `factor > 0` 锚点变更后残留脏瓦片。
   - 关注 `source/backend/stockfarm/services/factors/market.py` 中 Qlib 模式的 `AND instrument_id IN (?, ...)` 拼接在受限 SQLite 构建（`SQLITE_MAX_VARIABLE_NUMBER=999`）下的变量上限，以及 `Market.__init__` 设置 `PRAGMA main.mmap_size=4294967296` 的连接级副作用。

2. **长耗时诊断补充任务化（TODO）**
   - 位置：`source/backend/stockfarm/api/factors.py`、`source/frontend/src/api/factors.ts`、`source/frontend/src/components/StockFactors.vue`
   - 方向：将耗时数分钟的全池 `POST /diagnosis/stock/{symbol}` 迁入后台任务体系，提供逐因子进度回报和取消能力，移除前端 10 分钟 HTTP 长超时。

3. **合入 `main` 提醒**
   - 主线 `main` 近期同步修改了 `source/backend/stockfarm/services/factors/market.py`，合入时需重点核对合并冲突并回归 `test_factor_market.py` 与 `test_stock_diagnosis.py`。
