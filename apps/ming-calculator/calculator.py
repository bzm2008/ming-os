"""Bounded arithmetic for Ming Calculator; no Python expression evaluation."""
from decimal import Context, Decimal, DecimalException, DivisionByZero, Underflow, localcontext
import re
import unicodedata

MAX_TEXT = 256
MAX_TOKENS = 96
MAX_DEPTH = 24
PRECISION = 34
_CONTEXT = Context(prec=PRECISION, Emin=-99, Emax=99)
_NUMBER = re.compile(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?")
_TRANSLATE = str.maketrans({"×": "*", "÷": "/", "−": "-", "–": "-", "％": "%"})


class CalculationError(ValueError):
    """User-facing Chinese error; input is never interpreted as code."""


def tokens(text):
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise CalculationError("算式太长，请分开计算。")
    # Width normalization only. Compatibility characters such as ² should not
    # silently change mathematical meaning by becoming an ordinary digit.
    text = "".join(unicodedata.normalize("NFKC", c) if 0xFF01 <= ord(c) <= 0xFF5E else c
                   for c in text).translate(_TRANSLATE)
    result = []
    pos = 0
    while pos < len(text):
        if text[pos] in (" ", "\u3000", "\u00a0"):
            pos += 1
            continue
        number = _NUMBER.match(text, pos)
        if number:
            raw = number.group()
            digits = raw.lower().split("e", 1)[0].replace(".", "").lstrip("0")
            if len(digits) > PRECISION:
                raise CalculationError("一个数字最多输入 34 位。")
            result.append(("number", raw))
            pos = number.end()
        else:
            if text[pos] not in "+-*/()%":
                raise CalculationError("只支持数字、小数、括号、百分号和四则运算。")
            result.append((text[pos], ""))
            pos += 1
        if len(result) > MAX_TOKENS:
            raise CalculationError("算式太复杂，请分开计算。")
    result.append(("end", ""))
    return result


class Parser:
    def __init__(self, text):
        self.tokens = tokens(text)
        self.cursor = 0

    def look(self):
        return self.tokens[self.cursor][0]

    def advance(self):
        token = self.tokens[self.cursor]
        self.cursor += 1
        return token

    def parse(self):
        if self.look() == "end":
            raise CalculationError("请先输入算式。")
        value = self.expression(0)
        if self.look() != "end":
            raise CalculationError("算式不完整，请检查运算符或括号。")
        return value

    def expression(self, depth):
        result = self.term(depth)
        while self.look() in ("+", "-"):
            op, _ = self.advance()
            right = self.term(depth)
            result = result + right if op == "+" else result - right
        return result

    def term(self, depth):
        result = self.factor(depth)
        while self.look() in ("*", "/"):
            op, _ = self.advance()
            right = self.factor(depth)
            if op == "/" and right.is_zero():
                raise CalculationError("不能除以零。")
            result = result * right if op == "*" else result / right
        return result

    def factor(self, depth):
        if depth > MAX_DEPTH:
            raise CalculationError("括号或正负号嵌套太多。")
        if self.look() in ("+", "-"):
            op, _ = self.advance()
            value = self.factor(depth + 1)
            return value if op == "+" else -value
        if self.look() == "(":
            self.advance()
            value = self.expression(depth + 1)
            if self.look() != ")":
                raise CalculationError("缺少右括号。")
            self.advance()
        elif self.look() == "number":
            _, literal = self.advance()
            value = +Decimal(literal)
            if value.is_zero() and not Decimal(literal).is_zero():
                raise CalculationError("数字太小，超出此计算器的精度范围。")
        else:
            raise CalculationError("缺少数字或左括号。")
        if self.look() == "%":
            self.advance()
            value /= 100
        return value


def calculate(expression):
    """Evaluate with local Decimal context; caller controls display and history."""
    try:
        with localcontext(_CONTEXT) as ctx:
            ctx.traps[DivisionByZero] = True
            result = Parser(expression).parse()
            if ctx.flags[Underflow] or not result.is_finite():
                raise CalculationError("结果超出此计算器的精度范围。")
            return result
    except DivisionByZero:
        raise CalculationError("不能除以零。") from None
    except DecimalException:
        raise CalculationError("结果超出此计算器的精度范围。") from None


def display_result(value):
    if value.is_zero():
        return "0"
    with localcontext(_CONTEXT):
        normalized = value.normalize()
        # Scientific display keeps huge and tiny results compact and is
        # accepted as input, so pressing another operator can continue.
        if normalized.adjusted() >= 20 or normalized.adjusted() <= -12:
            return format(normalized, "E")
        return format(normalized, "f")
