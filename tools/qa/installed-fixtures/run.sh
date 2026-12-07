#!/bin/sh
set -eu
fixture="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
[ "$(id -u)" -ne 0 ]
[ "$(findmnt -nro FSTYPE --target "$fixture")" = iso9660 ]
case ",$(findmnt -nro OPTIONS --target "$fixture")," in *,ro,*) ;; *) exit 1;; esac
(cd "$fixture"; sha256sum --check --strict SHA256SUMS >/dev/null)
out="$(mktemp -d /tmp/ming-installed-qa.XXXXXX)"
python3 -B "$fixture/run-installed-workload.py" "$out/result"
fail=0
if ! timeout 240s python3 -B "$fixture/run-installed-accessibility.py" "$out/accessibility"; then
    printf '%s\n' 'MING QA ACCESS FAILED'
    fail=1
fi
# Keep the accessibility receipt visible before opening the recorder fixture.
sleep 10
if ! timeout 210s python3 -B "$fixture/run-installed-recorder.py" "$out/recorder"; then
    printf '%s\n' 'MING QA RECORDER FAILED'
    fail=1
fi
exit "$fail"
