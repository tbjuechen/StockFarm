# Python 回测策略

Python 策略在独立子进程中运行，当前策略接口为 `on_bar(ctx)` 与
`on_rebalance(ctx)`。策略只能使用编辑器展示的标准库及 `numpy`，禁止文件写入、
数据库、网络和子进程调用，并受策略配置中的执行超时限制。编辑器 API、类型桩位于
`source/backend/stockfarm/services/backtest/strategy_sdk.pyi`。

## 数据需求

可将常量字典写在策略文件顶层。静态可识别的因子、基准、行情字段和市值/行业中性化
依赖会自动发现。动态因子名应列入 `factors`，动态基准名应列入 `benchmarks`，
动态行情字段应列入 `price_fields`。

```python
STRATEGY_REQUIREMENTS = {
    "factors": ["momentum_20"],
    "benchmarks": ["000300.SH"],
    # 回测开始日前保留的交易日数，也限制运行时可请求的窗口。
    "history_days": 252,
    "price_fields": ["volume"],
    "market_cap": False,
    "neutralize_size": False,
    "industries": [],
}


def on_rebalance(ctx):
    momentum = ctx.factor("momentum_20")
    return ctx.select_top(momentum, 20)
```

未声明 `history_days` 时保留完整可用历史，以兼容旧策略。声明后只加载回测开始日
之前所需的窗口和回测区间。若代码请求超过声明范围，运行会明确报错。历史数据本身
不足时仍可能返回较短序列，策略应检查其长度和日期，不能把不足预热当作有效信号。

静态可见的 `ctx.factor(..., neutralize="size" / "industry" / "industry_size")`、
`ctx.market_cap()` 和 `ctx.industry()` 会补充相应面板。因子预处理不启用这些功能时，
市值与行业面板无需加载。`ctx.factor_history`、`ctx.price` 和 `ctx.benchmark` 的
历史窗口受 `history_days` 限制。

## 策略工作流

回测页提供静态依赖验证、因子和基准补全、运行环境信息、可折叠的 API 提示以及短区间
回测设置。验证不会保存草稿。开始回测时会再次解析依赖并固定已发布因子版本，源码、
参数、数据需求和因子版本随运行快照保存。数据准备还会检查日 K、交易日范围和基准覆盖。

运行失败时页面显示精简原因，完整 traceback 保留在“完整技术日志”折叠区。策略错误
行号取决于 traceback 是否包含用户策略帧。取消和超时仍由现有 worker 隔离机制处理。

当前限制包括多文件策略、外部编辑器项目同步和任意依赖安装尚未支持。动态因子和基准
应显式声明，编辑器静态检查不执行完整策略，也不会替代实际数据覆盖验证。
