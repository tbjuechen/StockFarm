"""Normalize supplier records before opening a database write transaction."""

import re
from dataclasses import dataclass
from datetime import date, timedelta

from .selection import ALL

A_SHARE = re.compile(r"(?:sh\.6|sz\.[03])\d{5}")


def day_number(value):
    return int(date.fromisoformat(value).strftime("%Y%m%d")) if value else None


def flag(value):
    if value not in ("0", "1"):
        raise ValueError(f"Unexpected BaoStock flag: {value!r}")
    return int(value)


def calendar_rows(calendar):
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
            yield exchange, day, opened, prior, successors[day]
        if opened:
            prior = day


@dataclass
class Snapshot:
    calendar: list[tuple]
    instruments: dict[str, tuple]
    trading: dict[str, int]
    effective_date: int

    def counts(self):
        return {
            "instruments": len(self.instruments),
            "instrument_status": len(self.trading),
            "trading_calendar": len(self.calendar),
            "industries": sum(bool(row[4]) for row in self.instruments.values()),
        }


def normalize(calendar, basics, day, stocks, industries, selected=ALL):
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
        instruments[key] = (
            f"{code}.{exchange}",
            code,
            exchange,
            name,
            sectors.get(key) or None,
            day_number(ipo),
            day_number(out),
            "LISTED" if flag(status) else "DELISTED",
        )
    trading = {}
    for key, value in stocks:
        if key in instruments:
            if key in trading:
                raise ValueError(f"Duplicate trading status: {key}")
            trading[key] = flag(value)
    listed = {k for k, v in instruments.items() if v[-1] == "LISTED"}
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
