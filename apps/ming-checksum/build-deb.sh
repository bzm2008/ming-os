#!/bin/sh
set -eu
cd "$(dirname "$0")"
out="${1:-dist}"
mkdir -p "$out"
stage=$(mktemp -d)
chmod 755 "$stage"
trap 'rm -rf -- "$stage"' EXIT HUP INT TERM
install -d "$stage/DEBIAN" "$stage/usr/bin" "$stage/usr/share/ming-checksum" \
  "$stage/usr/share/applications" "$stage/usr/share/icons/hicolor/scalable/apps" \
  "$stage/usr/share/doc/ming-checksum"
cat >"$stage/DEBIAN/control" <<'CONTROL'
Package: ming-checksum
Version: 0.1.0-1
Section: utils
Priority: optional
Architecture: all
Maintainer: Ming Checksum Contributors
Depends: python3, python3-gi, gir1.2-gtk-3.0
Description: Graphical SHA-256 verification for local files
 Verify a local file using a pasted SHA-256 digest or a GNU/BSD manifest.
CONTROL
printf '%s\n' '#!/bin/sh' 'exec /usr/bin/python3 -B /usr/share/ming-checksum/app.py "$@"' >"$stage/usr/bin/ming-checksum"
chmod 755 "$stage/usr/bin/ming-checksum"
install -m 644 app.py core.py "$stage/usr/share/ming-checksum/"
install -m 644 ming-checksum.desktop "$stage/usr/share/applications/"
install -m 644 ming-checksum.svg "$stage/usr/share/icons/hicolor/scalable/apps/"
if [ -n "${MING_IMAGE_NOTICE:-}" ]; then
    install -m 644 "$MING_IMAGE_NOTICE" "$stage/usr/share/doc/ming-checksum/copyright"
fi
install -m 644 README.md "$stage/usr/share/doc/ming-checksum/"
dpkg-deb --root-owner-group --build "$stage" "$out/ming-checksum_0.1.0-1_all.deb"
