"""Read shell syntax only. Never export code, identifiers, variable values or operands."""
import json
import re
import subprocess

VERBS = frozenset("rm rmdir unlink mv cp install chmod chown kill killall pkill su sudo runuser "
                  "update-alternatives exit return mkdir ln xdg-desktop-menu".split())
MODES = frozenset("install configure upgrade remove purge abort-upgrade failed-upgrade deconfigure".split())


def literal(word):
    parts = word.get("Parts", [])
    if len(parts) == 1 and parts[0].get("Type") in ("Lit", "SglQuoted"):
        return parts[0].get("Value", "")
    return ""


def branch_summary(raw, tree):
    calls = []
    count = 0

    def span(node):
        a, b = node["Pos"]["Offset"], node["End"]["Offset"]
        if not (type(a) is int and type(b) is int and 0 <= a <= b <= len(raw)):
            raise ValueError("invalid source span")
        return raw[a:b]

    def line(node):
        pos = node["Pos"]["Line"]
        if type(pos) is not int or not 0 < pos <= raw.count(b"\n") + 1:
            raise ValueError("invalid source line")
        return pos

    def walk(node, guards=(), function=None):
        nonlocal count
        if isinstance(node, list):
            for elem in node:
                walk(elem, guards, function)
            return
        if not isinstance(node, dict):
            return
        count += 1
        if count > 60000 or len(guards) > 40:
            raise ValueError("syntax bounds")
        kind = node.get("Type")
        if kind == "FuncDecl":
            function = line(node)
        if kind == "IfClause":
            cond = node.get("Cond") or []
            if not cond:
                walk(node.get("Then"), guards, function)
                return
            condition = b" ".join(span(s) for s in cond)
            words = set(re.findall(r"(?<![\w-])[a-z-]+(?![\w-])",condition.decode("utf-8","replace")))
            tags = sorted(words & MODES)
            info = dict(line=line(node), terms=tags, positional=bool(re.search(rb"\$(?:1\b|\{1\})",condition)),
                        existence=bool(re.search(rb"\s-[efdxL]\s",condition)))
            walk(cond,guards,function)
            for key in ("Then","Else"):
                child = node.get(key)
                if key=="Else" and type(child) is dict and "Then" in child:
                    child=dict(child,Type="IfClause")
                walk(child,guards+(dict(info,arm=key.lower()),),function)
            return
        if kind == "CallExpr" and node.get("Args"):
            cmd = literal(node["Args"][0]).rsplit("/",1)[-1]
            if cmd in VERBS:
                body = span(node)
                calls.append(dict(line=line(node),command=cmd,guards=list(guards),function_line=function,
                                  variable_operand=b"$" in body,desktop_reference=b".desktop" in body,
                                  recursive=cmd in ("rm","chown","chmod","cp") and
                                  bool(re.search(rb"\s-[A-Za-z]*[rR]",body))))
        for key, child in node.items():
            if key not in ("Pos","End","Comments"):
                walk(child,guards,function)
    walk(tree)
    if not calls or len(calls)>512:
        raise ValueError("missing or excessive recognized operations")
    return dict(parser="shfmt",static_only=True,control_flow_proven=False,operations=calls)


def parse(raw):
    if not 0<len(raw)<=524288:
        raise ValueError("unexpected length")
    result = subprocess.run(["/usr/bin/shfmt","-ln","bash","--to-json"], input=raw,
                            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=10,check=True)
    if len(result.stdout)>32*1024**2:
        raise ValueError("unexpected syntax size")
    return branch_summary(raw,json.loads(result.stdout))


def check_parser():
    example=b'if [ "$1" = upgrade ]; then\n rm -rf "$HOME/EXAMPLE"\nelse\n cp test.desktop "$HOME"\nfi\n'
    out=parse(example)
    first,second=out["operations"]
    if (first["command"]!="rm" or first["line"]!=2 or not first["recursive"]
            or first["guards"]!=[dict(line=1,terms=["upgrade"],positional=True,existence=False,arm="then")]
            or second["command"]!="cp" or second["guards"][0]["arm"]!="else"
            or not second["desktop_reference"] or "EXAMPLE" in json.dumps(out)):
        raise ValueError("unexpected parser schema")
