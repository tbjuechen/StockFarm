"""Normalize supplier records before opening a database write transaction."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import NamedTuple

from stockfarm.services.market.rules import infer_board

from .selection import ALL, Dataset

A_SHARE = re.compile(r"(?:sh\.6|sz\.[03])\d{5}")


def day_number(value: str) -> int:
    day = date.fromisoformat(value)
    return day.year * 10000 + day.month * 100 + day.day


def flag(value: str) -> int:
    if value not in ("0", "1"):
        raise ValueError(f"Unexpected BaoStock flag: {value!r}")
    return int(value)


class CalendarDay(NamedTuple):
    exchange: str
    trade_date: int
    is_open: int
    prev_trade_date: int | None
    next_trade_date: int | None


class Instrument(NamedTuple):
    symbol: str
    code: str
    exchange: str
    name: str
    industry: str | None
    list_date: int
    delist_date: int | None
    status: str
    board: str | None = None


def calendar_rows(calendar: Sequence[tuple[str, str]]) -> Iterator[CalendarDay]:
    days = []
    previous = None
    for raw, value in calendar:
        day = date.fromisoformat(raw)
        if previous and day != previous + timedelta(days=1):
            raise ValueError(f"Discontinuous trading calendar at {raw}")
        previous = day
        days.append((day_number(raw), flag(value)))
    following = None
    successors = {}
    for day, opened in reversed(days):
        successors[day] = following
        if opened:
            following = day
    prior = None
    for day, opened in days:
        for exchange in ("SH", "SZ"):
            yield CalendarDay(exchange, day, opened, prior, successors[day])
        if opened:
            prior = day


@dataclass(slots=True)
class Snapshot:
    calendar: list[CalendarDay]
    instruments: dict[str, Instrument]
    trading: dict[str, int]
    effective_date: int

    def counts(self) -> dict[str, int]:
        return {
            "instruments": len(self.instruments),
            "instrument_status": len(self.trading),
            "trading_calendar": len(self.calendar),
            "industries": sum(bool(row.industry) for row in self.instruments.values()),
        }


def normalize(
    calendar: Sequence[tuple[str, str]],
    basics: Sequence[tuple[str, str, str, str, str, str]],
    day: str,
    stocks: Sequence[tuple[str, str]],
    industries: Sequence[tuple[str, str]],
    selected: Sequence[Dataset] = ALL,
) -> Snapshot:
    if "instrument_status" in selected and (day, "1") not in calendar:
        raise ValueError("Trading status date is not an open day")
    sectors = dict(industries)
    instruments = {}
    for key, name, ipo, out, kind, status in basics:
        if kind != "1" or not A_SHARE.fullmatch(key):
            continue
        if key in instruments or not name or not ipo:
            raise ValueError(f"Invalid or duplicate security: {key}")
        exchange, code = key.upper().split(".")
        instruments[key] = Instrument(
            f"{code}.{exchange}",
            code,
            exchange,
            name,
            sectors.get(key) or None,
            day_number(ipo),
            day_number(out) if out else None,
            "LISTED" if flag(status) else "DELISTED",
            infer_board(exchange, code),
        )
    trading = {}
    for key, value in stocks:
        if key in instruments:
            if key in trading:
                raise ValueError(f"Duplicate trading status: {key}")
            trading[key] = flag(value)
    listed = {k for k, v in instruments.items() if v.status == "LISTED"}
    if "instruments" in selected and not listed:
        raise ValueError("Empty instrument list")
    if "instrument_status" in selected:
        if (
            not listed
            or not trading
            or len(listed & trading.keys()) < 0.95 * len(listed)
        ):
            raise ValueError("Insufficient trading status coverage")
        if any(
            not any(k.startswith(prefix) for k in trading) for prefix in ("sh.", "sz.")
        ):
            raise ValueError("Missing exchange")
    result = Snapshot(
        list(calendar_rows(calendar)) if "trading_calendar" in selected else [],
        instruments,
        trading,
        day_number(day),
    )
    if "industries" in selected and not result.counts()["industries"]:
        raise ValueError("Empty industry data")
    return result
