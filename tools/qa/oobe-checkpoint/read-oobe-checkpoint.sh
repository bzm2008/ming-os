#!/usr/bin/env bash
# Read only the bounded-OOBE event ledger, from this CI's disposable disk.
set -euo pipefail
umask 077
classifier="$(dirname "$0")/classify-oobe-checkpoint.py"
export LIBGUESTFS_BACKEND=direct LIBGUESTFS_BACKEND_SETTINGS=force_tcg
log=/home/user/.local/state/ming-os/oobe-account.jsonl

if [[ "${1:-}" == --preflight ]]; then
    work="$(mktemp -d)"
    trap 'rm -rf -- "$work"' EXIT
    truncate -s 20M "$work/fixture.raw"
    mkfs.ext4 -q "$work/fixture.raw"
    printf '{"event":"form_accepted","detail":"discard_me"}\n' > "$work/synthetic.jsonl"
    debugfs -w -R "write $work/synthetic.jsonl /checkpoint.jsonl" "$work/fixture.raw" >/dev/null 2>&1
    before="$(sha256sum "$work/fixture.raw")"
    positive="$(timeout 120 guestfish --ro --format=raw -a "$work/fixture.raw" -m /dev/sda:/ cat /checkpoint.jsonl 2>"$work/appliance.err" | python3 -B "$classifier")"
    test "$before" = "$(sha256sum "$work/fixture.raw")"
    test "$positive" = 'MING_QA_OOBE_READONLY_CHECKPOINT {"form_accepted": 1}'
    echo "MING_QA_OOBE_READONLY_PREFLIGHT read=true unchanged=true details_suppressed=true"
    exit
fi

base="${1:?disposable CI run directory required}"
[[ -f "$base/cold/native-installed-ui.ppm" && -f "$base/disposable.qcow2" && ! -L "$base/disposable.qcow2" ]]
disk="$base/disposable.qcow2"
# qemu-img obtains a disk lock and verifies metadata; never use force-sharing.
timeout 45 qemu-img check -f qcow2 "$disk" >/dev/null
qemu-img info -f qcow2 --output=json "$disk" | python3 -c 'import json, sys; i=json.load(sys.stdin); assert i["virtual-size"]==36*1024**3 and not i.get("backing-filename")'
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
if ! timeout 180 guestfish --ro --format=qcow2 -a "$disk" -i <<GUESTFISH >"$work/events" 2>"$work/appliance.err"
is-file $log
-cat $log
GUESTFISH
then
    echo "MING_QA_OOBE_READONLY_CHECKPOINT unavailable"
    exit 1
fi
read -r exists < "$work/events"
case "$exists" in
    true)
        if [[ $(wc -l < "$work/events") -lt 2 ]]; then
            echo "MING_QA_OOBE_READONLY_CHECKPOINT ledger_empty_or_unreadable"
        else
            tail -n +2 "$work/events" | python3 -B "$classifier"
        fi
        ;;
    false) echo "MING_QA_OOBE_READONLY_CHECKPOINT ledger_absent" ;;
    *) echo "MING_QA_OOBE_READONLY_CHECKPOINT unavailable"; exit 1 ;;
esac
