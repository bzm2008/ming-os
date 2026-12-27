"""Offline QA only. Run shipped staging, health checks, apps and GRUB in the VM."""
from pathlib import Path

from continuity_guest import DOC

ROOT = "/var/lib/ming-previous"
MEDIA = "/home/.ming-ota/verified-media"
COMMON = r"""#!/bin/bash
set -Eeuo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
[[ $(cat /sys/class/dmi/id/product_name) == MingQAPrevious ]]
[[ $(cat /sys/class/dmi/id/sys_vendor) == QEMU && ! -e /run/live/medium ]]
[[ $(findmnt -nro SOURCE -T /) =~ ^/dev/vda[0-9]+$ ]]
[[ $(findmnt -nro SOURCE -T /home) =~ ^/dev/vda[0-9]+$ ]]
[[ $(findmnt -nro SOURCE -T /boot) =~ ^/dev/vda[0-9]+$ ]]
slot=$(cat /etc/ming-ota-slot)
[[ $(ming-ota-ab status | jq -er .active_slot) == "$slot" ]]
[[ $(jq -er .build_id /etc/ming-os-build.json) == '@CURRENT@' ]]
jq -e '.profile=="vm-test" and .release_eligible==false' /etc/ming-os-build.json >/dev/null
cd /var/lib/ming-previous
"""
STAGE = COMMON + r"""
[[ $slot == A && $(cat /etc/ming-version) == '@VERSION@' && -f pending ]]
[[ ! -e /home/.ming-ota/ab-transaction.json ]]
mv pending started
finish() {
    if (( $? == 0 )); then echo PREVIOUS_STAGED >/dev/ttyS0; fi
    sync
    systemctl poweroff --no-block
}
trap finish EXIT
[[ $(realpath /home/mingtester) == /home/mingtester && -d /home/mingtester ]]
[[ $(id -u mingtester) -ge 1000 && $(id -u mingtester) == "$(stat -c %u /home/mingtester)" ]]
cmp sample /home/mingtester/previous.txt
echo PREVIOUS_STAGING >/dev/ttyS0
export MING_OTA_AB_TRUSTED_STAGING_ROOT=/home/.ming-ota/verified-media
/usr/local/sbin/ming-ota-ab-stage --iso "$MING_OTA_AB_TRUSTED_STAGING_ROOT/next.iso" \
    --version '@NEW_VERSION@' --build-id '@TARGET@' --checksum '@SHA256@'
jq -e '.status=="pending" and .previous_slot=="A" and .target_slot=="B"' \
    /home/.ming-ota/ab-transaction.json >/dev/null
"""

# Select the phase from the actual transaction *before* allowing login. Never
# create a migration receipt, touch the transaction or write a user setting as root.
OBSERVE = COMMON + r"""
[[ $slot == '@SLOT@' && $(cat /etc/ming-version) == '@VERSION@' ]]
tx=/home/.ming-ota/ab-transaction.json
if [[ $slot == B && ! -e /etc/ming-update/account-migration.json ]]; then
    # Observe the product's refusal; never stop or restart the manager here.
    systemctl is-failed --quiet ming-slot-users.service
    [[ $(cat /run/ming-slot-compat-reason) == state ]]
    [[ $(systemctl show lightdm.service -p ExecMainStartTimestampMonotonic --value) == 0 ]]
    echo PREVIOUS_INCOMPATIBLE_BEFORE_LOGIN >/dev/ttyS0
    exit 0
fi
if [[ $slot == B ]]; then
    jq -e '.build_id=="@CURRENT@"' /etc/ming-update/account-migration.json >/dev/null
fi
if [[ -e $tx ]]; then
    state=$(jq -er .status "$tx")
elif [[ ! -e pending && ! -e started ]]; then
    state=fresh
else
    exit 0
fi
case "$slot:$state" in
    A:fresh) phase=seed; required=fresh ;;
    A:rollback_required|A:rolled_back) phase=recovered; required=rolled_back ;;
    A:confirmed) phase=returned; required=confirmed ;;
    B:pending) phase=upgraded; required=confirmed ;;
    B:confirmed) phase=persisted; required=confirmed ;;
    *) exit 1 ;;
esac
uid=$(id -u mingtester)
[[ $uid -ge 1000 && $uid -lt 60000 && $uid == "$(stat -c %u /home/mingtester)" ]]
id -nG mingtester | tr ' ' '\n' | grep -Fx sudo >/dev/null
echo PREVIOUS_BOOT_${slot}_$phase >/dev/ttyS0

check_session() {
    for ((n=0; n<135; n++)); do
        if [[ $phase != seed ]]; then state=$(jq -er .status "$tx"); fi
        if [[ $state == "$required" ]] && pgrep -u "$uid" -x ming-session >/dev/null &&
           pgrep -u "$uid" -x ming-wm >/dev/null &&
           pgrep -u "$uid" -f '^((/usr/bin/)?python3[^ ]* )?(/usr/bin/)?ming-shell( |$)' >/dev/null &&
           jq -e '.oobe.completed == true' /home/mingtester/.config/ming/settings.json >/dev/null 2>&1; then
            # runuser reads the fixture program on stdin. The private QA
            # directory and boot controls stay inaccessible to the user.
            echo PREVIOUS_APP_CHECK_$phase >/dev/ttyS0
            runuser -u mingtester -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 HOME=/home/mingtester \
                /usr/bin/python3 -IB - "$phase" < continuity.py
            cmp sample /home/mingtester/previous.txt
            if [[ $phase == upgraded ]]; then
                # A confirmed transaction has no automatic undo. Exercise
                # the real old root once; keep B saved as the next default.
                [[ $slot == B ]]
                entry='Ming OS 高级启动>Ming OS slot '
                grub-editenv list | grep -Fx "saved_entry=${entry}B" >/dev/null
                grub-reboot "${entry}A"
                grub-editenv list | grep -Fx "next_entry=${entry}A" >/dev/null
            fi
            echo PREVIOUS_DESKTOP_${slot}_$phase >/dev/ttyS0
            return
        fi
        sleep 2
    done
    return 1
}
check_session &
exec /usr/bin/python3 -IB continuity.py watch >/dev/ttyS0
"""


def install(g, receipt, slot, target=None):
    assert slot in ("A", "B")
    staging = target is not None
    task = "stage" if staging else "observe"
    script = STAGE if staging else OBSERVE
    script = script.replace("@CURRENT@", receipt["build_id"]).replace("@VERSION@", receipt["version"])
    if staging:
        assert slot == "A"
        script = script.replace("@NEW_VERSION@", target["version"])
        script = script.replace("@TARGET@", target["build_id"]).replace("@SHA256@", target["iso_sha256"])
        g.write(ROOT + "/pending", b"yes")
        order = "Before=display-manager.service\nConditionPathExists=/var/lib/ming-previous/pending"
    else:
        script = script.replace("@SLOT@", slot)
        g.write(ROOT + "/sample", DOC)
        g.write(ROOT + "/continuity.py", Path(__file__).with_name("continuity_guest.py").read_bytes())
        # Do not hold multi-user.target while waiting for the health service.
        order = "After=ming-slot-users.service"
    g.write(ROOT + "/" + task, script.encode())
    unit = f"ming-previous-{task}.service"
    system = "/etc/systemd/system/"
    assert not g.exists(system + unit)
    g.write(system + unit, f"""[Unit]
Description=Disposable offline Beta rehearsal
After=local-fs.target
RequiresMountsFor=/boot /home
ConditionVirtualization=vm
{order}
[Service]
Type={'oneshot' if staging else 'simple'}
ExecStart=/bin/bash {ROOT}/{task}
TimeoutStartSec=720
StandardOutput=null
StandardError=null
""".encode())
    g.ln_s("../" + unit, system + "multi-user.target.wants/" + unit)
