from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class DailyBackfill(BaseModel, extra="forbid"):
    source: Literal["baostock", "tdx", "qlib"] = "baostock"
    start: date
    end: date
    mode: Literal["incremental", "full"] = "incremental"
    strategy: Literal["day", "stock"] = "day"
    workers: int = Field(default=1, ge=1, le=8, strict=True)


class FinancialBackfill(BaseModel, extra="forbid"):
    start: int = Field(default=1990, ge=1990)
    end: int = Field(ge=1990)
    full: bool = False
    qps: float = Field(default=2, ge=0.2, le=20, allow_inf_nan=False)
    workers: int = Field(default=3, ge=1, le=16, strict=True)
