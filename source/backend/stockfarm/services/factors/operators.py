"""Compile a restricted Python return expression to the existing factor grammar."""

import ast
import json
import re
from threading import Lock

from stockfarm.storage.repositories import factors as reg

from .builtin import NUMPY, REGISTRY
from .formula import KEY, RESERVED, FormulaError, parse

SYSTEM = tuple(REGISTRY)
LOCK = Lock()


def read(root, db=None):
    if db is None:
        with reg.catalog(root) as catalog:
            return read(root, catalog)
    row = db.execute(
        "SELECT value FROM factor_library_settings WHERE key='operators'"
    ).fetchone()
    if row is not None:
        return json.loads(row[0])
    # Legacy files remain readable until the first successful catalog mutation.
    path = root / "operators.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def write(db, rules):
    db.execute(
        "INSERT OR REPLACE INTO factor_library_settings VALUES('operators',?)",
        (json.dumps(rules, ensure_ascii=False),),
    )


def signature(name):
    return REGISTRY[name].params


def define(source):
    try:
        tree = ast.parse(source)
    except (SyntaxError, RecursionError) as exc:
        raise FormulaError("Python 语法错误") from exc
    match tree.body:
        case [
            ast.FunctionDef(
                name=name,
                args=args,
                body=[*steps, ast.Return(value=expr)],
                decorator_list=[],
                returns=None,
            )
        ] if expr:
            pass
        case _:
            raise FormulaError("请定义以 return 结尾的 Python 函数")
    key = name.lower()
    if (
        getattr(tree.body[0], "type_params", [])
        or not name.isascii()
        or not KEY.fullmatch(key)
        or key in RESERVED
    ):
        raise FormulaError("系统算子只读，请使用其他英文函数名")
    params = [a.arg for a in args.args]
    if (
        not 1 <= len(params) - ("n" in params) <= 2
        or ("n" in params and params[-1] != "n")
        or "np" in params
        or len(set(params)) != len(params)
        or any(not p.isascii() or p.lower() in SYSTEM for p in params)
        or args.defaults
        or args.kwonlyargs
        or args.vararg
        or args.kwarg
        or args.posonlyargs
        or any(a.annotation for a in args.args)
    ):
        raise FormulaError("请使用一至两个序列参数，可在末尾添加窗口 n")
    local = {}

    class Inline(ast.NodeTransformer):
        def visit_Name(self, node):
            if node.id in params:
                return node
            if node.id in local:
                return local[node.id]
            raise FormulaError("未知变量 " + node.id)

        def visit_Call(self, node):
            if node.keywords:
                raise FormulaError("只支持位置参数")
            match node.func:
                case ast.Attribute(value=ast.Name(id="np"), attr=attr):
                    spec = NUMPY.get("np." + attr)
                    if not spec or len(node.args) != spec[1]:
                        raise FormulaError("未开放的 NumPy 函数或参数数量错误")
                case ast.Name(id=fn) if fn.lower() in SYSTEM:
                    pass
                case _:
                    raise FormulaError("只能调用系统算子和已开放的 NumPy 函数")
            node.args = [self.visit(arg) for arg in node.args]
            return node

        def generic_visit(self, node):
            if not isinstance(
                node,
                (
                    ast.BinOp,
                    ast.Add,
                    ast.Sub,
                    ast.Mult,
                    ast.Div,
                    ast.UnaryOp,
                    ast.UAdd,
                    ast.USub,
                    ast.Constant,
                ),
            ):
                raise FormulaError("仅支持四则运算与系统算子")
            if isinstance(node, ast.Constant) and type(node.value) not in (float, int):
                raise FormulaError("仅支持数值常量")
            return super().generic_visit(node)

    def inline(value):
        try:
            result = Inline().visit(value)
        except RecursionError as exc:
            raise FormulaError("表达式过深") from exc
        for i, _ in enumerate(ast.walk(result)):
            if i >= 256:
                raise FormulaError("局部变量展开后过长")
        return result

    if (
        steps
        and isinstance(steps[0], ast.Expr)
        and isinstance(steps[0].value, ast.Constant)
        and isinstance(steps[0].value.value, str)
    ):
        steps = steps[1:]
    for step in steps:
        match step:
            case ast.Assign(targets=[ast.Name(id=target)], value=value):
                if target == "np" or target in params or target.lower() in SYSTEM:
                    raise FormulaError("局部变量不能覆盖参数或系统算子")
                local[target] = inline(value)
            case _:
                raise FormulaError("仅支持局部变量赋值和最后一条 return")
    expr = inline(expr)
    rule = {"source": source, "params": params, "expr": ast.unparse(expr)}
    parse(
        expand(
            f"{key}({','.join('20' if p == 'n' else 'close' for p in params)})",
            {key: rule},
        )
    )
    return key, rule


def save(root, source, label, base):
    key, rule = define(source)
    with LOCK, reg.catalog(root, True) as db:
        rules = read(root, db)
        if rules.get(key, {}).get("source") != base:
            raise ValueError("算子已存在或已修改，请重新加载")
        rules[key] = rule | {"label": label}
        write(db, rules)
    return key


def remove(root, name):
    key = name.lower()
    with LOCK, reg.catalog(root, True) as db:
        rules = read(root, db)
        if key not in rules:
            raise KeyError("自定义算子不存在")
        del rules[key]
        write(db, rules)
    return key


def expand(formula, rules):
    calls = {name.lower() for name in re.findall(r"\b([A-Za-z_]\w*)\s*\(", formula)}
    if not rules or not calls.intersection(rules):
        return formula
    try:
        tree = ast.parse(formula.strip(), mode="eval")
        total = len(list(ast.walk(tree)))
        if total > 512:
            raise FormulaError("表达式过长")

        class Expand(ast.NodeTransformer):
            def visit_Call(self, call):
                nonlocal total
                self.generic_visit(call)
                if (
                    not isinstance(call.func, ast.Name)
                    or call.func.id.lower() not in rules
                ):
                    return call
                rule = rules[call.func.id.lower()]
                if call.keywords or len(call.args) != len(rule["params"]):
                    raise FormulaError("自定义算子参数数量错误")
                values = dict(zip(rule["params"], call.args, strict=True))
                if "n" in values:
                    n = values["n"]
                    if (
                        not isinstance(n, ast.Constant)
                        or type(n.value) is not int
                        or not 1 <= n.value <= 1250
                    ):
                        raise FormulaError("窗口必须为 1 到 1250 的整数")

                class Substitute(ast.NodeTransformer):
                    def visit_Name(self, node):
                        return values.get(node.id, node)

                replacement = Substitute().visit(
                    ast.parse(rule["expr"], mode="eval").body
                )
                added = 0
                for added, _ in enumerate(ast.walk(replacement), 1):
                    if added > 512 or total + added > 2048:
                        raise FormulaError("展开后表达式过长")
                total += added
                return replacement

        return ast.unparse(Expand().visit(tree))
    except (SyntaxError, RecursionError) as exc:
        raise FormulaError("算子表达式错误") from exc
