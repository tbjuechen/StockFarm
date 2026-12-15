# 日频因子实现与验证

[设计稿](factor-engine.md)中的历史代码去重提前实施，存储原型改按自然月分块。

## 股票池

[证券沿革](../source/backend/stockfarm/services/factors/identity.py)只使用有公告证据的换码对，区间左闭右开。旧代码和新代码绑定同一逻辑证券。两者都在证券表中时，生效日前只读取旧代码，生效日及之后只读取新代码。仅有现代码时沿用供应商提供的回溯序列。不会根据股票简称或某天价格相同自行合并。行情库和下载检查点保持原始代码口径。

| 原代码 | 现代码 | 生效日与依据 |
| --- | --- | --- |
| 000022.SZ | 001872.SZ | [2018-12-26 招商港口公告](https://static.cninfo.com.cn/finalpage/2018-12-26/1205690369.PDF) |
| 000043.SZ | 001914.SZ | [2019-12-16 招商积余公告](https://static.cninfo.com.cn/finalpage/2019-12-06/1207141416.PDF) |
| 300114.SZ | 302132.SZ | [2025-02-17 中航成飞公告](https://disc.static.szse.cn/download/disc/disk03/finalpage/2025-02-15/cedb693a-f5ee-4463-9682-ea33d406b569.PDF) |
