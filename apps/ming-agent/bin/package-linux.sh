#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 4 ]]; then
    printf 'Usage: %s {desktop|hosted} VERSION /runtime-archives /absolute/output.deb\n' "$0" >&2
    exit 2
fi
mode=$1 version=$2 inputs=$3 output=$4
[[ $mode = desktop || $mode = hosted ]]
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && $output = /* && ! -e $output ]]
inputs=$(cd -- "$inputs" && pwd)
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)
source="$repo/apps/ming-agent"
stage=$(mktemp -d "${TMPDIR:-/tmp}/ming-tea-linux.XXXXXXXX")
trap 'rm -r -- "$stage"' EXIT
package=ming-tea
if [[ $mode = hosted ]]; then package=ming-tea-hosted; fi
agent="$stage/data/usr/lib/$package"
mkdir -p "$stage/control" "$agent/bin" "$agent/python"
cp -p "$source/"{package.json,package-lock.json} "$agent/"

for dir in lib .pi; do
    mkdir -p "$agent/$dir"
    cp -R "$source/$dir/." "$agent/$dir/"
done
cp -p "$source/bin/"{pi,launch.mjs,sca-service.py,hosted-relay.mjs} "$agent/bin/"
cp -p "$repo/system/ming-ai/ming_sca.py" "$agent/python/"
(
    cd "$inputs"
    awk '$2=="node-v22.19.0-linux-x64.tar.xz"' node-SHASUMS256.txt | shasum -a 256 -c -
)
tar -xJf "$inputs/node-v22.19.0-linux-x64.tar.xz" -C "$agent/bin" --strip-components=2 node-v22.19.0-linux-x64/bin/node
(
    cd "$agent"
    npm ci --omit=dev --ignore-scripts --os=linux --cpu=x64 --libc=glibc --no-audit --no-fund
)

dependencies='python3 (>= 3.11), python3-aiohttp'
if [[ $mode = desktop ]]; then
    dependencies="$dependencies, python3-pyatspi, libgtk-3-0t64, libnss3, libasound2t64, libgbm1, libxss1, xdg-utils"
    dependencies="$dependencies, python3-docx, python3-openpyxl, python3-reportlab, python3-lxml, python3-pil, python3-xlsxwriter, python3-typing-extensions, fonts-noto-cjk"
    sh "$source/bin/stage-office.sh" "$source/office" "$agent/office"
    for dir in app-chat app-editor; do
        while IFS= read -r -d '' path; do
            case "$path" in */test/*|*/tests/*|*.md|*/package-lock.json) continue ;; esac
            relative=${path#"$source"/}
            mkdir -p "$agent/$(dirname -- "$relative")"
            cp -p "$path" "$agent/$relative"
        done < <(find "$source/$dir" \
            -type d \( -name node_modules -o -name test -o -name tests \) -prune -o \
            -type f ! -name '*.md' ! -name package-lock.json -print0)
    done
    cp -p "$source/app-chat/ming-update.mjs" "$agent/app-chat/"
    node "$source/bin/write-update-config.mjs" "$agent/app-chat"
    cp -R "$source/app-editor/dist" "$agent/app-editor/"
    if [[ -n ${MING_IMAGE_NOTICE:-} ]]; then
        # Dependency notices are supplied by the reviewed image build,
        # verified against the actual installed paths after npm ci.
        [[ $EUID != 0 && "$MING_IMAGE_NOTICE" == /tmp/ming-build/tools/iso27-apps/copyright ]]
        supplement=/tmp/ming-build/tools/iso27-apps/third-party
        python3 -IB "$supplement/install-notices.py" "$agent"
        python3 -IB "$supplement/install-notices.py" "$agent" --check
        docs="$stage/data/usr/share/doc/$package"
        install -Dm644 "$MING_IMAGE_NOTICE" "$docs/copyright"
        install -m644 "$supplement/manifest.json" "$docs/supplemental-notices.json"
        install -m644 "$supplement/README.md" "$docs/supplemental-notices.md"
        # All bytes come from the exact verified archive and lockfile used
        # to build the shipped executable, editor bundle and icon font.
        tar -xJOf "$inputs/node-v22.19.0-linux-x64.tar.xz" node-v22.19.0-linux-x64/LICENSE >"$docs/LICENSE.node"
        editor="$source/app-editor/node_modules"
        install -m644 "$editor/monaco-editor/LICENSE" "$docs/LICENSE.monaco"
        install -m644 "$editor/monaco-editor/ThirdPartyNotices.txt" "$docs/ThirdPartyNotices.monaco.txt"
        install -m644 "$editor/esbuild/LICENSE.md" "$docs/LICENSE.esbuild"
        test -s "$docs/LICENSE.node"
    fi
    node --input-type=module -e "import fs from 'node:fs'; const [p,v] = process.argv.slice(1);
      const d = JSON.parse(fs.readFileSync(p)); fs.writeFileSync(p, JSON.stringify({...d, productName: 'Ming Tea', version: v}));" \
        "$agent/app-chat/package.json" "$version"
    (
        cd "$inputs"
        awk '$2=="electron-v45.4.1-linux-x64.zip" || $2=="*electron-v45.4.1-linux-x64.zip"' electron-SHASUMS256.txt | shasum -a 256 -c -
    )
    electron="$agent/app-editor/node_modules/electron"
    mkdir -p "$electron/dist" "$stage/data/usr/share/applications" "$stage/data/usr/bin"
    unzip -q "$inputs/electron-v45.4.1-linux-x64.zip" -d "$electron/dist"
    printf '%s\n' '{"name":"electron","version":"45.4.1"}' > "$electron/package.json"
    printf '%s\n' electron > "$electron/path.txt"
    chmod 4755 "$electron/dist/chrome-sandbox"
    cat > "$stage/control/preinst" <<'INSTALL'
#!/bin/sh
set -eu
if ! grep -Eq '^ID="?ming-os"?$' /etc/os-release; then
    echo 'Ming Tea desktop requires Ming OS.' >&2
    exit 1
fi
INSTALL
    chmod 755 "$stage/control/preinst"
    cat > "$stage/data/usr/bin/ming-tea" <<'LAUNCH'
#!/bin/sh
set -eu
unset ELECTRON_RUN_AS_NODE
exec /usr/lib/ming-tea/app-editor/node_modules/electron/dist/electron /usr/lib/ming-tea/app-chat "$@"
LAUNCH
    chmod 755 "$stage/data/usr/bin/ming-tea"
    install -Dm644 "$agent/app-chat/assets/ming-tea-icon.png" \
        "$stage/data/usr/share/icons/hicolor/512x512/apps/ming-tea.png"
    cat > "$stage/data/usr/share/applications/ming-tea.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=铭荼
Exec=ming-tea
Icon=ming-tea
Keywords=AI;助手;聊天;Ming Tea;
Terminal=false
Categories=Utility;
DESKTOP
else
    dependencies="$dependencies, systemd"
    mkdir -p "$stage/data/usr/lib/systemd/system" "$agent/app-editor"
    cp -p "$source/app-editor/"{launch.mjs,preview-protocol.mjs} "$agent/app-editor/"
    cp -p "$source/im-hub/ming-tea-hosted.service" "$stage/data/usr/lib/systemd/system/"
fi

printf 'Package: %s\nVersion: %s\nSection: utils\nPriority: optional\nArchitecture: amd64\nMaintainer: Ming OS\nDepends: %s\nDescription: Ming Tea %s runtime\n' \
    "$package" "$version" "$dependencies" "$mode" > "$stage/control/control"

python3 - "$stage" "$output" <<'PY'
from pathlib import Path
import shutil
import sys
import tarfile

stage = Path(sys.argv[1])

def root_owner(info):
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    return info

for directory in ("control", "data"):
    with tarfile.open(stage / (directory + ".tar.gz"), "w:gz", format=tarfile.GNU_FORMAT) as archive:
        archive.add(stage / directory, arcname=".", filter=root_owner)

(stage / "debian-binary").write_bytes(b"2.0\n")
with Path(sys.argv[2]).open("xb") as output:
    output.write(b"!<arch>\n")
    for name in ("debian-binary", "control.tar.gz", "data.tar.gz"):
        source = stage / name
        size = source.stat().st_size
        output.write(f"{name + '/':16}{0:<12}{0:<6}{0:<6}{'100644':8}{size:<10}`\n".encode("ascii"))
        with source.open("rb") as stream:
            shutil.copyfileobj(stream, output)
        if size % 2:
            output.write(b"\n")
PY
