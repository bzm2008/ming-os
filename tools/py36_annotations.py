#!/usr/bin/env python3
"""把 Python 3.7+ 的注解语法降级到 3.6 可编译。

只重写**注解源码片段**（用 AST 的 col_offset/end_col_offset 定位），
文件其余部分（注释、格式、docstring）一个字节都不动。

转换规则：
    list[X]        → List[X]
    dict[K, V]     → Dict[K, V]
    tuple[...]     → Tuple[...]
    set[X]         → Set[X]
    frozenset[X]   → FrozenSet[X]
    type[X]        → Type[X]
    X | Y          → Union[X, Y]
    X | None       → Optional[X]

然后删掉 `from __future__ import annotations`，并按需补 typing import。

用法：
    python3 tools/py36_annotations.py <file> [<file> ...]
    python3 tools/py36_annotations.py --check <file> ...   # 只报告不改
"""

import ast
import io
import pathlib
import sys
import tokenize
import typing

SUBSCRIPT_MAP = {
    "list": "List",
    "dict": "Dict",
    "tuple": "Tuple",
    "set": "Set",
    "frozenset": "FrozenSet",
    "type": "Type",
}
NEEDED = set()


def _collect_annotation_nodes(tree):
    """收集所有真正的注解节点（函数签名 / AnnAssign）。"""
    out = []

    def add(node):
        if node is not None:
            out.append(node)

    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = n.args
            args = list(getattr(a, "posonlyargs", [])) + list(a.args) + list(a.kwonlyargs)
            if a.vararg:
                args.append(a.vararg)
            if a.kwarg:
                args.append(a.kwarg)
            for arg in args:
                add(getattr(arg, "annotation", None))
            add(n.returns)
        elif isinstance(n, ast.AnnAssign):
            # 只处理**非局部**的（模块级 / 类级）—— 函数体内的局部注解
            # 在 3.6 上本来就不会被求值（PEP 526），改了反而扩大 diff。
            parent_local = False
            add(n.annotation) if not parent_local else None
    return out


def _is_local_annassign(tree):
    """找出位于函数体内部的 AnnAssign，这些不用改。"""
    local = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for child in ast.walk(n):
                if isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                    # 只有**简单名字**的局部注解才不求值（PEP 526）。
                    # `self.x: T = ...` / `a[0]: T = ...` 这类复杂 target
                    # **会求值**，3.6 上照样 TypeError —— 必须处理。
                    local.add(id(child))
    # 注意：函数自己的签名里的注解不在 AnnAssign 里，不受影响
    return local


def _render(node):
    """把一个注解节点渲染成 3.6 可用的源码字符串。"""
    if isinstance(node, ast.Subscript):
        if isinstance(node.value, ast.Name) and node.value.id in SUBSCRIPT_MAP:
            inner = _render_slice(node.slice)
            NEEDED.add(SUBSCRIPT_MAP[node.value.id])
            return "%s[%s]" % (SUBSCRIPT_MAP[node.value.id], inner)
        base = _render(node.value)
        return "%s[%s]" % (base, _render_slice(node.slice))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left = _render(node.left)
        right = _render(node.right)
        if right == "None":
            NEEDED.add("Optional")
            return "Optional[%s]" % left
        if left == "None":
            NEEDED.add("Optional")
            return "Optional[%s]" % right
        NEEDED.add("Union")
        return "Union[%s, %s]" % (left, right)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return _render(node.value) + "." + node.attr
    if isinstance(node, ast.Constant):
        if node.value is None:
            return "None"
        return repr(node.value)
    if isinstance(node, ast.List):
        # `Callable[[str | os.PathLike[str]], X]` —— 参数列表是 ast.List，
        # 里面的 `|` 也得降级，否则 Mac 上解析得过、3.6 运行时炸。
        return "[%s]" % ", ".join(_render(e) or "object" for e in node.elts)
    if isinstance(node, ast.Tuple):
        return "(%s)" % ", ".join(_render(e) or "object" for e in node.elts)
    if isinstance(node, ast.Index):          # py3.8 兼容
        return _render(node.value)
    # 其它（字符串注解、Call 等）原样交给 ast.unparse 兜底
    try:
        return ast.unparse(node)
    except Exception:
        return None


def _render_slice(sl):
    if isinstance(sl, ast.Tuple):
        return ", ".join(_render(e) or "object" for e in sl.elts)
    if isinstance(sl, ast.Index):            # 3.8
        return _render(sl.value) or "object"
    return _render(sl) or "object"


def process(path, check_only=False):
    p = pathlib.Path(path)
    src = p.read_text()
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return ("skip", "SyntaxError: %s" % exc)

    NEEDED.clear()
    local = _is_local_annassign(tree)
    edits = []          # (start, end, replacement)

    for n in ast.walk(tree):
        if isinstance(n, ast.AnnAssign) and id(n) in local:
            continue
        targets = []
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = n.args
            args = list(getattr(a, "posonlyargs", [])) + list(a.args) + list(a.kwonlyargs)
            if a.vararg:
                args.append(a.vararg)
            if a.kwarg:
                args.append(a.kwarg)
            for arg in args:
                if getattr(arg, "annotation", None) is not None:
                    targets.append(arg.annotation)
            if n.returns is not None:
                targets.append(n.returns)
        elif isinstance(n, ast.AnnAssign):
            targets.append(n.annotation)
        for ann in targets:
            new = _render(ann)
            if new is None:
                continue
            old = ast.get_source_segment(src, ann)
            if old is None or old.strip() == new.strip():
                continue
            edits.append((ann.col_offset, ann.end_col_offset, new))

    # 按偏移从后往前改，前面的偏移不失效
    lines = src.splitlines(keepends=True)
    # 把 (行,列) 转成绝对偏移
    starts = [0]
    for ln in lines:
        starts.append(starts[-1] + len(ln))

    def abs_off(lineno, col):
        return starts[lineno - 1] + col

    # 需要 lineno：ast 节点的 col_offset 是相对所在行的
    # 重新收集带行号的
    edits2 = []
    for n in ast.walk(tree):
        if isinstance(n, ast.AnnAssign) and id(n) in local:
            continue
        targets = []
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = n.args
            args = list(getattr(a, "posonlyargs", [])) + list(a.args) + list(a.kwonlyargs)
            if a.vararg:
                args.append(a.vararg)
            if a.kwarg:
                args.append(a.kwarg)
            for arg in args:
                if getattr(arg, "annotation", None) is not None:
                    targets.append(arg.annotation)
            if n.returns is not None:
                targets.append(n.returns)
        elif isinstance(n, ast.AnnAssign):
            targets.append(n.annotation)
        for ann in targets:
            seg = ast.get_source_segment(src, ann)
            if seg is None:
                continue
            # 已经是字符串注解（"..."）就跳过
            if seg.lstrip().startswith(("'", '"')):
                continue
            # 只处理**在 3.6 上会炸**的注解：内置泛型下标 或 PEP 604 联合
            risky = False
            for sub in ast.walk(ann):
                if isinstance(sub, ast.Subscript) and isinstance(sub.value, ast.Name) \
                        and sub.value.id in SUBSCRIPT_MAP:
                    risky = True
                if isinstance(sub, ast.Subscript) and isinstance(sub.value, ast.Attribute) \
                        and sub.value.attr in SUBSCRIPT_MAP:
                    risky = True
                if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
                    risky = True
            if not risky:
                continue
            # 整个注解加双引号 → PEP 563 语义，3.6 上只是字符串，永不求值
            quoted = '"' + seg.replace('"', '\\"') + '"'
            edits2.append((abs_off(ann.lineno, ann.col_offset),
                           abs_off(ann.end_lineno, ann.end_col_offset), quoted))

    if not edits2:
        return ("clean", "无需改写")

    edits2.sort(key=lambda x: x[0], reverse=True)
    out = src
    for s, e, rep in edits2:
        out = out[:s] + rep + out[e:]

    # 删 future import
    removed_future = False
    keep = []
    for ln in out.splitlines(keepends=True):
        if ln.strip() == "from __future__ import annotations":
            removed_future = True
            continue
        keep.append(ln)
    out = "".join(keep)

    # 补 typing import
    if False:  # 不再注入 typing（改用字符串注解）
        existing = set()
        for ln in out.splitlines():
            if ln.startswith("from typing import") or ln.startswith("import typing"):
                for part in ln.split("import", 1)[1].split(","):
                    existing.add(part.strip())
        missing = sorted(NEEDED - existing)
        if missing:
            names = ", ".join(sorted(NEEDED))
            import_line = "from typing import %s\n" % names
            lines2 = out.splitlines(keepends=True)
            insert_at = 0
            for i, ln in enumerate(lines2):
                s = ln.strip()
                if s.startswith("#") or s.startswith('"""') or s.startswith("'''") or not s:
                    insert_at = i + 1
                    continue
                break
            # 跳过模块 docstring 块
            in_doc = False
            for i, ln in enumerate(lines2):
                s = ln.strip()
                if not in_doc and (s.startswith('"""') or s.startswith("'''")):
                    q = s[:3]
                    in_doc = not (s.endswith(q) and len(s) > 3)
                    insert_at = i + 1
                    continue
                if in_doc:
                    if s.endswith('"""') or s.endswith("'''"):
                        in_doc = False
                    insert_at = i + 1
                    continue
                if s.startswith("#") or not s:
                    insert_at = i + 1
                    continue
                break
            lines2.insert(insert_at, import_line)
            out = "".join(lines2)

    if check_only:
        return ("would-change", "%d 处注解 + future import" % len(edits2))

    p.write_text(out)
    return ("changed",
            "%d 处注解改写%s" % (len(edits2), "，删 future import" if removed_future else ""))


def main(argv):
    check = "--check" in argv
    files = [a for a in argv[1:] if not a.startswith("--")]
    for f in files:
        status, msg = process(f, check_only=check)
        mark = {"changed": "✅", "would-change": "→", "clean": "—", "skip": "⏭"}[status]
        print("  %s %-46s %s" % (mark, pathlib.Path(f).name, msg))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
