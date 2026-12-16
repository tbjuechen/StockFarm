# 前端回归

在仓库根目录运行 `npm test --prefix source/frontend`。测试使用 Node 内置测试器和 Vite 的 SSR 模块加载器，覆盖金额格式、周期 K 线、复权基准、UUID 降级、HTTP 错误、分时空态、下载剩余时间及财报收入回退。无需真实行情或后端服务。

浏览器手动回归时启动 Vite 并打开 `/tests/intraday.html`。验证空态、显示行情、清空行情和 390px 窄屏。该页面只使用合成样本，不进入构建入口。
