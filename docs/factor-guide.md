# 因子研究使用指南 · v0.2.1

打开[因子研究](http://localhost:5173/#/factors)。行情未就绪时可以编辑、校验公式和保存算子。试算和正式计算需要交易日历、证券资料以及连续的 BaoStock 日 K。缺少交易日时，按页面提示到[日 K 回补](http://localhost:5173/#/daily)补齐。

## 从成交均价到截面排名

1. 在「衍生字段」库搜索 `field_vwap`。如果已经发布，直接进入下一步。否则点击「新建衍生字段」，选「成交均价」模板，确认公式为 `amount / volume`，试算后点「注册并计算」。等它发布后再引用。10 个模板可按需注册。
2. 点击「新建因子」，标识填 `vwap_rank`，公式填 `RANK(close / field_vwap - 1)`。先试算一天的全市场截面。数值越接近 1，表示收盘价相对当日成交均价的涨幅在当天有效股票中排名越高。
3. 注册后，在[进程管理](http://localhost:5173/#/processes)查看已校验月份和进度。百分比按月份计，最终以发布状态为准。还可以选择单股查看历史序列。
4. 改动成交均价规则时，点「编辑新版」。已有下游版本继续使用原来的字段版本。需要采用新规则时，更新下游引用并重新计算。

## 添加 Python 算子

打开「算子管理」，输入中文说明或代码搜索。系统源码只读，可点「复制为自定义算子」生成调用模板。也可以点「＋ 自定义算子」，说明填「有符号对数」，粘贴以下函数。

```python
def signed_log(x):
    magnitude = np.log1p(np.abs(x))
    return np.sign(x) * magnitude
```

保存后，在公式编辑器试算 `SIGNED_LOG(RET(adj_close, 20))`。例如输入为 −0.1，输出约为 −0.09531。这个变换保留正负号，压缩较大的绝对值。

- 输入 `np.` 查看函数和参数，按 Ctrl + Space 手动补全。代码编辑器提示语法错误，保存时后端还会检查函数和参数是否受支持。
- 支持一至两个序列参数，末尾可加整数窗口 `n`。函数体可写局部变量、四则运算和系统算子，最后用一条 `return` 返回。无需导入 NumPy。不能导入模块、写循环或在函数体内调用其他自定义算子。
- 注册因子时会保存展开后的公式。修改算子不会改变历史版本。要应用新实现，请编辑因子新版，重新插入算子并试算。
- 备份自定义定义时保留数据目录下的 `operators.json`。衍生字段和因子版本保存在 `factors.db`，计算结果在 `factors/`。

## 字段速查

| 分组 | 公式标识 |
|---|---|
| 行情 | `open`、`high`、`low`、`close`、`prev_close`、`pct_chg`、`is_st` |
| 后复权 | `adj_open`、`adj_high`、`adj_low`、`adj_close` |
| 量能 | `volume`、`amount`、`turnover_rate`、`turnover_rate_f`、`volume_ratio` |
| 估值与分红 | `pe`、`pe_ttm`、`pb`、`ps`、`ps_ttm`、`pcf_ncf_ttm`、`dv_ratio`、`dv_ttm` |
| 股本与市值 | `total_share`、`float_share`、`free_share`、`total_mv`、`circ_mv` |

价格、金额和市值用元，成交量和股本用股。涨跌幅、股息率和换手率用小数，5% 写成 `0.05`。日 K 就绪后市值仍为空时，检查同股同日的 Qlib 指标覆盖。字段缺失不会自动填零。

## 如何选择计算范围

| 目的 | 示例 | 计算范围 |
|---|---|---|
| 限制极端值 | `np.clip(pct_chg, -0.1, 0.1)` | 每只股票每天独立计算 |
| 计算移动均值 | `MA(close, 20)` | 同一股票最近 20 个交易日 |
| 比较历史位置 | `TS_RANK(volume, 20)` | 当日成交量在自身窗口内的排名 |
| 比较不同股票 | `RANK(volume)` | 同一天的有效股票 |

窗口可取 1 至 1250。试算最多回看 500 个交易日，单股最多返回 60 日，截面每次选一天。历史不足时会提示窗口不足，除零或对负数取对数会产生算术异常。

## NumPy 函数速查

以下 33 个函数可直接用于公式和自定义算子。调用时带上 `np.`，只传位置参数。

- 单参数 `np.abs`、`np.arctan`、`np.cbrt`、`np.ceil`、`np.cos`、`np.exp`、`np.expm1`、`np.floor`、`np.log`、`np.log10`、`np.log1p`、`np.log2`、`np.negative`、`np.reciprocal`、`np.rint`、`np.sign`、`np.sin`、`np.sqrt`、`np.square`、`np.tan`、`np.tanh`、`np.trunc`。
- 双参数 `np.add`、`np.arctan2`、`np.divide`、`np.hypot`、`np.logaddexp`、`np.maximum`、`np.minimum`、`np.multiply`、`np.power`、`np.subtract`。
- 三个参数 `np.clip`。

完整目录见[本地算子接口](http://localhost:5173/api/factors/catalog)。窗口口径和增量计算规则见[日频因子实现](factor-implementation.md)。
