# StockFarm 前端

使用 Vue 3、TypeScript 和 Vite。以下命令在 `source/frontend/` 执行。先按[后端指南](../backend/README.md)启动本机 8000 端口的 API。

```sh
npm ci
npm run dev
```

[开发代理](vite.config.ts)将 `/api` 请求转发至 `http://127.0.0.1:8000`。部署构建产物时需由 Web 服务提供同源 API 路由。

## 页面与数据来源

| 路由 | 入口 | 行为 |
| --- | --- | --- |
| `#/factors` | [因子库](src/views/Factors.vue) | 公式语法高亮与实时诊断、试算与注册、依赖拓扑图、算子管理与单股历史调试、JSON 因子库导入导出、常驻 Worker 负载与性能基准压测，以及已发布全市场截面或单股序列查询 |
| `#/processes` | [进程管理](src/views/Processes.vue) | 顶部通过[数据就绪总览](src/components/DataReadiness.vue)组织「1. 补元数据 / 2. 补日 K（含 7 只宽基与 `.sfk` 离线包首推）/ 3. 可选扩展数据（[OptionalDataModal](src/components/OptionalDataModal.vue)）」三步建库流程，下方每秒刷新任务、实时采集与性能摘要 |
| `#/extensions` | [管理扩展数据](src/components/OptionalDataModal.vue) | 管理指数成分、行业、估值和财务 |
| `#/daily` | [补日 K 弹窗](src/components/DailyBackfill.vue) | 打开进程管理中的补日 K 弹窗（首推 `.sfk` 离线导入，支持 BaoStock 在线回补与折叠的通达信纯量价预览） |
| `#/stock/600006.SH` | [个股看板](src/views/Stock.vue) | 搜索、读取行情、发起单股同步。省略代码时默认显示上证指数（`000001.SH`） |
| `#/instruments` | [证券列表](src/views/Instruments.vue) | 分页、包含退市股票、点击代码进入个股看板 |
| `#/calendar` | [交易日历](src/views/TradingCalendar.vue) | 按交易所查看开休市、相邻交易日和可隐藏的日 K 覆盖 |
| `#/trading-status`、`#/industries`、`#/sources` | [元数据查询](src/views/MetadataCatalog.vue) | 查看交易状态、行业、[六个来源的检测结果](src/components/SourceHealth.vue)与同步版本 |
| `#/watchlists` | [自选股](src/views/Watchlists.vue) | 跳转到扩展面板更新中证指数成分，查看最新报价或历史日 K |

[StockChart.vue](src/components/StockChart.vue) 封装 KLineChart。图表读取后端已确认的日线，[周期聚合](src/api/stocks.ts)按上海交易日计算。图表展示红涨绿跌的蜡烛和成交量，MA5、MA10、MA20、MA60 按可用数据长度显示。个股可在日 K 和因子覆盖从上市日至本地最后一根日线的全部交易日后切换复权方式。四项估值来自本地日 K，单独标明日期。缺失的估值、市值等字段显示为 `—`。

[分时图](src/components/Intraday.vue)通过[看板心跳](src/api/intraday.ts)获取最新报价和分钟序列。页面可见时每秒向后端发送心跳，隐藏或离开时停止。有本地日线时默认显示日 K，在市标的没有日线时默认显示分时。

## 验证

```sh
npm test
npm run build
```

测试覆盖行情转换、请求及组件空态，使用合成样本。浏览器分时回归入口见[测试说明](tests/README.md)。构建会先运行 `vue-tsc --noEmit`。修改页面后，按影响范围在浏览器中验证以下场景。

- 有数据、无数据和接口失败时，切换股票不会残留上一只股票的价格或图表。
- 切换周期、十字光标、缩放、复位、折叠侧栏与调整窗口后，价格和成交量仍按同一时间轴对齐。
- 任务列表刷新时展开行与日志保持可用。窄屏下表格可以在自身区域横向滚动。
- 验证下载和取消请使用独立数据目录。单击“同步该股”或提交回补表单会实际写库。

## 因子依赖与引用

因子详情中的依赖拓扑使用 MIT 许可的 `@xyflow/vue`（[TopologyGraph.vue](src/components/TopologyGraph.vue)），支持节点拖拽、缩放、适应画布、放大全屏以及跨列跳线与平行边避让布局（自动对齐端口中心并减少连线交叉）。图中展示当前公式的算子、常量、行情字段和直接依赖因子，点击依赖因子可以切换到对应版本的拓扑。因子状态以绿、黄、红分别表示正常、未补到最新和不可用。

被引用数量和列表位于各自详情区域，按引用方的标识去重，包含历史版本中的引用。行情字段详情和系统算子详情支持点击引用项跳转。自定义算子的历史公式只保存展开结果，尚不能恢复独立调用关系，详情中会明确提示。算子详情在被引用列表上方提供「单股历史调试 & 吞吐测算」，可直接对未保存源码草稿或系统算子在单股历史上试算并查看毫秒耗时与吞吐。版本及表单下拉统一使用自定义 [OptionPicker.vue](src/components/OptionPicker.vue)，支持方向键、Enter 和 Escape。

## 性能基准与 Worker 监控

因子研究页顶部的「性能基准」弹窗展示各常驻 Worker 槽位的 PID、CPU、内存、线程数与当前分片进度，提供常驻池大小切换以及轻/中/重三种复杂度模板的临时压测（支持 1–100 因子副本、区间选择、含落盘与禁用缓存直读对比），并在会话内保留历史压测对比记录。

## 宽基指数与可选扩展数据

BaoStock 市场级日 K 回补与每日增量会自动补齐并增量刷新全部七只内置宽基，无需在进程管理页单独点击同步；指定指数或全量重拉仍可调用 `POST /api/daily/sync-benchmarks`。历史指数成分（Qlib 轻量包与 5 只中证一键刷新）、行业分类（东方财富快照与 PIT CSV 导入）、Qlib 估值和财务 F10 统一收口在「管理扩展数据」弹窗中按需操作。

## 因子库交换

因子研究页面支持 JSON 文件预览、导入、导出和显式初始化默认库。默认库包含 10 个因子和 10 个衍生字段，来源标签可配置。系统算子保持只读，自定义算子可携带受限函数定义。格式、冲突处理和接口见[因子库 JSON](../../docs/factor-library.md)。

浏览器回归使用独立数据目录，依次验证空库初始化、重复初始化、错误文件提示、自定义算子与因子一并导入、来源名称更新和导出文件再次导入。窄屏验证使用 375 像素宽度，确认导入弹窗完整可操作且页面无横向溢出。公式编辑器还需验证字段联想、算子与数字颜色以及无效公式的行内红色波浪线。
