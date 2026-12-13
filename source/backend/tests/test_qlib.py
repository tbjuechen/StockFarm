import io
import json
import sqlite3
import tarfile
from struct import pack

import pytest

from stockfarm.providers.qlib.cache import prepare
from stockfarm.providers.qlib.releases import BASIC, PACKS, digest

DAY = "2026-12-10"
NEXT = "2026-12-11"
CAL = (DAY + "\n").encode()
FACTOR = "features/sh600000/factor.day.bin"


def bundle(folder, name, prefix, content):
    folder.mkdir(parents=True, exist_ok=True)
    content["checksums.sha256"] = "".join(
        f"{digest(data)}  {key}\n" for key, data in content.items()
    ).encode()
    with tarfile.open(folder / (name + ".tar.gz"), "w:gz") as z:
        for key, data in content.items():
            item = tarfile.TarInfo(prefix + "/" + key)
            item.size = len(data)
            z.addfile(item, io.BytesIO(data))


def full(folder, raw=CAL, hash_override=None):
    n = len(raw.splitlines())
    market = {
        "calendars/day.txt": raw,
        FACTOR: pack("<ff", 0, 0.5) + pack("<f", 0.6) * (n - 1),
    }
    bundle(folder, PACKS[0], "qlib_bin", market)
    features = {
        f"features/sh600000/{key}.day.bin": pack("<f", 0) + pack("<f", i + 1) * n
        for i, key in enumerate(BASIC)
    }
    features["manifest.json"] = json.dumps(
        {
            "dataset": "daily_basic",
            "features": BASIC,
            "files": list(features),
            "base_calendar_sha256": hash_override or digest(raw),
            "base_calendar_count": n,
            "base_calendar_end": folder.name,
            "source_max_date": folder.name,
        }
    ).encode()
    bundle(folder, PACKS[1], "daily_basic", features)


def delta(folder, broken=False):
    for name, dataset, key, old, value in [
        (PACKS[0], "market", FACTOR, 0.5, 0.6),
        (PACKS[1], "daily_basic", "features/sh600000/pe_ttm.day.bin", 5.0, 8.0),
    ]:
        prior = pack("<ff", 0, old)
        tail = pack("<f", value)
        info = {
            "dataset": dataset,
            "release_tag": NEXT,
            "base_release_tag": DAY,
            "calendar_before_sha256": digest(CAL),
            "calendar_after_sha256": digest(CAL + (NEXT + "\n").encode()),
            "calendar_after_count": 2,
            "calendar_append": [NEXT],
            "files": [
                {
                    "operation": "append",
                    "path": key,
                    "expected_old_sha256": digest(prior),
                    "new_sha256": "bad"
                    if broken and dataset == "daily_basic"
                    else digest(prior + tail),
                    "payload_offset": 0,
                    "payload_size": 4,
                }
            ],
        }
        bundle(
            folder,
            name + "_delta",
            dataset + "_delta",
            {"manifest.json": json.dumps(info).encode(), "payloads.bin": tail},
        )


def test_release_pair_and_delta(tmp_path, monkeypatch):
    cache = sqlite3.connect(":memory:")

    def load(tag):
        monkeypatch.setenv("STOCKFARM_QLIB_DIR", str(tmp_path / tag))
        return prepare(cache, tmp_path, tag, print, print)

    full(tmp_path / DAY, hash_override="wrong")
    with pytest.raises(ValueError):
        load(DAY)
    full(tmp_path / DAY)
    assert load(DAY) == ([20261210], DAY)
    delta(tmp_path / NEXT, broken=True)
    with pytest.raises(FileNotFoundError):
        load(NEXT)
    assert cache.execute("SELECT tag FROM release").fetchone() == (DAY,)
    assert cache.execute(
        "SELECT length(data) FROM series WHERE field='factor'"
    ).fetchone() == (8,)
    delta(tmp_path / NEXT)
    assert load(NEXT) == ([20261210, 20261211], DAY)
    assert load(NEXT) == ([20261210, 20261211], DAY)
    assert cache.execute("SELECT data FROM series WHERE field='pe_ttm'").fetchone() == (
        pack("<fff", 0, 5, 8),
    )
    cache.close()
