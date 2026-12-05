#!/bin/sh
# Build an opt-in Debian package; does not install anything or modify an ISO.
set -eu
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
    echo "Usage: $0 VERIFIED_PYTHON_PPTX_WHEEL [OUTPUT_DIRECTORY]" >&2
    exit 2
fi
wheel=$(realpath "$1")
out=$(realpath -m "${2:-dist}")
cd "$(dirname "$0")"
printf '160838e0b8565a8b1f67947675886e9fea18aa5e795db7ae531606d68e785cba  %s\n' "$wheel" | sha256sum --check
mkdir -p "$out"
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
chmod 755 "$stage"
install -d "$stage/DEBIAN" "$stage/usr/bin" "$stage/usr/share/ming-papyrus/workbench" \
    "$stage/usr/share/ming-papyrus/design-studio/static" "$stage/usr/share/ming-papyrus/lib" "$stage/usr/share/ming-papyrus/vendor" \
    "$stage/usr/share/applications" "$stage/usr/share/doc/ming-papyrus-workbench"
cat > "$stage/DEBIAN/control" <<'CONTROL'
Package: ming-papyrus-workbench
Version: 0.1.0~preview3
Architecture: all
Section: office
Priority: optional
Maintainer: Ming OS Contributors
Depends: python3, python3-gi, gir1.2-gtk-3.0, python3-docx, python3-openpyxl, python3-reportlab, python3-lxml, python3-pil, python3-xlsxwriter, python3-typing-extensions, fonts-noto-cjk
Recommends: okular, python3-pyqt5, python3-pypdf, python3-dbus, libglib2.0-bin
Suggests: libreoffice-writer, libreoffice-calc, libreoffice-impress, libreoffice-draw, inkscape, ffmpeg, xdg-utils
Description: Papyrus Office and PDF draft workbench for Ming OS
 Create and manage local editable Office and PDF drafts. Use the existing
 Ming OS Scallion session for conversational document generation.
CONTROL
install -m 0644 design-studio/engine.py design-studio/serve.py design-studio/DESIGN.md "$stage/usr/share/ming-papyrus/design-studio/"
install -m 0644 design-studio/static/* "$stage/usr/share/ming-papyrus/design-studio/static/"
install -m 0644 workbench/*.py "$stage/usr/share/ming-papyrus/workbench/"
install -m 0644 lib/*.py "$stage/usr/share/ming-papyrus/lib/"
install -m 0644 papyrus-main.py "$stage/usr/share/ming-papyrus/"
install -m 0644 WORKBENCH.md "$stage/usr/share/doc/ming-papyrus-workbench/README.md"
install -m 0644 papyrus-workbench.desktop papyrus-sca-account.desktop "$stage/usr/share/applications/"
# Pin a pure-Python wheel because Trixie provides the runtime deps, but not python3-pptx.
# Its license and metadata are included with the wheel, in vendor/*.dist-info.
python3 -m zipfile -e "$wheel" "$stage/usr/share/ming-papyrus/vendor"
find "$stage/usr/share/ming-papyrus/vendor" -type f -exec chmod 644 {} +
cat > "$stage/usr/bin/papyrus-workbench" <<'WRAPPER'
#!/bin/sh
PYTHONPATH=/usr/share/ming-papyrus:/usr/share/ming-papyrus/vendor
export PYTHONPATH
exec /usr/bin/python3 -P -B -m workbench "$@"
WRAPPER
cat > "$stage/usr/bin/papyrus-sca-account" <<'WRAPPER'
#!/bin/sh
exec /usr/bin/papyrus-workbench account
WRAPPER
chmod 755 "$stage/usr/bin/papyrus-workbench" "$stage/usr/bin/papyrus-sca-account"
dpkg-deb --root-owner-group --build "$stage" "$out/ming-papyrus-workbench_0.1.0~preview3_all.deb"
