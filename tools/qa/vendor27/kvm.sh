#!/bin/bash
# Ephemeral diagnostic only, on an isolated GitHub Actions Linux runner.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == bzm2008/ming-os ]]
[[ ${GITHUB_REF:-} == refs/heads/codex/ming-os-27-rc2 && -c /dev/kvm && -d ${RUNNER_TEMP:?} ]]
test -f assets/ming-store-core.py
test -f tools/qa/vendor27/kvm-init
guest=$(mktemp -d "$RUNNER_TEMP/vendor27-kvm.XXXXXXXX")
output="$RUNNER_TEMP/vendor-kvm.json"
printf '%s\n' '{"ok":false,"error":"guest_preparation"}' > "$output"
# Never export a rootfs, installer, raw X output or console as evidence.
trap 'sudo rm -f -- "$guest/kernel" "$guest/root.cpio.gz" "$guest/console" && rmdir "$guest"' EXIT
docker run --rm -v "$PWD/assets:/src/assets:ro" -v "$PWD/tools/qa/vendor27:/src/qa:ro" \
    -v "$guest:/out:rw" debian:13 bash -euo pipefail -c '
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get -yqq install --no-install-recommends -o Acquire::Retries=3 \
        linux-image-cloud-amd64 busybox cpio gzip iproute2 passwd python3 ca-certificates fonts-noto-cjk \
        dbus dbus-x11 xvfb xauth openbox xdotool x11-utils wmctrl procps desktop-file-utils libglib2.0-bin \
        xdg-utils libgtk-3-0t64 libgtk-3-bin libgl1-mesa-dri libgl1 libegl1 libasound2t64 libgbm1 libxss1 \
        libxtst6 libnss3 libnotify4 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-image0 \
        libxcb-keysyms1 libxcb-render-util0 libxcb-xinerama0 libxcb-xkb1 libxcb-randr0 libxcb-shape0 \
        libxcb-xfixes0 libx11-xcb1 libpulse0 libsecret-1-0 libdbus-1-3 libxcomposite1 libxdamage1 \
        libxrandr2 libxfixes3 libdrm2 libatspi2.0-0 libuuid1
    useradd -m -u 1000 -s /bin/bash vendorfixture
    qa=/lab/tools/qa/vendor27
    install -d "$qa" /lab/assets/ming-store-catalog "$qa/ming-store-catalog"
    install -m644 /src/qa/{fixture_user,check_session,kvm_lab,run_disposable}.py "$qa/"
    install -m644 /src/assets/ming-store{,-core,-control}.py /lab/assets/
    install -m644 /src/assets/ming-store{,-core}.py "$qa/"
    install -m644 /src/assets/ming-store-catalog/vendor-official.json /lab/assets/ming-store-catalog/
    install -m644 /src/assets/ming-store-catalog/vendor-official.json "$qa/ming-store-catalog/"
    install -m755 /src/qa/kvm-init /init
    python3 -IB "$qa/kvm_lab.py" fetch
    # Confirm the unmodified DEB has no unsatisfied offline dependencies.
    apt-get --no-remove --no-install-recommends -s install /lab/qq.deb | grep "^Inst "
    cp /boot/vmlinuz-* /out/kernel
    cd /
    find . -xdev \( -path ./out -o -path ./src -o -path ./.dockerenv -o -path ./proc -o -path ./sys \
        -o -path ./dev -o -path ./boot -o -path ./usr/lib/modules -o -path ./var/lib/apt/lists \
        -o -path ./var/cache/apt \) -prune -o -print0 | cpio --null -o -H newc | gzip -1 > /out/root.cpio.gz
    '
printf '%s\n' '{"ok":false,"error":"boot_or_probe_timeout"}' > "$output"
sudo timeout 340 qemu-system-x86_64 -machine q35,accel=kvm -cpu host -m 4096 -smp 2 \
    -nodefaults -display none -no-reboot -nic none -serial stdio -kernel "$guest/kernel" \
    -initrd "$guest/root.cpio.gz" -append 'console=ttyS0 quiet panic=1 rdinit=/init ming.vendor27=qq' > "$guest/console"
result=$(tr -d '\r' < "$guest/console" | sed -n '/^MING_VENDOR27_BEGIN$/,/^MING_VENDOR27_END$/p' | sed '1d;$d')
if jq -e 'type=="object" and has("ok")' <<< "$result" >/dev/null && [[ -n $result ]]; then
    jq . <<< "$result" > "$output"
fi
cat "$output"
jq -e '.ok and .network=="none" and .app=="qq" and .normal_exit_verified and .renderer_restricted and .dpkg_clean' "$output"
