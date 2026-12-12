"""Check the full market response before replacing any existing bars."""

from decimal import ROUND_HALF_UP, Decimal

from stockfarm.services.metadata.snapshot import A_SHARE, day_number, flag

FIELDS = "date code open high low close preclose volume amount adjustflag turn tradestatus isST"


def price(value):
    scaled = Decimal(value) * 10000
    if scaled != int(scaled):
        raise ValueError(f"价格精度超限 {value}")
    return int(scaled)


def normalize(day, rows, universe):
    ids = {code: pk for code, pk, _, _ in universe}
    expected = {
        code
        for code, _, start, end in universe
        if start <= day and (not end or day < end)
    }
    seen = set()
    bars = []
    statuses = []
    for dt, code, o, h, l, c, prev, volume, amount, adjust, turn, trading, st in rows:
        if not A_SHARE.fullmatch(code):
            continue
        if code not in ids:
            raise ValueError(f"未知证券 {code}，请更新证券资料")
        if code in seen or day_number(dt) != day or adjust != "3":
            raise ValueError(f"{day} {code} 重复、日期错误或非原始行情")
        seen.add(code)
        pk = ids[code]
        statuses.append((pk, day, flag(trading), flag(st) if st else None))
        if trading == "1":
            fen = int((Decimal(amount) * 100).to_integral_value(rounding=ROUND_HALF_UP))
            rate = float(Decimal(turn) / 100) if turn else None
            bars.append(
                (
                    pk,
                    day,
                    price(o),
                    price(h),
                    price(l),
                    price(c),
                    price(prev) or None if prev else None,
                    int(volume),
                    fen,
                    rate,
                )
            )
    missing = expected - seen
    if not seen or missing:
        raise ValueError(
            f"{day} 数据为空或缺少 {len(missing)} 只证券 {sorted(missing)[:3]}"
        )
    return bars, statuses
