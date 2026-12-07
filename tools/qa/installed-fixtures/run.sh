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
if ! timeout 165s python3 -B "$fixture/run-installed-scallion.py"; then
    printf '%s\n' 'MING QA SCALLION MOCK FAILED'
    fail=1
fi
# Keep the account receipt visible while the host observes the terminal.
sleep 10
if ! timeout 240s python3 -B "$fixture/run-installed-accessibility.py" "$out/accessibility"; then
    printf '%s\n' 'MING QA ACCESS FAILED'
    fail=1
fi
exit "$fail"
