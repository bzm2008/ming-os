"""Small AST source extraction compatibility helper for Python 3.6 tests."""
import ast


def source_segment(source, node):
    """Return node source on Python 3.6 through current Python.

    Python 3.6 has ``lineno``/``col_offset`` but no end positions.  The last
    descendant's line is the reliable statement boundary for the function and
    class nodes used by these tests; retaining that complete line is safe for
    ``textwrap.dedent`` and preserves the original test semantics.
    """
    getter = getattr(ast, "get_source_segment", None)
    if getter is not None:
        return getter(source, node)
    lines = source.splitlines(True)
    if not getattr(node, "lineno", None) or not lines:
        return None
    end_line = node.lineno
    for child in ast.walk(node):
        line = getattr(child, "lineno", None)
        if line is not None and line > end_line:
            end_line = line
    start = node.lineno - 1
    end = min(end_line, len(lines))
    selected = lines[start:end]
    if not selected:
        return None
    col = getattr(node, "col_offset", 0)
    selected[0] = selected[0][col:]
    return "".join(selected)
