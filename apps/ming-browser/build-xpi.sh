#!/usr/bin/env bash
set -euo pipefail

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if (( $# > 1 )); then
    echo "Usage: $0 [output.xpi]" >&2
    exit 2
fi

python3 - "${source_dir}/extension" "${1:-${source_dir}/ming-ai.xpi}" <<'PY'
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import zipfile

source, output = map(Path, sys.argv[1:])
manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
extension_id = manifest["browser_specific_settings"]["gecko"]["id"]
if extension_id != "ming-browser@ming-os":
    sys.exit(f"Invalid Ming AI extension ID: {extension_id}")
channels = (manifest, *(manifest.get(key, {}).get("gecko", {})
                        for key in ("browser_specific_settings", "applications")))
if any("update_url" in channel for channel in channels):
    sys.exit("Ming Browser XPI must not advertise a separate update URL")

members = (
    "background.js",
    "first-launch.js",
    "content_scripts/page.js",
    "content_scripts/playback.js",
    "sidebar/playback.js",
    "icons/ming-browser.svg",
    "icons/ruoheng-assistant.png",
    "manifest.json",
    "sidebar/index.html",
    "sidebar/citation.js",
    "sidebar/assistant-search.js",
    "sidebar/sidebar.css",
    "sidebar/sidebar.js",
    "start/favorites.js",
    "start/index.html",
    "start/mark.svg",
    "start/ruoheng-browser.png",
    "start/start.css",
    "start/start.js",
)
with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".ming-ai-", delete=False) as handle:
    temporary = Path(handle.name)
try:
    with zipfile.ZipFile(temporary, "w") as archive:
        for member in members:
            info = zipfile.ZipInfo(member, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, (source / member).read_bytes())
    temporary.chmod(0o644)
    temporary.replace(output)
finally:
    if temporary.exists():
        temporary.unlink()
print(f"Ming AI XPI: {output} ({extension_id}, sha256={hashlib.sha256(output.read_bytes()).hexdigest()})")
PY
