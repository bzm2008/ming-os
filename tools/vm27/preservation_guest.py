"""Install test-only observers in a stopped, private CI guest. Never replace an OTA binary."""
import json
import re
from pathlib import Path

from beta_stage_pin import KEY_SHA, QA
from previous_guest import ROOT, MEDIA
from preservation_pin import LEGACY

HERE = Path(__file__).resolve().parent
UNIT = "/etc/systemd/system/"
COMMON = r"""#!/bin/bash
set -Eeuo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export LC_ALL=C.UTF-8
[[ $EUID == 0 && $(cat /sys/class/dmi/id/product_name) == MingQAPrevious ]]
[[ $(cat /sys/class/dmi/id/sys_vendor) == QEMU && ! -e /run/live/medium ]]
[[ $(ls /sys/class/net) == lo && $(cat /etc/ming-ota-slot) == '@SLOT@' ]]
for point in / /boot /home; do
    [[ $(findmnt -nro SOURCE -T "$point") =~ ^/dev/vda[0-9]+$ ]]
done
cd /var/lib/ming-previous
trap 'echo PRESERVE_ERROR_$LINENO >/dev/ttyS0' ERR
tx=/home/.ming-ota/ab-transaction.json
[[ $(ming-ota-ab status | jq -er .active_slot) == '@SLOT@' ]]
echo '@KEY@  /etc/ming-update/ota-release.minisign.pub' | sha256sum -c --status -
jq -e '.source_commit=="@COMMIT@" and .version=="@VERSION@"' /etc/ming-os-build.json >/dev/null
[[ $(cat /etc/ming-version) == '@VERSION@' ]]
"""

# The synthetic DEB has no network access, maintainer scripts, triggers or
# dependencies. Only its ordinary-user executable creates its own profile.
PACKAGE = r"""
[[ ! -e package-root && ! -L package-root && ! -e /usr/bin/ming-preservation-local ]]
mkdir -p package-root/DEBIAN package-root/usr/bin
cat > package-root/DEBIAN/control <<'CONTROL'
Package: ming-preservation-local
Version: 1.0
Architecture: all
Maintainer: Offline QA <qa@example.invalid>
Description: Disposable slot-local test utility
CONTROL
cat > package-root/usr/bin/ming-preservation-local <<'APP'
#!/bin/sh
set -eu
[ "$(id -un)" = mingtester ] && [ "$HOME" = /home/mingtester ] || exit 1
umask 077
mkdir -p "$HOME/.config"
state="$HOME/.config/qa-local-deb.json"
if [ "$1" = seed ]; then
    set -C
    printf '%s\n' '{"view":"private"}' > "$state"
fi
grep -Fxq '{"view":"private"}' "$state"
echo local-deb-ok
APP
chmod 755 package-root/usr/bin/ming-preservation-local
dpkg-deb --build package-root local.deb
dpkg --install local.deb
echo PRESERVE_DEB_INSTALLED >/dev/ttyS0
"""

USB = r"""
read_media() {
    for ((i=0;i<50;i++)); do
        if [[ -b /dev/sda1 && -b /dev/sda2 && -b /dev/sda5 ]]; then break; fi
        sleep .25
    done
    [[ $(cat /sys/class/block/sda/ro) == 1 && $(blockdev --getsize64 /dev/sda) == 134217728 ]]
    [[ $(lsblk -dnro TRAN /dev/sda) == usb && $(blkid -p -s PTTYPE -o value /dev/sda) == gpt ]]
    [[ $(blkid -p -s TYPE -o value /dev/sda1) == ntfs && $(blkid -p -s TYPE -o value /dev/sda2) == vfat ]]
    echo '@WINDOWS@  /dev/sda' | sha256sum -c --status -
    echo PRESERVE_WINDOWS_VERIFIED >/dev/ttyS0
}
read_media
"""

STAGE = r"""
[[ -f armed && ! -L armed ]]
attempt=$(cat armed)
finish() {
    sync
    systemctl poweroff --no-block
}
trap finish EXIT
if [[ $attempt == cut ]]; then mv armed cut-boot-started; else mv armed "$attempt-started"; fi
sync
export MING_OTA_AB_TRUSTED_STAGING_ROOT=/home/.ming-ota/verified-media
dir=$MING_OTA_AB_TRUSTED_STAGING_ROOT
stage() {
    /usr/local/sbin/ming-ota-ab-stage --iso "$1" --version '@NEXT@' --build-id '@BUILD@' --checksum '@DIGEST@'
}
case "$attempt" in
    cut)
        [[ ! -e $tx && ! -e $dir/damaged.iso ]]
        head -c 65536 "$dir/next.iso" > "$dir/damaged.iso"
        chmod 600 "$dir/damaged.iso"
        if stage "$dir/damaged.iso" >diagnostic 2>&1; then exit 1; else status=$?; fi
        [[ $status == 2 && ! -e $tx ]]
        grep -Fxq 'ming-ota-ab-stage: ISO checksum mismatch' diagnostic
        echo PRESERVE_DAMAGED_REFUSED >/dev/ttyS0
        /usr/bin/python3 -IB cut_watch.py >/dev/ttyS0 &
        for ((i=0;i<50;i++)); do
            [[ ! -e /run/ming-beta-cut-ready ]] || break
            sleep .2
        done
        [[ -f /run/ming-beta-cut-ready ]]
        ;;
    first)
        [[ ! -e $tx && -f cut-started && -f cut-boot-started ]]
        ;;
    retry)
        [[ $(jq -er .status "$tx") == rolled_back ]]
        ;;
    incompatible)
        [[ ! -e $tx ]]
        if stage "$dir/next.iso" >diagnostic 2>&1; then exit 1; else status=$?; fi
        [[ $status == 2 && ! -e $tx ]]
        grep -Fxq '应用数据格式或读写版本不兼容，已停止升级并保留原有资料。' diagnostic
        echo PRESERVE_SCHEMA_REFUSED >/dev/ttyS0
        exit 0
        ;;
    *) exit 3 ;;
esac
echo PRESERVE_STAGING >/dev/ttyS0
stage "$dir/next.iso" >diagnostic 2>&1
jq -e '.status=="pending" and .previous_slot=="A" and .target_slot=="B"' "$tx" >/dev/null
echo PRESERVE_STAGED >/dev/ttyS0
"""

OBSERVE = r"""
[[ $(id -u mingtester) -ge 1000 && $(id -u mingtester) == "$(stat -c %u /home/mingtester)" ]]
[[ $(passwd -S mingtester | awk '{print $2}') == P ]]
id -nG mingtester | tr ' ' '\n' | grep -Fx sudo >/dev/null
if [[ -e $tx ]]; then state=$(jq -er .status "$tx"); else state=fresh; fi
case '@SLOT@':"$state" in
    A:fresh)
        phase=seed; required=fresh
        if [[ -f cut-started ]]; then phase=recovered; fi ;;
    A:rollback_required|A:rolled_back) phase=recovered; required=rolled_back ;;
    B:pending) phase=upgraded; required=confirmed ;;
    A:confirmed) phase=returned; required=confirmed ;;
    B:confirmed) phase=persisted; required=confirmed ;;
    *) exit 2 ;;
esac
echo PREVIOUS_BOOT_@SLOT@_$phase >/dev/ttyS0
if [[ '@SLOT@' == B ]]; then
    jq -e '.build_id=="@BUILD@"' /etc/ming-update/account-migration.json >/dev/null
fi
xfce=false
if [[ '@SLOT@' == A && '@SOURCE@' == preview1 ]]; then xfce=true; fi
check_session() {
    local dm=0 greeter=0 desktop=0
    for ((n=0;n<145;n++)); do
        if [[ -e $tx ]]; then state=$(jq -er .status "$tx"); fi
        if [[ $dm == 0 ]] && systemctl is-active --quiet display-manager.service; then
            echo PRESERVE_DISPLAY_MANAGER >/dev/ttyS0
            dm=1
        fi
        if [[ $greeter == 0 ]] && pgrep -u lightdm -f 'ming-lightdm-greeter|login27.py' >/dev/null; then
            echo PRESERVE_GREETER_PROCESS >/dev/ttyS0
            greeter=1
        fi
        if [[ $desktop == 0 ]] && pgrep -u mingtester -x ming-session >/dev/null; then
            echo PRESERVE_USER_SESSION >/dev/ttyS0
            desktop=1
        fi
        if [[ $state == "$required" ]]; then
            if $xfce; then
                if ! pgrep -u mingtester -x xfce4-session >/dev/null; then sleep 1; continue; fi
                sleep 8
            else
                if ! (pgrep -u mingtester -x ming-session && pgrep -u mingtester -x ming-wm &&
                      pgrep -u mingtester -f '^((/usr/bin/)?python3[^ ]* )?(/usr/bin/)?ming-shell( |$)') >/dev/null; then
                    sleep 1; continue
                fi
                if [[ $phase == seed ]] && ! jq -e '.oobe.completed==true' /home/mingtester/.config/ming/settings.json >/dev/null 2>&1; then
                    sleep 1; continue
                fi
            fi
            echo PRESERVE_PROFILE_BEGIN >/dev/ttyS0
            runuser -u mingtester -- env -i PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 HOME=/home/mingtester \
                /usr/bin/python3 -IB - "$phase" '@SOURCE@' < user.py >/dev/ttyS0
            if [[ $phase == upgraded ]]; then
                entry='Ming OS 高级启动>Ming OS slot '
                grub-editenv list | grep -Fx "saved_entry=${entry}B" >/dev/null
                grub-reboot "${entry}A"
                grub-editenv list | grep -Fx "next_entry=${entry}A" >/dev/null
            fi
            echo PREVIOUS_DESKTOP_@SLOT@_$phase >/dev/ttyS0
            # Give the host time for an actual post-login desktop capture.
            sleep 14
            sync
            if [[ $phase == upgraded ]]; then systemctl reboot --no-block; else systemctl poweroff --no-block; fi
            return
        fi
        sleep 1
    done
    exit 3
}
check_session &
if $xfce; then
    # The XFCE autostart stub always runs. It must exit before opening a
    # setup form. Also require a protected login and an intact user marker.
    echo PRESERVE_XFCE_READY >/dev/ttyS0
    for ((i=0;i<1450;i++)); do
        if pgrep -u mingtester -f '(zenity|yad).*设置账户' >/dev/null; then
            echo PREVIOUS_OOBE_OPEN >/dev/ttyS0
        fi
        sleep .2
    done
fi
exec /usr/bin/python3 -IB continuity.py watch >/dev/ttyS0
"""


def cut_script(old):
    # Adapt only the QA observer to the shipped direct staging invocation.
    # No production key, identity, helper or GRUB state is touched here.
    text = (QA / "cut_watch.py").read_text()
    replacements = {
        'QA = Path("/usr/local/lib/ming-beta-qa")': 'QA = BASE',
        'len(parent) == 11': 'len(parent) == 10',
        'parent[1:4] == [STAGER, "--require-beta-release", "--iso"]': 'parent[1:3] == [STAGER, "--iso"]',
        're.fullmatch(r"/var/lib/ming-update/ab-staging/beta-[a-zA-Z0-9_-]+\\.iso", parent[4])':
            f'parent[3] == "{MEDIA}/next.iso"',
        'parent[5:]': 'parent[4:]',
        '(QA/"armed").read_text() == "first"': '(QA/"cut-boot-started").read_text() == "cut"',
        '"27.0.0-rc.3"': '"27.0.0"',
        '"27.0.0-rc.2"': json.dumps(old["version"]),
    }
    for original, replacement in replacements.items():
        assert text.count(original) == 1
        text = text.replace(original, replacement)
    return text


def render(body, info, slot, source, new, windows_digest, *, splash=False):
    text = COMMON + (USB if body in (OBSERVE, STAGE) else "") + body
    if splash and slot == "B" and body == OBSERVE:
        # QA waits for the real optional post-health service to finish before
        # requesting the existing one-shot A return. It neither starts the
        # service nor edits the shared GRUB menu; the offline host proves the
        # full byte delta independently of this readiness check.
        anchor = '            if [[ $phase == upgraded ]]; then\n                entry='
        assert text.count(anchor) == 1
        text = text.replace(anchor, r"""            if [[ $phase == upgraded ]]; then
                splash_ready=false
                for ((attempt=0;attempt<38;attempt++)); do
                    if grep -Fq "menuentry 'Ming OS slot B - Show startup messages'" /boot/grub/grub.cfg &&
                       grep -Eq 'linux /ming-slots/B/vmlinuz root=UUID=[0-9a-fA-F-]+ ro quiet splash systemd.show_status=auto' /boot/grub/grub.cfg &&
                       [[ $(systemctl show -p ActiveState --value ming-boot-splash-migrate.service) == inactive &&
                          $(systemctl show -p Result --value ming-boot-splash-migrate.service) == success ]]; then
                        splash_ready=true
                        break
                    fi
                    sleep 1
                done
                [[ $splash_ready == true ]]
                echo PRESERVE_BOOTSPLASH_CONFIRMED >/dev/ttyS0
                entry=""")
    for name, value in dict(COMMIT=info["source_commit"], VERSION=info["version"], KEY=KEY_SHA,
                            SLOT=slot, SOURCE=source, WINDOWS=windows_digest, NEXT=new["version"],
                            BUILD=new["build_id"], DIGEST=new["iso_sha256"]).items():
        text = text.replace("@" + name + "@", value)
    assert not re.search(r"@[A-Z]+@", text)
    return text.encode()


def install_unit(g, name, script, conditions):
    file = "ming-preserve-" + name + ".service"
    path = UNIT + file
    assert not g.exists(path) and not g.is_symlink(path)
    g.write(ROOT + "/" + name, script)
    g.write(path, f"""[Unit]
Description=Private offline upgrade evidence
ConditionVirtualization=vm
After=local-fs.target
RequiresMountsFor=/home /boot
Before=display-manager.service
{conditions}
[Service]
Type={'simple' if name == 'observe' else 'oneshot'}
ExecStart=/bin/bash {ROOT}/{name}
TimeoutStartSec=880
StandardOutput=null
StandardError=null
""".encode())
    g.ln_s("../" + file, UNIT + "multi-user.target.wants/" + file)


def install(g, vm, slot):
    info = vm.old if slot == "A" else vm.new
    assert not g.exists(ROOT) and not g.is_symlink(ROOT)
    g.mkdir_mode(ROOT, 0o700)

    def script(body):
        return render(body, info, slot, vm.baseline, vm.new, vm.original_windows["windows"],
                      splash=getattr(vm, "splash_expected", False))

    g.write(ROOT + "/user.py", (HERE / "preservation_user.py").read_bytes())
    g.write(ROOT + "/continuity.py", (HERE / "continuity_guest.py").read_bytes())
    install_unit(g, "observe", script(OBSERVE), f"After=ming-slot-users.service\nBefore=ming-preserve-stage.service ming-preserve-provision-legacy.service\nConditionPathExists=!{ROOT}/armed\nConditionPathExists=!{ROOT}/provision")
    if slot == "A":
        g.write(ROOT + "/cut_watch.py", cut_script(info).encode())
        g.write(ROOT + "/release.json", json.dumps(dict(version=vm.new["version"], architecture="amd64",
                                                       build_id=vm.new["build_id"], checksum=vm.new["iso_sha256"])).encode())
        install_unit(g, "stage", script(STAGE), f"ConditionPathExists={ROOT}/armed")
        if info["version"] == LEGACY:
            from transition import DRIVER, DOC
            # Same protected synthetic two-user setup as the original legacy
            # lab. Separate it from staging so we can log into A before OTA.
            base, boundary, _ = DRIVER.partition("step=stage\n")
            assert boundary
            base = base.replace("MingQAUpgrade", "MingQAPrevious").replace("/var/lib/ming-acceptance", ROOT)
            base = base.replace("aaccept", "mingtester").replace("pending", "provision")
            base += """
runuser -u mingtester -- sh -ec 'umask 077; mkdir -p "$HOME/.config/ming-os"; echo configured > "$HOME/.config/ming-os/oobe-account-done"'
step=provisioned
"""
            g.write(ROOT + "/sample", DOC)
            g.write(ROOT + "/account", f"mingtester:{vm.test_secret}:19872:19872:mingtester:/home/mingtester:/bin/bash\n".encode())
            g.chmod(0o600, ROOT + "/account")
            g.write(ROOT + "/provision", b"yes")
            install_unit(g, "provision-legacy", script(base), "After=ming-autologin-setup.service ming-preserve-package.service\nConditionPathExists=" + ROOT + "/provision")
        install_unit(g, "package", script(PACKAGE), "ConditionPathExists=!" + ROOT + "/local.deb")
