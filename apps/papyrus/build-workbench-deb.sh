#!/bin/sh
# Build an opt-in Debian package; does not install anything or modify an ISO.
set -eu
version=0.2.0~beta1-1
if [ "${1:-}" = "--version" ]; then
    [ "$#" -ge 3 ] || { echo "--version needs a Debian version and a verified wheel" >&2; exit 2; }
    version=$2
    shift 2
fi
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
    echo "Usage: $0 [--version VERSION] VERIFIED_PYTHON_PPTX_WHEEL [OUTPUT_DIRECTORY]" >&2
    exit 2
fi
# Keep filenames and the signed OTA's exact APT selectors unambiguous; no epochs.
case "$version" in
    ""|*[!0-9A-Za-z.+~_-]*|*-|*+)
        echo "Invalid Papyrus Debian version: $version" >&2; exit 2 ;;
esac
if ! dpkg --validate-version "$version"; then
    echo "Invalid Papyrus Debian version: $version" >&2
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
{
printf 'Package: ming-papyrus-workbench\nVersion: %s\n' "$version"
cat <<'CONTROL'
Architecture: all
Section: office
Priority: optional
Maintainer: Ming OS Contributors
Depends: python3, python3-gi, gir1.2-gtk-3.0, librsvg2-common, python3-docx, python3-openpyxl, python3-reportlab, python3-lxml, python3-pil, python3-xlsxwriter, python3-typing-extensions, fonts-noto-cjk
Recommends: libreoffice-writer, libreoffice-calc, libreoffice-impress, libreoffice-gtk3, libreoffice-l10n-zh-cn, okular, python3-pypdf, python3-dbus, libglib2.0-bin, qpdf, poppler-utils, tesseract-ocr, tesseract-ocr-eng, tesseract-ocr-chi-sim
Suggests: python3-pyqt5, libreoffice-draw, inkscape, ffmpeg, xdg-utils
Description: Papyrus Office and PDF draft workbench for Ming OS
 Create and manage local editable Office and PDF drafts. Use the existing
 Ming OS Scallion session for conversational document generation.
CONTROL
} > "$stage/DEBIAN/control"
install -m 0644 design-studio/engine.py design-studio/serve.py design-studio/DESIGN.md "$stage/usr/share/ming-papyrus/design-studio/"
install -m 0644 design-studio/static/* "$stage/usr/share/ming-papyrus/design-studio/static/"
install -m 0644 workbench/*.py "$stage/usr/share/ming-papyrus/workbench/"
install -m 0644 lib/*.py "$stage/usr/share/ming-papyrus/lib/"
install -m 0644 papyrus-main.py "$stage/usr/share/ming-papyrus/"
if [ -n "${MING_IMAGE_NOTICE:-}" ]; then
    install -m 0644 "$MING_IMAGE_NOTICE" "$stage/usr/share/doc/ming-papyrus-workbench/copyright"
fi
install -m 0644 WORKBENCH.md "$stage/usr/share/doc/ming-papyrus-workbench/README.md"
install -m 0644 SYSTEM-OTA.md "$stage/usr/share/doc/ming-papyrus-workbench/"
install -Dm644 papyrus-workbench.svg "$stage/usr/share/icons/hicolor/scalable/apps/papyrus-workbench.svg"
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
dpkg-deb --root-owner-group --build "$stage" "$out/ming-papyrus-workbench_${version}_all.deb"
