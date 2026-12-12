"""Stable API names in download order."""

from typing import Literal

Dataset = Literal["trading_calendar", "instruments", "instrument_status", "industries"]
LABELS = {
    "trading_calendar": "交易日历",
    "instruments": "证券资料",
    "instrument_status": "交易状态",
    "industries": "行业分类",
}
ALL = tuple(LABELS)


def stages(datasets):
    return ["登录", *(LABELS[key] for key in datasets), "校验", "写入", "提交"]
