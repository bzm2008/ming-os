"""Prepare approved sources for the existing Ming Tea and Papyrus packaging scripts."""
import base64
import hashlib
import json
from pathlib import Path
import shutil
import sys
from urllib.parse import urlsplit


HERE = Path(__file__).resolve().parent
TEA_BASE = "26.4.7"
REGISTRY = "https://registry.npmjs.org"


def locked_dependencies(path):
    """Retain the pinned SHA512 values and fetch only from the upstream registry."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("lockfileVersion") != 3 or not data.get("packages", {}).get(""):
        raise ValueError(f"Unsupported npm lockfile: {path}")
    for name, item in data["packages"].items():
        if not name:
            continue
        source = urlsplit(item.get("resolved", ""))
        integrity = item.get("integrity", "")
        if (source.scheme != "https" or source.netloc not in ("registry.npmmirror.com", "registry.npmjs.org")
                or source.query or source.fragment or not source.path.endswith(".tgz")
                or not integrity.startswith("sha512-")
                or len(base64.b64decode(integrity[7:], validate=True)) != 64):
            raise ValueError(f"Unpinned or unsupported npm input: {name}")
        item["resolved"] = REGISTRY + source.path
    return data


def versioned_builder(source, suffix):
    """Label this tree separately from public binaries without changing upstream files."""
    edits = [
        ("'Ming Tea', version: v", f"'Ming Tea', version: v + '-ming27release.{suffix}'"),
        ('"$package" "$version" "$dependencies"', f'"$package" "${{version}}~ming27release.{suffix}" "$dependencies"'),
    ]
    for old, new in edits:
        if source.count(old) != 1:
            raise ValueError("Ming Tea build metadata changed, review candidate version handling")
        source = source.replace(old, new)
    return source


def stage(tree, target):
    tree = tree.resolve(strict=True)
    target.mkdir(mode=0o755)
    digest = hashlib.sha256()
    for relative in (HERE / "inputs.list").read_text(encoding="utf-8").splitlines():
        file = tree / relative
        if not file.is_file() or file.resolve(strict=True) != file or not file.is_relative_to(tree):
            raise ValueError(f"Missing, linked or invalid source: {relative}")
        dest = target / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, dest)
        dest.chmod(0o755 if file.stat().st_mode & 0o111 else 0o644)
        if not relative.startswith("apps/papyrus/"):
            digest.update(relative.encode() + b"\0" + hashlib.sha256(dest.read_bytes()).digest())
    tea = target / "apps/ming-agent"
    for lock in (tea / "package-lock.json", tea / "app-editor/package-lock.json"):
        pinned = locked_dependencies(lock)
        lock.write_text(json.dumps(pinned, ensure_ascii=False), encoding="utf-8")
    suffix = digest.hexdigest()[:12]
    builder = tea / "bin/package-linux.sh"
    builder.write_text(versioned_builder(builder.read_text(), suffix))
    return f"{TEA_BASE}~ming27release.{suffix}"


if __name__ == "__main__":
    print(stage(Path(sys.argv[1]), Path(sys.argv[2])))
