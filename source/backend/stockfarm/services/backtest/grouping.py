from typing import NamedTuple

import numpy as np

from stockfarm.services.factors.identity import identity
from stockfarm.storage.backends.sqlite import connection
from stockfarm.storage.repositories.instruments.industries import industry_as_of


class GroupPanel(NamedTuple):
    days: np.ndarray
    slots: dict
    labels: np.ndarray
    group_names: list[str]
    scheme: str
    granularity: str
    approximate: bool
    note: str


def load_group_panel(
    root, days, *, scheme="sw2021", level=1, slots=None, allow_snapshot_fallback=True
):
    with connection(root / "metadata.db") as db:
        stocks = {
            pk: identity(s)
            for pk, s in db.execute(
                "SELECT id,symbol FROM instruments WHERE asset_type='STOCK'"
            )
        }
        if slots is None:
            slots = {s: j for j, s in enumerate(sorted(set(stocks.values())))}
        labels = np.full((len(days), max(slots.values(), default=-1) + 1), -1, np.int32)
        names = {}
        snapshot = None
        previous_quarter = None
        quarter_row = None
        approximate = False
        for i, d in enumerate(days):
            rows = industry_as_of(db, scheme, d)
            if not rows and allow_snapshot_fallback:
                q = (d // 10000, (d // 100 % 100 - 1) // 3)
                # TODO: replace only this lookup with imported quarterly/daily group files.
                if snapshot is None:
                    snapshot = industry_as_of(db, scheme, 0, allow_snapshot=True)
                    if not snapshot and scheme == "sw2021":
                        snapshot = industry_as_of(db, "em2016", 0, allow_snapshot=True)
                if previous_quarter == q:
                    labels[i] = quarter_row
                    continue
                rows = snapshot
                approximate |= bool(rows)
                previous_quarter = q
                quarter_row = labels[i]
            for pk, levels in rows.items():
                s = stocks.get(pk)
                name = levels[level - 1]
                if name and s in slots:
                    labels[i, slots[s]] = names.setdefault(name, len(names))
    return GroupPanel(
        np.asarray(days),
        slots,
        labels,
        list(names),
        scheme,
        "quarter" if approximate else "day",
        approximate,
        "行业分组暂由最新快照按季度兜底（非 PIT）" if approximate else "",
    )
