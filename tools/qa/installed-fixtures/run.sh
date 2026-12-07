#!/bin/sh
set -eu
fixture="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)"
[ "$(id -u)" -ne 0 ]
[ "$(findmnt -nro FSTYPE --target "$fixture")" = iso9660 ]
case ",$(findmnt -nro OPTIONS --target "$fixture")," in *,ro,*) ;; *) exit 1;; esac
(cd "$fixture"; sha256sum --check --strict SHA256SUMS >/dev/null)
out="$(mktemp -d /tmp/ming-installed-qa.XXXXXX)"
python3 "$fixture/run-installed-workload.py" "$out/result"

python3 -B "$fixture/run-installed-recorder.py" "$out/recorder"
