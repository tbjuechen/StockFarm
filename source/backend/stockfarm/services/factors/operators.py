"""Compile a restricted Python return expression to the existing factor grammar."""

import ast
import json
from threading import Lock

from .formula import CROSS, KEY, PAIR, POINT, RESERVED, WINDOW, FormulaError, parse

SYSTEM = POINT + CROSS + WINDOW
LOCK = Lock()


def read(root):
    path = root / "operators.json"
    return json.loads(path.read_text()) if path.exists() else {}


def signature(name):
    return ["x", *(["y"] if name in PAIR else []), *(["n"] if name in WINDOW else [])]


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
                body=[ast.Return(value=expr)],
                decorator_list=[],
                returns=None,
            )
        ] if expr:
            pass
        case _:
            raise FormulaError("请定义一个仅含 return 表达式的 Python 函数")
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
        params not in (["x"], ["x", "y"], ["x", "n"], ["x", "y", "n"])
        or args.defaults
        or args.kwonlyargs
        or args.vararg
        or args.kwarg
        or args.posonlyargs
        or any(a.annotation for a in args.args)
    ):
        raise FormulaError("参数仅支持 x、x,y、x,n 或 x,y,n")
    nodes = list(ast.walk(expr))
    if len(nodes) > 256 or any(
        not isinstance(
            t,
            (
                ast.BinOp,
                ast.Add,
                ast.Sub,
                ast.Mult,
                ast.Div,
                ast.UnaryOp,
                ast.UAdd,
                ast.USub,
                ast.Name,
                ast.Load,
                ast.Call,
                ast.Constant,
            ),
        )
        for t in nodes
    ):
        raise FormulaError("仅支持四则运算与系统算子")
    for t in nodes:
        if isinstance(t, ast.Call) and (
            not isinstance(t.func, ast.Name) or t.func.id.lower() not in SYSTEM
        ):
            raise FormulaError("只能调用系统算子")
        if (
            isinstance(t, ast.Name)
            and t.id not in params
            and t.id.lower() not in SYSTEM
        ):
            raise FormulaError("未知参数")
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
    with LOCK:
        rules = read(root)
        if rules.get(key, {}).get("source") != base:
            raise ValueError("算子已存在或已修改，请重新加载")
        rules[key] = rule | {"label": label}
        tmp = root / "operators.json.tmp"
        tmp.write_text(json.dumps(rules, ensure_ascii=False))
        tmp.replace(root / "operators.json")
    return key


def expand(formula, rules):
    if not rules or not any(k in formula.lower() for k in rules):
        return formula
    try:
        tree = ast.parse(formula.strip(), mode="eval")
        if len(list(ast.walk(tree))) > 512:
            raise FormulaError("表达式过长")

        class Expand(ast.NodeTransformer):
            def visit_Call(self, call):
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
                for count, _ in enumerate(ast.walk(replacement)):
                    if count > 512:
                        raise FormulaError("展开后表达式过长")
                return replacement

        return ast.unparse(Expand().visit(tree))
    except (SyntaxError, RecursionError) as exc:
        raise FormulaError("算子表达式错误") from exc
