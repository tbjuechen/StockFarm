"""Transfer daily market data between StockFarm installations."""

import argparse
import hashlib
import json
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

from stockfarm.storage.backends.sqlite import (
    CHANGE_TABLES,
    MIGRATIONS,
    TABLES,
    VERSION,
    _apply,
    data_directory,
    initialize_databases,
)
from stockfarm.storage.writers.offline import initialize_market

FORMAT = "StockFarm/SFK1"
DISK_RESERVE = 1024**3
MAX_ARCHIVE_BYTES = 64 * 1024**3
FILES = {"main": "daily.db", "meta": "metadata.db"}


def copy_digest(source, destination, *, limit=None):
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(1024 * 1024):
        size += len(chunk)
        if limit is not None and size > limit:
            raise ValueError("离线包成员超过声明大小")
        digest.update(chunk)
        destination.write(chunk)
    return digest.hexdigest()


def export(root: Path, target: Path):
    """Pin both read snapshots, including committed WAL frames, before backup."""
    if target.exists():
        raise FileExistsError(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        archive = Path(temp) / "snapshot.sfk"
        hashes = {}
        uri = (root / "daily.db").resolve().as_uri() + "?mode=ro"
        with (
            closing(sqlite3.connect(uri, uri=True)) as db,
            zipfile.ZipFile(
                archive, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1
            ) as package,
        ):
            db.execute(
                "ATTACH DATABASE ? AS meta",
                ((root / "metadata.db").resolve().as_uri() + "?mode=ro",),
            )
            db.execute("BEGIN")
            db.execute("SELECT 1 FROM bars_1d, meta.instruments LIMIT 1").fetchone()
            for schema, name in FILES.items():
                if db.execute(f"PRAGMA {schema}.user_version").fetchone()[0] != VERSION:
                    raise ValueError(f"{name} 数据库版本不匹配")
                path = Path(temp) / name
                with closing(sqlite3.connect(path)) as out:
                    db.backup(out, name=schema, pages=4096)
                    out.execute("PRAGMA journal_mode=DELETE")
                with (
                    path.open("rb") as source,
                    package.open(name, "w", force_zip64=True) as dest,
                ):
                    hashes[name] = copy_digest(source, dest)
                path.unlink()
            package.writestr(
                "manifest.json",
                json.dumps({"format": FORMAT, "schema": VERSION, "sha256": hashes}),
            )
        target.hardlink_to(archive)


def restore(source: Path, target: Path):
    if target.exists():
        raise FileExistsError(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError("离线包超过大小上限")
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        work = Path(temp) / "data"
        work.mkdir()
        with zipfile.ZipFile(source) as package:
            if sorted(package.namelist()) != sorted([*FILES.values(), "manifest.json"]):
                raise ValueError("离线包文件清单不匹配")
            if package.getinfo("manifest.json").file_size > 4096:
                raise ValueError("清单过大")
            manifest = json.loads(package.read("manifest.json"))
            if manifest["format"] != FORMAT or manifest["schema"] not in range(
                8, VERSION + 1
            ):
                raise ValueError("离线包版本不匹配")
            required = sum(package.getinfo(name).file_size for name in FILES.values())
            if required * 3 + DISK_RESERVE >= shutil.disk_usage(work).free:
                raise OSError("磁盘空间不足以解压离线包")
            for name in FILES.values():
                path = work / name
                with package.open(name) as src, path.open("xb") as dest:
                    if (
                        copy_digest(src, dest, limit=package.getinfo(name).file_size)
                        != manifest["sha256"][name]
                    ):
                        raise ValueError(f"{name} SHA-256 不匹配")
                with closing(sqlite3.connect(path)) as db:
                    db.execute("PRAGMA trusted_schema=OFF")
                    with closing(sqlite3.connect(":memory:")) as reference:
                        for version in range(1, manifest["schema"] + 1):
                            _apply(
                                reference,
                                MIGRATIONS
                                / f"{version:03d}"
                                / name.replace(".db", ".sql"),
                            )
                        allowed = set(
                            reference.execute(
                                "SELECT type,name,sql FROM sqlite_schema WHERE type IN ('trigger','view')"
                            )
                        )
                    objects = set(
                        db.execute(
                            "SELECT type,name,sql FROM sqlite_schema WHERE type IN ('trigger','view')"
                        )
                    )
                    if objects != allowed:
                        raise ValueError(f"{name} 包含不允许的触发器或视图")
                    tables = {
                        row[0]
                        for row in db.execute(
                            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                        )
                    }
                    expected = (
                        TABLES[path.stem]
                        - (CHANGE_TABLES if manifest["schema"] < 12 else set())
                        - (
                            {"index_member_intervals", "industry_membership"}
                            if manifest["schema"] < 19
                            else set()
                        )
                    )
                    if tables != expected:
                        raise ValueError(f"{name} 数据表不匹配")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                    if version != manifest["schema"] or db.execute(
                        "PRAGMA quick_check"
                    ).fetchall() != [("ok",)]:
                        raise ValueError(f"{name} 数据库校验失败")
        initialize_databases(work)
        for name in FILES.values():
            with closing(sqlite3.connect(work / name)) as db, db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("UPDATE input_state SET instance=lower(hex(randomblob(16)))")
                db.execute("DELETE FROM change_log")
        work.rename(target)


def import_market(source: Path, target: Path, *, replace=False):
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target) as temp:
        extracted = Path(temp) / "market"
        restore(source, extracted)
        initialize_market(extracted, target, replace=replace)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    dump = commands.add_parser("export", help="导出日 K 和证券资料到新文件")
    dump.add_argument("output", type=Path)
    dump.add_argument("--data-dir", type=Path)
    for command, help_text in (
        ("restore", "恢复 SFK 包到新目录"),
        ("parquet", "转换 BaoStock 下载目录，需 --extra offline"),
    ):
        sub = commands.add_parser(command, help=help_text)
        sub.add_argument("source", type=Path)
        sub.add_argument("output", type=Path)
    load = commands.add_parser("import", help="停服后初始化项目数据库")
    load.add_argument("source", type=Path)
    load.add_argument("output", type=Path, nargs="?", default=data_directory())
    load.add_argument(
        "--replace", action="store_true", help="覆盖全部已有日线、因子和指标"
    )
    args = parser.parse_args()
    try:
        if args.command == "export":
            export(
                data_directory(args.data_dir.resolve() if args.data_dir else None),
                args.output,
            )
        elif args.command == "import":
            import_market(args.source, args.output.resolve(), replace=args.replace)
        elif args.command == "restore":
            restore(args.source, args.output)
        else:
            from stockfarm.services.backfill.offline import convert

            convert(args.source, args.output)
    except FileExistsError as exc:
        parser.exit(1, f"目标已存在，未覆盖 {exc}\n")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        ImportError,
        sqlite3.Error,
        zipfile.BadZipFile,
    ) as exc:
        parser.exit(1, f"离线处理失败 {exc}\n")
    print(f"已完成 {args.output.resolve()}")


if __name__ == "__main__":
    main()
