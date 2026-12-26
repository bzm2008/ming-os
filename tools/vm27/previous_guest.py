"""Fixed one-shot staging and read-only boot observations in the offline QA guest."""

DOC = b"Ming QA: preserve this document across both Beta boots.\n"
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
[[ $slot == A && $(cat /etc/ming-version) == 27.0.0-beta.1 && -f pending ]]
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
[[ ! -e /home/mingtester/previous.txt && ! -L /home/mingtester/previous.txt ]]
install -m600 -o mingtester -g "$(id -g mingtester)" sample /home/mingtester/previous.txt
echo PREVIOUS_STAGING >/dev/ttyS0
export MING_OTA_AB_TRUSTED_STAGING_ROOT=/home/.ming-ota/verified-media
/usr/local/sbin/ming-ota-ab-stage --iso "$MING_OTA_AB_TRUSTED_STAGING_ROOT/next.iso" \
    --version 27.0.0-beta.2 --build-id '@TARGET@' --checksum '@SHA256@'
jq -e '.status=="pending" and .previous_slot=="A" and .target_slot=="B"' \
    /home/.ming-ota/ab-transaction.json >/dev/null
"""

# The observer never writes transaction or boot state. Every boot gets a new
# private serial file. No account data or guest output is exported from it.
OBSERVE = COMMON + r"""
[[ $slot == '@SLOT@' && $(cat /etc/ming-version) == '@VERSION@' ]]
if [[ $slot == B ]]; then
    jq -e '.build_id=="@CURRENT@"' /etc/ming-update/account-migration.json >/dev/null
fi
uid=$(id -u mingtester)
[[ $(stat -c '%u:%a' /home/mingtester/previous.txt) == "$uid:600" ]]
cmp sample /home/mingtester/previous.txt
echo PREVIOUS_BOOT_$slot >/dev/ttyS0
for ((n=0; n<110; n++)); do
    state=$(jq -er .status /home/.ming-ota/ab-transaction.json)
    if [[ $slot:$state == A:rolled_back || $slot:$state == B:confirmed ]]; then
        if pgrep -u "$uid" -x ming-session >/dev/null && pgrep -u "$uid" -x ming-wm >/dev/null; then
            echo PREVIOUS_DESKTOP_$slot >/dev/ttyS0
            exit 0
        fi
    fi
    sleep 2
done
exit 1
"""


def install(g, receipt, target=None):
    staging = target is not None
    task = "stage" if staging else "observe"
    script = STAGE if staging else OBSERVE
    script = script.replace("@CURRENT@", receipt["build_id"])
    if staging:
        script = script.replace("@TARGET@", target["build_id"]).replace("@SHA256@", target["iso_sha256"])
        g.write(ROOT + "/pending", b"yes")
        order = "Before=display-manager.service\nConditionPathExists=/var/lib/ming-previous/pending"
    else:
        script = script.replace("@SLOT@", "A" if receipt["version"].endswith(".1") else "B")
        script = script.replace("@VERSION@", receipt["version"])
        # The health service waits for multi-user.target. The observer must
        # not hold that target waiting on the result of the health service.
        order = "After=ming-slot-users.service"
    g.write(ROOT + "/sample", DOC)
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
