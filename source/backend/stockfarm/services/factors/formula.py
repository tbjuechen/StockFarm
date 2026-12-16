"""Small numeric grammar. Identifiers never become Python names or SQL."""

import math
import re
from dataclasses import dataclass

from .builtin import NUMPY, names

QLIB_FIELDS = (
    "turnover_rate",
    "turnover_rate_f",
    "volume_ratio",
    "pe",
    "pe_ttm",
    "pb",
    "ps",
    "ps_ttm",
    "dv_ratio",
    "dv_ttm",
    "total_share",
    "float_share",
    "free_share",
    "total_mv",
    "circ_mv",
)
FIELDS = QLIB_FIELDS + (
    "prev_close",
    "is_st",
    "pct_chg",
    "pcf_ncf_ttm",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "adj_open",
    "adj_high",
    "adj_low",
    "adj_close",
)
POINT = names("point")
CROSS = names("cross")
LAG = names("lag", "ref")
PAIR = names("pair")
WINDOW = LAG + PAIR + names("rolling")
RESERVED = set(
    FIELDS
    + POINT
    + CROSS
    + WINDOW
    + (
        "np",
        "catalog",
        "validate",
        "preview",
        "jobs",
        "readiness",
        "maintenance",
        "library",
    )
)
TOKEN = re.compile(
    r"[a-zA-Z][a-zA-Z0-9_]{0,63}|(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|[-+*/(),]|\S"
)
KEY = re.compile("[a-z][a-z0-9_]{0,63}")


class FormulaError(ValueError):
    def __init__(self, message, start=0, end=0, code="INVALID_FORMULA"):
        super().__init__(message)
        self.detail = {"message": message, "start": start, "end": end, "code": code}


@dataclass(frozen=True, slots=True)
class Node:
    op: str
    args: tuple["Node", ...] = ()
    value: str | float | int = 0

    @property
    def history(self):
        extra = 0
        if self.op in WINDOW:
            extra = self.value - (self.op not in LAG)
        return extra + max((a.history for a in self.args), default=0)

    def walk(self):
        yield self
        for child in self.args:
            yield from child.walk()

    @property
    def names(self):
        return {n.value for n in self.walk() if n.op == "name"}

    @property
    def cross(self):
        return any(n.op in CROSS for n in self.walk())


def parse(source: str, known=()):
    if len(source.encode()) > 4096:
        raise FormulaError("公式超过 4 KiB")
    allowed = set(FIELDS) | set(known)
    tokens = [(m[0].lower(), m.start(), m.end()) for m in TOKEN.finditer(source)]
    tokens.append(("", len(source), len(source)))
    index = 0
    count = 0

    def error(message, code="INVALID_FORMULA"):
        raise FormulaError(message, *tokens[index][1:], code)

    def take(expected=None):
        nonlocal index
        token = tokens[index][0]
        if not token or expected and token != expected:
            error(f"需要 {expected or '表达式'}")
        index += 1
        return token

    def node(*args):
        nonlocal count
        count += 1
        if count > 256:
            error("公式超过 256 个节点")
        return Node(*args)

    def expression(level=0, depth=1):
        if depth > 32:
            error("公式嵌套超过 32 层")
        word, start, end = tokens[index]
        take()
        if word == "(":
            result = expression(0, depth + 1)
            take(")")
        elif word in ("+", "-"):
            result = node(
                "positive" if word == "+" else "negative", (expression(3, depth + 1),)
            )
        elif word == "np" and tokens[index][0] == ".":
            take(".")
            name = "np." + take()
            if name not in NUMPY:
                raise FormulaError("未开放的 NumPy 函数", start, end)
            take("(")
            args = []
            for i in range(NUMPY[name][1]):
                if i:
                    take(",")
                args.append(expression(0, depth + 1))
            take(")")
            result = node(name, tuple(args))
        elif word in POINT + CROSS + WINDOW:
            take("(")
            args = (expression(0, depth + 1),)
            if word in PAIR:
                take(",")
                args += (expression(0, depth + 1),)
            n = 0
            if word in WINDOW:
                take(",")
                raw = tokens[index][0]
                if (
                    not raw.isdecimal()
                    or not raw.isascii()
                    or not 1 <= int(raw) <= 1250
                ):
                    error("窗口必须为 1 到 1250 的整数", "INVALID_WINDOW")
                n = int(take())
            take(")")
            result = node(word, args, n)
        elif word in allowed:
            result = node("name", (), word)
        elif word[0] in "0123456789." and word != ".":
            number = float(word)
            if not math.isfinite(number):
                raise FormulaError("数值超出范围", start, end)
            result = node("number", (), number)
        else:
            raise FormulaError(
                f"未知字段、因子或符号 {word}", start, end, "UNKNOWN_NAME"
            )
        precedence = {"+": 1, "-": 1, "*": 2, "/": 2}
        while (p := precedence.get(tokens[index][0], 0)) > level:
            op = take()
            result = node(op, (result, expression(p, depth + 1)))
        return result

    tree = expression()
    if tokens[index][0]:
        error("多余的符号")
    if not tree.names:
        error("公式需要引用数据")

    def check(item, depth):
        if depth > 32:
            error("公式树超过 32 层")
        for child in item.args:
            check(child, depth + 1)

    check(tree, 1)
    if tree.history > 2500:
        error("回看超过 2500 天")
    return tree
