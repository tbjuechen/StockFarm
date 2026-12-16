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
| `#/factors` | [因子库](src/views/Factors.vue) | 校验、试算和注册公式，查看版本、任务和已发布的全市场截面或单股序列 |
| `#/processes` | [进程管理](src/views/Processes.vue) | 每秒刷新任务和性能摘要，支持筛选、展开明细、日志与取消。通过[离线导入](src/components/OfflineImport.vue)上传 SFK 文件初始化空库或确认全量覆盖 |
| `#/daily` | [回补弹窗](src/components/DailyBackfill.vue) | 打开进程管理中的日 K 回补表单，预览区间后手动提交 |
| `#/stock/600006.SH` | [个股看板](src/views/Stock.vue) | 搜索、读取行情、发起单股同步。省略代码时默认显示上证指数（`000001.SH`） |
| `#/instruments` | [证券列表](src/views/Instruments.vue) | 分页、包含退市股票、点击代码进入个股看板 |
| `#/calendar` | [交易日历](src/views/TradingCalendar.vue) | 按交易所查看开休市、相邻交易日和可隐藏的日 K 覆盖 |
| `#/trading-status`、`#/industries`、`#/sources` | [元数据查询](src/views/MetadataCatalog.vue) | 查看交易状态、行业、[六个来源的检测结果](src/components/SourceHealth.vue)与同步版本 |
| `#/watchlists` | [自选股](src/views/Watchlists.vue) | 更新中证指数成分，查看最新报价或历史日 K |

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

因子详情中的依赖拓扑使用 MIT 许可的 `@xyflow/vue`，支持节点拖拽、缩放、适应画布和放大查看。图中展示当前公式的算子、常量、行情字段和直接依赖因子，点击依赖因子可以切换到对应版本的拓扑。因子状态以绿、黄、红分别表示正常、未补到最新和不可用。

被引用数量和列表位于各自详情区域，按引用方的标识去重，包含历史版本中的引用。行情字段详情和系统算子详情支持点击引用项跳转。自定义算子的历史公式只保存展开结果，尚不能恢复独立调用关系，详情中会明确提示。版本选择菜单支持方向键、Enter 和 Escape。

## 宽基指数同步

进程管理的“同步宽基指数”会确认后增量更新七只内置宽基，首次下载其历史日 K。任务与其他 BaoStock 下载共用调度槽，进度、日志和取消沿用任务列表。空数据时先同步证券资料和交易日历。指定指数或全量重拉可调用 POST /api/daily/sync-benchmarks，传入 symbols 和 mode。
