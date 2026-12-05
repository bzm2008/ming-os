from decimal import Decimal
from pathlib import Path
import runpy

import pytest

APP = Path(__file__).resolve().parents[1] / "apps" / "ming-calculator"
MODULE = runpy.run_path(str(APP / "calculator.py"))
calculate = MODULE["calculate"]
display_result = MODULE["display_result"]
CalculationError = MODULE["CalculationError"]


@pytest.mark.parametrize(("expression", "answer"), [
    ("0.1+0.2", "0.3"),
    (".125 × ８", "1"),
    ("７＋（３－２）×４", "11"),
    ("2+3*4", "14"),
    ("2*3+4", "10"),
    ("12÷3÷2", "2"),
    ("-(2+3)×4", "-20"),
    ("4 + -2", "2"),
    ("(2 + 3) * (7 - 11)", "-20"),
    ("25％", "0.25"),
    ("200 × 10%", "20"),
    ("-25%", "-0.25"),
    ("-(2-2)", "0"),
    ("1E+18 * 1E+5", "1E+23"),
    ("1E-100 + 1E-100", "2E-100"),
    ("1/3", "0.3333333333333333333333333333333333"),
])
def test_everyday_decimal_calculation(expression, answer):
    result = calculate(expression)
    assert type(result) is Decimal
    assert display_result(result) == answer
    assert calculate(answer) == result


@pytest.mark.parametrize("expression", [
    "1/0", "0/0", "1/(-0)", "", "1+", "(1+2", "1+2)", ")(", "2(1+2)",
    "1..2", "1 2", "7,3", "1²", "1^2", "1\n+2", "__import__('os')",
    "sum([1])", "1E+999", "1E-999", "1E-132 / 2", "1" * 35,
    " " * 257, "(" * 30 + "1" + ")" * 30, "- " * 30 + "1", "1+" * 48 + "2",
])
def test_syntax_safety_and_resource_bounds(expression):
    with pytest.raises(CalculationError):
        calculate(expression)


def test_divide_by_zero_message():
    with pytest.raises(CalculationError, match="不能除以零"):
        calculate("24/(1-1)")


def test_desktop_entry_keeps_native_exec_and_icon():
    desktop = (APP / "ming-calculator.desktop").read_text()
    assert "Exec=/usr/bin/python3 /usr/local/lib/ming-os/ming-calculator/main.py\n" in desktop
    assert "Icon=ming-calculator\n" in desktop
    assert "Name[zh_CN]=铭算计算器\n" in desktop
    assert (APP / "ming-calculator.svg").is_file()
