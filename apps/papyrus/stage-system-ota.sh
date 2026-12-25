#!/bin/sh
# Build only; no install, signing, system APT configuration or publication.
set -eu

if [ "$#" -ne 3 ]; then
    echo "Usage: $0 VERSION VERIFIED_PYTHON_PPTX_WHEEL NEW_STAGING_DIRECTORY" >&2
    exit 2
fi

# Reject existing paths and dangling links before canonicalizing. This
# guard must work even on hosts without the GNU realpath -m option.
if [ -e "$3" ] || [ -L "$3" ]; then
    echo "Refusing to replace existing staging directory: $3" >&2
    exit 2
fi
version=$1
wheel=$(realpath -- "$2")
destination=$(realpath -m -- "$3")
app=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -e "$destination" ] || [ -L "$destination" ]; then
    echo "Refusing to replace existing staging directory: $destination" >&2
    exit 2
fi
parent=$(dirname -- "$destination")
mkdir -p -- "$parent"
stage=$(mktemp -d "$parent/.papyrus-ota.XXXXXX")
trap 'rm -rf -- "$stage"' EXIT

pool=pool/main/m/ming-papyrus-workbench
suite=dists/trixie
index=main/binary-amd64/Packages
mkdir -p -- "$stage/$pool" "$stage/$suite/$(dirname -- "$index")"
# Existing builder validates the version and the pinned wheel before including it.
"$app/build-workbench-deb.sh" --version "$version" "$wheel" "$stage/$pool"
(
    cd "$stage"
    dpkg-scanpackages -a amd64 "$pool" /dev/null > "$suite/$index"
    gzip -n -c -- "$suite/$index" > "$suite/$index.gz"
    sha256sum -- "$pool"/ming-papyrus-workbench_*.deb > SHA256SUMS
)
python3 - "$stage" "$version" <<'PY'
from datetime import datetime, timezone
from email.utils import format_datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

stage = Path(sys.argv[1])
version = sys.argv[2]
distribution = stage / "dists" / "trixie"
timestamp = os.environ.get("SOURCE_DATE_EPOCH")
when = datetime.fromtimestamp(int(timestamp), timezone.utc) if timestamp else datetime.now(timezone.utc)
release = [
    "Origin: Ming OS Staging",
    "Label: Papyrus OTA staging, unsigned",
    "Suite: trixie",
    "Codename: trixie",
    f"Date: {format_datetime(when, usegmt=True)}",
    "Architectures: amd64",
    "Components: main",
    "SHA256:",
]
for relative in ("main/binary-amd64/Packages", "main/binary-amd64/Packages.gz"):
    content = (distribution / relative).read_bytes()
    release.append(f" {sha256(content).hexdigest()} {len(content):16d} {relative}")
(distribution / "Release").write_text("\n".join(release) + "\n", encoding="ascii")
fragment = {"apt_packages": [f"ming-papyrus-workbench={version}"]}
(stage / "papyrus-apt-packages.json").write_text(json.dumps(fragment, indent=2) + "\n", encoding="utf-8")
PY
printf '%s\n' '本目录为未签名的本地构建候选。禁止配置 trusted=yes 或部署到现网。' \
    'papyrus-apt-packages.json 仅是字段示例，不是系统 OTA 清单。' > "$stage/UNSIGNED-STAGING.txt"
chmod 755 "$stage"
mv -T -n -- "$stage" "$destination"
if [ -d "$stage" ]; then
    echo "Staging directory was created by another process: $destination" >&2
    exit 2
fi
printf 'Unsigned local Papyrus APT staging: %s\n' "$destination"
