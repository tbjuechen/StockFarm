"""Portable libraries use temporary databases and never need market downloads."""

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from stockfarm.main import app
from stockfarm.services.factors import builtin, library, operators
from stockfarm.services.factors.formula import FormulaError
from stockfarm.storage.backends import sqlite as storage
from stockfarm.storage.repositories import factors as reg


@pytest.fixture
def root(tmp_path):
    storage.initialize_databases(tmp_path)
    return tmp_path


def bundle(**changes):
    return library.defaults().model_copy(
        update={"factors": [], "derived_fields": [], **changes}
    )


def entry(key="test_signal", formula="close", **changes):
    return library.Entry(key=key, name=key, formula=formula, **changes)


def custom(key="bias"):
    return library.CustomOperator(
        key=key,
        label="偏离",
        source_type="custom",
        source=f"def {key}(x,n): return x / MA(x,n) - 1",
    )


def test_defaults_initialize_and_retry(root):
    document = library.defaults()
    assert len(document.factors) == len(document.derived_fields) == 10
    assert "return_open" not in {item.key for item in document.factors}
    assert library.load(root, document) == {
        "imported": 20,
        "operators": 0,
        "skipped": [],
    }
    assert len(library.load(root, document)["skipped"]) == 20
    with reg.catalog(root) as db:
        assert db.execute("SELECT count(*) FROM factor_jobs").fetchone()[0] == 20
        assert all(row["state"] == "queued" for row in reg.versions(db))
        assert {v["source_type"] for v in reg.versions(db)} == {
            "academic",
            "classic",
            "custom",
        }
    result = library.export(root)
    assert len(result["factors"]) == len(result["derived_fields"]) == 10
    assert all("source" not in op for op in result["operators"])
    assert {op["key"] for op in result["operators"]} == set(builtin.REGISTRY)


def test_bundle_keeps_dependency_links_and_order(root, tmp_path):
    # Child is deliberately listed before its unpublished upstream.
    document = bundle(
        factors=[entry("score", "RANK(field_price)")],
        derived_fields=[entry("field_price", "MA(close,2)")],
        operators=[custom()],
    )
    library.load(root, document)
    with reg.catalog(root) as db:
        versions = {v["key"]: v for v in reg.versions(db)}
        assert reg.dependencies(db, versions["score"]["id"]) == {
            "field_price": versions["field_price"]["id"]
        }
        assert versions["score"]["formula"] == "RANK(field_price)"
    exported = library.export(root)
    assert exported["factors"][0]["formula"] == "RANK(field_price)"
    destination = tmp_path / "destination"
    storage.initialize_databases(destination)
    result = library.load(destination, library.Library.model_validate(exported))
    assert result["imported"] == 2 and result["operators"] == 1
    assert library.export(destination) == exported


@pytest.mark.parametrize("formula", ["unknown + close", "12", "REF(close,-1)", "score"])
def test_failure_rolls_back_everything(root, formula):
    document = bundle(
        factors=[entry("valid"), entry("score", formula)], operators=[custom()]
    )
    document.factor_sources = document.factor_sources | {"classic": "技术指标"}
    with pytest.raises((FormulaError, ValueError)):
        library.load(root, document)
    with reg.catalog(root) as db:
        assert not reg.versions(db)
        assert not db.execute("SELECT * FROM factor_jobs").fetchall()
        assert not db.execute("SELECT * FROM factor_library_settings").fetchall()
    assert operators.read(root) == {}


def test_cycle_rolls_back(root):
    with pytest.raises(FormulaError, match="循环"):
        library.load(
            root, bundle(factors=[entry("first", "second"), entry("second", "first")])
        )
    with reg.catalog(root) as db:
        assert not reg.versions(db)


def test_custom_operator_restricted_and_conflict(root):
    document = bundle(operators=[custom()], factors=[entry(formula="BIAS(close,2)")])
    assert library.load(root, document)["operators"] == 1
    with reg.catalog(root) as db:
        assert "BIAS" not in reg.versions(db)[0]["formula"]
    changed = custom().model_copy(update={"source": "def bias(x,n): return DELTA(x,n)"})
    with pytest.raises(ValueError, match="同名"):
        library.load(root, bundle(operators=[changed]))
    unsafe = custom("unsafe").model_copy(
        update={"source": "def unsafe(x): return __import__('os').system(x)"}
    )
    with pytest.raises(FormulaError):
        library.load(root, bundle(operators=[unsafe]))
    assert list(operators.read(root)) == ["bias"]


def test_system_operator_contract_is_read_only(root):
    op = library.SystemOperator(
        key="ma", source_type="system", params=["x", "n"], kind="rolling"
    )
    assert library.load(root, bundle(operators=[op]))["operators"] == 0
    for changed in ({"params": ["x"]}, {"kind": "point"}, {"key": "unavailable"}):
        with pytest.raises(ValueError, match="系统算子不兼容"):
            library.load(root, bundle(operators=[op.model_copy(update=changed)]))
    with pytest.raises(ValidationError):
        library.Library.model_validate(
            bundle().model_dump()
            | {"operators": [op.model_dump() | {"source": "malicious"}]}
        )
    assert builtin.REGISTRY["ma"].kind == "rolling"


def test_existing_definition_is_preserved(root):
    library.load(root, bundle(factors=[entry(formula="open", source_type="academic")]))
    result = library.load(
        root, bundle(factors=[entry(formula="close", source_type="classic")])
    )
    assert result["imported"] == 0 and result["skipped"] == ["test_signal"]
    with reg.catalog(root) as db:
        row = reg.versions(db)[0]
        assert row["formula"] == "open" and row["source_type"] == "academic"
        assert row["revision"] == 1


def test_custom_labels_and_legacy_operator_file(root):
    rule = custom()
    key, compiled = operators.define(rule.source)
    old = {key: compiled | {"label": rule.label}}
    path = root / "operators.json"
    path.write_text(json.dumps(old), encoding="utf-8")
    assert operators.read(root) == old
    document = bundle()
    document.factor_sources["academic"] = "论文因子"
    document.operator_sources["system"] = "内置算子"
    library.load(root, document)
    assert library.export(root)["factor_sources"]["academic"] == "论文因子"
    assert library.export(root)["operator_sources"]["system"] == "内置算子"
    assert operators.read(root) == old
    operators.remove(root, key)
    assert operators.read(root) == {}  # Legacy file must not resurrect removed rules.
    assert path.exists()
    operators.save(root, rule.source, rule.label, None)
    assert key in operators.read(root)


def test_historical_pin_exports_without_rebinding(root, tmp_path):
    with reg.catalog(root, True) as db:
        first = reg.register(db, "upstream", "上游", "close", {})["version_id"]
        db.execute(
            "UPDATE factors SET default_version_id=? WHERE key='upstream'", (first,)
        )
        reg.register(db, "child", "下游", "upstream + open", {"upstream": first})
        second = reg.register(db, "upstream", "上游", "high", {}, base=first)[
            "version_id"
        ]
        db.execute(
            "UPDATE factors SET default_version_id=? WHERE key='upstream'", (second,)
        )
    exported = library.export(root)
    definitions = {v["key"]: v for v in exported["factors"]}
    assert definitions["upstream"]["formula"] == "high"
    assert definitions["child"]["formula"] == "(close) + open"
    destination = tmp_path / "destination"
    storage.initialize_databases(destination)
    assert (
        library.load(destination, library.Library.model_validate(exported))["imported"]
        == 2
    )


@pytest.mark.parametrize(
    ("key", "call"),
    [("exp", "np.exp"), ("exp", "NP . EXP"), ("sqrt", "np . sqrt")],
)
def test_historical_pin_export_preserves_numpy_calls(root, tmp_path, key, call):
    with reg.catalog(root, True) as db:
        first = reg.register(db, key, key, "close", {})["version_id"]
        db.execute("UPDATE factors SET default_version_id=? WHERE key=?", (first, key))
        reg.register(
            db,
            "child",
            "下游",
            f"{key} + {call}(close) + {key.upper()}",
            {key: first},
        )
        reg.register(db, key, key, "open", {}, base=first)
    exported = library.export(root)
    child = next(item for item in exported["factors"] if item["key"] == "child")
    assert child["formula"] == f"(close) + {call}(close) + (close)"
    destination = tmp_path / "destination"
    storage.initialize_databases(destination)
    assert (
        library.load(destination, library.Library.model_validate(exported))["imported"]
        == 2
    )
    imported = library.export(destination)
    assert {item["key"]: item for item in imported["factors"]} == {
        item["key"]: item for item in exported["factors"]
    }


def test_upgrade_v17_preserves_existing_data(tmp_path, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(storage, "VERSION", 17)
        storage.initialize_databases(tmp_path)
    with storage.connection(tmp_path / "factors.db") as db, db:
        db.execute(
            "INSERT INTO factors(key,name,auto_update) VALUES('existing','保留',1)"
        )
    storage.initialize_databases(tmp_path)
    storage.initialize_databases(tmp_path)
    with reg.catalog(tmp_path) as db:
        row = db.execute(
            "SELECT name,source_type FROM factors WHERE key='existing'"
        ).fetchone()
        assert tuple(row) == ("保留", "custom")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize(
    "change",
    [
        {"schema_version": 2},
        {"extra": 1},
        {"factor_sources": {"extra": "额外"}},
        {"operator_sources": {"system": "", "custom": "自定义"}},
        {"factors": [{"key": "field_x", "name": "错位", "formula": "close"}]},
        {"derived_fields": [{"key": "signal", "name": "错位", "formula": "close"}]},
        {"factors": [{"key": "close", "name": "冲突", "formula": "open"}]},
        {
            "factors": [
                {
                    "key": "signal",
                    "name": "空白",
                    "formula": "close",
                    "auto_update": "false",
                }
            ]
        },
    ],
)
def test_invalid_schema(change):
    with pytest.raises(ValidationError):
        library.Library.model_validate(bundle().model_dump() | change)


def test_api_without_market_and_download_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKFARM_DATA_DIR", str(tmp_path))
    with TestClient(app) as client:
        path = "/api/factors/library"
        assert client.get(path + "/defaults").json() == library.defaults().model_dump()
        assert client.post(path + "/initialize").json()["imported"] == 20
        exported = client.get(path)
        assert exported.status_code == 200
        assert (
            client.post(path + "/import", json=exported.json()).json()["imported"] == 0
        )
        assert client.post(path + "/import", content="{ broken").status_code == 422
        assert (
            client.post(
                path + "/import", content=" " * (library.MAX_BYTES + 1)
            ).status_code
            == 413
        )
        catalog = client.get("/api/factors/catalog").json()
        assert len(catalog["derived_fields"]) == 10
        assert len(catalog["factor_sources"]) == 3
        assert len(catalog["operator_sources"]) == 2
        assert {
            v["source_type"] for v in client.get("/api/factors").json()["items"]
        } == {"academic", "classic", "custom"}


def test_different_existing_dependency_rejects_entire_bundle(root):
    with reg.catalog(root, True) as db:
        ident = reg.register(db, "upstream", "上游", "high", {})["version_id"]
        db.execute(
            "UPDATE factors SET default_version_id=? WHERE key='upstream'", (ident,)
        )
    with pytest.raises(ValueError, match="已有依赖公式不同"):
        library.load(
            root,
            bundle(
                factors=[entry("child", "upstream+open"), entry("upstream", "close")],
                operators=[custom()],
            ),
        )
    with reg.catalog(root) as db:
        assert [v["key"] for v in reg.versions(db)] == ["upstream"]
    assert operators.read(root) == {}


@pytest.mark.parametrize(
    ("latest_formula", "incoming_formula", "conflict"),
    [
        ("close", "close", True),
        ("close", None, True),
        ("OPEN", "open", False),
        ("OPEN", None, False),
        ("close", "open", False),
    ],
)
def test_import_checks_transitive_pins(
    root, latest_formula, incoming_formula, conflict
):
    with reg.catalog(root, True) as db:
        first = reg.register(db, "upstream", "上游", "open", {})["version_id"]
        db.execute(
            "UPDATE factors SET default_version_id=? WHERE key='upstream'", (first,)
        )
        middle = reg.register(db, "middle", "中间", "upstream", {"upstream": first})[
            "version_id"
        ]
        db.execute(
            "UPDATE factors SET default_version_id=? WHERE key='middle'", (middle,)
        )
        latest = reg.register(db, "upstream", "上游", latest_formula, {}, base=first)[
            "version_id"
        ]
        db.execute(
            "UPDATE factors SET default_version_id=? WHERE key='upstream'", (latest,)
        )
        original_jobs = db.execute("SELECT count(*) FROM factor_jobs").fetchone()[0]
    entries = [entry("valid"), entry("child", "middle"), entry("middle", "UPSTREAM")]
    if incoming_formula is not None:
        entries.append(entry("upstream", incoming_formula))
    document = bundle(factors=entries, operators=[custom()])
    document.factor_sources["classic"] = "技术指标"
    if conflict:
        with pytest.raises(ValueError, match="已有依赖公式不同"):
            library.load(root, document)
        with reg.catalog(root) as db:
            assert {v["key"] for v in reg.versions(db)} == {"upstream", "middle"}
            assert (
                db.execute("SELECT count(*) FROM factor_jobs").fetchone()[0]
                == original_jobs
            )
            assert not db.execute("SELECT * FROM factor_library_settings").fetchall()
        assert operators.read(root) == {}
    else:
        assert library.load(root, document)["imported"] == 2
        with reg.catalog(root) as db:
            child = next(v for v in reg.versions(db) if v["key"] == "child")
            assert reg.dependencies(db, child["id"]) == {"middle": middle}
            assert reg.dependencies(db, middle) == {"upstream": first}


def test_export_respects_import_size_limit(root, monkeypatch):
    library.load(root, bundle(factors=[entry()]))
    monkeypatch.setattr(library, "MAX_BYTES", 1)
    with pytest.raises(ValueError, match="超过 2 MiB"):
        library.export(root)


def test_export_inlines_each_historical_dependency_once(root):
    with reg.catalog(root, True) as db:
        first = reg.register(db, "upstream", "上游", "open", {})["version_id"]
        db.execute(
            "UPDATE factors SET default_version_id=? WHERE key='upstream'", (first,)
        )
        middle = reg.register(
            db, "middle", "中间", "upstream + close", {"upstream": first}
        )["version_id"]
        db.execute(
            "UPDATE factors SET default_version_id=? WHERE key='middle'", (middle,)
        )
        current = reg.register(db, "upstream", "上游", "high", {}, base=first)[
            "version_id"
        ]
        db.execute(
            "UPDATE factors SET default_version_id=? WHERE key='upstream'", (current,)
        )
        reg.register(
            db,
            "child",
            "下游",
            "middle + upstream",
            {"middle": middle, "upstream": current},
        )
        reg.register(db, "middle", "中间", "low", {}, base=middle)
    definitions = {v["key"]: v for v in library.export(root)["factors"]}
    assert definitions["child"]["formula"] == "((open) + close) + upstream"
