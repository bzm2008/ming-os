"""Python 3.6 兼容性护栏。

为什么要有这个文件：**同一类 bug 今晚撞了 4 次**。

    ① shell:    `subprocess.run(capture_output=)`      —— 3.7+
    ② oobe:     `from __future__ import annotations`   —— 3.7+
    ③ tokens:   `from __future__ import annotations`   —— 3.7+（4 个文件）
    ④ 全仓扫描: 11 个文件带 future import / 2 个 walrus —— 3.8+

**每撞一次，某个功能在验证机上就完全不可用，而且"Mac 上跑得好好的"。**

验证机（`scallion-admin-prod`）是 **Python 3.6.8**，而且是**唯一带 `gi`（PyGObject）的
Python** —— 3.8/3.11 虽然存在，但没有 gi 绑定，所以 GUI 验证只能用它。

⇒ 3.6 兼容不是"顺手支持一下"，是**验证链路的硬前提**。

这些测试在 Mac（3.9）上跑，用 AST + 正则检查**源码里的模式**，
不需要真的用 3.6 解释器。真 3.6 编译由 `gate-beta.sh` 做（在验证机上）。
"""
import ast
import pathlib
import re
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
#: 要扫的目录（相对仓库根）
SCAN_DIRS = ("desktop", "assets", "tests", "tools")
#: 不扫的路径片段
SKIP_PARTS = ("node_modules", ".git", "__pycache__", "/tests/fixtures/")

#: 3.7+ 才有的 `from __future__` 特性
FUTURE_37 = "annotations"

#: 3.7+ 的关键字参数（运行期崩，不是语法错，最难发现）
KWARG_37 = (
    ("capt" + "ure_output", "3.7+，用 stdout=PIPE, stderr=PIPE"),
    ("text=True", "3.7+，用 universal_newlines=True"),
)

#: 3.9+ 的字符串方法
STR_39 = ("removeprefix", "removesuffix")


def _iter_py():
    me = pathlib.Path(__file__).resolve()
    for d in SCAN_DIRS:
        root = REPO / d
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*.py")):
            s = str(p)
            if any(skip in s for skip in SKIP_PARTS):
                continue
            if p.resolve() == me:      # 护栏自己不是产品代码
                continue
            yield p


def _strip_comments_and_docstrings(src):
    """去掉注释和 docstring —— 否则"说明这个 bug 的注释"会把护栏自己骗过去。

    今晚的真实教训：oobe 的护栏就因为这个把自己 `skipTest` 掉了，
    因为**解释 bug 的注释里写着 `gettext`**。
    """
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return src          # 解析不了就退化成原文，宁可多报
    doc_lines = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                d = body[0]
                doc_lines.update(range(d.lineno, (d.end_lineno or d.lineno) + 1))
    out = []
    for i, ln in enumerate(src.splitlines(), 1):
        if i in doc_lines:
            continue
        code = ln.split("#", 1)[0] if not re.search(r"['\"].*#", ln) else ln
        out.append(code)
    return "\n".join(out)


class Python36SyntaxTests(unittest.TestCase):
    """语法级：这些模式会让**整个文件**在 3.6 上 SyntaxError。"""

    def test_no_future_annotations(self):
        """`from __future__ import annotations` 是 3.7+。

        今晚 4 个文件栽在这上面。修法是**把受影响的注解加引号**
        （PEP 563 语义，3.6 上永不求值），而不是删掉 future import 就完事
        —— 那样注解会被求值，`list[str]` 在 3.6 上照样 TypeError。
        """
        bad = []
        for p in _iter_py():
            for i, ln in enumerate(p.read_text(errors="replace").splitlines(), 1):
                s = ln.strip()
                if s.startswith("#"):
                    continue
                if s == "from __future__ import annotations":
                    bad.append("%s:%d" % (p.relative_to(REPO), i))
        self.assertEqual(bad, [], "3.7+ 的 future import（3.6 上 SyntaxError）：\n  " + "\n  ".join(bad))

    def test_no_walrus_operator(self):
        """海象运算符 `:=` 是 3.8+。

        注意：字典字面量 `{k: v}` 和文字里的 `:=` 不是运算符 ——
        所以用 AST 判，不用 grep。
        """
        bad = []
        for p in _iter_py():
            src = p.read_text(errors="replace")
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            walrus = getattr(ast, "NamedExpr", None)
            if walrus is None:          # 3.7 及更早的 ast 没有这个节点
                continue
            for node in ast.walk(tree):
                if isinstance(node, walrus):
                    bad.append("%s:%d" % (p.relative_to(REPO), node.lineno))
        self.assertEqual(bad, [], "3.8+ 的海象运算符（3.6 上 SyntaxError）：\n  " + "\n  ".join(bad))

    def test_no_modern_annotation_syntax_outside_strings(self):
        """未加引号的 `list[str]` / `X | None` 注解是 3.9+/3.10+。

        3.6 上会在 **def/class 定义时**求值 → `TypeError`，比 SyntaxError 更难发现。
        **字符串注解（`"list[str]"`）是允许的** —— 那正是修法。
        """
        BUILTIN_GENERICS = {"list", "dict", "tuple", "set", "frozenset", "type"}
        bad = []

        def annotation_nodes(tree):
            for n in ast.walk(tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    a = n.args
                    args = list(getattr(a, "posonlyargs", [])) + list(a.args) + list(a.kwonlyargs)
                    if a.vararg:
                        args.append(a.vararg)
                    if a.kwarg:
                        args.append(a.kwarg)
                    for arg in args:
                        if getattr(arg, "annotation", None) is not None:
                            yield arg.annotation
                    if n.returns is not None:
                        yield n.returns
                elif isinstance(n, ast.AnnAssign) and n.annotation is not None:
                    yield n.annotation

        for p in _iter_py():
            src = p.read_text(errors="replace")
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            # PEP 526：**函数体内、target 是简单名字**的注解不求值（3.6 安全）。
            # 但签名注解、`self.x: T`、`a[0]: T`、模块/类级注解**都会求值**。
            local = set()
            for n in ast.walk(tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    for c in ast.walk(n):
                        if isinstance(c, ast.AnnAssign) and isinstance(c.target, ast.Name):
                            local.add(id(c))
            # 过滤掉安全的局部简单名字注解
            safe_anns = set()
            for n in ast.walk(tree):
                if isinstance(n, ast.AnnAssign) and id(n) in local:
                    safe_anns.add(id(n.annotation))
            for ann in annotation_nodes(tree):
                if id(ann) in safe_anns:
                    continue
                # 字符串注解：跳过
                if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
                    continue
                for sub in ast.walk(ann):
                    if isinstance(sub, ast.Subscript) and isinstance(sub.value, ast.Name) \
                            and sub.value.id in BUILTIN_GENERICS:
                        bad.append("%s:%d 内置泛型下标 %s[...]（应加引号）"
                                   % (p.relative_to(REPO), sub.lineno, sub.value.id))
                if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
                    bad.append("%s:%d PEP 604 联合 X|Y（应加引号）"
                               % (p.relative_to(REPO), ann.lineno))
        self.assertEqual(bad, [], "3.9+/3.10+ 注解写法（3.6 上 TypeError）：\n  " + "\n  ".join(bad))


class Python36RuntimeTests(unittest.TestCase):
    """运行期 API：语法能过、跑起来才崩。"""

    def test_no_subprocess_capture_output(self):
        """`subprocess.run(capture_output=)` 是 3.7+。"""
        bad = []
        for p in _iter_py():
            code = _strip_comments_and_docstrings(p.read_text(errors="replace"))
            for i, ln in enumerate(code.splitlines(), 1):
                for kw, why in KWARG_37:
                    if kw in ln and ("subprocess" in ln or "run(" in ln or "Popen" in ln
                                     or ".check_output(" in ln or "call(" in ln):
                        bad.append("%s:%d %s —— %s" % (p.relative_to(REPO), i, kw, why))
        self.assertEqual(bad, [], "3.7+ 的 subprocess 关键字参数：\n  " + "\n  ".join(bad))

    def test_no_39_string_methods(self):
        """`str.removeprefix` / `removesuffix` 是 3.9+。"""
        bad = []
        for p in _iter_py():
            code = _strip_comments_and_docstrings(p.read_text(errors="replace"))
            for i, ln in enumerate(code.splitlines(), 1):
                for m in STR_39:
                    if re.search(r"\.\s*%s\s*\(" % m, ln):
                        bad.append("%s:%d .%s() —— 3.9+" % (p.relative_to(REPO), i, m))
        self.assertEqual(bad, [], "3.9+ 的字符串方法：\n  " + "\n  ".join(bad))


class VerifyHostFactTests(unittest.TestCase):
    """把"为什么必须支持 3.6"钉成测试 —— 防止有人哪天把护栏删了。"""

    def test_tokens_gen_is_36_clean(self):
        """`ming-tokens-gen` 必须能在 3.6 上跑。

        它是 tokens/主题/关怀模式**唯一的**生成入口。它一崩，
        所有 GUI 组件都拿不到 Tokens，界面静默退化成 GTK 默认样式
        （今晚就是这样：主题一整晚都没生效，而所有测试都是绿的）。
        """
        gen = REPO / "desktop" / "lib" / "ming-tokens-gen"
        self.assertTrue(gen.exists(), "ming-tokens-gen 不见了")
        # 它和它 import 的 ming_tokens 包都不能有 3.7+ 语法
        for p in [gen] + sorted((REPO / "desktop" / "lib" / "ming_tokens").rglob("*.py")):
            src = p.read_text(errors="replace")
            for i, ln in enumerate(src.splitlines(), 1):
                if ln.strip() == "from __future__ import annotations":
                    self.fail("%s:%d 有 3.7+ 的 future import，3.6 上 tokens-gen 会崩"
                              % (p.relative_to(REPO), i))


if __name__ == "__main__":
    unittest.main()
