#!/bin/sh
set -eu
# Reuse your installed vendor SDK, rather than fetch/execute scripts at runtime.
if [ "$#" -ne 2 ]; then
  echo "Usage: $0 /path/to/ONLYOFFICE/sdkjs-plugins/v1/plugins.js output.plugin" >&2
  exit 2
fi
sdk=$(realpath "$1")
out=$(realpath -m "$2")
test -s "$sdk"
cd "$(dirname "$0")"
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
for i in config.json host-guard.js entry.png entry@2x.png index.html panel.css panel.mjs chat.mjs selection.mjs commands.mjs icon.png icon@2x.png; do
  install -m 644 "$i" "$stage/$i"
done
install -m 644 "$sdk" "$stage/plugins.js"
python3 - "$stage" "$out" <<'PY'
import pathlib, sys, zipfile
stage=pathlib.Path(sys.argv[1])
with zipfile.ZipFile(sys.argv[2], "w", zipfile.ZIP_DEFLATED) as archive:
    for file in sorted(stage.iterdir()):
        archive.write(file, file.name)
PY
