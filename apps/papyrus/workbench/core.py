"""Papyrus workbench model and local document library (no network)."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import csv
import io
import json
import os
import re
import sqlite3
import uuid

KINDS = {"docx": "文字", "pptx": "演示", "xlsx": "表格", "pdf": "PDF"}
TITLE = 100
LIMIT = 180_000
ID_RE = re.compile(r"[a-f0-9]{32}")
CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]")


class WorkbenchError(ValueError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def check_string(value, maxlen, *, nonempty=False):
    if not isinstance(value, str) or len(value) > maxlen or CTRL.search(value):
        raise WorkbenchError("内容超出长度限制，或含不支持的字符。")
    if nonempty and not value.strip():
        raise WorkbenchError("标题不能为空。")
    return value


def checked_list(data, n):
    if not isinstance(data, list) or len(data) > n:
        raise WorkbenchError("内容的结构或条目数量不正确。")
    return data


def normalize(kind, title, data):
    if not isinstance(kind, str) or kind not in KINDS or not isinstance(data, dict):
        raise WorkbenchError("请选择文字、演示、表格或 PDF。")
    title = check_string(title, TITLE, nonempty=True).strip()
    if kind == "xlsx":
        columns = [check_string(c, 120) for c in checked_list(data.get("columns", []), 24)]
        rows = []
        for row in checked_list(data.get("rows", []), 600):
            row = checked_list(row, len(columns))
            for cell in row:
                if isinstance(cell, str):
                    check_string(cell, 350)
                elif type(cell) not in (int, float, bool, type(None)) or (
                        type(cell) in (int, float) and not -1e14 <= cell <= 1e14):
                    raise WorkbenchError("表格中只能使用文本、数字、布尔值或空白。")
            rows.append(row)
        totals = checked_list(data.get("totals", []), 24)
        if any(type(i) is not int or i < 0 or i >= len(columns) for i in totals):
            raise WorkbenchError("合计列超出范围。")
        clean = {"columns": columns, "rows": rows, "totals": sorted(set(totals))}
    elif kind == "pptx":
        slides = []
        for slide in checked_list(data.get("slides", []), 30):
            if not isinstance(slide, dict):
                raise WorkbenchError("演示页格式不正确。")
            slides.append({
                "title": check_string(slide.get("title", ""), 100),
                "bullets": [check_string(x, 160) for x in checked_list(slide.get("bullets", []), 8)],
            })
        clean = {"slides": slides}
    else:
        blocks = []
        for block in checked_list(data.get("blocks", []), 300):
            if not isinstance(block, dict) or block.get("style") not in ("heading", "paragraph"):
                raise WorkbenchError("文字段落格式不正确。")
            blocks.append({"style": block["style"], "text": check_string(block.get("text"), 2500)})
        clean = {"blocks": blocks}
    if len(json.dumps(clean, ensure_ascii=False).encode("utf-8")) > LIMIT:
        raise WorkbenchError("文档草稿过大。")
    return title, clean


def blank(kind):
    return {
        "docx": {"blocks": []}, "pdf": {"blocks": []},
        "pptx": {"slides": [{"title": "", "bullets": []}]},
        "xlsx": {"columns": ["项目", "金额"], "rows": [], "totals": [1]},
    }[kind]


def as_text(kind, data):
    if kind == "xlsx":
        buffer = io.StringIO()
        writer = csv.writer(buffer, delimiter="\t", lineterminator="\n")
        writer.writerow(data["columns"])
        writer.writerows(data["rows"])
        return buffer.getvalue().removesuffix("\n")
    if kind == "pptx":
        return "\n---\n".join("\n".join([s["title"], *s["bullets"]]) for s in data["slides"])
    return "\n".join(("# " if b["style"] == "heading" else "") + b["text"] for b in data["blocks"])


def from_text(kind, value, totals=(), *, previous=None):
    if len(value.encode("utf-8")) > LIMIT:
        raise WorkbenchError("文档草稿过大。")
    if kind == "xlsx":
        table = list(csv.reader(io.StringIO(value + "\n"), delimiter="\t", strict=True))
        original = previous["rows"] if previous else []
        columns = table[0] if table else []
        def cell(text, i, j):
            # Editing a neighbouring field must not turn imported codes, booleans
            # or blanks into numbers/strings just because TSV lost their type.
            if i < len(original) and j < len(original[i]):
                old = original[i][j]
                if text == ("" if old is None else str(old)):
                    return old
            if re.fullmatch(r"-?(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,8})?", text):
                return float(text) if "." in text else int(text)
            return text
        return {"columns": columns, "rows": [[cell(x, i, j) for j, x in enumerate(row)]
                                            for i, row in enumerate(table[1:])],
                "totals": [x for x in totals if x < len(columns)]}
    if kind == "pptx":
        sections = [x.splitlines() for x in re.split(r"\n[ \t]*---[ \t]*\n", value)]
        return {"slides": [{"title": s[0], "bullets": [x for x in s[1:] if x.strip()]}
                           for s in sections if s]}
    return {"blocks": [{"style": "heading" if line.startswith("# ") else "paragraph",
                        "text": line[2:] if line.startswith("# ") else line} for line in value.splitlines()]}


class Library:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else (
            Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "ming-papyrus")
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.exports = self.root / "exports"
        self.exports.mkdir(mode=0o700, exist_ok=True)
        self.db = self.root / "library.sqlite3"
        fd = os.open(self.db, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with closing(self.connect()) as c, c:
            c.execute("CREATE TABLE IF NOT EXISTS docs (id TEXT PRIMARY KEY, kind TEXT, title TEXT, data TEXT, "
                      "revision INTEGER, updated TEXT)")
            c.execute("CREATE TABLE IF NOT EXISTS proposals (id TEXT PRIMARY KEY, doc_id TEXT, revision INTEGER, "
                      "title TEXT, data TEXT, created TEXT)")

    def connect(self):
        c = sqlite3.connect(self.db, timeout=6)
        c.row_factory = sqlite3.Row
        return c

    @staticmethod
    def unpack(record):
        if record is None:
            raise WorkbenchError("找不到该文档。")
        result = dict(record)
        if "data" in result:
            result["data"] = json.loads(result["data"])
        return result

    @staticmethod
    def id_guard(doc_id):
        if not isinstance(doc_id, str) or not ID_RE.fullmatch(doc_id):
            raise WorkbenchError("文档编号无效。")

    def list(self, query="", *, kind=None):
        query = check_string(query, 120)
        # instr uses literal substring semantics: % and _ are ordinary characters.
        with closing(self.connect()) as c:
            return [self.unpack(x) for x in c.execute(
                "SELECT id,kind,title,revision,updated FROM docs WHERE (instr(lower(title),lower(?))>0 OR ?='') "
                "AND (? IS NULL OR kind=?) "
                "ORDER BY updated DESC,id LIMIT 250", (query, query, kind, kind))]

    def get(self, doc_id):
        self.id_guard(doc_id)
        with closing(self.connect()) as c:
            return self.unpack(c.execute("SELECT * FROM docs WHERE id=?", (doc_id,)).fetchone())

    def create(self, kind, title, data):
        title, data = normalize(kind, title, data)
        doc_id = uuid.uuid4().hex
        with closing(self.connect()) as c, c:
            c.execute("INSERT INTO docs VALUES (?,?,?,?,?,?)",
                      (doc_id, kind, title, json.dumps(data, ensure_ascii=False), 1, now()))
        return self.get(doc_id)

    def revise(self, doc_id, revision, title, data):
        current = self.get(doc_id)
        if type(revision) is not int or revision < 1:
            raise WorkbenchError("文档版本无效。")
        title, data = normalize(current["kind"], title, data)
        with closing(self.connect()) as c, c:
            result = c.execute("UPDATE docs SET title=?,data=?,revision=revision+1,updated=? WHERE id=? AND revision=?",
                               (title, json.dumps(data, ensure_ascii=False), now(), doc_id, revision))
            if result.rowcount != 1:
                raise WorkbenchError("文档已在别处更新。请重新打开，避免覆盖较新的内容。")
        return self.get(doc_id)

    def propose(self, doc_id, revision, title, data):
        current = self.get(doc_id)
        if revision != current["revision"] or type(revision) is not int:
            raise WorkbenchError("文档已更新，请先重新读取。")
        title, data = normalize(current["kind"], title, data)
        proposal_id = uuid.uuid4().hex
        with closing(self.connect()) as c, c:
            c.execute("INSERT INTO proposals VALUES (?,?,?,?,?,?)",
                      (proposal_id, doc_id, revision, title, json.dumps(data, ensure_ascii=False), now()))
        return {"id": proposal_id, "doc_id": doc_id, "revision": revision, "state": "waiting_review"}

    def proposals(self, doc_id):
        self.id_guard(doc_id)
        with closing(self.connect()) as c:
            return [self.unpack(x) for x in c.execute(
                "SELECT * FROM proposals WHERE doc_id=? ORDER BY created DESC, rowid DESC LIMIT 30", (doc_id,))]

    def apply_proposal(self, doc_id, proposal_id):
        self.id_guard(doc_id)
        self.id_guard(proposal_id)
        with closing(self.connect()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            p = self.unpack(c.execute("SELECT * FROM proposals WHERE id=? AND doc_id=?",
                                      (proposal_id, doc_id)).fetchone())
            result = c.execute("UPDATE docs SET title=?,data=?,revision=revision+1,updated=? WHERE id=? AND revision=?",
                               (p["title"], json.dumps(p["data"], ensure_ascii=False), now(), doc_id, p["revision"]))
            if result.rowcount != 1:
                raise WorkbenchError("这份建议基于旧版本，不能覆盖新内容。")
            c.execute("DELETE FROM proposals WHERE id=? AND doc_id=?", (proposal_id, doc_id))
        return self.get(doc_id)
