"""Stable API names in download order."""

from collections.abc import Sequence
from enum import IntEnum
from typing import Literal

Dataset = Literal["trading_calendar", "instruments", "instrument_status", "industries"]
LABELS: dict[Dataset, str] = {
    "trading_calendar": "交易日历",
    "instruments": "证券资料",
    "instrument_status": "交易状态",
    "industries": "行业分类",
}
ALL = tuple(LABELS)


class MetadataStep(IntEnum):
    LOGIN = 0
    CALENDAR = 1
    INSTRUMENTS = 2
    STATUS = 3
    INDUSTRIES = 4
    VALIDATE = 5
    WRITE = 6
    COMMIT = 7


DATA_STEPS = {
    "trading_calendar": MetadataStep.CALENDAR,
    "instruments": MetadataStep.INSTRUMENTS,
    "instrument_status": MetadataStep.STATUS,
    "industries": MetadataStep.INDUSTRIES,
}


def selected_steps(datasets: Sequence[Dataset]) -> list[MetadataStep]:
    return [
        MetadataStep.LOGIN,
        *(DATA_STEPS[key] for key in datasets),
        MetadataStep.VALIDATE,
        MetadataStep.WRITE,
        MetadataStep.COMMIT,
    ]


def stages(datasets: Sequence[Dataset]) -> list[str]:
    return ["登录", *(LABELS[key] for key in datasets), "校验", "写入", "提交"]
