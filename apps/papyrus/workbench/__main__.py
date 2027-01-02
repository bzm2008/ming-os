"""Papyrus workbench and local, versioned interface for Ming Tea."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

from .core import Library, WorkbenchError


DESIGN_COMMANDS = ("design-list", "design-get", "design-create", "design-revise",
                   "design-asset", "design-reuse", "design-export")


def dispatch_design(command, data, library):
    studio_dir = Path(__file__).resolve().parents[1] / "design-studio"
    if not studio_dir.is_dir():
        raise WorkbenchError("尚未安装 Papyrus 创作工作台。")
    sys.path.insert(0, str(studio_dir))
    try:
        from engine import Studio, render
    finally:
        sys.path.remove(str(studio_dir))
    studio = Studio(library.root / "design-studio")
    if command == "design-list":
        return {"projects": studio.list("project"), "assets": studio.list("asset")}
    if command == "design-create":
        return studio.create(data)
    identifier = data.get("id")
    if command == "design-get":
        return studio.get(identifier)
    if command == "design-revise":
        return studio.revise(identifier, data.get("rev"), data.get("document"))
    if command in ("design-asset", "design-reuse"):
        return studio.copy(identifier, "asset" if command == "design-asset" else "project")
    import os
    import stat
    import tempfile

    item = studio.get(identifier)
    fmt = data.get("format")
    if fmt not in ("html", "svg", "pdf", "png", "pptx", "mp4"):
        raise WorkbenchError("不支持的设计导出格式。")
    dest = library.exports / f"design-{identifier}-v{item['rev']}.{fmt}"
    if not dest.exists():
        blob, _ = render(item, fmt)
        with tempfile.NamedTemporaryFile(dir=library.exports, delete=False) as f:
            try:
                f.write(blob); f.flush()
                try: os.link(f.name, dest)
                except FileExistsError: pass
            finally:
                os.unlink(f.name)
    info = dest.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise WorkbenchError("设计导出路径无效。")
    return {"id": identifier, "revision": item["rev"], "format": fmt, "path": str(dest)}


def render_docx(data):
    """Render and independently reopen a DOCX in memory. Never create a library record or path."""
    import base64
    from hashlib import sha256
    from io import BytesIO
    from .export import render
    if (not isinstance(data, dict) or set(data) != {"kind", "title", "data"} or data["kind"] != "docx"
            or not isinstance(data["data"], dict) or set(data["data"]) != {"blocks"}):
        raise WorkbenchError("仅接受结构化 DOCX 草稿。")
    payload = render(data)
    from docx import Document
    actual = [p.text for p in Document(BytesIO(payload)).paragraphs]
    expected = [data["title"].strip(), *(b["text"] for b in data["data"]["blocks"])]
    if actual != expected or len(payload) > 350000:
        raise WorkbenchError("文档回读不一致或文件过大，没有保存。")
    return {"kind": "docx", "content": base64.b64encode(payload).decode(),
            "bytes": len(payload), "sha256": sha256(payload).hexdigest()}


def dispatch(command, data, library):
    if not isinstance(data, dict):
        raise WorkbenchError("接口参数必须是 JSON 对象。")
    if command == "render-docx":
        return render_docx(data)
    if command in DESIGN_COMMANDS:
        return dispatch_design(command, data, library)
    if command == "list":
        return library.list(data.get("query", ""))
    if command == "get":
        return library.get(data.get("id"))
    if command == "create":
        return library.create(data.get("kind"), data.get("title"), data.get("data"))
    if command == "propose":
        return library.propose(data.get("id"), data.get("revision"), data.get("title"), data.get("data"))
    if command == "export":
        doc = library.get(data.get("id"))
        export_path = library.exports / f'{doc["id"]}-v{doc["revision"]}.{doc["kind"]}'
        # Retries may use a previous export, never a symlink or another user's file.
        from .office import _existing_file, _private_dir
        _private_dir(library.exports)
        if data.get("revision", doc["revision"]) != doc["revision"]:
            raise WorkbenchError("草稿版本已变化，请重新预览。")
        if not _existing_file(export_path):
            from .export import save_new

            save_new(doc, export_path)
        return {"id": doc["id"], "kind": doc["kind"], "revision": doc["revision"], "path": str(export_path)}
    raise WorkbenchError("不支持的文档操作。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", choices=("ui", "account", "list", "get", "create", "propose", "export", "render-docx", *DESIGN_COMMANDS),
                        default="ui")
    parser.add_argument("--open", dest="local_file", type=Path, help="在本地界面以工作副本打开文件")
    parser.add_argument("filename", nargs="?", type=Path)
    args = parser.parse_args()
    source = args.local_file or args.filename
    if (source and args.command != "ui") or (args.local_file and args.filename):
        parser.error("只有本地界面允许指定单个文件。")
    if args.command in ("ui", "account"):
        if args.command == "ui":
            # Set the X11 identity before importing GTK, which would otherwise
            # derive it from the generic Python module entry point.
            from gi.repository import GLib
            GLib.set_prgname("papyrus-workbench")
        from .ui import main as show
        if source is not None:
            return show(account=False, source=source)
        return show(account=args.command == "account")
    try:
        raw = sys.stdin.buffer.read(256_001)
        if len(raw) > 256_000:
            raise WorkbenchError("请求过大。")
        params = json.loads(raw or b"{}")
        print(json.dumps({"version": 1, "ok": True,
                          "result": dispatch(args.command, params, None if args.command == "render-docx" else Library())}, ensure_ascii=False))
        return 0
    except (ValueError, OSError, sqlite3.Error) as error:
        print(json.dumps({"version": 1, "ok": False, "error": str(error)[:500]}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
