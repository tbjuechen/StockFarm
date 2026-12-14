from pydantic import BaseModel, Field


class Schedule(BaseModel, extra="forbid", strict=True):
    daily: bool = True
    daily_time: str = Field("18:30", pattern=r"^(1[89]|2[0-3]):[0-5][0-9]$")
    financial: bool = True
    financial_time: str = Field("21:00", pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
