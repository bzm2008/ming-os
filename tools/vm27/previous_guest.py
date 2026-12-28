"""Offline QA only. Run shipped staging, health checks, apps and GRUB in the VM."""
from pathlib import Path
import re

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
jq -e --arg sha '@SOURCE@' --arg version '@VERSION@' '.source_commit==$sha and .version==$version and .architecture=="amd64"' /etc/ming-os-build.json >/dev/null
[[ $(ls /sys/class/net | sort) == lo ]]
cd /var/lib/ming-previous
"""
STAGE = COMMON + r"""
[[ $slot == A && $(cat /etc/ming-version) == '@VERSION@' && -f pending ]]
[[ ! -e /home/.ming-ota/ab-transaction.json ]]
mv pending started
finish() {
    sync
    systemctl poweroff --no-block
}
trap finish EXIT
[[ $(realpath /home/mingtester) == /home/mingtester && -d /home/mingtester ]]
[[ $(id -u mingtester) -ge 1000 && $(id -u mingtester) == "$(stat -c %u /home/mingtester)" ]]
cmp sample /home/mingtester/previous.txt
echo PREVIOUS_STAGING >/dev/ttyS0
export MING_OTA_AB_TRUSTED_STAGING_ROOT=/home/.ming-ota/verified-media
export LC_ALL=C.UTF-8
if /usr/local/sbin/ming-ota-ab-stage --iso "$MING_OTA_AB_TRUSTED_STAGING_ROOT/next.iso" \
        --version '@NEW_VERSION@' --build-id '@TARGET@' --checksum '@SHA256@' 2>stage-error; then
    if [[ -e expect-refusal ]]; then
        echo PREVIOUS_UNEXPECTED_ACCEPTANCE >/dev/ttyS0
        exit 1
    fi
    jq -e '.status=="pending" and .previous_slot=="A" and .target_slot=="B"' \
        /home/.ming-ota/ab-transaction.json >/dev/null
    echo PREVIOUS_STAGED >/dev/ttyS0
else
    rc=$?
    reason=OTHER
    if grep -Fxq '应用数据格式或读写版本不兼容，已停止升级并保留原有资料。' stage-error; then
        reason=STATE
    elif grep -Fxq '请先在原系统设置本机密码并关闭免密或自动登录。' stage-error; then
        reason=LOGIN
    elif grep -Fxq '无法安全保留原有用户组或文件访问权限，已停止升级。' stage-error; then
        reason=GROUP
    fi
    echo PREVIOUS_STAGE_FAILURE_$reason >/dev/ttyS0
    case "$(cat /etc/ming-version):@NEW_VERSION@" in
        27.0.0-beta.3:27.0.0-rc.1|27.0.0-beta.3:27.0.0-rc.2|27.0.0-rc.1:27.0.0-rc.2|27.0.0-beta.3:27.0.0-rc.3|27.0.0-rc.1:27.0.0-rc.3) ;;
        *) exit 4 ;;
    esac
    [[ -f expect-refusal && $rc == 2 && $reason == STATE ]] || exit 4
    grep -Fxq 'ming-ota-ab-stage: 无法确认账户和个人资料可安全升级及回滚，原系统未更改' stage-error || exit 4
    [[ ! -e /home/.ming-ota/ab-transaction.json ]] || exit 4
    echo PREVIOUS_PREFLIGHT_REFUSED >/dev/ttyS0
fi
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


def receipt_profile(receipt, slot):
    assert slot in ("A", "B")
    version, sha = receipt["version"], receipt["source_commit"]
    historical = ("27.0.0-beta.1", "27.0.0-beta.2", "27.0.0-beta.3", "27.0.0-rc.1", "27.0.0-rc.2")
    if version == "27.0.0-rc.3":
        assert slot == "B" and receipt.get("xiahai_included", False) is False
        profile, eligible = "beta-candidate", True
    else:
        assert version in historical
        profile, eligible = "vm-test", False
    channel = version.split("-")[1].replace(".", "")
    assert re.fullmatch("[a-f0-9]{40}", sha)
    assert re.fullmatch(f"2700-{channel}-{sha[:12]}-" + r"[0-9]{8}T[0-9]{6}Z", receipt["build_id"])
    assert receipt.get("profile", profile) == profile and receipt.get("release_eligible", eligible) is eligible
    assert receipt.get("architecture", "amd64") == "amd64"
    return profile


def install(g, receipt, slot, target=None):
    profile = receipt_profile(receipt, slot)
    staging = target is not None
    task = "stage" if staging else "observe"
    script = STAGE if staging else OBSERVE
    # Keep the original RC2 observer contract; the independent signed OTA
    # test may have already specialized it to the exact RC3 B-slot profile.
    historical_guard = '.profile=="vm-test" and .release_eligible==false'
    beta_guard = '.profile=="beta-candidate" and .release_eligible==true'
    if profile == "beta-candidate":
        assert script.count(historical_guard) + script.count(beta_guard) == 1
        script = script.replace(historical_guard, beta_guard)
        script = script.replace(beta_guard, beta_guard + ' and .xiahai_included==false')
    else:
        assert script.count(historical_guard) == 1 and beta_guard not in script
    script = script.replace("@CURRENT@", receipt["build_id"]).replace("@VERSION@", receipt["version"])
    script = script.replace("@SOURCE@", receipt["source_commit"])
    if staging:
        assert slot == "A"
        from continuity_checks import BASELINES, baselines
        assert receipt["version"] in {BASELINES[key][0] for key in baselines(target["version"])}
        receipt_profile(target, "B")
        assert re.fullmatch("[a-f0-9]{64}", target["iso_sha256"])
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
