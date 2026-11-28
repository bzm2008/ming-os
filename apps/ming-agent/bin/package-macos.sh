#!/usr/bin/env bash
set -euo pipefail

if [[ $(uname -s) != Darwin || $(uname -m) != arm64 || $# != 2 ]]; then
    printf 'Usage on macOS arm64: %s VERSION /absolute/output.dmg\n' "$0" >&2
    exit 2
fi
version=$1
output=$2
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && $output = /* && ! -e $output ]]

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)
agent="$repo/apps/ming-agent"
stage=$(mktemp -d "${TMPDIR:-/tmp}/ming-tea-macos.XXXXXXXX")
trap 'rm -r -- "$stage"' EXIT
app="$stage/image/Ming Tea.app"
mkdir -p "$stage/image"
ditto "$agent/app-editor/node_modules/electron/dist/Electron.app" "$app"
resources="$app/Contents/Resources"
source="$resources/app"
mkdir -p "$source"

while IFS= read -r -d '' file; do
    relative=${file#"$repo"/}
    case "$relative" in */test/*|*/tests/*|*.md|*/package-lock.json) continue ;; esac
    mkdir -p "$source/$(dirname -- "$relative")"
    cp -p "$file" "$source/$relative"
done < <(find "$agent/lib" "$agent/.pi" "$agent/app-chat" "$agent/app-editor" \
    -type d \( -name node_modules -o -name test -o -name tests \) -prune -o \
    -type f ! -name '*.md' ! -name package-lock.json -print0)
while IFS= read -r -d '' file; do
    relative=${file#"$repo"/}
    mkdir -p "$source/$(dirname -- "$relative")"
    cp -p "$file" "$source/$relative"
done < <(find "$repo/system/ming-ai" -maxdepth 1 -type f -name ming_sca.py -print0)
bundle="$source/apps/ming-agent"
mkdir -p "$bundle/.pi"
cp -p "$agent/.pi/system-prompt.md" "$bundle/.pi/"
cp -p "$agent/app-chat/ming-update.mjs" "$bundle/app-chat/"
cp -p "$agent/lib/release-manifest.mjs" "$bundle/lib/"
mkdir "$bundle/bin"
cp -p "$agent/bin/"{pi,launch.mjs,sca-service.py} "$bundle/bin/"
ditto "$agent/node_modules" "$bundle/node_modules"
ditto "$agent/app-editor/dist" "$bundle/app-editor/dist"
node_path=$(node -p 'process.execPath')
[[ $(node -p 'process.arch') == arm64 ]]
cp -p "$node_path" "$bundle/bin/node"

uv python install 3.12 --install-dir "$stage/python" --no-bin
for python_home in "$stage/python"/cpython-3.12.*-macos-aarch64-none; do
    if [[ -x "$python_home/bin/python3.12" ]]; then
        ditto "$python_home" "$resources/python"
        break
    fi
done
uv pip install --python "$resources/python/bin/python3.12" --target "$resources/python-packages" 'aiohttp==3.14.5'
cat > "$resources/sca-python" <<'PYTHON'
#!/bin/sh
set -eu
resources=$(dirname "$0")
export PYTHONPATH="$resources/python-packages"
export PYTHONNOUSERSITE=1
export PYTHONDONTWRITEBYTECODE=1
exec "$resources/python/bin/python3.12" "$@"
PYTHON
chmod 755 "$resources/sca-python"
"$resources/sca-python" -c 'import aiohttp'

printf '{"name":"ming-tea","productName":"Ming Tea","version":"%s","type":"module","main":"entry.mjs"}\n' "$version" > "$source/package.json"
if [[ -n ${MING_TEA_UPDATE_PUBLIC_KEY_FILE:-} ]]; then
    node --input-type=module -e "import {createPublicKey} from 'node:crypto'; import {readFileSync} from 'node:fs';
      const key = createPublicKey(readFileSync(process.argv[1]));
      if (key.asymmetricKeyType !== 'ed25519') throw new Error('Expected Ed25519 release public key.');
      process.stdout.write(key.export({type: 'spki', format: 'pem'}));" "$MING_TEA_UPDATE_PUBLIC_KEY_FILE" > "$source/release-public.pem"
    printf '%s\n' "${MING_TEA_UPDATE_MANIFEST_URL:-https://sca-hub.cn/api/ming-tea/update}" > "$source/release-url"
fi
cat > "$source/entry.mjs" <<'ENTRY'
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

process.env.MING_AGENT_BUNDLED_ELECTRON = process.execPath;
process.env.MING_SCA_PYTHON = join(process.resourcesPath, 'sca-python');
const releaseKey = new URL('./release-public.pem', import.meta.url);
if (existsSync(releaseKey)) {
  process.env.MING_TEA_UPDATE_PUBLIC_KEY = readFileSync(releaseKey, 'utf8');
  process.env.MING_TEA_UPDATE_MANIFEST_URL = readFileSync(new URL('./release-url', import.meta.url), 'utf8').trim();
}
if (process.argv.at(-2) === '--ming-editor-managed' || process.argv.includes('--self-test-preview')) {
  await import('./apps/ming-agent/app-editor/main.mjs');
} else {
  await import('./apps/ming-agent/app-chat/main.mjs');
}
ENTRY

/usr/libexec/PlistBuddy -c 'Set :CFBundleIdentifier systems.ming.tea' \
    -c 'Set :CFBundleName Ming Tea' -c 'Set :CFBundleDisplayName Ming Tea' \
    -c "Set :CFBundleShortVersionString $version" -c "Set :CFBundleVersion $version" "$app/Contents/Info.plist"
codesign --force --deep --sign "${MING_TEA_MAC_SIGN_IDENTITY:--}" "$app"
codesign --verify --deep --strict "$app"
ln -s /Applications "$stage/image/Applications"
hdiutil create -srcfolder "$stage/image" -volname 'Ming Tea' -format UDZO "$output"
