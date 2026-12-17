"""Versioned JSON definitions, with atomic imports and read-only system contracts."""

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from stockfarm.storage.repositories import factors as reg

from . import builtin, operators
from .formula import FIELDS, KEY, RESERVED, TOKEN, FormulaError, parse

DEFAULT_PATH = Path(__file__).with_name("default_library.json")
MAX_BYTES = 2 * 1024 * 1024


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Entry(StrictModel):
    key: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    formula: str = Field(min_length=1, max_length=4096)
    source_type: Literal["academic", "classic", "custom"] = "custom"
    auto_update: bool = True


class SystemOperator(StrictModel):
    key: str = Field(min_length=1, max_length=64)
    source_type: Literal["system"]
    params: list[str] = Field(max_length=8)
    kind: str = Field(min_length=1, max_length=40)


class CustomOperator(StrictModel):
    key: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=80)
    source_type: Literal["custom"]
    source: str = Field(min_length=1, max_length=2048)


class Library(StrictModel):
    schema_version: Literal[1]
    factor_sources: dict[str, str]
    operator_sources: dict[str, str]
    factors: list[Entry] = Field(default_factory=list, max_length=500)
    derived_fields: list[Entry] = Field(default_factory=list, max_length=500)
    operators: list[
        Annotated[SystemOperator | CustomOperator, Field(discriminator="source_type")]
    ] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def validate_library(self):
        if set(self.factor_sources) != {"academic", "classic", "custom"}:
            raise ValueError("因子来源需要 academic、classic、custom 三类")
        if set(self.operator_sources) != {"system", "custom"}:
            raise ValueError("算子来源需要 system、custom 两类")
        for labels in (self.factor_sources, self.operator_sources):
            if any(not value.strip() or len(value) > 80 for value in labels.values()):
                raise ValueError("来源名称需要 1 至 80 个字符")
        keys = [item.key for item in self.factors + self.derived_fields]
        if len(set(keys)) != len(keys):
            raise ValueError("因子和衍生字段标识重复")
        if len({item.key.lower() for item in self.operators}) != len(self.operators):
            raise ValueError("算子标识重复")
        for field, items in ((False, self.factors), (True, self.derived_fields)):
            for item in items:
                if (
                    not KEY.fullmatch(item.key)
                    or item.key in RESERVED
                    or item.key == "library"
                ):
                    raise ValueError("无效或保留的标识 " + item.key)
                if not item.name.strip():
                    raise ValueError("名称不能为空")
                if item.key.startswith("field_") != field or item.key == "field_":
                    raise ValueError(
                        "衍生字段标识必须以 field_ 开头并填写后缀，因子不能使用该前缀"
                    )
        return self


def defaults():
    return Library.model_validate_json(DEFAULT_PATH.read_text(encoding="utf-8"))


def sources(db):
    configured = dict(
        db.execute(
            "SELECT key,value FROM factor_library_settings WHERE key IN ('factor_sources','operator_sources')"
        )
    )
    default = defaults()
    return {
        key: json.loads(configured[key]) if key in configured else getattr(default, key)
        for key in ("factor_sources", "operator_sources")
    }


def export(root):
    with reg.catalog(root) as db:
        result = {
            "schema_version": 1,
            **sources(db),
            "factors": [],
            "derived_fields": [],
            "operators": [],
        }
        versions = {v["id"]: v for v in reg.versions(db)}
        latest = {}
        for version in versions.values():
            latest.setdefault(version["key"], version)
        selected = {key: v for key, v in latest.items() if not v["archived"]}

        def expanded(version, chain=()):
            if version["id"] in chain or len(chain) > 64:
                raise ValueError("导出依赖存在循环或层级过深")
            replacements = {}
            for key, ident in reg.dependencies(db, version["id"]).items():
                # Retain selected links, while inlining historical pins exactly once.
                if selected.get(key, {}).get("id") != ident:
                    replacements[key.lower()] = (
                        "(" + expanded(versions[ident], (*chain, version["id"])) + ")"
                    )
            source = version["formula"]
            pieces = []
            end = 0
            attribute = False
            for token in TOKEN.finditer(source):
                replacement = replacements.get(token[0].lower())
                if replacement is not None and not attribute:
                    pieces.extend((source[end : token.start()], replacement))
                    end = token.end()
                attribute = token[0] == "."
            formula = "".join((*pieces, source[end:]))
            if len(formula.encode()) > 4096:
                raise ValueError("展开历史依赖后的公式超过 4 KiB，请拆分后导出")
            return formula

        for version in selected.values():
            item = {k: version[k] for k in ("key", "name", "source_type")}
            item.update(
                formula=expanded(version), auto_update=bool(version["auto_update"])
            )
            result[
                "derived_fields" if version["key"].startswith("field_") else "factors"
            ].append(item)
        for key, operator in builtin.REGISTRY.items():
            result["operators"].append(
                {
                    "key": key,
                    "params": operator.params,
                    "kind": operator.kind,
                    "source_type": "system",
                }
            )
        for key, rule in operators.read(root, db).items():
            result["operators"].append(
                {
                    "key": key,
                    "label": rule["label"],
                    "source": rule["source"],
                    "source_type": "custom",
                }
            )
        result = Library.model_validate(result).model_dump()
        if (
            len((json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode())
            > MAX_BYTES
        ):
            raise ValueError("导出文件超过 2 MiB，请精简定义后重试")
        return result


def load(root, document):
    """Commit operators, factor versions, dependency bindings and labels together."""
    with operators.LOCK, reg.catalog(root, True) as db:
        rules = operators.read(root, db)
        skipped = []
        added_operators = 0
        for item in document.operators:
            if item.source_type == "system":
                operator = builtin.REGISTRY.get(item.key)
                if (
                    operator is None
                    or operator.params != item.params
                    or operator.kind != item.kind
                ):
                    raise ValueError("系统算子不兼容，请核对应用版本 " + item.key)
                continue
            key, rule = operators.define(item.source)
            if key != item.key:
                raise ValueError("算子标识与函数名不一致")
            if key in rules:
                if (
                    rules[key]["source"] != item.source
                    or rules[key]["label"] != item.label
                ):
                    raise ValueError("同名自定义算子定义不同，请重命名后导入 " + key)
                skipped.append(key)
            else:
                rules[key] = rule | {"label": item.label}
                added_operators += 1
        known = reg.defaults(db)
        existing = {row[0] for row in db.execute("SELECT key FROM factors")}
        pending = {}
        incoming = {
            item.key: item for item in document.factors + document.derived_fields
        }
        for item in document.factors + document.derived_fields:
            if item.key in existing:
                skipped.append(item.key)
            else:
                pending[item.key] = item.model_copy(
                    update={"formula": operators.expand(item.formula, rules)}
                )
        imported = {}
        local_definitions = {}
        requested_definitions = {}

        def local_definition(ident):
            if ident not in local_definitions:
                formula = reg.one(
                    db, "SELECT formula FROM factor_versions WHERE id=?", (ident,)
                )["formula"]
                local_definitions[ident] = (
                    "".join(formula.split()).lower(),
                    tuple(
                        (key, local_definition(dependency))
                        for key, dependency in sorted(
                            reg.dependencies(db, ident).items()
                        )
                    ),
                )
            return local_definitions[ident]

        def requested_definition(key, chain=()):
            if key not in incoming:
                return local_definition(known[key])
            if key in chain or len(chain) >= 64:
                raise FormulaError(
                    "循环引用或依赖层级过深 " + " → ".join((*chain, key))
                )
            if key not in requested_definitions:
                formula = operators.expand(incoming[key].formula, rules)
                tree = parse(formula, set(known) | set(incoming))
                requested_definitions[key] = (
                    "".join(formula.split()).lower(),
                    tuple(
                        (dependency, requested_definition(dependency, (*chain, key)))
                        for dependency in sorted(tree.names - set(FIELDS))
                    ),
                )
            return requested_definitions[key]

        def register(key, chain=()):
            if key in imported:
                return imported[key]
            if key in chain or len(chain) >= 64:
                raise FormulaError(
                    "循环引用或依赖层级过深 " + " → ".join((*chain, key))
                )
            item = pending[key]
            tree = parse(item.formula, set(known) | set(pending))
            for dependency in sorted(tree.names - set(FIELDS)):
                if dependency in pending:
                    register(dependency, (*chain, key))
                elif (
                    dependency in incoming
                    and dependency in known
                    and local_definition(known[dependency])
                    != requested_definition(dependency)
                ):
                    raise ValueError("已有依赖公式不同，请重命名后导入 " + dependency)
            preserved = {key: job["version_id"] for key, job in imported.items()}
            bindings = reg.describe(db, item.formula, key, known | preserved)[
                "bindings"
            ]
            imported[key] = reg.register(
                db,
                key,
                item.name,
                item.formula,
                bindings,
                item.auto_update,
                preserve=preserved,
                source_type=item.source_type,
            )
            return imported[key]

        for key in pending:
            register(key)
        for key in ("factor_sources", "operator_sources"):
            db.execute(
                "INSERT OR REPLACE INTO factor_library_settings VALUES(?,?)",
                (key, json.dumps(getattr(document, key), ensure_ascii=False)),
            )
        operators.write(db, rules)
        return {
            "imported": len(imported),
            "operators": added_operators,
            "skipped": skipped,
        }
