#!/usr/bin/env bash
set -euo pipefail

LAYOUT="${MING_OTA_AB_LAYOUT:-/etc/ming-update/slots.json}"
TRANSACTION="${MING_OTA_AB_TRANSACTION:-/home/.ming-ota/ab-transaction.json}"
MOUNT_ROOT="${MING_OTA_AB_MOUNT_ROOT:-/run/ming-ota-inactive}"
ISO=""
VERSION=""
BUILD_ID=""
CHECKSUM=""
ISO_MOUNT=""
CHECK_ROOT=""
REQUIRE_BETA_RELEASE=false
TRUSTED_STAGING_ROOT="${MING_OTA_AB_TRUSTED_STAGING_ROOT:-/var/lib/ming-update/ab-staging}"

fail() { printf 'ming-ota-ab-stage: %s\n' "$*" >&2; exit 2; }
cleanup() {
    if mountpoint -q "${MOUNT_ROOT}" 2>/dev/null; then
        umount "${MOUNT_ROOT}" || true
    fi
    if [[ -n "${CHECK_ROOT}" ]]; then
        if mountpoint -q "${CHECK_ROOT}" 2>/dev/null; then
            umount "${CHECK_ROOT}" || true
        fi
        rmdir "${CHECK_ROOT}" 2>/dev/null || true
    fi
    if [[ -n "${ISO_MOUNT}" ]] && mountpoint -q "${ISO_MOUNT}" 2>/dev/null; then
        umount "${ISO_MOUNT}" || true
    fi
    [[ -z "${ISO_MOUNT}" ]] || rmdir "${ISO_MOUNT}" 2>/dev/null || true
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --require-beta-release) REQUIRE_BETA_RELEASE=true; shift ;;
        --iso) [[ $# -ge 2 ]] || fail "--iso requires a path"; ISO="$2"; shift 2 ;;
        --version) [[ $# -ge 2 ]] || fail "--version requires a value"; VERSION="$2"; shift 2 ;;
        --build-id) [[ $# -ge 2 ]] || fail "--build-id requires a value"; BUILD_ID="$2"; shift 2 ;;
        --checksum) [[ $# -ge 2 ]] || fail "--checksum requires a value"; CHECKSUM="$2"; shift 2 ;;
        *) fail "unknown argument: $1" ;;
    esac
done

[[ ${EUID:-$(id -u)} -eq 0 ]] || fail "root privileges are required"
# All signed online, offline and beta writers share this guard. Do not
# install cleanup until we own the lock and know the mountpoint was free.
exec 9>>/run/ming-ota-ab-stage.lock
flock -n 9 || fail "another A/B stage is running"
if [[ -e "$TRANSACTION" || -L "$TRANSACTION" ]]; then
    [[ -f "$TRANSACTION" && ! -L "$TRANSACTION" ]] &&
        jq -e '.status == "confirmed" or .status == "rolled_back"' "$TRANSACTION" >/dev/null ||
        fail "pending, rollback-required or invalid A/B transaction"
fi
if mountpoint -q "$MOUNT_ROOT" 2>/dev/null; then
    fail "inactive staging mount is busy"
fi
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
[[ -f "${ISO}" && ! -L "${ISO}" ]] || fail "ISO is missing or unsafe"
[[ "${CHECKSUM}" =~ ^[A-Fa-f0-9]{64}$ ]] || fail "checksum is invalid"
[[ "${VERSION}" =~ ^[0-9]+(\.[0-9]+){1,3}([A-Za-z0-9._-]*)?$ ]] || fail "version is invalid"
[[ -n "${BUILD_ID}" ]] || fail "build id is invalid"
ming-ota-ab validate-identity --version "${VERSION}" --build-id "${BUILD_ID}" \
    || fail "build id is invalid"
command -v grub-reboot >/dev/null 2>&1 || fail "grub-reboot is unavailable"
command -v grub-editenv >/dev/null 2>&1 || fail "grub-editenv is unavailable"
ISO="$(readlink -f -- "${ISO}")" || fail "cannot resolve trusted ISO staging path"
trusted_root="$(readlink -f -- "${TRUSTED_STAGING_ROOT}")" || fail "trusted ISO staging root is missing"
[[ "${ISO}" == "${trusted_root}/"*.iso ]] || fail "ISO is outside trusted ISO staging"
[[ "$(stat -c '%u:%g:%a' "${trusted_root}")" == "0:0:700" ]] || fail "trusted ISO staging directory ownership or mode is unsafe"
[[ "$(stat -c '%u:%g:%a' "${ISO}")" == "0:0:600" ]] || fail "trusted ISO staging file ownership or mode is unsafe"
[[ "$(sha256sum -- "${ISO}" | awk '{print $1}')" == "${CHECKSUM,,}" ]] || fail "ISO checksum mismatch"

status="$(ming-ota-ab --layout "${LAYOUT}" --transaction "${TRANSACTION}" status)" \
    || fail "ming-ota-ab status rejected this machine"
active="$(jq -r '.active_slot' <<<"${status}")"
target="$(jq -r '.inactive_slot' <<<"${status}")"
target_device="$(jq -r '.inactive.device' <<<"${status}")"
target_uuid="$(jq -r '.inactive.uuid' <<<"${status}")"
target_entry="$(jq -r '.inactive.grub_entry' <<<"${status}")"
target_label="${target_entry##*>}"
case "${target_entry}" in
    "Ming OS 高级启动>Ming OS slot ${target}") ;;
    *) fail "target GRUB entry must include Ming OS 高级启动> submenu path" ;;
esac
[[ "${active}" != "${target}" && "${target_device}" == /dev/* ]] || fail "inactive slot identity is invalid"
[[ -b "${target_device}" ]] || fail "inactive slot is not a block device"
[[ "$(findmnt -nro UUID -T /)" != "${target_uuid}" ]] || fail "refusing to overwrite the mounted root slot"
[[ -z "$(findmnt -nro TARGET -S "${target_device}" 2>/dev/null || true)" ]] || fail "inactive slot is already mounted"
[[ -z "$(findmnt -nro TARGET -S "UUID=${target_uuid}" 2>/dev/null || true)" ]] || fail "inactive slot UUID is already mounted"
[[ "$(blkid -s UUID -o value "${target_device}")" == "${target_uuid}" ]] || fail "inactive slot UUID changed"
grep -Fq "submenu 'Ming OS 高级启动'" /boot/grub/grub.cfg \
    || fail "Ming advanced GRUB submenu is absent"
grep -Fq "menuentry '${target_label}'" /boot/grub/grub.cfg \
    || grep -Fq "menuentry \"${target_label}\"" /boot/grub/grub.cfg \
    || fail "target slot is absent from grub.cfg"
grep -Fq "/ming-slots/${target}/vmlinuz" /boot/grub/grub.cfg \
    || fail "target GRUB entry does not use its slot-specific kernel"
grep -Fq "/ming-slots/${target}/initrd.img" /boot/grub/grub.cfg \
    || fail "target GRUB entry does not use its slot-specific initrd"

ISO_MOUNT="$(mktemp -d /run/ming-ota-iso.XXXXXX)"
mount -o loop,ro "${ISO}" "${ISO_MOUNT}"
squash="${ISO_MOUNT}/live/filesystem.squashfs"
[[ -f "${squash}" ]] || fail "ISO has no live filesystem"
expanded_bytes=""
if [[ -s "${ISO_MOUNT}/live/filesystem.size" ]]; then
    expanded_bytes="$(tr -d '[:space:]' < "${ISO_MOUNT}/live/filesystem.size")"
fi
if [[ ! "${expanded_bytes}" =~ ^[0-9]+$ || "${expanded_bytes}" -le 0 ]]; then
    expanded_bytes="$(unsquashfs -lln "${squash}" 2>/dev/null \
        | awk '$3 ~ /^[0-9]+$/ {total += $3} END {printf "%.0f", total}')"
fi
[[ "${expanded_bytes}" =~ ^[0-9]+$ && "${expanded_bytes}" -gt 0 ]] \
    || fail "cannot determine expanded filesystem size"
capacity="$(blockdev --getsize64 "${target_device}")"
headroom=$((expanded_bytes / 10))
[[ "${headroom}" -ge 1073741824 ]] || headroom=1073741824
required=$((expanded_bytes + headroom))
[[ "${capacity}" -gt "${required}" ]] || fail "inactive slot is too small for expanded filesystem"

# Check the authenticated payload as data only, before touching the previous
# fallback slot. Recheck on first boot after the active session has stopped.
CHECK_ROOT="$(mktemp -d /run/ming-ota-check.XXXXXX)"
mount -t squashfs -o loop,ro,nosuid,nodev,noexec "${squash}" "${CHECK_ROOT}"
if [[ "$REQUIRE_BETA_RELEASE" == true ]]; then
    # Only the separately authenticated beta route requires this additional
    # embedded release receipt. A signed index cannot upgrade a lab build
    # into a release or make it safe to overwrite the inactive slot.
    receipt="$CHECK_ROOT/etc/ming-os-build.json"
    [[ -f "$receipt" && ! -L "$receipt" && $(realpath "$receipt") == "$receipt" ]] ||
        fail "缺少可验证的内测发行记录"
    jq -e --arg version "$VERSION" --arg build "$BUILD_ID" '
        .release_eligible==true and .profile!="vm-test" and (.profile|type=="string" and length>0)
        and .architecture=="amd64" and .version==$version and .build_id==$build
        and (.source_commit|type=="string" and test("^[a-f0-9]{40}$"))' "$receipt" >/dev/null ||
        fail "此镜像没有获准进入内测通道，未写入备用系统槽"
fi
/usr/local/sbin/ming-slot-users --preflight-root "${CHECK_ROOT}" \
    --version "${VERSION}" --build-id "${BUILD_ID}" \
    || fail "无法确认账户和个人资料可安全升级及回滚，原系统未更改"
umount "${CHECK_ROOT}"
rmdir "${CHECK_ROOT}"
CHECK_ROOT=""

mkdir -p "${MOUNT_ROOT}"
mount -o rw,nosuid,nodev "${target_device}" "${MOUNT_ROOT}"
filesystem_bytes="$(df --output=size -B1 "${MOUNT_ROOT}" | tail -n 1 | tr -d ' ')"
[[ "${filesystem_bytes}" =~ ^[0-9]+$ && "${filesystem_bytes}" -gt "${required}" ]] \
    || fail "inactive filesystem has insufficient expanded capacity"
find "${MOUNT_ROOT}" -mindepth 1 -maxdepth 1 -xdev -exec rm -rf -- {} +
unsquashfs -f -d "${MOUNT_ROOT}" "${squash}"
ming-ota-ab --layout "${LAYOUT}" prepare-root --root "${MOUNT_ROOT}" --target "${target}"
kernel="$(find "${MOUNT_ROOT}/boot" -maxdepth 1 -type f -name 'vmlinuz-*' -print | sort -V | tail -n 1)"
initrd="$(find "${MOUNT_ROOT}/boot" -maxdepth 1 -type f -name 'initrd.img-*' -print | sort -V | tail -n 1)"
[[ -f "${kernel}" && -f "${initrd}" ]] || fail "new slot kernel or initrd is missing"
slot_boot="/boot/ming-slots/${target}"
install -d -o root -g root -m 0755 "${slot_boot}"
install -o root -g root -m 0644 "${kernel}" "${slot_boot}/.vmlinuz.new"
install -o root -g root -m 0644 "${initrd}" "${slot_boot}/.initrd.img.new"
mv -f "${slot_boot}/.vmlinuz.new" "${slot_boot}/vmlinuz"
mv -f "${slot_boot}/.initrd.img.new" "${slot_boot}/initrd.img"
# Installer GRUB entries use /ming-slots/${target}/vmlinuz and
# /ming-slots/${target}/initrd.img on the shared boot filesystem.
sync -f "${MOUNT_ROOT}"
sync -f "${slot_boot}"
umount "${ISO_MOUNT}"
rmdir "${ISO_MOUNT}"
ISO_MOUNT=""

# Transaction command: ming-ota-ab begin
ming-ota-ab --layout "${LAYOUT}" --transaction "${TRANSACTION}" begin \
    --target "${target}" --version "${VERSION}" --build-id "${BUILD_ID}" --checksum "${CHECKSUM}" >/dev/null
grub-reboot "${target_entry}" || fail "grub-reboot failed for target slot"
grub_env="$(grub-editenv list 2>/dev/null)" || {
    grub-editenv unset next_entry >/dev/null 2>&1 || true
    fail "grub-editenv readback failed"
}
grep -Fqx "next_entry=${target_entry}" <<<"${grub_env}" \
    || {
        grub-editenv unset next_entry >/dev/null 2>&1 || true
        fail "GRUB next_entry readback failed"
    }
printf 'staged slot %s; previous slot %s remains the default\n' "${target}" "${active}"
