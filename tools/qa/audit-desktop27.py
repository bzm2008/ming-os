#!/usr/bin/env python3
"""Inventory Xfce references and optionally check a Ming 27 rootfs."""

import argparse
import json
import os
from pathlib import Path
import re
import stat


SCAN_ROOTS = ("build_onion_os.sh", "modules", "assets", "desktop")
CATEGORIES = ("source", "cleanup_or_compatibility", "documentation", "tests")
RETIRED = re.compile(
    r"(?:task-xfce-desktop|xfce4(?:-[a-z0-9+-]+)?|xfdesktop4?(?:-data)?|xfwm4(?:-themes)?|"
    r"xfconf|libxfconf(?:-[a-z0-9+-]+)|libxfce4[a-z0-9+-]+|thunar(?:-[a-z0-9+-]+)?|"
    r"libthunar[a-z0-9+-]+|plank(?:-data)?|libplank[a-z0-9+-]+)"
)
RETIRED_SESSION = re.compile(
    r"(?<![a-z0-9-])(?:startxfce4|xfce(?:-x11|-wayland)?|xfce4(?:-[a-z0-9+-]+)?|"
    r"xfwm4|xfdesktop4?|xfconf(?:-query)?|thunar|plank)(?![a-z0-9-])", re.IGNORECASE,
)
REFERENCES = re.compile(
    r"(?<![a-z0-9])(?:[a-z0-9-]*xfce[a-z0-9-]*|startxfce4|xfconf(?:-query)?|"
    r"libxfconf[a-z0-9-]*|xfwm4|xfdesktop4?|xfsettingsd|xflock4|xfrun4|"
    r"(?:lib)?thunar[a-z0-9-]*|(?:lib)?plank[a-z0-9-]*|"
    r"(?:lib)?garcon[a-z0-9-]*|tumbler[a-z0-9-]*|libexo[a-z0-9-]*|exo-(?:open|utils))"
    r"(?![a-z0-9])", re.IGNORECASE,
)
CLEANUP = re.compile(
    r"\b(?:purge|autoremove|unlink|rm|pkill|killall|require_absent|"
    r"cleanup|retired|legacy|compat(?:ibility)?|migrat(?:e|ion)|fallback|obsolete)\b"
    r"|(?:cleanup|retired|legacy|compat|migration|fallback)_|(?:^|\s)--quit\b", re.IGNORECASE,
)
SESSION_DIRS = (
    "usr/share/xsessions", "usr/share/wayland-sessions", "usr/local/share/xsessions",
    "usr/local/share/wayland-sessions", "usr/share/lightdm/sessions", "etc/X11/sessions",
)


def read_text(path):
    with path.open("rb") as source:
        initial = source.read(4096)
        if b"\0" in initial:
            return None
        return (initial + source.read()).decode("utf-8")


def scan_files(root, errors):
    def record_error(error):
        errors.append(f"Cannot scan repository directory: {error}")

    for relative in SCAN_ROOTS:
        path = root / relative
        if path.is_symlink():
            continue
        if path.is_file():
            yield path
        elif path.is_dir():
            for directory, directories, files in os.walk(path, onerror=record_error):
                parent = Path(directory)
                directories[:] = sorted(name for name in directories if not name.startswith(".")
                                         and name != "__pycache__" and not (parent / name).is_symlink())
                for name in sorted(files):
                    candidate = parent / name
                    if not candidate.is_symlink() and candidate.is_file():
                        yield candidate


def source_references(root):
    references = {category: [] for category in CATEGORIES}
    errors = []
    for path in scan_files(root, errors):
        relative = path.relative_to(root)
        is_test = (bool({"test", "tests"} & set(relative.parts[:-1]))
                   or path.name.startswith(("test_", "test-")))
        is_doc = (path.suffix.lower() in {".md", ".rst", ".adoc"}
                  or path.name.lower().startswith(("readme", "changelog"))
                  or bool({"doc", "docs"} & set(relative.parts[:-1])))
        hash_comments = path.suffix.lower() not in {".c", ".cc", ".cpp", ".h", ".hpp", ".css"}
        try:
            document = read_text(path)
        except UnicodeDecodeError:
            continue
        except OSError as error:
            errors.append(f"Cannot read {relative}: {error}")
            continue
        cleanup_continues = False
        for number, line in enumerate((document or "").splitlines(), 1):
            content = line.strip()
            cleanup = cleanup_continues or bool(CLEANUP.search(content))
            cleanup_continues = cleanup and content.endswith("\\")
            matches = sorted({match.group().lower() for match in REFERENCES.finditer(content)})
            if not matches:
                continue
            if is_test:
                category = "tests"
            elif (is_doc or content.startswith(("//", "/*", "* ", "<!--"))
                  or (hash_comments and content.startswith("#"))):
                category = "documentation"
            elif cleanup:
                category = "cleanup_or_compatibility"
            else:
                category = "source"
            references[category].append({
                "path": relative.as_posix(), "line": number, "matches": matches, "text": content,
            })
    return references, errors


def rootfs_path(root, relative):
    path = (root / relative).resolve()
    try:
        path.relative_to(root)
    except ValueError as error:
        raise ValueError(f"Path escapes rootfs: {relative}") from error
    return path


def retired_packages(status_path):
    text = status_path.read_text(encoding="utf-8")
    for paragraph in re.split(r"\n[ \t]*\n", text):
        fields = {}
        for line in paragraph.splitlines():
            if not line.startswith((" ", "\t")):
                key, _, value = line.partition(":")
                fields[key.lower()] = value.strip()
        package = fields.get("package", "").lower()
        if not RETIRED.fullmatch(package.split(":", 1)[0]):
            continue
        status = fields.get("status", "").lower().split()
        if len(status) != 3 or status[-1] not in {"not-installed", "config-files"}:
            yield {"package": package, "status": " ".join(status) or "missing"}


def session_reference(path, launcher_name):
    if RETIRED_SESSION.search(Path(launcher_name).stem):
        return launcher_name
    section = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
        key, separator, value = line.partition("=")
        if (section == "Desktop Entry" and separator and key in {"Exec", "TryExec", "DesktopNames"}
                and RETIRED_SESSION.search(value)):
            return line
    return None


def inspect_rootfs(root):
    report = {"path": str(root), "packages": [], "sessions": [], "errors": []}
    try:
        status = rootfs_path(root, "var/lib/dpkg/status")
        if not stat.S_ISREG(status.stat().st_mode):
            raise ValueError("var/lib/dpkg/status is not a regular file")
        report["packages"] = sorted(retired_packages(status), key=lambda item: item["package"])
    except (OSError, RuntimeError, ValueError) as error:
        report["errors"].append(f"Cannot inspect dpkg status: {error}")

    for relative in SESSION_DIRS:
        try:
            directory = rootfs_path(root, relative)
            if not directory.exists():
                continue
            if not directory.is_dir():
                raise ValueError("expected a directory")
            launchers = sorted(path for path in directory.iterdir() if path.suffix == ".desktop")
        except (OSError, RuntimeError, ValueError) as error:
            report["errors"].append(f"Cannot inspect {relative}: {error}")
            continue
        for launcher in launchers:
            display_path = f"{relative}/{launcher.name}"
            try:
                target = rootfs_path(root, display_path)
                if not stat.S_ISREG(target.stat().st_mode):
                    raise ValueError("expected a regular file")
                reference = session_reference(target, launcher.name)
                if reference:
                    report["sessions"].append({"path": display_path, "reference": reference})
            except (OSError, RuntimeError, ValueError) as error:
                report["errors"].append(f"Cannot inspect {display_path}: {error}")
    return report


def render_markdown(report):
    lines = ["# Ming 27 desktop dependency audit", "", "Source classifications are heuristic."]
    for category, title in zip(CATEGORIES, ("Source clues", "Cleanup or compatibility", "Documentation", "Tests")):
        items = report["references"][category]
        lines.extend(("", f"## {title} ({len(items)})", ""))
        for item in items:
            text = item["text"].replace("`", "'")
            lines.append(f'- `{item["path"]}:{item["line"]}` · `{text}`')
    rootfs = report["rootfs"]
    if rootfs is not None:
        lines.extend(("", "## Rootfs", ""))
        for item in rootfs["packages"]:
            lines.append(f'- Retired package `{item["package"]}` · `{item["status"]}`')
        for item in rootfs["sessions"]:
            lines.append(f'- Retired session `{item["path"]}` · `{item["reference"]}`')
        if not any(rootfs[key] for key in ("packages", "sessions", "errors")):
            lines.append("No retired packages or sessions found.")
    errors = report["errors"] + (rootfs["errors"] if rootfs is not None else [])
    if errors:
        lines.extend(("", "## Errors", "", *(f"- {error}" for error in errors)))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2],
                        help="checkout root, defaults to the checkout containing this script")
    parser.add_argument("--format", choices=("json", "markdown"), default="markdown")
    parser.add_argument("--rootfs", type=Path, help="check an unpacked rootfs for retired desktop components")
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    if not (repo / SCAN_ROOTS[0]).is_file():
        parser.error(f"checkout does not contain {SCAN_ROOTS[0]}: {repo}")
    references, errors = source_references(repo)
    rootfs = inspect_rootfs(args.rootfs.resolve()) if args.rootfs is not None else None
    failed = bool(errors) or (rootfs is not None and any(
        rootfs[key] for key in ("packages", "sessions", "errors")
    ))
    report = {"ok": not failed, "references": references, "rootfs": rootfs, "errors": errors}
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.format == "json" else render_markdown(report))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
