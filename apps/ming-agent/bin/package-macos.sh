#!/usr/bin/env bash
set -euo pipefail

if [[ $(uname -s) != Darwin || $(uname -m) != arm64 || $# != 2 ]]; then
    printf 'Usage on macOS arm64: %s VERSION /absolute/output.{app,dmg,pkg}\n' "$0" >&2
    exit 2
fi
version=$1
output=$2
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && $output = /* && ! -e $output ]]
case "$output" in
    *.app|*.dmg) ;;
    *.pkg)
        if [[ ${MING_TEA_MAC_UNSIGNED_PKG_PREVIEW:-0} != 1 &&
              ( -z ${MING_TEA_MAC_SIGN_IDENTITY:-} || ${MING_TEA_MAC_SIGN_IDENTITY} = - ||
                -z ${MING_TEA_MAC_INSTALLER_SIGN_IDENTITY:-} ) ]]; then
            printf 'A release PKG requires both app and installer signing identities.\n' >&2
            exit 2
        fi ;;
    *) printf 'Output must end in .app, .dmg or .pkg.\n' >&2; exit 2 ;;
esac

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
swiftc -O "$agent/app-chat/computer-mac.swift" -o "$bundle/app-chat/computer-mac"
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
mkdir -p "$bundle/office"
cp -p "$agent/office/ming-export.py" "$bundle/office/"
uv pip install --python "$resources/python/bin/python3.12" --target "$bundle/office/vendor" \
    'python-docx==1.2.0' 'openpyxl==3.1.5' 'python-pptx==1.0.2' 'reportlab==5.1.3'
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

app_version=$version
if [[ $output == *.app ]]; then app_version="$version-preview.local.1"; fi
printf '{"name":"ming-tea","productName":"Ming Tea","version":"%s","type":"module","main":"entry.mjs"}\n' "$app_version" > "$source/package.json"
node "$agent/bin/write-update-config.mjs" "$bundle/app-chat"
cat > "$source/entry.mjs" <<'ENTRY'
import { join } from 'node:path';

process.env.MING_AGENT_BUNDLED_ELECTRON = process.execPath;
process.env.MING_SCA_PYTHON = join(process.resourcesPath, 'sca-python');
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
if [[ $output == *.app ]]; then
    mv "$app" "$output"
elif [[ $output == *.pkg ]]; then
    components="$stage/components.plist"
    cat > "$components" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
  <array>
    <dict>
      <key>RootRelativeBundlePath</key>
      <string>Ming Tea.app</string>
      <key>BundleHasStrictIdentifier</key>
      <true/>
      <key>BundleIsRelocatable</key>
      <false/>
      <key>BundleIsVersionChecked</key>
      <true/>
      <key>BundleOverwriteAction</key>
      <string>upgrade</string>
    </dict>
  </array>
</plist>
PLIST
    package_args=(--root "$stage/image" --component-plist "$components" --install-location /Applications
        --identifier systems.ming.tea.installer --version "$version")
    if [[ -n ${MING_TEA_MAC_INSTALLER_SIGN_IDENTITY:-} ]]; then
        package_args+=(--sign "$MING_TEA_MAC_INSTALLER_SIGN_IDENTITY")
    fi
    pkgbuild "${package_args[@]}" "$output"
else
    ln -s /Applications "$stage/image/Applications"
    hdiutil create -srcfolder "$stage/image" -volname 'Ming Tea' -format UDZO "$output"
fi
