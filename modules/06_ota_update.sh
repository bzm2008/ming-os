#!/usr/bin/env bash
# ============================================================================
# Ming OS module 06: OTA update system
# ============================================================================

set -uo pipefail

readonly OTA_CONFIG_DIR="/etc/ming-update"
readonly OTA_CACHE_DIR="/var/cache/ming-update"
readonly OTA_UPDATE_SERVER="https://ming.sca-hub.cn"
readonly OTA_LEGACY_UPDATE_SERVER="https://ming.scallion.uno"
readonly OTA_API_ENDPOINT="/api/onion-update"

install_ota_dependencies() {
    echo "Installing OTA update dependencies..."
    apt install -y --no-install-recommends \
        curl wget jq rsync python3 squashfs-tools zenity yad libnotify-bin \
        pkexec polkitd lxpolkit minisign aria2
}

deploy_ota_release_trust() {
    local source="/tmp/ming-build/assets/ota-release.minisign.pub"
    local destination="/etc/ming-update/ota-release.minisign.pub"
    install -d -o root -g root -m 0755 /etc/ming-update
    if [[ ! -s "${source}" ]]; then
        # Internal/test images may intentionally remain browse-only until the
        # release public key is provisioned.  Never install a guessed key.
        rm -f -- "${destination}"
        echo "OTA release public key not provisioned; online OTA verification is disabled."
        return 0
    fi
    [[ ! -L "${source}" && "$(stat -c '%u:%g' "${source}")" == "0:0" ]] || {
        echo "OTA release public key source is not root-owned or is a symlink" >&2
        return 1
    }
    # Minisign public keys have a comment line followed by a base64 key line.
    grep -Eq '^RW[A-Za-z0-9+/=]{40,}$' "${source}" || {
        echo "OTA release public key format is invalid" >&2
        return 1
    }
    install -o root -g root -m 0644 "${source}" "${destination}"
}

deploy_ota_backup_engine() {
    local source="/tmp/ming-build/assets/ming-ota-backup.sh"
    if [[ ! -s "${source}" ]]; then
        echo "[06_ota_update][ERROR] Missing OTA backup engine: ${source}" >&2
        return 1
    fi
    install -m 0755 "${source}" /usr/local/sbin/ming-ota-backup
    bash -n /usr/local/sbin/ming-ota-backup
}

deploy_ota_ab_engine() {
    local controller="/tmp/ming-build/assets/ming-ota-ab.py"
    local stage="/tmp/ming-build/assets/ming-ota-ab-stage.sh"
    if [[ ! -s "${controller}" || ! -s "${stage}" ]]; then
        echo "[06_ota_update][ERROR] Missing OTA A/B engine assets" >&2
        return 1
    fi
    install -m 0755 "${controller}" /usr/local/sbin/ming-ota-ab
    install -m 0755 "${stage}" /usr/local/sbin/ming-ota-ab-stage
    python3 -m py_compile /usr/local/sbin/ming-ota-ab
    bash -n /usr/local/sbin/ming-ota-ab-stage
}

deploy_ota_bundle_engine() {
    local source="/tmp/ming-build/assets/ming-ota-bundle.py"
    if [[ ! -s "${source}" ]]; then
        echo "[06_ota_update][ERROR] Missing offline OTA bundle validator: ${source}" >&2
        return 1
    fi
    install -d -o root -g root -m 0755 /usr/lib/ming-os
    install -o root -g root -m 0755 "${source}" /usr/lib/ming-os/ming-ota-bundle.py
    install -o root -g root -m 0644 /tmp/ming-build/assets/ming_ota_mirrors.py \
        /usr/lib/ming-os/ming_ota_mirrors.py || return 1
    install -o root -g root -m 0644 /tmp/ming-build/assets/ming_ota_torrent.py \
        /usr/lib/ming-os/ming_ota_torrent.py || return 1
    install -o root -g root -m 0644 /tmp/ming-build/assets/ming_ota_import.py \
        /usr/lib/ming-os/ming_ota_import.py || return 1
    python3 -m py_compile /usr/lib/ming-os/ming_ota_mirrors.py /usr/lib/ming-os/ming_ota_torrent.py /usr/lib/ming-os/ming_ota_import.py || return 1
    python3 -m py_compile /usr/lib/ming-os/ming-ota-bundle.py || return 1
    # A power cut or SIGKILL can bypass EXIT cleanup. Only at boot, before
    # users start new updates, reclaim the reserved private temporary names.
    install -d -m 0755 /usr/lib/tmpfiles.d
    printf '%s\n' 'r! /var/lib/ming-update/ab-staging/.offline-????????.iso - - - -' \
        > /usr/lib/tmpfiles.d/ming-offline-update.conf
}

deploy_ota_cli() {
    echo "Deploying ming-update CLI..."

    cat > /usr/local/bin/ming-update << 'OTACLI'
#!/usr/bin/env bash
set -euo pipefail

resolve_home() {
    local uid home
    uid="${EUID:-$(id -u)}"
    home="$(getent passwd "${uid}" 2>/dev/null | cut -d: -f6 || true)"
    if [[ -n "${home}" ]]; then
        printf '%s\n' "${home}"
    elif [[ "${uid}" -eq 0 ]]; then
        printf '%s\n' /root
    else
        printf '%s\n' "/tmp/ming-update-${uid}"
    fi
}

HOME="${HOME:-$(resolve_home)}"
export HOME

readonly SCRIPT_VERSION="1.3.1"
readonly CONFIG_DIR="/etc/ming-update"
readonly CACHE_DIR="/var/cache/ming-update"
readonly STATE_FILE="${CONFIG_DIR}/state.json"
readonly CONFIG_FILE="${CONFIG_DIR}/config.json"
readonly STAGING_DIR="/var/lib/ming-update"
readonly STAGING_RECORD="/var/lib/ming-update/staging.json"
readonly AB_STAGING_DIR="/var/lib/ming-update/ab-staging"
readonly INSTALL_MODE_FILE="/etc/ming-update/install-mode.json"
readonly USER_CONFIG_DIR="${HOME}/.config/ming-update"
readonly USER_CACHE_DIR="${HOME}/.cache/ming-update"
readonly USER_STATE_FILE="${USER_CONFIG_DIR}/state.json"
readonly USER_CONFIG_FILE="${USER_CONFIG_DIR}/config.json"
readonly UPDATE_SERVER="https://ming.sca-hub.cn"
readonly LEGACY_UPDATE_SERVER="https://ming.scallion.uno"
readonly API_ENDPOINT="/api/onion-update"
readonly DOWNLOAD_SERVER="https://downloads.sca-hub.cn"
readonly GITEE_OTA_MANIFEST="https://gitee.com/bai-sca/ming-os-updates/raw/main/stable.json"
readonly GITHUB_OTA_MANIFEST="https://github.com/bzm2008/ming-os/releases/download/ming-os-ota-stable/stable.json"
readonly BACKGROUND_AVAILABILITY_FILE="${CACHE_DIR}/background-availability.json"
readonly OTA_RELEASE_PUBLIC_KEY="/etc/ming-update/ota-release.minisign.pub"
readonly OFFLINE_BUNDLE_TOOL="/usr/lib/ming-os/ming-ota-bundle.py"
readonly OFFLINE_BUNDLE_CACHE="/var/lib/ming-update/offline"

log_info() { printf '[INFO] %s\n' "$*"; }
log_warn() { printf '[WARN] %s\n' "$*" >&2; }
log_error() { printf '[ERROR] %s\n' "$*" >&2; }
log_step() { printf '\n=====> %s <=====\n\n' "$*"; }

offline_bundle_verify_signature() {
    # No caller-provided key, output path or scan options are admitted by
    # the public command dispatcher. The verifier reads a single pinned fd.
    python3 -I -B "${OFFLINE_BUNDLE_TOOL}" --current-version "$(current_version)" \
        --verify-key "${OTA_RELEASE_PUBLIC_KEY}" --staging "${AB_STAGING_DIR}" "$@"
}

offline_bundle_scan() {
    [[ -n "${1:-}" ]] || { printf '{"ok":false,"reason":"missing_bundle"}\n'; return 1; }
    offline_bundle_verify_signature -- "$1"
}

offline_bundle_stage() (
    local bundle="${1:-}" expected="${2:-}" result bundle_sha payload_sha version build_id
    local tx=/home/.ming-ota/ab-transaction.json old
    [[ "$EUID" -eq 0 ]] || { log_error "离线更新暂存需要管理员权限。"; return 1; }
    [[ -n "${bundle}" && "${expected}" =~ ^[A-Fa-f0-9]{64}$ ]] || {
        log_error "必须提供更新包路径和已确认的 SHA256 指纹。"
        return 1
    }
    major_ota_allowed || return 1
    ota_ab_status_json | jq -e '.ready == true' >/dev/null || {
        log_error "离线更新需要可验证的 A/B 系统槽。"
        return 1
    }
    if [[ -e "$tx" || -L "$tx" ]]; then
        [[ -f "$tx" && ! -L "$tx" ]] &&
            jq -e '.status == "confirmed" or .status == "rolled_back"' "$tx" >/dev/null || {
            log_error "已有更新等待启动确认或回滚，或事务记录异常。"
            return 1
        }
    fi
    umask 077
    exec 8>>/run/ming-offline-stage.lock
    flock -n 8 || { log_error "已有离线更新正在处理。"; return 1; }
    for dir in "${OFFLINE_BUNDLE_CACHE}" "${AB_STAGING_DIR}"; do
        [[ ! -L "$dir" ]] || return 1
        install -d -o root -g root -m 0700 "$dir"
        [[ "$(realpath -e -- "$dir")" == "$dir" ]] || return 1
    done
    # Only orphaned, private copies from this writer, under the same lock.
    for old in "${AB_STAGING_DIR}"/.offline-????????.iso; do
        [[ -f "$old" && ! -L "$old" && "$(stat -c '%u:%g:%a:%h' "$old")" == 0:0:600:1 ]] || continue
        rm -f -- "$old"
    done
    offline_private_iso="$(mktemp --suffix=.iso "${AB_STAGING_DIR}/.offline-XXXXXXXX")"
    trap 'rm -f -- "$offline_private_iso"' EXIT
    trap 'exit 130' INT TERM HUP
    if ! result="$(offline_bundle_verify_signature --expected "$expected" --target "$offline_private_iso" -- "$bundle")"; then
        printf '%s\n' "$result"
        return 1
    fi
    jq -e '.ok == true and .signature_verified == true and .space_ok == true' <<<"$result" >/dev/null || return 1
    bundle_sha="$(jq -er '.bundle_sha256' <<<"$result")"
    [[ "$bundle_sha" == "${expected,,}" ]] || return 1
    payload_sha="$(jq -er '.payload_sha256' <<<"$result")"
    version="$(jq -er '.version' <<<"$result")"
    build_id="$(jq -er '.build_id' <<<"$result")"
    [[ "$(stat -c %s -- "$offline_private_iso")" == "$(jq -er '.payload_size' <<<"$result")" ]] || return 1
    # The shared engine rereads the private copy's hash before any mount.
    /usr/local/sbin/ming-ota-ab-stage --iso "${offline_private_iso}" --version "${version}" \
        --build-id "${build_id}" --checksum "${payload_sha}" >&2 || {
        log_error "写入备用系统失败，请检查系统更新状态。"
        return 1
    }
    # No boot entry points to the staging ISO. Leave only a transaction-bound
    # receipt and a boot-local, path-free view for unprivileged Settings.
    target_receipt="$(mktemp /run/.ming-offline-status.XXXXXXXX)"
    if jq -e '{ok:true,status:"staged",version,build_id}' <<<"$result" > "$target_receipt" &&
            chmod 0644 "$target_receipt"; then
        mv -f -- "$target_receipt" /run/ming-offline-status.json
    else
        rm -f -- "$target_receipt"
    fi
    offline_bundle_receipt
)

offline_bundle_receipt() {
    local target_iso="" payload=""
    # New receipts reference the transaction, never a retained ISO.
    local record_tmp="${OFFLINE_BUNDLE_CACHE}/.staging.$$.tmp"
    jq -ne --arg path "${bundle}" --arg sha "${bundle_sha}" --arg payload "${payload}" \
       --argjson scan "${result}" \
       --arg iso "${target_iso}" \
       '{status:"staged", source_bundle:$path, bundle_sha256:$sha, payload_path:$payload, iso_path:$iso, scan:$scan, staged_at:(now|todateiso8601)}' \
       > "${record_tmp}" && chmod 0600 "${record_tmp}" &&
        mv -f -- "${record_tmp}" "${OFFLINE_BUNDLE_CACHE}/staging.json" || {
        rm -f -- "${record_tmp}"
        log_error "A/B 已暂存，但离线更新记录写入失败。请检查系统更新状态，勿重复暂存。"
        return 1
    }
    printf '%s\n' "${result}" | jq --arg state "${OFFLINE_BUNDLE_CACHE}/staging.json" '. + {status:"staged", state_path:$state}'
}

offline_bundle_status() {
    local record="${OFFLINE_BUNDLE_CACHE}/staging.json" status iso expected actual
    if [[ "$EUID" -ne 0 && -f /run/ming-offline-status.json && ! -L /run/ming-offline-status.json &&
          "$(stat -c %u:%a /run/ming-offline-status.json)" == 0:644 ]]; then
        jq -e '{ok,status,version,build_id}' /run/ming-offline-status.json
        return
    fi
    if [[ ! -f "${record}" || -L "${record}" ]]; then
        printf '{"status":"none","ok":true}\n'
        return 0
    fi
    status="$(jq -r '.status // ""' "${record}" 2>/dev/null || true)"
    iso="$(jq -r '.iso_path // ""' "${record}" 2>/dev/null || true)"
    expected="$(jq -r '.scan.payload_sha256 // ""' "${record}" 2>/dev/null || true)"
    if [[ "$status" == staged && -z "$iso" ]]; then
        offline_transaction_status "$record" /home/.ming-ota/ab-transaction.json
        return
    fi
    [[ "${status}" == staged && "${iso}" == "${AB_STAGING_DIR}/"*.iso &&
       -f "${iso}" && ! -L "${iso}" &&
       "$(stat -c '%u:%a' "${iso}" 2>/dev/null || true)" == "0:600" ]] || {
        printf '{"status":"failed","ok":false,"error":"暂存状态或 ISO 不可信。"}\n'
        return 1
    }
    actual="$(sha256sum -- "${iso}" | awk '{print $1}')"
    [[ "${actual,,}" == "${expected,,}" ]] || {
        printf '{"status":"failed","ok":false,"error":"暂存 ISO 校验失败。"}\n'
        return 1
    }
    jq '{ok:true,status,version:.scan.version,build_id:.scan.build_id,bundle_sha256,iso_path}' "${record}"
}

offline_transaction_status() {
    local record="$1" tx="$2"
    if [[ ! -e "$tx" && ! -L "$tx" ]]; then
        printf '{"status":"none","ok":true}\n'
        return
    fi
    if [[ -f "$tx" && ! -L "$tx" && "$(stat -c %u:%a "$record")" == 0:600 ]]; then
        if jq -e '.status == "confirmed" or .status == "rolled_back" or .status == "rollback_required"' "$tx" >/dev/null; then
            printf '{"status":"none","ok":true}\n'
            return
        fi
        if jq -e --slurpfile receipt "$record" '
          .status == "pending" and .version == $receipt[0].scan.version and
          .build_id == $receipt[0].scan.build_id and (.checksum | test("^[a-f0-9]{64}$")) and
          .checksum == ($receipt[0].scan.payload_sha256 | ascii_downcase)
        ' "$tx" >/dev/null; then
            jq '{ok:true,status,version:.scan.version,build_id:.scan.build_id,bundle_sha256}' "$record"
            return
        fi
    fi
    printf '{"status":"failed","ok":false,"error":"离线更新记录与启动事务不符。"}\n'
    return 1
}

major_ota_allowed() {
    # A preserved dual-boot install cannot safely replace a complete root
    # slot.  Refuse all major/A-B writes while retaining patch/minor updates.
    if [[ ! -e "${INSTALL_MODE_FILE}" ]]; then
        return 0
    fi
    if [[ ! -f "${INSTALL_MODE_FILE}" || -L "${INSTALL_MODE_FILE}" ]]; then
        log_error "安装模式文件不可信，拒绝大版本 A/B OTA。"
        return 1
    fi
    local mode major_ota
    if ! jq -e '
        type == "object" and
        (.mode | type == "string") and
        (.major_ota | type == "string")
    ' "${INSTALL_MODE_FILE}" >/dev/null 2>&1; then
        log_error "安装模式文件结构无效，拒绝大版本 A/B OTA。"
        return 1
    fi
    mode="$(jq -r '.mode' "${INSTALL_MODE_FILE}")"
    major_ota="$(jq -r '.major_ota' "${INSTALL_MODE_FILE}")"
    case "${mode}:${major_ota}" in
        blank_ab:ab_slot|legacy_mbr:ab_slot) return 0 ;;
        dual_boot_preserve:disabled_dual_boot)
            log_error "此安装为保留双系统模式，大版本 A/B OTA 已禁用；patch/minor 仍可使用。"
            return 1
            ;;
        *)
            log_error "安装模式与 OTA 策略不一致，拒绝大版本 A/B OTA。"
            return 1
            ;;
    esac
}

dual_boot_major_ota_blocked() {
    [[ -r "${INSTALL_MODE_FILE}" && ! -L "${INSTALL_MODE_FILE}" ]] || return 1
    [[ "$(jq -r '.mode // empty' "${INSTALL_MODE_FILE}" 2>/dev/null || true)" == "dual_boot_preserve" ]] \
        && [[ "$(jq -r '.major_ota // empty' "${INSTALL_MODE_FILE}" 2>/dev/null || true)" == "disabled_dual_boot" ]]
}

ensure_dirs() {
    if [[ ${EUID:-$(id -u)} -eq 0 || ( -w "${CONFIG_DIR}" && -w "${CACHE_DIR}" ) ]]; then
        mkdir -p "${CONFIG_DIR}" "${CACHE_DIR}"
        chmod 755 "${CONFIG_DIR}" "${CACHE_DIR}"
    else
        mkdir -p "${USER_CONFIG_DIR}" "${USER_CACHE_DIR}"
        chmod 700 "${USER_CONFIG_DIR}" "${USER_CACHE_DIR}"
    fi
}

config_file() {
    if [[ ${EUID:-$(id -u)} -eq 0 || ( -w "${CONFIG_DIR}" && -w "${CACHE_DIR}" ) ]]; then
        printf '%s\n' "${CONFIG_FILE}"
    else
        printf '%s\n' "${USER_CONFIG_FILE}"
    fi
}

cache_dir() {
    if [[ ${EUID:-$(id -u)} -eq 0 || ( -w "${CONFIG_DIR}" && -w "${CACHE_DIR}" ) ]]; then
        printf '%s\n' "${CACHE_DIR}"
    else
        printf '%s\n' "${USER_CACHE_DIR}"
    fi
}

state_file() {
    if [[ ${EUID:-$(id -u)} -eq 0 || ( -w "${CONFIG_DIR}" && -w "${CACHE_DIR}" ) ]]; then
        printf '%s\n' "${STATE_FILE}"
    else
        printf '%s\n' "${USER_STATE_FILE}"
    fi
}

find_cached_manifest() {
    local candidate
    candidate="$(cache_dir)/update_info.json"
    if [[ -f "${candidate}" ]]; then
        printf '%s\n' "${candidate}"
        return 0
    fi
    # Scheduled checks run as root; expose that root-owned, read-only cache to
    # the unprivileged Settings process as its authoritative background result.
    if [[ -r "${CACHE_DIR}/update_info.json" ]] && ! manual_check_suppresses_root_cache; then
        printf '%s\n' "${CACHE_DIR}/update_info.json"
        return 0
    fi
    if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
        for candidate in /home/*/.cache/ming-update/update_info.json; do
            if [[ -f "${candidate}" ]]; then
                printf '%s\n' "${candidate}"
                return 0
            fi
        done
    fi
    return 1
}

manual_check_suppresses_root_cache() {
    local result available ready checked_at background_at
    [[ ${EUID:-$(id -u)} -ne 0 ]] || return 1
    result="${USER_CACHE_DIR}/check-result.json"
    [[ -r "${result}" ]] || return 1
    available="$(jq -r '.available // false' "${result}" 2>/dev/null || true)"
    ready="$(jq -r '.ready // false' "${result}" 2>/dev/null || true)"
    checked_at="$(jq -r '.checked_at_epoch // 0' "${result}" 2>/dev/null || true)"
    background_at="$(jq -r '.checked_at_epoch // 0' "${BACKGROUND_AVAILABILITY_FILE}" 2>/dev/null || true)"
    [[ "${available}" != "true" || "${ready}" != "true" ]] || return 1
    [[ "${checked_at}" =~ ^[0-9]+$ && "${background_at}" =~ ^[0-9]+$ ]] || return 0
    (( checked_at >= background_at ))
}

state_candidate_is_downloaded() {
    local candidate="$1" status iso_path
    [[ -f "${candidate}" ]] || return 1
    status="$(jq -r '.status // ""' "${candidate}" 2>/dev/null || true)"
    iso_path="$(jq -r '.iso_path // ""' "${candidate}" 2>/dev/null || true)"
    [[ "${status}" == "downloaded" && -n "${iso_path}" && -f "${iso_path}" ]]
}

find_download_state_file() {
    local candidate
    candidate="$(state_file)"
    if state_candidate_is_downloaded "${candidate}"; then
        printf '%s\n' "${candidate}"
        return 0
    fi
    if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
        for candidate in /home/*/.config/ming-update/state.json; do
            if state_candidate_is_downloaded "${candidate}"; then
                printf '%s\n' "${candidate}"
                return 0
            fi
        done
    fi
    return 1
}

find_update_state_file() {
    local candidate
    candidate="$(state_file)"
    if [[ -f "${candidate}" ]]; then
        # A user-mode download imported by the privileged updater retains its
        # local cached ISO, but the matching root-owned staged state is the
        # authoritative status for this identical release.
        if [[ "${candidate}" != "${STATE_FILE}" && -f "${STATE_FILE}" && ! -L "${STATE_FILE}" ]]; then
            local downloaded_identity staged_identity
            downloaded_identity="$(jq -c 'select(.status == "downloaded") |
                [.version, .build_id, .checksum] | select(all(.[]; type=="string" and length>0))' "${candidate}" 2>/dev/null || true)"
            staged_identity="$(jq -c 'select(.status == "staged") |
                [.version, .build_id, .checksum] | select(all(.[]; type=="string" and length>0))' "${STATE_FILE}" 2>/dev/null || true)"
            if [[ -n "${downloaded_identity}" && "${downloaded_identity}" == "${staged_identity}" ]]; then
                printf '%s\n' "${STATE_FILE}"
                return 0
            fi
        fi
        printf '%s\n' "${candidate}"
        return 0
    fi
    if [[ -r "${STATE_FILE}" ]]; then
        printf '%s\n' "${STATE_FILE}"
        return 0
    fi
    if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
        for candidate in /home/*/.config/ming-update/state.json; do
            if [[ -f "${candidate}" ]]; then
                printf '%s\n' "${candidate}"
                return 0
            fi
        done
    fi
    return 1
}

update_state_fields() {
    local state_path="$1" filter="$2"
    shift 2
    local tmp owner mode
    owner="$(stat -c '%u:%g' "${state_path}")"
    mode="$(stat -c '%a' "${state_path}")"
    tmp="$(mktemp "${state_path}.tmp.XXXXXX")"
    if ! jq "$@" "${filter}" "${state_path}" > "${tmp}"; then
        rm -f "${tmp}"
        return 1
    fi
    chmod "${mode}" "${tmp}"
    chown "${owner}" "${tmp}"
    mv -f "${tmp}" "${state_path}"
}

physical_disks_for_path() {
    local path="$1" device
    device="$(findmnt -nro SOURCE -T "${path}" 2>/dev/null || true)"
    [[ "${device}" == /dev/* ]] || return 1
    lsblk -s -nrpo NAME,TYPE "${device}" 2>/dev/null \
        | awk '$2 == "disk" {print $1}' \
        | sort -u
}

paths_share_physical_disk() {
    local left="$1" right="$2" left_disks right_disks disk
    left_disks="$(physical_disks_for_path "${left}" || true)"
    right_disks="$(physical_disks_for_path "${right}" || true)"
    [[ -n "${left_disks}" && -n "${right_disks}" ]] || return 2
    while IFS= read -r disk; do
        [[ -n "${disk}" ]] || continue
        grep -Fxq -- "${disk}" <<< "${right_disks}" && return 0
    done <<< "${left_disks}"
    return 1
}

home_is_independent_device() {
    local root_majmin home_majmin root_uuid home_uuid shared_status
    root_majmin="$(findmnt -nro MAJ:MIN -T / 2>/dev/null || true)"
    home_majmin="$(findmnt -nro MAJ:MIN -T /home 2>/dev/null || true)"
    root_uuid="$(findmnt -nro UUID -T / 2>/dev/null || true)"
    home_uuid="$(findmnt -nro UUID -T /home 2>/dev/null || true)"
    [[ -n "${root_majmin}" && -n "${home_majmin}" ]] || return 1
    # Btrfs subvolumes may have different SOURCE strings but share MAJ:MIN/UUID.
    [[ "${root_majmin}" != "${home_majmin}" ]] || return 1
    if [[ -n "${root_uuid}" && -n "${home_uuid}" && "${root_uuid}" == "${home_uuid}" ]]; then
        return 1
    fi
    if paths_share_physical_disk / /home; then
        return 1
    else
        shared_status=$?
        [[ "${shared_status}" -eq 1 ]] || return 1
    fi
}

ota_backup_destination() {
    local destination=""
    if [[ -f /run/ming-os/storage-info ]]; then
        destination="$(awk -F= '$1 == "data_mount" {print substr($0, index($0, "=") + 1); exit}' \
            /run/ming-os/storage-info 2>/dev/null || true)"
    fi
    destination="${MING_OTA_BACKUP_DEST:-${destination}}"
    [[ -n "${destination}" && -d "${destination}" ]] || return 1
    printf '%s\n' "${destination}"
}

ota_ab_status_json() {
    [[ -x /usr/local/sbin/ming-ota-ab && -f /etc/ming-update/slots.json ]] || return 1
    /usr/local/sbin/ming-ota-ab status 2>/dev/null
}

ota_ab_layout_expected() {
    [[ -e /etc/ming-update/slots.json || -L /etc/ming-update/slots.json ||
       -e /etc/ming-update/ota-ready || -L /etc/ming-update/ota-ready ]]
}

ota_ab_presentation_status_json() {
    if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
        ota_ab_status_json
    else
        /usr/local/sbin/ming-ota-ab public-status 2>/dev/null
    fi
}

home_preservation_status_json() {
    # This is presentation-only. The privileged major OTA path revalidates
    # every filesystem, UUID, capacity and checksum before staging GRUB.
    local update_type="$1" destination="" backup_uuid="" shared_status=0
    if [[ "${update_type}" != "major" ]]; then
        jq -n --arg message "此更新不会替换系统分区，无需准备用户文件备份。" \
            '{ready: true, strategy: "not_required", message: $message}'
        return 0
    fi

    local ab_status
    ab_status="$(ota_ab_presentation_status_json 2>/dev/null || true)"
    if [[ "$(printf '%s' "${ab_status}" | jq -r '.ready // false' 2>/dev/null)" == "true" ]]; then
        printf '%s' "${ab_status}" | jq \
            '. + {message: "此设备已使用 A/B 系统槽；更新会写入非活动槽，/home 保持不变，失败会回到旧槽。"}'
        return 0
    fi

    if ota_ab_layout_expected || [[ -d /etc/ming-update && ! -x /etc/ming-update ]]; then
        jq -n --arg message "检测到 A/B 安装，但暂时无法验证系统槽位。请重新检查或联系支持；不会因状态不可读而要求另一块备份盘。" \
            '{ready: false, strategy: "ab_unverified", message: $message}'
        return 0
    fi

    if home_is_independent_device; then
        jq -n --arg source "$(findmnt -nro SOURCE -T /home 2>/dev/null || true)" \
            --arg message "/home 已位于独立物理设备，major OTA 会保留用户文件。" \
            '{ready: true, strategy: "separate_home", source: $source, message: $message}'
        return 0
    fi

    destination="$(ota_backup_destination 2>/dev/null || true)"
    if [[ -z "${destination}" ]]; then
        jq -n --arg message "major OTA 需要独立 /home 或另一块物理备份盘；请连接备份盘后重新检查。" \
            '{ready: false, strategy: "backup_required", message: $message}'
        return 0
    fi

    if paths_share_physical_disk / "${destination}"; then
        jq -n --arg destination "${destination}" \
            --arg message "检测到的备份位置与系统盘相同，不能用于 major OTA；请连接另一块物理备份盘。" \
            '{ready: false, strategy: "backup_required", destination: $destination, message: $message}'
        return 0
    else
        shared_status=$?
        if [[ "${shared_status}" -ne 1 ]]; then
            jq -n --arg destination "${destination}" \
                --arg message "无法验证备份盘是否独立于系统盘；为保护用户文件，major OTA 不会开始。" \
                '{ready: false, strategy: "backup_required", destination: $destination, message: $message}'
            return 0
        fi
    fi

    backup_uuid="$(findmnt -nro UUID -T "${destination}" 2>/dev/null || true)"
    if [[ -z "${backup_uuid}" ]]; then
        jq -n --arg destination "${destination}" \
            --arg message "备份盘没有可验证 UUID；请使用正常挂载的本地磁盘后重新检查。" \
            '{ready: false, strategy: "backup_required", destination: $destination, message: $message}'
        return 0
    fi

    jq -n --arg destination "${destination}" --arg backup_uuid "${backup_uuid}" \
        --arg message "已检测到独立备份盘；开始更新前会精确核验 /home 所需空间并创建可恢复备份。" \
        '{ready: true, strategy: "completed_backup", destination: $destination,
          backup_uuid: $backup_uuid, message: $message}'
}

fetch_authoritative_major_manifest() {
    local temporary
    temporary="$(mktemp)" || return 1
    if ! select_ota_manifest "${temporary}" >/dev/null; then
        rm -f -- "${temporary}"
        log_error "unable to refetch authoritative major update manifest"
        return 1
    fi
    cat -- "${temporary}"
    rm -f -- "${temporary}"
}

validate_staging_inputs() {
    local state_path="$1" state status version build_id iso_path checksum actual_checksum
    local backup_uuid backup_manifest backup_manifest_relative strategy iso_name
    local iso_uuid iso_mount_target iso_boot_path shared_status
    local manifest_uuid manifest_complete manifest_strategy mount_target expected_relative
    local authoritative authoritative_tmp authoritative_version authoritative_build_id authoritative_checksum authoritative_filename
    local authoritative_ready authoritative_available authoritative_type authoritative_size
    state="$(cat "${state_path}")"
    status="$(printf '%s' "${state}" | jq -r '.status // ""')"
    version="$(printf '%s' "${state}" | jq -r '.version // ""')"
    build_id="$(printf '%s' "${state}" | jq -r '.build_id // ""')"
    iso_path="$(printf '%s' "${state}" | jq -r '.iso_path // ""')"
    checksum="$(printf '%s' "${state}" | jq -r '.checksum // ""')"
    backup_uuid="$(printf '%s' "${state}" | jq -r '.backup_uuid // ""')"
    backup_manifest="$(printf '%s' "${state}" | jq -r '.backup_manifest // ""')"
    backup_manifest_relative="$(printf '%s' "${state}" | jq -r '.backup_manifest_relative // ""')"
    strategy="$(printf '%s' "${state}" | jq -r '.home_preservation.strategy // ""')"

    [[ "${status}" == "downloaded" ]] || { log_error "OTA state is not downloaded"; return 1; }
    [[ "${version}" =~ ^[0-9]+(\.[0-9]+){1,3}([A-Za-z0-9._-]*)?$ ]] || {
        log_error "OTA version has an unsafe format"; return 1;
    }
    [[ "${checksum}" =~ ^[A-Fa-f0-9]{64}$ ]] || {
        log_error "major update state requires a valid SHA256"; return 1;
    }
    [[ "${backup_uuid}" =~ ^[A-Fa-f0-9-]{4,128}$ ]] || {
        log_error "backup UUID has an unsafe format"; return 1;
    }
    [[ "${backup_manifest_relative}" =~ ^/[A-Za-z0-9._/+:-]+$ ]] || {
        log_error "backup manifest relative path has an unsafe format"; return 1;
    }
    [[ -f "${iso_path}" && ! -L "${iso_path}" ]] || { log_error "OTA ISO is missing or a symlink"; return 1; }
    iso_path="$(readlink -f -- "${iso_path}")" || return 1
    iso_uuid="$(findmnt -nro UUID -T "${iso_path}" 2>/dev/null || true)"
    [[ -n "${iso_uuid}" && "${iso_uuid}" == "${backup_uuid}" ]] || {
        log_error "OTA ISO is not staged on the verified preservation filesystem"; return 1;
    }
    iso_mount_target="$(findmnt -nro TARGET -T "${iso_path}" 2>/dev/null || true)"
    [[ -n "${iso_mount_target}" ]] || { log_error "OTA ISO mount target is unavailable"; return 1; }
    if [[ "${iso_mount_target}" == "/" ]]; then
        iso_boot_path="/${iso_path#/}"
    elif [[ "${iso_path}" == "${iso_mount_target}/"* ]]; then
        iso_boot_path="/${iso_path#${iso_mount_target}/}"
    else
        log_error "OTA ISO path is outside its mounted filesystem"
        return 1
    fi
    [[ "${iso_boot_path}" =~ ^/[A-Za-z0-9._/+:-]+\.iso$ ]] || {
        log_error "OTA ISO boot path has an unsafe format"; return 1;
    }
    if paths_share_physical_disk / "${iso_path}"; then
        log_error "OTA ISO preservation media shares the system target physical disk"
        return 1
    else
        shared_status=$?
        [[ "${shared_status}" -eq 1 ]] || {
            log_error "unable to verify OTA ISO physical disk ancestry"; return 1;
        }
    fi
    iso_name="$(basename -- "${iso_path}")"
    [[ "${iso_name}" == ming-os-"${version}"*.iso ]] || {
        log_error "OTA ISO filename does not match the validated version"; return 1;
    }
    actual_checksum="$(sha256sum -- "${iso_path}" | awk '{print $1}')"
    [[ "${actual_checksum}" == "${checksum,,}" ]] || { log_error "OTA ISO SHA256 mismatch"; return 1; }

    authoritative="$(fetch_authoritative_major_manifest)" || return 1
    authoritative_tmp="$(mktemp)" || return 1
    if ! printf '%s\n' "${authoritative}" >"${authoritative_tmp}" || \
       ! validate_ota_manifest_schema "${authoritative_tmp}" || \
       ! verify_signed_ota_manifest "${authoritative_tmp}"; then
        rm -f "${authoritative_tmp}"
        log_error "authoritative ISO manifest signature or schema is invalid"
        return 1
    fi
    authoritative_available="$(ota_manifest_has_update "${authoritative_tmp}")"
    authoritative_ready="$(ota_manifest_ready "${authoritative_tmp}")"
    authoritative_type="$(jq -r '.update_type // "major"' "${authoritative_tmp}")"
    authoritative_version="$(jq -r '.version // .latest_version // ""' "${authoritative_tmp}")"
    authoritative_build_id="$(jq -r '.build_id // ""' "${authoritative_tmp}")"
    authoritative_checksum="$(jq -r '.checksum // .sha256 // ""' "${authoritative_tmp}")"
    authoritative_filename="$(jq -r '.filename // .iso_name // empty' "${authoritative_tmp}")"
    authoritative_filename="${authoritative_filename:-ming-os-${authoritative_version}.iso}"
    authoritative_size="$(jq -r '.size // 0' "${authoritative_tmp}")"
    if [[ "${authoritative_available}" != "true" || "${authoritative_ready}" != "true" ||
          "${authoritative_type}" != "major" || "${authoritative_version}" != "${version}" ||
          "${authoritative_build_id}" != "${build_id}" ||
          "${authoritative_checksum,,}" != "${checksum,,}" ||
          "${authoritative_size}" != "$(stat -c '%s' -- "${iso_path}")" ||
          "$(basename -- "${authoritative_filename}")" != "${iso_name}" ]]; then
        rm -f "${authoritative_tmp}"
        log_error "authoritative ISO metadata mismatch"
        return 1
    fi
    rm -f "${authoritative_tmp}"

    [[ -f "${backup_manifest}" && ! -L "${backup_manifest}" ]] || {
        log_error "backup manifest is missing or a symlink"; return 1;
    }
    backup_manifest="$(readlink -f -- "${backup_manifest}")" || return 1
    manifest_uuid="$(jq -r '.backup_uuid // .disk_uuid // ""' "${backup_manifest}" 2>/dev/null || true)"
    manifest_complete="$(jq -r '.complete // .completed // false' "${backup_manifest}" 2>/dev/null || true)"
    [[ "${manifest_uuid}" == "${backup_uuid}" && "${manifest_complete}" == "true" ]] || {
        log_error "backup manifest fields do not match staged state"; return 1;
    }

    case "${strategy}" in
        completed_backup)
            /usr/local/sbin/ming-ota-backup verify --manifest "${backup_manifest}" >/dev/null || return 1
            mount_target="$(findmnt -nro TARGET -T "${backup_manifest}" 2>/dev/null || true)"
            [[ -n "${mount_target}" ]] || { log_error "backup manifest mount is unavailable"; return 1; }
            if [[ "${mount_target}" == "/" ]]; then
                expected_relative="/${backup_manifest#/}"
            else
                expected_relative="/${backup_manifest#${mount_target}/}"
            fi
            [[ "${backup_manifest_relative}" == "${expected_relative}" ]] || {
                log_error "backup manifest relative path mismatch"; return 1;
            }
            ;;
        separate_home)
            manifest_strategy="$(jq -r '.strategy // ""' "${backup_manifest}" 2>/dev/null || true)"
            [[ "${manifest_strategy}" == "separate_home" ]] || {
                log_error "independent /home preservation plan is invalid"; return 1;
            }
            [[ "${backup_manifest}" == "/home/.ming-ota/home-preservation.json" &&
               "${backup_manifest_relative}" == "/.ming-ota/home-preservation.json" ]] || {
                log_error "independent /home preservation path mismatch"; return 1;
            }
            home_is_independent_device || { log_error "/home is not on an independent block device"; return 1; }
            [[ "$(findmnt -nro UUID -T /home 2>/dev/null || true)" == "${backup_uuid}" ]] || {
                log_error "independent /home UUID changed"; return 1;
            }
            ;;
        *) log_error "unknown home preservation strategy"; return 1 ;;
    esac

    jq -n \
        --arg version "${version}" --arg iso_path "${iso_path}" --arg iso_boot_path "${iso_boot_path}" \
        --arg checksum "${checksum,,}" \
        --arg backup_uuid "${backup_uuid}" --arg backup_manifest "${backup_manifest}" \
        --arg relative "${backup_manifest_relative}" --arg strategy "${strategy}" \
        --arg source_state "$(readlink -f -- "${state_path}")" \
        '{status: "validated", version: $version, iso_path: $iso_path,
          iso_boot_path: $iso_boot_path, checksum: $checksum,
          backup_uuid: $backup_uuid, backup_manifest: $backup_manifest,
          backup_manifest_relative: $relative, home_preservation: {strategy: $strategy},
          source_state: $source_state}'
}

current_version() {
    cat /etc/ming-version 2>/dev/null || echo "unknown"
}

current_build_id() {
    jq -r '.build_id // empty' /etc/ming-os-build.json 2>/dev/null || true
}

readonly OTA_2641_TARGET_VERSION="26.4.1"
readonly OTA_FORWARD_MIN_VERSION="26.4.5-preview.1"

is_2641_upgrade_source() {
    local source="$1"
    case "${source}" in
        26.3|26.3.*|26.3-*)
            return 0
            ;;
        26.4|26.4-*|26.4.0|26.4.0.*|26.4.0-*|\
        26.4.1-preview*|26.4.1-pre*|26.4.1-alpha*|26.4.1-beta*|26.4.1-rc*)
            return 0
            ;;
    esac
    return 1
}

ota_version_parts() {
    local value="$1" major minor patch revision suffix stage sequence=0
    [[ "${value}" =~ ^([0-9]{1,9})[.]([0-9]{1,9})([.]([0-9]{1,9}))?([.]([0-9]{1,9}))?([A-Za-z][A-Za-z0-9._-]*|-[A-Za-z0-9._-]+)?$ ]] || return 1
    major="${BASH_REMATCH[1]}"
    minor="${BASH_REMATCH[2]}"
    patch="${BASH_REMATCH[4]:-0}"
    revision="${BASH_REMATCH[6]:-0}"
    suffix="${BASH_REMATCH[7]:-}"
    if [[ -z "${suffix}" ]]; then
        stage=9
    elif [[ "${suffix}" =~ ^-?(alpha|preview|pre|beta|rc)([.-]?([0-9]{1,9}))?$ ]]; then
        sequence="${BASH_REMATCH[3]:-0}"
        case "${BASH_REMATCH[1]}" in
            alpha) stage=0 ;;
            preview|pre) stage=1 ;;
            beta) stage=2 ;;
            rc) stage=3 ;;
        esac
    elif [[ "${suffix}" =~ ^-r([0-9]{1,9})$ ]] && is_2641_upgrade_source "${value}"; then
        # Preserve the 26.3/26.4.0 maintenance source contract.
        stage=10
        sequence="${BASH_REMATCH[1]}"
    else
        return 1
    fi
    printf '%s %s %s %s %s %s\n' \
        "${major}" "${minor}" "${patch}" "${revision}" "${stage}" "${sequence}"
}

version_is_strictly_newer() {
    local source="$1" target="$2"
    local source_parts target_parts
    local source_major source_minor source_patch source_revision source_stage source_sequence
    local target_major target_minor target_patch target_revision target_stage target_sequence
    source_parts="$(ota_version_parts "${source}")" || return 1
    target_parts="$(ota_version_parts "${target}")" || return 1
    read -r source_major source_minor source_patch source_revision source_stage source_sequence <<< "${source_parts}"
    read -r target_major target_minor target_patch target_revision target_stage target_sequence <<< "${target_parts}"
    source_major=$((10#${source_major}))
    source_minor=$((10#${source_minor}))
    source_patch=$((10#${source_patch}))
    target_major=$((10#${target_major}))
    target_minor=$((10#${target_minor}))
    target_patch=$((10#${target_patch}))
    source_revision=$((10#${source_revision}))
    target_revision=$((10#${target_revision}))
    if (( target_major != source_major )); then
        (( target_major > source_major ))
        return
    fi
    if (( target_minor != source_minor )); then
        (( target_minor > source_minor ))
        return
    fi
    if (( target_patch != source_patch )); then
        (( target_patch > source_patch ))
        return
    fi
    if (( target_revision != source_revision )); then
        (( target_revision > source_revision ))
        return
    fi
    if (( target_stage != source_stage )); then
        (( target_stage > source_stage ))
        return
    fi
    (( 10#${target_sequence} > 10#${source_sequence} ))
}

is_forward_ota_version() {
    ota_version_parts "$1" >/dev/null || return 1
    ! version_is_strictly_newer "$1" "${OTA_FORWARD_MIN_VERSION}"
}

ota_release_key() {
    local version="$1" major minor patch
    [[ "${version}" =~ ^([0-9]+)[.]([0-9]+)([.]([0-9]+))? ]] || return 1
    major="${BASH_REMATCH[1]}"
    minor="${BASH_REMATCH[2]}"
    patch="${BASH_REMATCH[4]:-0}"
    printf '%s%s%s\n' "${major}" "${minor}" "${patch}"
}

ota_rc_build_number() {
    local version="$1" build_id="$2" release_key
    release_key="$(ota_release_key "${version}")" || return 1
    [[ "${build_id}" =~ ^${release_key}-rc([0-9]+)-[A-Fa-f0-9]{7,40}-[0-9]{8}T[0-9]{6}Z$ ]] || return 1
    printf '%s\n' "${BASH_REMATCH[1]}"
}

rc_build_is_strictly_newer() {
    local source_version="$1" target_version="$2" source_build_id="$3" target_build_id="$4"
    local source_rc target_rc
    [[ "${source_version}" == "${target_version}" ]] || return 1
    [[ "${target_version}" == "${OTA_2641_TARGET_VERSION}" ]] || return 1
    source_rc="$(ota_rc_build_number "${source_version}" "${source_build_id}")" || return 1
    target_rc="$(ota_rc_build_number "${target_version}" "${target_build_id}")" || return 1
    (( 10#${target_rc} > 10#${source_rc} ))
}

validate_update_route() {
    local source="$1" target="$2"
    local source_build_id="${3:-}" target_build_id="${4:-}"

    if ! version_is_strictly_newer "${source}" "${target}"; then
        if rc_build_is_strictly_newer "${source}" "${target}" "${source_build_id}" "${target_build_id}"; then
            return 0
        fi
        log_error "目标版本 ${target} / 构建 ${target_build_id:-unknown} 不是当前版本 ${source} / 构建 ${source_build_id:-unknown} 的严格前进版本，拒绝 OTA。"
        return 1
    fi

    if is_forward_ota_version "${target}"; then
        if is_forward_ota_version "${source}"; then
            return 0
        fi
        log_error "${target} 只接受 ${OTA_FORWARD_MIN_VERSION} 及以后的新发布线升级。"
        return 1
    fi

    case "${target}" in
        "${OTA_2641_TARGET_VERSION}")
            if [[ "${source}" == "${OTA_2641_TARGET_VERSION}" ]]; then
                log_error "当前已是 ${OTA_2641_TARGET_VERSION}，拒绝重复安装或降级。"
                return 1
            fi
            if ! is_2641_upgrade_source "${source}"; then
                log_error "${OTA_2641_TARGET_VERSION} 只接受 26.3 全系列和 26.4 预览/正式版本升级。"
                return 1
            fi
            return 0
            ;;
        26.4|26.4.*|26.4-*)
            log_error "26.4 只支持 ${OTA_2641_TARGET_VERSION} 兼容路由和 ${OTA_FORWARD_MIN_VERSION} 起的新发布线，拒绝 ${target}。"
            return 1
            ;;
        *)
            # Keep the existing non-26.4 update contract intact for older
            # maintenance channels.  This release-specific guard only narrows
            # the 26.4 transition that is being prepared here.
            return 0
            ;;
    esac
}

init_config() {
    ensure_dirs
    local cfg
    cfg=$(config_file)
    if [[ ! -f "${cfg}" ]]; then
        cat > "${cfg}" << CONFIGJSON
{
  "update_server": "${UPDATE_SERVER}",
  "api_endpoint": "${API_ENDPOINT}",
  "channel": "stable",
  "auto_check": true,
  "auto_download": false,
  "verify_checksum": true,
  "download_retries": 3,
  "notify_enabled": true,
  "last_check": "",
  "current_version": "$(current_version)"
}
CONFIGJSON
        chmod 644 "${cfg}"
    fi
}

get_config() {
    local key="$1"
    init_config
    jq -r "${key}" "$(config_file)" 2>/dev/null || echo ""
}

set_config() {
    local key="$1"
    local value="$2"
    init_config
    local tmp_file cfg
    cfg=$(config_file)
    tmp_file="$(mktemp)"
    jq --arg value "${value}" "${key} = \$value" "${cfg}" > "${tmp_file}"
    install -m 0644 "${tmp_file}" "${cfg}"
    rm -f "${tmp_file}"
}

api_url() {
    local server endpoint channel version
    server=$(get_config '.update_server')
    endpoint=$(get_config '.api_endpoint')
    channel=$(get_config '.channel')
    version=$(current_version)
    server=${server:-${UPDATE_SERVER}}
    endpoint=${endpoint:-${API_ENDPOINT}}
    if [[ -z "${server}" || "${server}" == "${LEGACY_UPDATE_SERVER}" || \
          "${server}" == "https://scallion.uno" || "${endpoint}" == "/api/ming-update" ]]; then
        server="${UPDATE_SERVER}"
        endpoint="${API_ENDPOINT}"
    fi
    channel=${channel:-stable}
    if [[ "${server}" != "${UPDATE_SERVER}" ]]; then
        log_error "OTA 服务器地址不受信任；只允许 Ming OS 官方 HTTPS 更新服务。"
        return 1
    fi
    if [[ "${endpoint}" != "${API_ENDPOINT}" ]]; then
        log_error "OTA 接口路径不受信任，拒绝连接。"
        return 1
    fi
    if [[ ! "${version}" =~ ^[0-9]+(\.[0-9]+){1,3}[A-Za-z0-9._-]*$ ]]; then
        log_error "当前系统版本格式无效，拒绝构造 OTA 请求。"
        return 1
    fi
    if [[ ! "${channel}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$ ]]; then
        log_error "OTA 更新频道格式无效。"
        return 1
    fi
    printf '%s%s/check?version=%s&channel=%s\n' "${server}" "${endpoint}" "${version}" "${channel}"
}

validate_ota_manifest_schema() {
    local manifest="$1"
    jq -e '
        (if has("has_update") then (.has_update | type == "boolean")
         elif has("update_available") then (.update_available | type == "boolean")
         else (.available | type == "boolean") end) and
        (if has("ready") then (.ready | type == "boolean") else true end) and
        ((.update_type // "major") | IN("patch", "minor", "major")) and
        (if (if has("has_update") then .has_update elif has("update_available") then .update_available else .available end) then
            ((.version // .latest_version // "") |
                type == "string" and test("^[0-9]+(\\.[0-9]+){1,3}[A-Za-z0-9._-]*$")) and
            (if ((.update_type // "major") == "major") then
                (if ((.version // .latest_version // "") == "26.4.1") then
                    ((.build_id // "") | type == "string" and test("^2641-rc[0-9]+-[A-Fa-f0-9]{7,40}-[0-9]{8}T[0-9]{6}Z$"))
                 else true end) and
                ((.checksum // .sha256 // "") |
                    type == "string" and test("^[A-Fa-f0-9]{64}$")) and
                ((.download_url // .url // "") |
                    type == "string" and startswith("https://"))
             else true end)
         else true end)
    ' "${manifest}" >/dev/null 2>&1
}

validate_ota_discovery_schema() {
    local manifest="$1"
    validate_ota_manifest_schema "${manifest}" && jq -e '
        (.schema == "ming.update.discovery.v1") and
        (.available | type == "boolean") and
        (.delivery | type == "string") and
        (.capability | type == "string")
    ' "${manifest}" >/dev/null 2>&1
}

verify_signed_ota_manifest() {
    local manifest="$1" signature expected_trusted_comment
    signature="$(jq -r '.signature // .minisign_signature // empty' "${manifest}" 2>/dev/null || true)"
    expected_trusted_comment="$(jq -r '.trusted_comment // .minisign_trusted_comment // empty' "${manifest}" 2>/dev/null || true)"
    if [[ ! -r "${OTA_RELEASE_PUBLIC_KEY}" || -L "${OTA_RELEASE_PUBLIC_KEY}" ||
          ! -s "${OTA_RELEASE_PUBLIC_KEY}" ]]; then
        log_error "系统 OTA 发布公钥缺失，拒绝在线更新。Papyrus 公钥不能用于系统 OTA。"
        return 1
    fi
    if [[ -z "${signature}" ]]; then
        log_error "更新清单缺少 Minisign signature，拒绝在线更新。"
        return 1
    fi
    if [[ -z "${expected_trusted_comment}" ]]; then
        log_error "更新清单缺少 Minisign trusted_comment，拒绝在线更新。"
        return 1
    fi
    if ! command -v minisign >/dev/null 2>&1; then
        log_error "缺少 minisign，无法验证系统 OTA 签名。"
        return 1
    fi
    local tmp_manifest tmp_sig verified_json
    tmp_manifest="$(mktemp)"
    tmp_sig="$(mktemp)"
    # The trusted comment is part of the signed JSON payload.  Removing it
    # here would let an attacker replace the release namespace after signing.
    jq 'del(.signature, .minisign_signature)' \
        "${manifest}" > "${tmp_manifest}" || { rm -f "${tmp_manifest}" "${tmp_sig}"; return 1; }
    printf '%s\n' "${signature}" > "${tmp_sig}"
    if ! minisign -V -q -p "${OTA_RELEASE_PUBLIC_KEY}" -m "${tmp_manifest}" -x "${tmp_sig}"; then
        rm -f "${tmp_manifest}" "${tmp_sig}"
        log_error "系统 OTA 签名验证失败。"
        return 1
    fi
    rm -f "${tmp_manifest}" "${tmp_sig}"
    if [[ ! "${expected_trusted_comment}" =~ ^Ming[[:space:]]OS[[:space:]]OTA([[:space:]:/_-].*)?$ ]]; then
        log_error "系统 OTA 签名说明不匹配，拒绝复用非系统发布签名。"
        return 1
    fi
    verified_json=true
}

ota_sources() {
    local production channel
    production="$(api_url)" || return 1
    channel="$(get_config '.channel')"
    if [[ -z "${channel}" || "${channel}" == null || "${channel}" == stable ]]; then
        printf 'gitee %s\ngithub %s\n' "${GITEE_OTA_MANIFEST}" "${GITHUB_OTA_MANIFEST}"
    fi
    printf 'production %s\n' "${production}"
}

ota_download_candidates() {
    python3 -I /usr/lib/ming-os/ming_ota_mirrors.py list "$1"
}

ota_manifest_has_update() {
    jq -r 'if has("has_update") then .has_update
        elif has("update_available") then .update_available else .available end' "$1"
}

ota_manifest_ready() {
    jq -r 'if has("ready") then .ready else true end' "$1"
}

read_ota_source() {
    local url="$1" target="$2" channel version build_id ready available type size filename
    # Only HTTPS redirects are permitted for discovery. GitHub Release assets
    # redirect to its asset host. ISO downloads use a separate strict policy.
    if ! curl --disable -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 --max-redirs 3 \
        --connect-timeout 4 --max-time 9 --max-filesize 262144 "${url}" > "${target}"; then
        return 1
    fi
    validate_ota_discovery_schema "${target}" && verify_signed_ota_manifest "${target}" || return 1
    channel="$(get_config '.channel')"
    [[ -n "${channel}" && "${channel}" != null ]] || channel=stable
    [[ "$(jq -r '.channel // "stable"' "${target}")" == "${channel}" ]] || return 1
    version="$(jq -r '.version // .latest_version // ""' "${target}")"
    [[ "${version}" =~ ^[0-9]+(\.[0-9]+){1,3}[A-Za-z0-9._-]*$ ]] || return 1
    if [[ "${channel}" == stable ]]; then
        [[ "${version}" =~ ^[0-9]+(\.[0-9]+){1,3}$ ]] || return 1
        jq -e '.prerelease != true' "${target}" >/dev/null || return 1
    fi
    ready="$(ota_manifest_ready "${target}")"
    available="$(ota_manifest_has_update "${target}")"
    [[ "${ready}" == true && "$(jq -r '.error // ""' "${target}")" == "" ]] || return 1
    if [[ "${available}" == false ]]; then
        # A no-update response older than this installation is stale.
        [[ "${version}" == "$(current_version)" &&
           "$(jq -r '.delivery' "${target}")" == none ]] || return 1
        build_id="$(jq -r '.build_id // ""' "${target}")"
        [[ -z "${build_id}" || "${build_id}" == "$(current_build_id)" ]] || return 1
        return 0
    fi
    build_id="$(jq -r '.build_id // ""' "${target}")"
    if [[ "${version}" == "$(current_version)" && "${build_id}" == "$(current_build_id)" ]]; then
        return 0
    fi
    validate_update_route "$(current_version)" "${version}" "$(current_build_id)" "${build_id}" || return 1
    type="$(jq -r '.update_type // "major"' "${target}")"
    if [[ "${type}" == major ]]; then
        filename="$(jq -r '.filename // .iso_name // empty' "${target}")"
        filename=${filename:-ming-os-${version}.iso}
        size="$(jq -r '.size // 0' "${target}")"
        [[ "${build_id}" =~ ^[a-zA-Z0-9._-]{1,160}$ &&
           "${filename}" =~ ^ming-os-[a-zA-Z0-9._-]+\.iso$ &&
           "${size}" =~ ^[1-9][0-9]{0,12}$ ]] && ota_download_candidates "${target}" >/dev/null || return 1
    else
        local package
        jq -e '(.patch_script_url // "") == "" and
            (.apt_packages | type == "array" and length > 0 and
                all(.[]; type == "string" and (test("[[:space:]\\x00-\\x1f]") | not)))' "${target}" >/dev/null || return 1
        while IFS= read -r package; do
            is_safe_apt_package "${package}" || return 1
        done < <(jq -r '.apt_packages[]' "${target}")
    fi
}

select_ota_manifest() {
    local target="$1" sources source url
    sources="$(ota_sources)" || return 1
    while read -r source url; do
        if read_ota_source "${url}" "${target}"; then
            printf '%s\n' "${source}"
            return 0
        fi
        log_warn "${source} 未提供可用的已签名系统更新清单，尝试后续来源。"
    done <<< "${sources}"
    return 1
}

record_background_availability() {
    # A manual Settings check can expose an update in its own page, but only a
    # scheduled/boot check may add the "更新并关机" action to the power menu.
    [[ "${MING_UPDATE_BACKGROUND_CHECK:-0}" == "1" ]] || return 0
    [[ ${EUID:-$(id -u)} -eq 0 ]] || return 0

    local manifest="${CACHE_DIR}/update_info.json"
    if [[ ! -f "${manifest}" ]]; then
        rm -f "${BACKGROUND_AVAILABILITY_FILE}"
        return 0
    fi

    local available ready version update_type checked_at checked_at_epoch tmp
    available="$(ota_manifest_has_update "${manifest}" 2>/dev/null || true)"
    ready="$(ota_manifest_ready "${manifest}" 2>/dev/null || true)"
    version="$(jq -r '.version // .latest_version // empty' "${manifest}" 2>/dev/null || true)"
    update_type="$(jq -r '.update_type // "major"' "${manifest}" 2>/dev/null || true)"
    if [[ "${available}" != "true" || "${ready}" != "true" || -z "${version}" ]]; then
        rm -f "${BACKGROUND_AVAILABILITY_FILE}"
        return 0
    fi

    checked_at="$(date -Iseconds)"
    checked_at_epoch="$(date +%s)"
    tmp="$(mktemp "${CACHE_DIR}/.background-availability.XXXXXX")"
    jq -n \
        --arg version "${version}" \
        --arg update_type "${update_type}" \
        --arg checked_at "${checked_at}" \
        --argjson checked_at_epoch "${checked_at_epoch}" \
        '{available: true, version: $version, update_type: $update_type,
          checked_at: $checked_at, checked_at_epoch: $checked_at_epoch}' \
        > "${tmp}"
    chmod 0644 "${tmp}"
    mv -f "${tmp}" "${BACKGROUND_AVAILABILITY_FILE}"
}

record_check_result() {
    # Keep a per-user, atomic record of an explicit check.  It prevents an
    # older root/background manifest from reappearing after the user just saw
    # that the server has withdrawn an update.
    local available="$1" ready="$2" version="$3" notes="$4" update_type="$5" source="${6:-}"
    local cdir target tmp checked_at checked_at_epoch
    cdir="$(cache_dir)"
    target="${cdir}/check-result.json"
    checked_at="$(date -Iseconds)"
    checked_at_epoch="$(date +%s)"
    tmp="$(mktemp "${cdir}/.check-result.XXXXXX")"
    jq -n \
        --argjson available "${available}" \
        --argjson ready "${ready}" \
        --arg version "${version}" \
        --arg notes "${notes}" \
        --arg update_type "${update_type}" \
        --arg source "${source}" \
        --arg checked_at "${checked_at}" \
        --argjson checked_at_epoch "${checked_at_epoch}" \
        '{available: $available, ready: $ready, version: $version, notes: $notes,
          update_type: $update_type, source: $source, checked_at: $checked_at,
          checked_at_epoch: $checked_at_epoch}' > "${tmp}"
    chmod 0644 "${tmp}"
    mv -f "${tmp}" "${target}"
}

checked_manifest_digest_file() {
    printf '%s\n' "$(cache_dir)/checked-manifest.sha256"
}

record_checked_manifest_digest() {
    local manifest="$1" target digest tmp
    [[ -f "${manifest}" && ! -L "${manifest}" ]] || return 1
    digest="$(sha256sum -- "${manifest}" | awk '{print $1}')"
    [[ "${digest}" =~ ^[A-Fa-f0-9]{64}$ ]] || return 1
    target="$(checked_manifest_digest_file)"
    tmp="$(mktemp "${target}.XXXXXX")" || return 1
    printf '%s\n' "${digest,,}" > "${tmp}"
    chmod 0644 "${tmp}"
    mv -f -- "${tmp}" "${target}"
}

checked_manifest_is_current() {
    local manifest="$1" target expected actual
    target="$(checked_manifest_digest_file)"
    [[ -f "${target}" && ! -L "${target}" && -r "${target}" ]] || return 1
    expected="$(tr -d '[:space:]' < "${target}")"
    [[ "${expected}" =~ ^[A-Fa-f0-9]{64}$ ]] || return 1
    actual="$(sha256sum -- "${manifest}" | awk '{print $1}')"
    [[ "${actual,,}" == "${expected,,}" ]]
}

invalidate_check_result() {
    local cdir="$1" reason="$2"
    rm -f -- "${cdir}/update_info.json"
    rm -f -- "${cdir}/checked-manifest.sha256"
    if [[ "${cdir}" == "${CACHE_DIR}" ]]; then
        rm -f -- "${BACKGROUND_AVAILABILITY_FILE}"
    fi
    set_config '.last_check' "$(date -Iseconds)"
    record_check_result false false "" "${reason}" ""
    record_background_availability
}

check_update() {
    log_step "检查更新"
    init_config

    local version cdir manifest manifest_tmp source
    cdir=$(cache_dir)
    manifest="${cdir}/update_info.json"
    version=$(current_version)
    log_info "当前版本：${version}"

    manifest_tmp="$(mktemp "${cdir}/.update-info.XXXXXX")" || {
        invalidate_check_result "${cdir}" "无法安全写入更新清单"
        return 1
    }
    if ! source="$(select_ota_manifest "${manifest_tmp}")"; then
        rm -f -- "${manifest_tmp}"
        invalidate_check_result "${cdir}" "所有更新来源均未提供可用的已签名系统 OTA 清单"
        log_error "所有更新来源均未提供可用的已签名系统 OTA 清单。"
        return 1
    fi
    log_info "更新来源：${source}"

    local has_update new_version new_build_id notes update_type
    has_update="$(ota_manifest_has_update "${manifest_tmp}")"
    new_version="$(jq -r '.version // .latest_version' "${manifest_tmp}")"
    new_build_id="$(jq -r '.build_id // ""' "${manifest_tmp}")"
    notes="$(jq -r '.release_notes // .message // "暂无更新说明。"' "${manifest_tmp}")"
    update_type="$(jq -r '.update_type // "major"' "${manifest_tmp}")"
    if [[ "${new_version}" == "${version}" && "${new_build_id}" == "$(current_build_id)" ]]; then
        has_update=false
    fi
    if [[ "${has_update}" == true ]] && ! validate_update_route "${version}" "${new_version}" "$(current_build_id)" "${new_build_id}"; then
        rm -f -- "${manifest_tmp}"
        invalidate_check_result "${cdir}" "服务器返回的版本不是严格前进版本"
        return 1
    fi

    if [[ "${has_update}" != "true" ]]; then
        rm -f -- "${manifest_tmp}" "${manifest}"
        rm -f "${cdir}/checked-manifest.sha256"
        set_config '.last_check' "$(date -Iseconds)"
        record_check_result false false "" "" "" "${source}"
        record_background_availability
        log_info "当前已是最新版本。"
        return 0
    fi

    chmod 0644 "${manifest_tmp}"
    mv -f -- "${manifest_tmp}" "${manifest}"
    if [[ "${update_type}" == "major" ]] && dual_boot_major_ota_blocked; then
        rm -f "${cdir}/checked-manifest.sha256"
        record_check_result true true "${new_version}" "${notes}" "${update_type}" "${source}"
        log_error "此安装为保留双系统模式，大版本 A/B OTA 已禁用；patch/minor 仍可使用。"
        return 1
    fi
    chmod 644 "${manifest}"
    if ! record_checked_manifest_digest "${manifest}"; then
        invalidate_check_result "${cdir}" "无法记录已验证的更新清单指纹"
        log_error "无法绑定已验证的更新清单，已取消 OTA。"
        return 1
    fi
    set_config '.last_check' "$(date -Iseconds)"
    record_check_result true true "${new_version}" "${notes}" "${update_type}" "${source}"
    record_background_availability

    log_info "发现新版本：${new_version}"
    printf '\n新版本：%s\n当前版本：%s\n\n更新说明：\n%s\n\n' "${new_version}" "${version}" "${notes}"

    if [[ "${MING_UPDATE_INBOX:-0}" != 1 ]] && command -v notify-send >/dev/null 2>&1; then
        notify-send -i ming-update-icon "Ming OS 有可用更新" "版本 ${new_version} 已就绪。" 2>/dev/null || true
    fi
}

download_ota_iso() {
    local url="$1" target="$2" size="$3" checksum="$4" retries="$5"
    local resumed=false
    if [[ -f "${target}" && "${size}" =~ ^[1-9][0-9]*$ ]] &&
       [[ "$(stat -c '%s' -- "${target}")" -ge "${size}" ]]; then
        if [[ "$(stat -c '%s' -- "${target}")" == "${size}" &&
              "$(sha256sum -- "${target}" | awk '{print $1}')" == "${checksum,,}" ]]; then
            return 0
        fi
        # An interrupted transfer can finish writing before it reports failure.
        # Verify a complete partial file before reusing it.
        rm -f -- "${target}"
    fi
    [[ ! -s "${target}" ]] || resumed=true
    while true; do
        if ! wget --no-config -c --https-only --secure-protocol=TLSv1_2 \
            --max-redirect=0 --tries="${retries}" --timeout=30 --read-timeout=30 --show-progress \
            -O "${target}" "${url}"; then
            return 1
        fi
        if [[ ( "${size}" =~ ^[1-9][0-9]*$ && "$(stat -c '%s' -- "${target}")" != "${size}" ) ||
              "$(sha256sum -- "${target}" | awk '{print $1}')" != "${checksum,,}" ]]; then
            rm -f -- "${target}"
            # A failed mirror may leave a corrupt prefix. Retry this URL from
            # zero only once, and only if this transfer resumed existing bytes.
            if [[ "${resumed}" == true ]]; then
                resumed=false
                log_warn "OTA 续传文件的大小或 SHA256 不匹配，尝试重新下载。"
                continue
            fi
            log_error "OTA 文件的大小或 SHA256 不匹配。"
            return 1
        fi
        return 0
    done
}

ota_iso_is_complete() {
    local target="$1" size="$2" digest="$3"
    [[ -f "${target}" && "$(stat -c '%s' -- "${target}")" == "${size}" &&
       "$(sha256sum -- "${target}" | awk '{print $1}')" == "${digest,,}" ]]
}

download_ota_iso_preserving_cache() (
    local url="$1" target="$2" size="$3" checksum="$4" retries="$5" fresh
    fresh="$(mktemp "${target}.direct.XXXXXX")" || return 1
    # Isolate this cleanup from download_update's manifest snapshot EXIT trap.
    trap 'rm -f -- "${fresh}"' EXIT
    download_ota_iso "${url}" "${fresh}" "${size}" "${checksum}" "${retries}" ||
        ota_iso_is_complete "${fresh}" "${size}" "${checksum}" || return 1
    mv -f -- "${fresh}" "${target}"
)

download_manifest_iso() {
    local manifest_path="$1" target="$2" size="$3" digest="$4" tries="$5" hybrid_limit="${6:-0}"
    local candidates entry label helper_result
    candidates="$(ota_download_candidates "${manifest_path}")" || return 1
    # Explicit per-download consent only. Not enabled by a manifest, background
    # check, auto-update, a persisted flag or the presence of a .torrent file.
    if [[ "${hybrid_limit}" != 0 && "${EUID:-$(id -u)}" -ne 0 ]]; then
        if ota_iso_is_complete "${target}" "${size}" "${digest}"; then
            downloaded_source=cache
            downloaded_url=''
            return 0
        fi
        local signed_r2="" hybrid_status=0 route=""
        local hybrid_name
        hybrid_name="$(jq -r '.filename // .iso_name // ("ming-os-" + (.version // .latest_version) + ".iso")' "${manifest_path}")"
        while IFS= read -r entry; do
            if [[ "${entry}" == "${DOWNLOAD_SERVER}/ota/${digest,,}.iso" ]]; then
                signed_r2="${entry}"
                break
            elif [[ "${entry}" == "${DOWNLOAD_SERVER}/${hybrid_name}" ]]; then
                signed_r2="${entry}"
            fi
        done <<< "${candidates}"
        if [[ -n "${signed_r2}" ]]; then
            log_info "正在尝试前台种子加速；下载期间可能上传已校验的分片，限速 ${hybrid_limit} KiB/s。"
            route="$(python3 -I /usr/lib/ming-os/ming_ota_torrent.py "${manifest_path}" \
                "${OTA_RELEASE_PUBLIC_KEY}" "${target}" "${hybrid_limit}")" || hybrid_status=$?
            if [[ "$hybrid_status" == 75 ]]; then return 75; fi
            [[ "${hybrid_status}" != 130 && "${hybrid_status}" != 143 ]] || return 130
            if [[ "${hybrid_status}" == 0 ]] && ota_iso_is_complete "${target}" "${size}" "${digest}"; then
                case "$route" in
                    r2|cache|torrent) downloaded_source="$route" ;;
                    *) return 1 ;;
                esac
                downloaded_url="${signed_r2}"
                return 0
            fi
            log_info "种子加速不可用；使用原有已签名 HTTPS/分片下载路径。"
        fi
    fi
    while IFS= read -r entry; do
        # A previous attempt may have finished writing before reporting an
        # error. Revalidate before attributing any bytes to the next mirror.
        if ota_iso_is_complete "${target}" "${size}" "${digest}"; then
            downloaded_source=cache
            downloaded_url=''
            return 0
        fi
        case "${entry}" in
            "${DOWNLOAD_SERVER}/"*) label="R2" ;;
            gitee_parts) label="Gitee" ;;
            github_parts|https://github.com/*) label="GitHub" ;;
            "${UPDATE_SERVER}/"*) label="旧版生产镜像源" ;;
            *) return 1 ;;
        esac
        log_info "尝试从 ${label} 下载系统镜像。"
        case "${entry}" in
            gitee_parts|github_parts|https://github.com/*)
                helper_result="$(python3 -I /usr/lib/ming-os/ming_ota_mirrors.py get \
                    "${manifest_path}" "${entry}" "${target}")" || {
                        log_warn "${label} 下载未完成，尝试后续来源。"
                        continue
                    }
                if ! ota_iso_is_complete "${target}" "${size}" "${digest}"; then
                    # A signed Gitee prefix says nothing about the cached
                    # tail, even when the target already has the full length.
                    # Preserve it for GitHub's per-part validation and repair.
                    if [[ "${entry}" == gitee_parts ]] &&
                       jq -e --argjson size "${size}" \
                           '([.gitee_parts[].size] | add) < $size' "${manifest_path}" >/dev/null; then
                        continue
                    fi
                    rm -f -- "${target}"
                    continue
                fi
                # Trust the helper's reuse marker only after whole-ISO checks.
                if [[ "${helper_result}" == cache ]]; then
                    downloaded_source=cache
                    downloaded_url=''
                    return 0
                fi
                if [[ "${entry}" == gitee_parts || "${entry}" == github_parts ]]; then
                    entry="$(jq -r --arg parts "${entry}" '.[$parts][0].url' "${manifest_path}")"
                fi
                ;;
            "${UPDATE_SERVER}/"*|"${DOWNLOAD_SERVER}/"*)
                # Preserve valid later parts of a complete-size damaged cache
                # for the multipart helper if a fresh direct transfer fails.
                if [[ -f "${target}" && "$(stat -c '%s' -- "${target}")" -ge "${size}" ]]; then
                    download_ota_iso_preserving_cache "${entry}" "${target}" "${size}" "${digest}" "${tries}"
                else
                    if [[ "${entry}" == "${DOWNLOAD_SERVER}/"* && "${size}" -ge 33554432 ]]; then
                        # This function is reached only after the snapshot's
                        # release signature/schema have been verified. Accel
                        # writes the same checksum-bound contiguous prefix.
                        local accel_status=0
                        python3 -I /usr/lib/ming-os/ming_ota_mirrors.py accelerate-r2 \
                            "${manifest_path}" "${entry}" "${target}" || accel_status=$?
                        if [[ "${accel_status}" == 2 ]]; then
                            log_warn "R2 加速线路身份或访问校验失败，停止尝试该线路。"
                            continue
                        fi
                        if [[ "${accel_status}" != 0 ]] ||
                           ! ota_iso_is_complete "${target}" "${size}" "${digest}"; then
                            log_info "使用普通下载路径继续。"
                            download_ota_iso "${entry}" "${target}" "${size}" "${digest}" "${tries}"
                        fi
                    else
                        download_ota_iso "${entry}" "${target}" "${size}" "${digest}" "${tries}"
                    fi
                fi || {
                    log_warn "${label} 下载未完成，尝试后续来源。"
                    continue
                }
                ;;
            *) return 1 ;;
        esac
        # Return only the signed URL, never a short-lived CDN redirect.
        downloaded_url="${entry}"
        case "${entry}" in
            "${DOWNLOAD_SERVER}/"*) downloaded_source=r2 ;;
            https://gitee.com/*) downloaded_source=gitee ;;
            https://github.com/*) downloaded_source=github ;;
            *) downloaded_source=production ;;
        esac
        return 0
    done <<< "${candidates}"
    # Also recognize completion when the last candidate reports failure.
    if ota_iso_is_complete "${target}" "${size}" "${digest}"; then
        downloaded_source=cache
        downloaded_url=''
        return 0
    fi
    return 1
}

download_update() (
    log_step "下载更新"
    init_config

    local cdir manifest sfile source expected_digest="${1:-}" hybrid_limit="${2:-0}" reuse_uid="${3:-0}" snapshot
    cdir=$(cache_dir)
    manifest="$(find_cached_manifest 2>/dev/null || true)"
    sfile=$(state_file)

    # Linux util-linux flock serializes the ordinary and hybrid routes using
    # this user cache. No second writer may race the checksum-bound prefix.
    if command -v flock >/dev/null 2>&1; then
        local download_lock_fd
        [[ ! -L "${cdir}/.download.lock" ]] || return 1
        exec {download_lock_fd}>>"${cdir}/.download.lock" || return 1
        flock -n "${download_lock_fd}" || {
            log_error "另一个更新下载正在进行。"
            return 1
        }
    fi

    if [[ -z "${manifest}" || ! -f "${manifest}" || -L "${manifest}" ]]; then
        log_error "没有缓存的更新信息。请先运行：ming-update check"
        return 1
    fi

    # A partial file is never a valid download receipt.
    rm -f -- "${sfile}"
    source="$(jq -r '.source // ""' "${manifest%/*}/check-result.json" 2>/dev/null || true)"
    snapshot="$(mktemp)" || return 1
    trap 'rm -f -- "${snapshot}"' EXIT
    if ! cat -- "${manifest}" > "${snapshot}"; then
        log_error "无法读取更新清单，请重新检查更新。"
        return 1
    fi
    if [[ -n "${expected_digest}" &&
          "$(sha256sum -- "${snapshot}" | awk '{print $1}')" != "${expected_digest}" ]]; then
        log_error "更新清单已变化，请重新检查更新。"
        return 1
    fi
    manifest="${snapshot}"
    if ! validate_ota_discovery_schema "${manifest}" || \
       ! verify_signed_ota_manifest "${manifest}"; then
        log_error "缓存的 OTA 清单结构或签名无效，请重新检查更新。"
        return 1
    fi

    local available ready update_type
    available="$(ota_manifest_has_update "${manifest}")"
    ready="$(ota_manifest_ready "${manifest}")"
    update_type="$(jq -r '.update_type // "major"' "${manifest}")"
    if [[ "${available}" != "true" || "${ready}" != "true" || "${update_type}" != "major" ]]; then
        log_error "缓存清单不是可下载的 major 更新。"
        return 1
    fi

    local info version build_id checksum expected_size iso_name safe_iso_name iso_file tmp_file retries
    info=$(cat "${manifest}")
    version=$(printf '%s' "${info}" | jq -r '.version // .latest_version // "unknown"')
    build_id=$(printf '%s' "${info}" | jq -r '.build_id // ""')
    checksum=$(printf '%s' "${info}" | jq -r '.checksum // .sha256 // ""')
    expected_size=$(printf '%s' "${info}" | jq -r '.size // 0')
    iso_name=$(printf '%s' "${info}" | jq -r '.filename // .iso_name // empty')
    iso_name=${iso_name:-ming-os-${version}.iso}
    validate_update_route "$(current_version)" "${version}" "$(current_build_id)" "${build_id}" || return 1
    safe_iso_name="$(basename -- "${iso_name}")"
    if [[ "${iso_name}" != "${safe_iso_name}" || ! "${iso_name}" =~ ^ming-os-[a-zA-Z0-9._-]+\.iso$ ]]; then
        log_error "ISO filename must be a basename"
        return 1
    fi
    iso_name="${safe_iso_name}"
    iso_file="${cdir}/${iso_name}"
    if [[ ! "${checksum}" =~ ^[A-Fa-f0-9]{64}$ ]]; then
        log_error "major update manifest requires a valid SHA256"
        return 1
    fi
    tmp_file="${iso_file}.${checksum,,}.tmp"
    if [[ -e "${tmp_file}" || -L "${tmp_file}" ]]; then
        if [[ ! -f "${tmp_file}" || -L "${tmp_file}" ]]; then
            log_error "OTA 临时文件不可信。"
            return 1
        fi
    fi

    if ! ota_download_candidates "${manifest}" >/dev/null; then
        log_error "OTA 下载地址不是受信任的 Ming OS HTTPS 地址。"
        return 1
    fi

    if [[ "${expected_size}" =~ ^[0-9]+$ && "${expected_size}" -gt 0 ]]; then
        local free_bytes need_bytes
        free_bytes=$(df --output=avail -B1 "${cdir}" | tail -n 1 | tr -d ' ')
        need_bytes=$(( expected_size + 536870912 ))
        # With a single checksum-bound partial, account only for remaining
        # blocks. The downloader rechecks allocation and every piece itself.
        if [[ "$hybrid_limit" != 0 && "$EUID" != 0 ]]; then
            local part blocks max_alloc=0
            for part in "$tmp_file" "$tmp_file".*.bt/"$iso_name" ; do
                [[ -f "$part" && ! -L "$part" && -O "$part" ]] || continue
                blocks="$(stat -c %b -- "$part" 2>/dev/null)" || continue
                [[ "$blocks" =~ ^[0-9]+$ ]] || continue
                if ((blocks*512 > max_alloc && blocks*512 <= expected_size+4096)); then max_alloc=$((blocks*512)); fi
            done
            need_bytes=$((expected_size + 536870912 - max_alloc))
        fi
        if [[ "${free_bytes:-0}" -lt "${need_bytes}" ]]; then
            log_error "磁盘空间不足。需要 $((need_bytes / 1048576))MB，当前可用 $(( ${free_bytes:-0} / 1048576 ))MB。"
            return 1
        fi
    fi

    retries=$(get_config '.download_retries')
    # wget treats zero as unlimited retries. A dead R2 source must not prevent
    # the client from reaching Gitee or GitHub.
    [[ "${retries}" =~ ^[1-5]$ ]] || retries=3

    local identity sources candidate_source candidate_manifest_url downloaded_url downloaded_source candidate downloaded=false
    if [[ "${reuse_uid}" != 0 ]]; then
        # The privileged path never launches the peer parser. A separate
        # no-network importer opens only the invoking user's signed basename
        # and verifies all bytes before replacing the root cache prefix.
        [[ "${EUID:-$(id -u)}" -eq 0 && "${expected_size}" =~ ^[1-9][0-9]*$ ]] || return 1
        log_info "导入已下载并校验的普通用户镜像。"
        python3 -I /usr/lib/ming-os/ming_ota_import.py "${reuse_uid}" "${iso_name}" \
            "${expected_size}" "${checksum,,}" "${cdir}" || return 1
    fi
    log_info "正在下载 ${version}"
    rm -f -- "${iso_file}"
    local download_status=0
    download_manifest_iso "${manifest}" "${tmp_file}" "${expected_size}" "${checksum}" "${retries}" "${hybrid_limit}" || download_status=$?
    [[ "${download_status}" != 130 ]] || return 130
    [[ "${download_status}" != 75 ]] || return 75
    if [[ "${download_status}" != 0 ]]; then
        identity="$(manifest_apply_identity "${manifest}")" || return 1
        sources="$(ota_sources)" || return 1
        candidate="$(mktemp)" || return 1
        # Continue strictly after the originally selected source. A cache
        # without a source record (older updater) may try all fixed sources.
        local previous_source="${source}"
        case "${previous_source}" in
            gitee|github|production) ;;
            *) previous_source="" ;;
        esac
        while read -r candidate_source candidate_manifest_url; do
            if [[ -n "${previous_source}" ]]; then
                [[ "${candidate_source}" != "${previous_source}" ]] || previous_source=""
                continue
            fi
            read_ota_source "${candidate_manifest_url}" "${candidate}" || continue
            if [[ "$(manifest_apply_identity "${candidate}")" != "${identity}" ]]; then
                log_warn "备用来源的更新内容已变化，跳过此来源。"
                continue
            fi
            log_info "尝试从 ${candidate_source} 继续下载。"
            if download_manifest_iso "${candidate}" "${tmp_file}" "${expected_size}" "${checksum}" "${retries}"; then
                source="${candidate_source}"
                downloaded=true
                break
            fi
        done <<< "${sources}"
        rm -f -- "${candidate}"
        if [[ "${downloaded}" != true ]]; then
            log_error "OTA 下载中断；未生成可安装文件。"
            return 1
        fi
    fi
    log_info "SHA256 校验通过。"

    chmod 0600 -- "${tmp_file}" || return 1
    mv -f -- "${tmp_file}" "${iso_file}" || return 1

    local state_tmp
    state_tmp="$(mktemp "${sfile}.XXXXXX")" || {
        log_error "无法安全保存 OTA 下载状态。"
        rm -f -- "${iso_file}"
        return 1
    }
    if ! jq -n --arg version "${version}" --arg build_id "${build_id}" \
        --arg iso_path "${iso_file}" --arg download_url "${downloaded_url}" --arg checksum "${checksum}" \
        --arg source "${source}" --arg download_time "$(date -Iseconds)" \
        --arg download_source "${downloaded_source}" \
        '{status: "downloaded", version: $version, build_id: $build_id, iso_path: $iso_path,
          download_url: $download_url, checksum: $checksum, source: $source,
          download_source: $download_source, download_time: $download_time}' > "${state_tmp}"; then
        rm -f -- "${state_tmp}"
        log_error "无法安全保存 OTA 下载状态。"
        rm -f -- "${iso_file}"
        return 1
    fi
    chmod 0644 "${state_tmp}"
    mv -f -- "${state_tmp}" "${sfile}"
    log_info "更新已下载：${iso_file}"
)

download_command() {
    local limit=0 digest=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --p2p-upload-kib)
                [[ $# -ge 2 && "${limit}" == 0 && "$2" =~ ^[1-9][0-9]{0,3}$ && "$2" -le 1024 ]] || {
                    log_error "提供 1–1024 KiB/s 的上传限速值。"
                    return 1
                }
                limit="$2"
                shift 2
                ;;
            --sha256)
                [[ $# -ge 2 && -z "${digest}" && "$2" =~ ^[a-f0-9]{64}$ ]] || return 1
                digest="$2"
                shift 2
                ;;
            *) log_error "未知 download 参数：$1"; return 1 ;;
        esac
    done
    if [[ "${limit}" != 0 && "${EUID:-$(id -u)}" -eq 0 ]]; then
        log_error "种子加速请以普通用户运行；管理员或自动更新仍使用 HTTPS。"
        return 1
    fi
    download_update "${digest}" "${limit}"
}

install_update() {
    log_step "安装更新"
    init_config

    if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
        log_error "写入 OTA 启动项需要管理员权限。请使用：sudo ming-update install"
        return 1
    fi
    local sfile
    if ! sfile="$(find_download_state_file)"; then
        log_error "没有找到已下载的更新状态。请先运行：ming-update download"
        return 1
    fi

    local state status iso_path iso_boot_path version build_id mount_point custom_cfg tmp_cfg previous_cfg candidate_record record_tmp
    local backup_uuid backup_manifest backup_manifest_rel
    candidate_record="$(mktemp)"
    if ! validate_staging_inputs "${sfile}" > "${candidate_record}"; then
        rm -f "${candidate_record}"
        log_error "untrusted OTA state failed root staging validation"
        return 1
    fi
    state=$(cat "${candidate_record}")
    status=$(printf '%s' "${state}" | jq -r '.status // ""')
    iso_path=$(printf '%s' "${state}" | jq -r '.iso_path // ""')
    iso_boot_path=$(printf '%s' "${state}" | jq -r '.iso_boot_path // ""')
    version=$(printf '%s' "${state}" | jq -r '.version // "unknown"')
    build_id=$(printf '%s' "${state}" | jq -r '.build_id // ""')
    backup_uuid=$(printf '%s' "${state}" | jq -r '.backup_uuid // ""')
    backup_manifest=$(printf '%s' "${state}" | jq -r '.backup_manifest // ""')
    backup_manifest_rel=$(printf '%s' "${state}" | jq -r '.backup_manifest_relative // ""')

    if [[ "${status}" != "validated" ]]; then
        rm -f "${candidate_record}"
        log_error "root staging validation did not produce a validated record"
        return 1
    fi
    validate_update_route "$(current_version)" "${version}" "$(current_build_id)" "${build_id}" || {
        rm -f "${candidate_record}"
        return 1
    }

    mount_point="$(mktemp -d)"
    if ! mount -o loop,ro "${iso_path}" "${mount_point}"; then
        rm -f "${candidate_record}"
        rmdir "${mount_point}" || true
        log_error "无法挂载 ISO：${iso_path}"
        return 1
    fi

    if [[ ! -f "${mount_point}/live/vmlinuz" || ! -f "${mount_point}/live/initrd" || ! -f "${mount_point}/live/filesystem.squashfs" ]]; then
        umount "${mount_point}" || true
        rmdir "${mount_point}" || true
        rm -f "${candidate_record}"
        log_error "ISO 不完整：缺少 live/vmlinuz、live/initrd 或 live/filesystem.squashfs。"
        return 1
    fi
    umount "${mount_point}" || true
    rmdir "${mount_point}" || true

    install -d -o root -g root -m 0700 "${STAGING_DIR}"
    record_tmp="$(mktemp "${STAGING_DIR}/.staging.XXXXXX")"
    install -o root -g root -m 0600 "${candidate_record}" "${record_tmp}"
    mv -f "${record_tmp}" "${STAGING_RECORD}"
    rm -f "${candidate_record}"

    # Only the root-owned, sanitized record is used to compose privileged boot state.
    state="$(cat "${STAGING_RECORD}")"
    iso_path="$(printf '%s' "${state}" | jq -r '.iso_path')"
    version="$(printf '%s' "${state}" | jq -r '.version')"
    backup_uuid="$(printf '%s' "${state}" | jq -r '.backup_uuid')"
    backup_manifest_rel="$(printf '%s' "${state}" | jq -r '.backup_manifest_relative')"

    custom_cfg="/boot/grub/custom.cfg"
    tmp_cfg="$(mktemp)"
    previous_cfg="$(mktemp)"
    mkdir -p /boot/grub
    if [[ -f "${custom_cfg}" ]]; then
        cp -f -- "${custom_cfg}" "${previous_cfg}"
        sed '/^### BEGIN MING OTA ###$/,/^### END MING OTA ###$/d' "${custom_cfg}" > "${tmp_cfg}"
    else
        : > "${previous_cfg}"
        : > "${tmp_cfg}"
    fi

    cat >> "${tmp_cfg}" << GRUBMENU
### BEGIN MING OTA ###
menuentry "Ming OS ${version} OTA Installer" {
    set iso_path="${iso_boot_path}"
    search --no-floppy --fs-uuid --set=root ${backup_uuid}
    loopback loop (\$root)\${iso_path}
    linux (loop)/live/vmlinuz boot=live components live-config username=user user-fullname=Ming_OS_User hostname=ming-os findiso=\${iso_path} ming.ota=1 ming.ota_backup_uuid=${backup_uuid} ming.ota_manifest=${backup_manifest_rel} locales=zh_CN.UTF-8 quiet splash
    initrd (loop)/live/initrd
}
### END MING OTA ###
GRUBMENU
    install -m 0644 "${tmp_cfg}" "${custom_cfg}"
    rm -f "${tmp_cfg}"

    if ! command -v update-grub >/dev/null 2>&1 || ! update-grub; then
        install -m 0644 "${previous_cfg}" "${custom_cfg}"
        command -v update-grub >/dev/null 2>&1 && update-grub >/dev/null 2>&1 || true
        rm -f "${previous_cfg}" "${STAGING_RECORD}"
        log_error "failed to regenerate GRUB after OTA staging"
        return 1
    fi
    if ! configure_ota_next_boot "Ming OS ${version} OTA Installer"; then
        install -m 0644 "${previous_cfg}" "${custom_cfg}"
        command -v update-grub >/dev/null 2>&1 && update-grub >/dev/null 2>&1 || true
        rm -f "${previous_cfg}" "${STAGING_RECORD}"
        log_error "failed to configure one-shot OTA boot entry"
        return 1
    fi
    rm -f "${previous_cfg}"

    update_state_fields "${sfile}" \
        '. + {status: "staged", grub_entry: $entry, staged_time: $time, staging_record: $record}' \
        --arg entry "Ming OS ${version} OTA Installer" \
        --arg time "$(date -Iseconds)" \
        --arg record "${STAGING_RECORD}"
    chmod 644 "${sfile}"
    log_info "OTA 启动项已写入 ${custom_cfg}。"
    log_info "重启后请选择：Ming OS ${version} OTA Installer"
}

configure_ota_next_boot() {
    local entry="$1" env_output
    if [[ -z "${entry}" ]]; then
        log_error "OTA 启动项名称为空。"
        return 1
    fi
    if ! command -v grub-reboot >/dev/null 2>&1 || ! command -v grub-editenv >/dev/null 2>&1; then
        log_error "缺少 grub-reboot 或 grub-editenv，无法设置一次性 OTA 启动。"
        return 1
    fi
    if ! grub-reboot "${entry}"; then
        log_error "grub-reboot 无法设置 OTA 启动项：${entry}"
        return 1
    fi
    env_output="$(grub-editenv list 2>/dev/null || true)"
    if ! grep -Fqx "next_entry=${entry}" <<< "${env_output}"; then
        # A successful grub-reboot followed by an unreadable/stale environment
        # must not leave a one-shot boot entry that can surprise the next boot.
        grub-editenv unset next_entry >/dev/null 2>&1 || true
        log_error "GRUB next_entry 回读失败，拒绝自动重启进入 OTA。"
        return 1
    fi
    log_info "已设置下一次启动进入：${entry}"
}

manifest_apply_identity() {
    # Only fields that change the privileged operation are compared.  A
    # release-note edit must not turn a valid selected update into a different
    # installation, while a different package list/ISO/checksum must stop it.
    local manifest="$1"
    jq -ce '
        {
          available: (if has("has_update") then .has_update
            elif has("update_available") then .update_available else .available end),
          ready: (if has("ready") then .ready else true end),
          version: (.version // .latest_version // ""),
          build_id: (.build_id // ""),
          update_type: (.update_type // "major"),
          apt_packages: ((.apt_packages // []) |
            if type == "array" then map(select(type == "string")) | sort else [] end),
          checksum: ((.checksum // .sha256 // "") | ascii_downcase),
          size: (.size // 0),
          filename: (.filename // .iso_name // ("ming-os-" + (.version // .latest_version // "") + ".iso"))
        }' "${manifest}" 2>/dev/null
}

selected_manifest_path_is_safe() {
    local path="$1" resolved
    [[ "${path}" == /* && -f "${path}" && ! -L "${path}" ]] || return 1
    resolved="$(readlink -f -- "${path}")" || return 1
    # Refuse path-component symlinks as well as a symlink at the final path.
    [[ "${path}" == "${resolved}" ]] || return 1
    [[ "${resolved}" == "${CACHE_DIR}/update_info.json" || \
       "${resolved}" =~ ^/home/[^/]+/\.cache/ming-update/update_info\.json$ ]]
}

stage_selected_manifest() {
    # Settings passes the manifest path and its fingerprint to pkexec.  Root
    # reads a root-owned copy, checks the fingerprint, then compares every
    # operation-relevant field with a freshly fetched authoritative result.
    local source="$1" expected_sha256="$2" tmp actual selected authoritative root_manifest root_digest
    root_manifest="${CACHE_DIR}/update_info.json"
    [[ "${expected_sha256}" =~ ^[A-Fa-f0-9]{64}$ ]] || {
        log_error "更新清单指纹格式无效。"
        return 1
    }
    if ! selected_manifest_path_is_safe "${source}"; then
        log_error "更新清单路径不受信任。请重新检查更新。"
        return 1
    fi

    tmp="$(mktemp "${CACHE_DIR}/.selected-update-manifest.XXXXXX")"
    if ! cat -- "${source}" > "${tmp}"; then
        rm -f -- "${tmp}"
        log_error "无法读取更新清单。"
        return 1
    fi
    actual="$(sha256sum -- "${tmp}" | awk '{print $1}')"
    if [[ "${actual,,}" != "${expected_sha256,,}" ]]; then
        rm -f -- "${tmp}"
        log_error "更新清单已变化，请重新检查更新。"
        return 1
    fi

    if ! validate_ota_manifest_schema "${tmp}" || ! verify_signed_ota_manifest "${tmp}"; then
        rm -f -- "${tmp}"
        log_error "选中的更新清单结构或 Minisign 签名无效。"
        return 1
    fi

    root_digest="$(sha256sum -- "${root_manifest}" 2>/dev/null | awk '{print $1}')" || {
        rm -f -- "${tmp}"
        log_error "服务器尚未确认选中的更新，请重新检查更新。"
        return 1
    }
    selected="$(manifest_apply_identity "${tmp}" || true)"
    authoritative="$(manifest_apply_identity "${root_manifest}" || true)"
    if [[ -z "${selected}" || -z "${authoritative}" || "${selected}" != "${authoritative}" ||
          "${root_digest}" != "$(sha256sum -- "${root_manifest}" 2>/dev/null | awk '{print $1}')" ]]; then
        rm -f -- "${tmp}"
        log_error "服务器上的更新已变化；为避免安装错误版本，请重新检查更新。"
        return 1
    fi
    # Keep the fresh manifest and bind the digest returned to apply_update.
    # It may point to an equivalent payload on a working mirror.
    rm -f -- "${tmp}"
    printf '%s\n' "${root_digest}"
}

clear_applied_update_cache() {
    # Clear both sides of a successfully applied selection.  Otherwise an
    # unprivileged Settings cache would immediately re-offer the same update.
    local selected_manifest="${1:-}" selected_result=""
    rm -f -- \
        "${CACHE_DIR}/update_info.json" \
        "${CACHE_DIR}/checked-manifest.sha256" \
        "${CACHE_DIR}/check-result.json" \
        "${BACKGROUND_AVAILABILITY_FILE}"
    if [[ -n "${selected_manifest}" ]] && selected_manifest_path_is_safe "${selected_manifest}"; then
        selected_result="${selected_manifest%/update_info.json}/check-result.json"
        rm -f -- "${selected_manifest}" "${selected_result}" \
            "${selected_manifest%/update_info.json}/checked-manifest.sha256"
    fi
}

show_status_json() {
    # This is intentionally the sole machine-readable update contract for the
    # Settings page and the power menu.  Never mix progress/log output here.
    init_config
    local current manifest state_path state_status manual_result manifest_path manifest_sha256 error=""
    local available=false ready=false version="" notes="" update_type=""
    local action="check" background_available=false background_version="" source=""
    local manual_result_present=false manual_available=false manual_ready=false manual_version="" manual_notes="" manual_update_type=""
    local manual_checked_at_epoch=0 background_checked_at_epoch=0 manual_source=""
    local home_preservation="" preservation_ready=false
    current="$(current_version)"
    manifest="$(find_cached_manifest 2>/dev/null || true)"

    if [[ -n "${manifest}" && -f "${manifest}" ]]; then
        available="$(ota_manifest_has_update "${manifest}" 2>/dev/null || true)"
        ready="$(ota_manifest_ready "${manifest}" 2>/dev/null || true)"
        source="$(jq -r '.source // ""' "${manifest%/*}/check-result.json" 2>/dev/null || true)"
        version="$(jq -r '.version // .latest_version // ""' "${manifest}" 2>/dev/null || true)"
        notes="$(jq -r '.release_notes // .message // ""' "${manifest}" 2>/dev/null || true)"
        update_type="$(jq -r '.update_type // "major"' "${manifest}" 2>/dev/null || true)"
    else
        source="$(jq -r '.source // ""' "$(cache_dir)/check-result.json" 2>/dev/null || true)"
    fi
    [[ "${available}" == "true" ]] || available=false
    [[ "${ready}" == "true" ]] || ready=false

    # This file is private to the logged-in user.  It only changes that user's
    # presentation of root's public background cache, never the root cache or
    # any other user's update state.
    manual_result="${USER_CACHE_DIR}/check-result.json"
    if [[ -r "${manual_result}" ]]; then
        manual_result_present=true
        manual_available="$(jq -r '.available // false' "${manual_result}" 2>/dev/null || true)"
        manual_ready="$(jq -r '.ready // false' "${manual_result}" 2>/dev/null || true)"
        manual_version="$(jq -r '.version // ""' "${manual_result}" 2>/dev/null || true)"
        manual_source="$(jq -r '.source // ""' "${manual_result}" 2>/dev/null || true)"
        manual_notes="$(jq -r '.notes // ""' "${manual_result}" 2>/dev/null || true)"
        manual_update_type="$(jq -r '.update_type // ""' "${manual_result}" 2>/dev/null || true)"
        manual_checked_at_epoch="$(jq -r '.checked_at_epoch // 0' "${manual_result}" 2>/dev/null || true)"
    fi
    [[ "${manual_available}" == "true" ]] || manual_available=false
    [[ "${manual_ready}" == "true" ]] || manual_ready=false
    [[ "${manual_checked_at_epoch}" =~ ^[0-9]+$ ]] || manual_checked_at_epoch=0

    state_path="$(find_update_state_file 2>/dev/null || true)"
    state_status=""
    if [[ -n "${state_path}" && -f "${state_path}" ]]; then
        state_status="$(jq -r '.status // ""' "${state_path}" 2>/dev/null || true)"
        if [[ "${state_status}" == "staged" ]]; then
            source="$(jq -r '.source // ""' "${state_path}" 2>/dev/null || true)"
            version="$(jq -r --arg version "${version}" '.version // $version' "${state_path}" 2>/dev/null || printf '%s' "${version}")"
            available=true
            ready=true
            action="reboot"
        fi
    fi
    if [[ -r "${BACKGROUND_AVAILABILITY_FILE}" ]]; then
        background_version="$(jq -r '.version // ""' "${BACKGROUND_AVAILABILITY_FILE}" 2>/dev/null || true)"
        background_checked_at_epoch="$(jq -r '.checked_at_epoch // 0' "${BACKGROUND_AVAILABILITY_FILE}" 2>/dev/null || true)"
        [[ "${background_checked_at_epoch}" =~ ^[0-9]+$ ]] || background_checked_at_epoch=0
        if [[ "$(jq -r '.available // false' "${BACKGROUND_AVAILABILITY_FILE}" 2>/dev/null || true)" == "true" && \
              -n "${background_version}" && "${background_version}" == "${version}" ]]; then
            background_available=true
        fi
    fi

    # A newer explicit "no update" or "not ready" result wins over an older
    # root background cache.  A staged OTA is intentionally exempt: it is
    # already a protected local operation, not a server availability claim.
    if [[ "${action}" != "reboot" && "${manual_result_present}" == "true" && \
          "${manifest}" == "${CACHE_DIR}/update_info.json" && \
          "${manual_checked_at_epoch}" -ge "${background_checked_at_epoch}" && \
          ( "${manual_available}" != "true" || "${manual_ready}" != "true" ) ]]; then
        available="${manual_available}"
        ready="${manual_ready}"
        version="${manual_version}"
        notes="${manual_notes}"
        update_type="${manual_update_type}"
        source="${manual_source}"
        action="check"
        background_available=false
    elif [[ "${action}" != "reboot" && "${available}" == "true" && "${ready}" == "true" ]]; then
        action="apply"
    fi

    # A one-click privileged apply is allowed only when this status response
    # can name and fingerprint the exact manifest shown to the user.
    manifest_path=""
    manifest_sha256=""
    if [[ "${action}" == "apply" ]]; then
        if selected_manifest_path_is_safe "${manifest}"; then
            manifest_sha256="$(sha256sum -- "${manifest}" | awk '{print $1}')"
            if [[ "${manifest_sha256}" =~ ^[A-Fa-f0-9]{64}$ ]]; then
                manifest_path="${manifest}"
            else
                action="check"
                error="无法校验更新清单，请重新检查更新。"
            fi
        else
            action="check"
            error="更新清单路径不安全，请重新检查更新。"
        fi
    fi

    home_preservation="$(home_preservation_status_json "${update_type}")"
    preservation_ready="$(printf '%s' "${home_preservation}" | jq -r '.ready // false' 2>/dev/null || true)"
    [[ "${preservation_ready}" == "true" ]] || preservation_ready=false
    if [[ "${action}" != "reboot" && "${update_type}" == "major" ]] \
       && dual_boot_major_ota_blocked; then
        action="blocked"
        error="此安装为保留双系统模式，大版本 A/B OTA 已禁用；patch/minor 仍可使用。"
        home_preservation="$(jq -n --arg message "${error}" \
            '{ready: false, strategy: "disabled_dual_boot", message: $message}')"
        preservation_ready=false
        manifest_path=""
        manifest_sha256=""
    fi

    jq -n \
        --arg current_version "${current}" \
        --arg new_version "${version}" \
        --arg release_notes "${notes}" \
        --arg update_type "${update_type}" \
        --arg action "${action}" \
        --arg source "${source}" \
        --arg manifest_path "${manifest_path}" \
        --arg manifest_sha256 "${manifest_sha256}" \
        --arg state_status "${state_status}" \
        --arg error "${error}" \
        --arg last_check "$(get_config '.last_check')" \
        --argjson home_preservation "${home_preservation}" \
        --argjson available "${available}" \
        --argjson ready "${ready}" \
        --argjson background_available "${background_available}" \
        --argjson preservation_ready "${preservation_ready}" \
        '{current_version: $current_version, available: $available, ready: $ready,
          new_version: $new_version, release_notes: $release_notes,
          update_type: $update_type, action: $action, state_status: $state_status, source: $source,
          manifest_path: $manifest_path, manifest_sha256: $manifest_sha256,
          background_available: $background_available, last_check: $last_check,
          home_preservation: $home_preservation, preservation_ready: $preservation_ready,
          error: $error}'
}

show_status() {
    if [[ "${1:-}" == "--json" ]]; then
        show_status_json
        return
    fi
    init_config
    local manifest sfile
    manifest="$(find_cached_manifest 2>/dev/null || true)"
    sfile="$(find_update_state_file 2>/dev/null || true)"
    log_step "更新状态"
    echo "当前版本：$(current_version)"
    echo "最近来源：$(jq -r '.source // ""' "$(cache_dir)/check-result.json" 2>/dev/null || true)"
    echo "频道：$(get_config '.channel')"
    echo "上次检查：$(get_config '.last_check')"
    if [[ -n "${sfile}" && -f "${sfile}" ]]; then
        jq . "${sfile}" || cat "${sfile}"
    elif [[ -n "${manifest}" && -f "${manifest}" ]]; then
        echo "已缓存更新："
        jq '{version, has_update, ready, update_type, download_url, checksum, size}' "${manifest}"
    else
        echo "没有缓存的更新。"
    fi
}

configure_update() {
    init_config
    local server channel auto_check auto_download cfg
    cfg=$(config_file)
    read -r -p "Update server [${UPDATE_SERVER}]: " server
    read -r -p "Channel [stable]: " channel
    read -r -p "Auto check [true]: " auto_check
    read -r -p "Auto download [false]: " auto_download
    server=${server:-${UPDATE_SERVER}}
    channel=${channel:-stable}
    auto_check=${auto_check:-true}
    auto_download=${auto_download:-false}

    if [[ "${server}" != "${UPDATE_SERVER}" ]]; then
        log_error "只允许使用 Ming OS 官方 HTTPS OTA 服务。"
        return 1
    fi
    [[ "${channel}" =~ ^[A-Za-z0-9._-]+$ ]] || {
        log_error "OTA 频道格式无效。"
        return 1
    }
    [[ "${auto_check}" == true || "${auto_check}" == false ]] || {
        log_error "自动检查必须是 true 或 false。"
        return 1
    }
    [[ "${auto_download}" == true || "${auto_download}" == false ]] || {
        log_error "自动下载必须是 true 或 false。"
        return 1
    }

    local last_check current_version
    last_check="$(get_config '.last_check')"
    current_version="$(current_version)"
    jq -n \
        --arg server "${server}" \
        --arg endpoint "${API_ENDPOINT}" \
        --arg channel "${channel}" \
        --argjson auto_check "${auto_check}" \
        --argjson auto_download "${auto_download}" \
        --arg last_check "${last_check}" \
        --arg current_version "${current_version}" \
        '{update_server: $server, api_endpoint: $endpoint, channel: $channel,
          auto_check: $auto_check, auto_download: $auto_download,
          verify_checksum: true, download_retries: 3, notify_enabled: true,
          last_check: $last_check, current_version: $current_version}' > "${cfg}"
    chmod 644 "${cfg}"
    log_info "Config saved."
}

show_help() {
    cat << HELP
Ming OS OTA client v${SCRIPT_VERSION}

Usage: ming-update [check|apply|patch|download|install|auto-restart|status [--json]|doctor|config|help]

Commands:
  check             检查是否有可用更新（含分级：patch/minor/major）。
  apply             按已确认更新的类型自动完成 patch/minor 或 major OTA 流程。
  patch             执行 patch 级小修复（apt 补丁 + 配置脚本，无需重启）。
  download          下载并校验 major ISO 更新包（默认 HTTPS）。
  download --p2p-upload-kib 128
                    前台可选种子加速，下载中上传已校验分片，限速 128 KiB/s；
                    完成后不做种，Ctrl-C 取消，随后可正常续传。
  install           将已下载的 ISO 暂存为 GRUB 启动项（major 升级，保留用户文件）。
  auto-restart      自动完成「检查→下载→安装→重启」全流程（适合一键更新）。
  auto-shutdown     兼容别名；行为与 auto-restart 相同，完成后重启而不是关机。
  status            显示当前 OTA 状态。
  doctor            检查 APT、缓存、备份引擎和 major OTA 保留状态。
  config            配置更新源/频道。
  offline-scan      扫描并验证 U 盘中的 .ming-ota bundle（只读）。
  offline-stage     重新验证并暂存离线 bundle，不直接修改活动系统。
  offline-status    读取已暂存离线更新状态。

更新策略：
  patch  小修复、驱动更新、配置补丁 → apt/脚本应用，通常无需重启
  minor  组件升级、新功能 → apt + 可能需重启
  major  大版本 ISO → 完整系统替换，/home 用户文件严格保留
HELP
}

validate_staging_record_local() {
    [[ -e "${STAGING_RECORD}" ]] || return 0
    [[ -f "${STAGING_RECORD}" && ! -L "${STAGING_RECORD}" && -r "${STAGING_RECORD}" ]] || return 1
    local status iso_path checksum backup_uuid manifest iso_uuid actual_checksum
    status="$(jq -r '.status // ""' "${STAGING_RECORD}" 2>/dev/null || true)"
    iso_path="$(jq -r '.iso_path // ""' "${STAGING_RECORD}" 2>/dev/null || true)"
    checksum="$(jq -r '.checksum // ""' "${STAGING_RECORD}" 2>/dev/null || true)"
    backup_uuid="$(jq -r '.backup_uuid // ""' "${STAGING_RECORD}" 2>/dev/null || true)"
    manifest="$(jq -r '.backup_manifest // ""' "${STAGING_RECORD}" 2>/dev/null || true)"
    [[ "${status}" == "validated" && "${checksum}" =~ ^[A-Fa-f0-9]{64}$ ]] || return 1
    [[ -f "${iso_path}" && ! -L "${iso_path}" && -f "${manifest}" && ! -L "${manifest}" ]] || return 1
    iso_uuid="$(findmnt -nro UUID -T "${iso_path}" 2>/dev/null || true)"
    [[ -n "${iso_uuid}" && "${iso_uuid}" == "${backup_uuid}" ]] || return 1
    actual_checksum="$(sha256sum -- "${iso_path}" | awk '{print $1}')"
    [[ "${actual_checksum}" == "${checksum,,}" ]]
}

ota_doctor() {
    init_config
    local apt_ok=true backup_engine=false staging_ok=true staging_present=false
    local state_path="" state_status="none"
    local cached_manifest="" dpkg_audit=""
    command -v /usr/local/sbin/ming-ota-backup >/dev/null 2>&1 && backup_engine=true
    dpkg_audit="$(dpkg --audit 2>/dev/null || true)"
    [[ -z "${dpkg_audit}" ]] || apt_ok=false
    state_path="$(find_download_state_file 2>/dev/null || true)"
    if [[ -n "${state_path}" ]]; then
        state_status="$(jq -r '.status // "unknown"' "${state_path}" 2>/dev/null || echo invalid)"
    fi
    cached_manifest="$(find_cached_manifest 2>/dev/null || true)"
    if [[ -e "${STAGING_RECORD}" ]]; then
        staging_present=true
        validate_staging_record_local || staging_ok=false
    fi
    jq -n \
        --argjson apt_ok "${apt_ok}" \
        --argjson backup_engine "${backup_engine}" \
        --argjson staging_ok "${staging_ok}" \
        --argjson staging_present "${staging_present}" \
        --arg state_path "${state_path}" \
        --arg state_status "${state_status}" \
        --arg cached_manifest "${cached_manifest}" \
        --arg dpkg_audit "${dpkg_audit}" \
        '{apt_ok: $apt_ok, backup_engine: $backup_engine,
          staging_ok: $staging_ok, staging_present: $staging_present, state_path: $state_path,
          state_status: $state_status, cached_manifest: $cached_manifest,
          dpkg_audit: $dpkg_audit}'
    [[ "${apt_ok}" == "true" && "${backup_engine}" == "true" && "${staging_ok}" == "true" ]]
}

# ======================== patch 级小修复（apt 补丁路径）========================
# 用途：驱动更新、安全补丁、配置修正，通常不需要重启。
# 原理：从更新服务器拉取 patch manifest，执行 apt install 和 patch scripts。
is_safe_apt_package() {
    local package_spec="$1" package_name
    package_name="${package_spec%%=*}"
    [[ "${package_spec}" =~ ^[a-z0-9][a-z0-9+.-]*(:[a-z0-9][a-z0-9-]*)?(=[0-9A-Za-z.+:~_-]+)?$ ]] || return 1
    [[ "${package_spec}" != *[-+] && "${package_name}" != *[-+] ]]
}

recover_dpkg() {
    if ! timeout 300 bash -c '
        while fuser /var/lib/dpkg/lock /var/lib/dpkg/lock-frontend \
                    /var/lib/apt/lists/lock /var/cache/apt/archives/lock \
                    >/dev/null 2>&1; do
            sleep 2
        done
    '; then
        log_error "等待 APT/dpkg 锁超时（300 秒）。"
        return 1
    fi
    DEBIAN_FRONTEND=noninteractive dpkg --configure -a </dev/null
    DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Use-Pty=0 -f install </dev/null
}

patch_update() {
    log_step "Ming OS patch 级更新"
    init_config
    [[ ${EUID:-$(id -u)} -eq 0 ]] || {
        log_error "APT patch/minor 更新需要管理员权限，请使用 pkexec ming-update patch。"
        return 1
    }
    # Compatibility command: use the same signed discovery manifest as the
    # Settings one-click flow.  The legacy unsigned patch endpoint is not an
    # authority for package installation.
    check_update || return 1

    local manifest="${CACHE_DIR}/update_info.json" update_type version manifest_sha256
    if [[ ! -f "${manifest}" || -L "${manifest}" ]]; then
        log_info "当前已是最新（patch/minor 级别），无需更新。"
        return 0
    fi
    update_type="$(jq -r '.update_type // "major"' "${manifest}" 2>/dev/null || true)"
    case "${update_type}" in
        patch|minor) ;;
        major)
            log_error "检测到 major 更新，请使用 ming-update apply 走 A/B 或备份门禁。"
            return 1
            ;;
        *)
            log_error "更新类型无效：${update_type}"
            return 1
            ;;
    esac
    manifest_sha256="$(sha256sum -- "${manifest}" | awk '{print $1}')"
    [[ "${manifest_sha256}" =~ ^[A-Fa-f0-9]{64}$ ]] || {
        log_error "无法绑定 patch/minor 更新清单指纹。"
        return 1
    }
    apply_manifest_apt_update "${manifest}" "${manifest_sha256}" || return 1
    version="$(jq -r '.version // .latest_version // "unknown"' "${manifest}" 2>/dev/null || true)"
    clear_applied_update_cache
    set_config '.patch_version' "${version}"
    set_config '.last_patch' "$(date -Iseconds)"
    notify-send -i system-software-update "Ming OS patch/minor 更新完成" \
        "已应用 ${version}。" 2>/dev/null || true
}

apply_manifest_apt_update() {
    # A one-button patch/minor update must execute exactly the manifest that
    # was displayed to the user.  Do not delegate to the legacy patch endpoint
    # here: it can describe a different update or report no patch at all.
    local manifest="$1" expected_sha256="${2:-}" version package manifest_digest update_type script_url
    local -a packages=()
    [[ ${EUID:-$(id -u)} -eq 0 ]] || {
        log_error "应用更新需要管理员权限。请使用：pkexec ming-update apply"
        return 1
    }
    [[ -f "${manifest}" && ! -L "${manifest}" ]] || {
        log_error "更新清单不存在或不可信。"
        return 1
    }
    if ! validate_ota_manifest_schema "${manifest}"; then
        log_error "更新清单结构无效，拒绝应用 patch/minor 更新。"
        return 1
    fi
    if ! verify_signed_ota_manifest "${manifest}"; then
        log_error "更新清单 Minisign 签名无效，拒绝应用 patch/minor 更新。"
        return 1
    fi
    manifest_digest="$(sha256sum -- "${manifest}" | awk '{print $1}')"
    [[ "${expected_sha256}" =~ ^[A-Fa-f0-9]{64}$ && \
       "${manifest_digest}" =~ ^[A-Fa-f0-9]{64}$ ]] || {
        log_error "更新清单指纹格式无效。"
        return 1
    }
    if [[ "${manifest_digest,,}" != "${expected_sha256,,}" ]]; then
        log_error "更新清单指纹已变化，拒绝应用 patch/minor 更新。"
        return 1
    fi
    update_type="$(jq -r '.update_type // "major"' "${manifest}" 2>/dev/null || true)"
    case "${update_type}" in patch|minor) ;; *)
        log_error "APT 更新入口只接受 patch/minor 清单。"
        return 1
        ;;
    esac
    script_url="$(jq -r '.patch_script_url // empty' "${manifest}" 2>/dev/null || true)"
    if [[ -n "${script_url}" ]]; then
        log_error "unsigned patch_script_url is not supported; refusing the patch manifest"
        return 1
    fi

    mapfile -t packages < <(jq -r '.apt_packages[]? | select(type == "string")' "${manifest}" 2>/dev/null)
    if [[ ${#packages[@]} -eq 0 ]]; then
        log_error "更新清单没有可安全应用的 APT 软件包；不会把未执行的更新标记为成功。"
        return 1
    fi
    for package in "${packages[@]}"; do
        if ! is_safe_apt_package "${package}"; then
            log_error "更新清单包含非法 APT 包名：${package}"
            return 1
        fi
    done

    recover_dpkg || return 1
    log_info "应用 ${#packages[@]} 个更新包：${packages[*]}"
    if ! DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Use-Pty=0 \
        install -- "${packages[@]}" </dev/null; then
        log_error "APT 更新失败，已保留 dpkg 状态供 ming-update doctor 检查。"
        return 1
    fi
    version="$(jq -r '.version // .latest_version // "unknown"' "${manifest}" 2>/dev/null || echo unknown)"
    set_config '.last_applied_update' "${version}"
    log_info "更新完成：${version}"
}

# ======================== major ISO 升级（保留用户文件）========================
# 核心承诺：用户数据和 Live ISO 都位于目标系统盘之外。
# Calamares 在分区前再次比较目标根分区与保留介质的物理盘祖先。
prepare_authoritative_ab_iso() {
    local sfile="$1" authoritative temporary
    local state_version state_build_id state_checksum state_iso state_name
    local authoritative_available authoritative_ready authoritative_type
    local authoritative_version authoritative_build_id authoritative_checksum authoritative_filename authoritative_size
    local trusted_iso trusted_tmp actual_checksum free copy_bytes

    [[ -f "${sfile}" && ! -L "${sfile}" ]] || {
        log_error "A/B 下载状态不受信任。"
        return 1
    }
    state_version="$(jq -r '.version // ""' "${sfile}")"
    state_build_id="$(jq -r '.build_id // ""' "${sfile}")"
    state_checksum="$(jq -r '.checksum // ""' "${sfile}")"
    state_iso="$(jq -r '.iso_path // ""' "${sfile}")"
    [[ "${state_version}" =~ ^[0-9]+(\.[0-9]+){1,3}([A-Za-z0-9._-]*)?$ ]] || return 1
    [[ "${state_checksum}" =~ ^[A-Fa-f0-9]{64}$ ]] || return 1
    [[ -f "${state_iso}" && ! -L "${state_iso}" ]] || return 1
    state_iso="$(readlink -f -- "${state_iso}")" || return 1
    state_name="$(basename -- "${state_iso}")"

    install -d -o root -g root -m 0700 "${AB_STAGING_DIR}"
    trusted_tmp="$(mktemp "${AB_STAGING_DIR}/.iso.XXXXXX")" || return 1
    # Only alias the root downloader's protected, closed file on the same
    # filesystem. Never link a user-selected file, removable media or HOME.
    # The second authority lookup and the stage writer rehash the bytes.
    if [[ "$EUID" == 0 && "${sfile}" == "${STATE_FILE}" &&
          "${state_iso}" == "${CACHE_DIR}/${state_name}" &&
          "${state_name}" =~ ^ming-os-[a-zA-Z0-9._-]+\.iso$ &&
          "$(stat -c '%u:%g:%a:%h' -- "$state_iso")" == 0:0:600:1 &&
          "$(stat -c '%u:%g:%a' -- "$CACHE_DIR")" == 0:0:755 &&
          "$(stat -c '%d' -- "$state_iso")" == "$(stat -c '%d' -- "$AB_STAGING_DIR")" ]] &&
          ln -fT -- "$state_iso" "$trusted_tmp" 2>/dev/null; then
        [[ "$state_iso" -ef "$trusted_tmp" ]] || return 1
    else
        free="$(df --output=avail -B1 "$AB_STAGING_DIR" | tail -1 | tr -d ' ')"
        copy_bytes="$(stat -c '%s' -- "$state_iso")"
        if [[ ! "$free" =~ ^[0-9]+$ || ! "$copy_bytes" =~ ^[0-9]+$ ]] ||
           (( copy_bytes > 8589934592 || free < copy_bytes + 268435456 )); then
            rm -f -- "$trusted_tmp"
            log_error "备用系统的暂存分区空间不足，原下载已保留。"
            return 1
        fi
        if ! install -o root -g root -m 0600 "${state_iso}" "${trusted_tmp}"; then
            rm -f "${trusted_tmp}"
            return 1
        fi
    fi
    sync -f "${trusted_tmp}"

    authoritative="$(fetch_authoritative_major_manifest)" || {
        rm -f "${trusted_tmp}"
        return 1
    }
    temporary="$(mktemp)"
    printf '%s\n' "${authoritative}" > "${temporary}"
    if ! validate_ota_manifest_schema "${temporary}" || \
       ! verify_signed_ota_manifest "${temporary}"; then
        rm -f "${temporary}" "${trusted_tmp}"
        log_error "A/B 权威更新清单结构或签名无效。"
        return 1
    fi
    authoritative_available="$(ota_manifest_has_update "${temporary}")"
    authoritative_ready="$(ota_manifest_ready "${temporary}")"
    authoritative_type="$(jq -r '.update_type // "major"' "${temporary}")"
    authoritative_version="$(jq -r '.version // .latest_version // ""' "${temporary}")"
    authoritative_build_id="$(jq -r '.build_id // ""' "${temporary}")"
    authoritative_checksum="$(jq -r '.checksum // .sha256 // ""' "${temporary}")"
    authoritative_filename="$(jq -r '.filename // .iso_name // empty' "${temporary}")"
    authoritative_size="$(jq -r '.size // 0' "${temporary}")"
    rm -f "${temporary}"
    authoritative_filename="${authoritative_filename:-ming-os-${authoritative_version}.iso}"
    if [[ "${authoritative_available}" != true || "${authoritative_ready}" != true ||
          "${authoritative_type}" != major || "${authoritative_version}" != "${state_version}" ||
          "${authoritative_build_id}" != "${state_build_id}" ||
          "${authoritative_size}" != "$(stat -c '%s' -- "${trusted_tmp}")" ||
          "${authoritative_checksum,,}" != "${state_checksum,,}" ||
          "${authoritative_filename}" != "$(basename -- "${authoritative_filename}")" ||
          "${state_name}" != "${authoritative_filename}" ]]; then
        log_error "A/B 权威清单与下载状态不匹配。"
        rm -f "${trusted_tmp}"
        return 1
    fi
    validate_update_route "$(current_version)" "${authoritative_version}" "$(current_build_id)" "${authoritative_build_id}" || {
        rm -f "${trusted_tmp}"
        return 1
    }

    trusted_iso="${AB_STAGING_DIR}/${authoritative_filename}"
    actual_checksum="$(sha256sum -- "${trusted_tmp}" | awk '{print $1}')"
    if [[ "${actual_checksum}" != "${authoritative_checksum,,}" ]]; then
        rm -f "${trusted_tmp}"
        log_error "A/B root 私有 ISO 副本校验失败。"
        return 1
    fi
    mv -f -- "${trusted_tmp}" "${trusted_iso}"
    sync -f "${AB_STAGING_DIR}"
    jq -n --arg iso_path "${trusted_iso}" --arg version "${authoritative_version}" \
        --arg build_id "${authoritative_build_id}" \
        --arg checksum "${authoritative_checksum,,}" \
        '{iso_path: $iso_path, version: $version, build_id: $build_id, checksum: $checksum}'
}

major_install_to_inactive_slot() {
    # Serialize prepare + stage against cache replacement by a second updater.
    (
    local sfile source_iso checksum version build_id status trusted cached_iso
    [[ ! -L "$CACHE_DIR/.download.lock" ]] || return 1
    exec 8>>"$CACHE_DIR/.download.lock" || return 1
    flock -n 8 || { log_error "已有下载或安装正在进行。"; return 1; }
    major_ota_allowed || return 1
    sfile="$(find_download_state_file)" || {
        log_error "未找到已下载的 major 更新。"
        return 1
    }
    status="$(ota_ab_status_json)" || {
        log_error "A/B 槽位清单与当前挂载状态不一致，拒绝写入。"
        return 1
    }
    [[ "$(printf '%s' "${status}" | jq -r '.ready // false')" == "true" ]] || return 1
    trusted="$(prepare_authoritative_ab_iso "${sfile}")" || return 1
    source_iso="$(jq -er '.iso_path' <<<"${trusted}")" || return 1
    [[ "$source_iso" == "$AB_STAGING_DIR/"*.iso && -f "$source_iso" && ! -L "$source_iso" ]] || return 1
    trap 'rm -f -- "$source_iso"' EXIT
    trap 'exit 130' INT TERM HUP
    checksum="$(jq -r '.checksum' <<<"${trusted}")"
    version="$(jq -r '.version' <<<"${trusted}")"
    build_id="$(jq -r '.build_id' <<<"${trusted}")"
    /usr/local/sbin/ming-ota-ab-stage \
        --iso "${source_iso}" --version "${version}" --build-id "${build_id}" \
        --checksum "${checksum}" || return 1
    update_state_fields "${sfile}" \
        '. + {status: "staged", home_preservation: {strategy: "ab_slot", prepared: true},
              staged_time: $time}' --arg time "$(date -Iseconds)"
    # GRUB uses the new slot's kernel, not the download. Release only the
    # identical root cache inode, never a user's file or an unrelated retry.
    cached_iso="$CACHE_DIR/${source_iso##*/}"
    if [[ "$sfile" == "$STATE_FILE" && ! -L "$cached_iso" && "$cached_iso" -ef "$source_iso" ]]; then
        rm -f -- "$cached_iso"
    fi
    log_info "新系统已写入非活动槽；旧槽仍是失败回退目标。"
    )
}

major_install_with_home_backup() {
    log_step "Ming OS major 大版本升级（保留用户文件）"
    major_ota_allowed || return 1
    if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
        log_error "major OTA 备份与启动项暂存需要管理员权限。"
        return 1
    fi

    if ota_ab_status_json >/dev/null 2>&1; then
        major_install_to_inactive_slot
        return $?
    fi
    if ota_ab_layout_expected; then
        log_error "A/B 槽位清单与当前挂载状态不一致或不可读，拒绝退回其他写入路径。"
        return 1
    fi

    local manifest sfile version
    if ! manifest=$(find_cached_manifest); then
        log_error "未找到已下载的更新 manifest，请先运行：ming-update download"
        return 1
    fi
    if ! sfile="$(find_download_state_file)"; then
        log_error "未找到普通用户或系统缓存中的下载状态。"
        return 1
    fi
    version="$(jq -r '.version // "unknown"' "${sfile}" 2>/dev/null)"

    local update_type
    update_type=$(jq -r '.update_type // "major"' "${manifest}" 2>/dev/null)
    if [[ "${update_type}" == "patch" || "${update_type}" == "minor" ]]; then
        log_warn "当前缓存的更新类型为 ${update_type}，建议使用 ming-update patch 而非 major 升级。"
    fi

    # SOURCE differs for Btrfs subvolumes, so preservation requires a distinct block device.
    local home_separate=false home_src=""
    if home_is_independent_device; then
        home_separate=true
        home_src="$(findmnt -nro SOURCE -T /home 2>/dev/null || true)"
    fi

    local backup_uuid="" backup_manifest="" backup_manifest_relative=""
    local strategy="" preservation_dir="" mount_target=""
    local machine backup_dir backup_disk=""
    machine="$(cat /etc/machine-id 2>/dev/null || echo unknown)"

    if [[ "${home_separate}" == "true" ]]; then
        strategy="separate_home"
        backup_uuid="$(findmnt -nro UUID /home 2>/dev/null || true)"
        if [[ -z "${backup_uuid}" ]]; then
            log_error "独立 /home 分区缺少可验证 UUID，拒绝暂存 major OTA。"
            return 1
        fi
        preservation_dir="/home/.ming-ota"
        mkdir -p "${preservation_dir}"
        chmod 700 "${preservation_dir}"
        mount_target="$(findmnt -nro TARGET -T /home 2>/dev/null || true)"
        [[ -n "${mount_target}" ]] || {
            log_error "无法确定独立 /home 的挂载点。"
            return 1
        }
        backup_manifest="/home/.ming-ota/home-preservation.json"
        backup_manifest_relative="/.ming-ota/home-preservation.json"
        local plan_tmp
        plan_tmp="$(mktemp "${backup_manifest}.tmp.XXXXXX")"
        jq -n \
            --arg strategy "${strategy}" \
            --arg source "${home_src}" \
            --arg backup_uuid "${backup_uuid}" \
            --arg created_at "$(date -Iseconds)" \
            '{schema: 1, complete: true, completed: true, strategy: $strategy,
              source: $source, backup_uuid: $backup_uuid, disk_uuid: $backup_uuid,
              created_at: $created_at}' > "${plan_tmp}"
        chmod 600 "${plan_tmp}"
        mv -f "${plan_tmp}" "${backup_manifest}"
        log_info "/home 有独立分区（${home_src}），已建立 UUID 保留计划。"
    else
        # 同盘 /home 或单分区必须完整备份到另一块物理磁盘。
        backup_disk="$(ota_backup_destination 2>/dev/null || true)"
        if [[ -z "${backup_disk}" ]]; then
            log_error "未检测到独立物理备份盘；major OTA 不会继续。"
            return 1
        fi
        strategy="completed_backup"
        backup_dir="${backup_disk%/}/ming-ota-backup/${machine}/${version}"
        log_info "正在把 /home 原子备份到 ${backup_dir}。"
        /usr/local/sbin/ming-ota-backup backup --source /home --dest "${backup_dir}" || return 1
        backup_manifest="${backup_dir}/manifest.json"
        /usr/local/sbin/ming-ota-backup verify --manifest "${backup_manifest}" || return 1
        backup_uuid="$(jq -r '.backup_uuid // .disk_uuid // ""' "${backup_manifest}")"
        mount_target="$(findmnt -nro TARGET -T "${backup_manifest}" 2>/dev/null || true)"
        if [[ -z "${backup_uuid}" || -z "${mount_target}" ]]; then
            log_error "无法确定备份盘 UUID 或 manifest 相对路径。"
            return 1
        fi
        if [[ "${mount_target}" == "/" ]]; then
            backup_manifest_relative="/${backup_manifest#/}"
        else
            backup_manifest_relative="/${backup_manifest#${mount_target}/}"
        fi
    fi

    local source_iso checksum iso_name media_dir staged_iso staged_tmp
    local iso_bytes free_bytes staged_uuid
    source_iso="$(jq -r '.iso_path // ""' "${sfile}" 2>/dev/null)"
    checksum="$(jq -r '.checksum // ""' "${sfile}" 2>/dev/null)"
    [[ -f "${source_iso}" && ! -L "${source_iso}" && "${checksum}" =~ ^[A-Fa-f0-9]{64}$ ]] || {
        log_error "下载状态中的 ISO 或 SHA256 无效。"
        return 1
    }
    iso_name="$(basename -- "${source_iso}")"
    media_dir="${mount_target%/}/ming-ota-media/${machine}/${version}"
    install -d -m 0700 "${media_dir}"
    staged_iso="${media_dir}/${iso_name}"
    staged_tmp="${staged_iso}.tmp.$$"
    iso_bytes="$(stat -c '%s' "${source_iso}")"
    free_bytes="$(df --output=avail -B1 "${media_dir}" | tail -n 1 | tr -d ' ')"
    if [[ ! "${free_bytes}" =~ ^[0-9]+$ || "${free_bytes}" -lt $((iso_bytes + 268435456)) ]]; then
        log_error "保留介质空间不足，无法安全暂存 OTA ISO。"
        return 1
    fi
    rm -f -- "${staged_tmp}"
    if ! cp --reflink=auto --sparse=always -- "${source_iso}" "${staged_tmp}"; then
        rm -f -- "${staged_tmp}"
        log_error "复制 OTA ISO 到保留介质失败。"
        return 1
    fi
    chmod 0600 "${staged_tmp}"
    if [[ "$(sha256sum -- "${staged_tmp}" | awk '{print $1}')" != "${checksum,,}" ]]; then
        rm -f -- "${staged_tmp}"
        log_error "保留介质上的 OTA ISO 校验失败。"
        return 1
    fi
    mv -f -- "${staged_tmp}" "${staged_iso}"
    staged_uuid="$(findmnt -nro UUID -T "${staged_iso}" 2>/dev/null || true)"
    if [[ -z "${staged_uuid}" || "${staged_uuid}" != "${backup_uuid}" ]]; then
        rm -f -- "${staged_iso}"
        log_error "OTA ISO 与备份 manifest 不在同一验证文件系统。"
        return 1
    fi

    update_state_fields "${sfile}" \
        '. + {iso_path: $iso, backup_uuid: $uuid, backup_manifest: $manifest,
              backup_manifest_relative: $relative,
              home_preservation: {strategy: $strategy, prepared: true}}' \
        --arg iso "${staged_iso}" \
        --arg uuid "${backup_uuid}" \
        --arg manifest "${backup_manifest}" \
        --arg relative "${backup_manifest_relative}" \
        --arg strategy "${strategy}"

    # install_update 会再次检查 manifest 与保留字段，门禁通过后才写入 GRUB。
    install_update
}

schedule_update_restart() {
    log_info "更新已完成，正在请求系统自动重启。"
    sync
    if command -v systemctl >/dev/null 2>&1; then
        systemctl reboot --no-wall --message="Ming OS 更新已完成，正在自动重启。" && return 0
    fi
    reboot 2>/dev/null
}

apply_update() {
    # The UI calls one privileged action after a successful check.  When it
    # supplies a manifest path+fingerprint, root rechecks the server and then
    # applies that exact displayed manifest (or refuses if it has changed).
    init_config
    local manifest manifest_sha256 update_type available ready target_version target_build_id already_checked=false restart_after_stage=false
    local selected_manifest="" selected_sha256="" selected_root_digest="" reuse_user_download=false reuse_uid=0
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --checked)
                already_checked=true
                shift
                ;;
            --restart-after-stage)
                restart_after_stage=true
                shift
                ;;
            --reuse-user-download)
                [[ "${reuse_user_download}" == false ]] || return 1
                reuse_user_download=true
                shift
                ;;
            --manifest)
                [[ $# -ge 2 && -z "${selected_manifest}" ]] || {
                    log_error "--manifest 参数无效。"
                    return 1
                }
                selected_manifest="$2"
                shift 2
                ;;
            --sha256)
                [[ $# -ge 2 && -z "${selected_sha256}" ]] || {
                    log_error "--sha256 参数无效。"
                    return 1
                }
                selected_sha256="$2"
                shift 2
                ;;
            *)
                log_error "未知 apply 参数：$1"
                return 1
                ;;
        esac
    done
    if [[ -n "${selected_manifest}" || -n "${selected_sha256}" ]] && \
       [[ -z "${selected_manifest}" || -z "${selected_sha256}" ]]; then
        log_error "必须同时提供更新清单和 SHA256 指纹。"
        return 1
    fi
    if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
        log_error "应用更新需要管理员权限。请使用：pkexec ming-update apply"
        return 1
    fi
    if [[ "${reuse_user_download}" == true ]]; then
        # pkexec identifies the authorized ordinary caller. Require the
        # displayed manifest pin and never turn this into unattended staging.
        [[ "${PKEXEC_UID:-}" =~ ^[1-9][0-9]{0,9}$ && -n "${selected_manifest}" &&
           -n "${selected_sha256}" && "${already_checked}" == false && "${restart_after_stage}" == false ]] || {
            log_error "已下载镜像必须由当前用户明确确认安装。"
            return 1
        }
        reuse_uid="${PKEXEC_UID}"
    fi
    if [[ "${already_checked}" != "true" ]]; then
        log_info "重新确认更新信息，避免使用过期缓存。"
        if ! check_update; then
            log_error "无法重新确认更新信息，已取消执行。"
            return 1
        fi
    fi
    if [[ -n "${selected_manifest}" ]]; then
        if ! selected_root_digest="$(stage_selected_manifest "${selected_manifest}" "${selected_sha256}")"; then
            return 1
        fi
    fi

    # Root applies only its freshly confirmed cache.  Do not fall back to an
    # arbitrary user's cache when no explicit Settings selection was supplied.
    manifest="${CACHE_DIR}/update_info.json"
    if [[ ! -f "${manifest}" || -L "${manifest}" ]]; then
        log_error "没有已确认的更新。请先运行：ming-update check"
        return 1
    fi
    if [[ "${already_checked}" == "true" ]]; then
        if ! checked_manifest_is_current "${manifest}"; then
            log_error "检查后的 OTA 清单已变化或缺少绑定指纹，拒绝继续更新。"
            return 1
        fi
    fi
    if ! validate_ota_manifest_schema "${manifest}" || ! verify_signed_ota_manifest "${manifest}"; then
        log_error "待应用的 OTA 清单结构或签名无效，拒绝继续更新。"
        return 1
    fi
    manifest_sha256="$(sha256sum -- "${manifest}" | awk '{print $1}')"
    [[ "${manifest_sha256}" =~ ^[A-Fa-f0-9]{64}$ ]] || {
        log_error "无法绑定已确认更新清单的 SHA256 指纹。"
        return 1
    }
    if [[ -n "${selected_root_digest}" && "${selected_root_digest}" != "${manifest_sha256}" ]]; then
        log_error "更新清单已变化，请重新检查更新。"
        return 1
    fi
    available="$(ota_manifest_has_update "${manifest}" 2>/dev/null || true)"
    ready="$(ota_manifest_ready "${manifest}" 2>/dev/null || true)"
    update_type="$(jq -r '.update_type // "major"' "${manifest}" 2>/dev/null || true)"
    target_version="$(jq -r '.version // .latest_version // "unknown"' "${manifest}" 2>/dev/null || true)"
    target_build_id="$(jq -r '.build_id // ""' "${manifest}" 2>/dev/null || true)"
    if [[ "${available}" != "true" || "${ready}" != "true" ]]; then
        log_error "更新尚未准备完成，请稍后再次检查。"
        return 1
    fi
    validate_update_route "$(current_version)" "${target_version}" "$(current_build_id)" "${target_build_id}" || return 1

    [[ "${reuse_user_download}" != true || "${update_type}" == major ]] || return 1
    case "${update_type}" in
        patch|minor)
            if apply_manifest_apt_update "${manifest}" "${manifest_sha256}"; then
                clear_applied_update_cache "${selected_manifest}"
                if [[ "${restart_after_stage}" == "true" ]] && ! schedule_update_restart; then
                    log_error "更新已完成，但自动重启未成功。请手动重启系统。"
                    return 2
                fi
                return 0
            fi
            return 1
            ;;
        major)
            major_ota_allowed || return 1
            if download_update "${manifest_sha256}" 0 "${reuse_uid}" && major_install_with_home_backup; then
                clear_applied_update_cache "${selected_manifest}"
                if [[ "${restart_after_stage}" == "true" ]] && ! schedule_update_restart; then
                    log_error "更新已准备完成，但自动重启未成功。请手动重启系统。"
                    return 2
                fi
                return 0
            fi
            return 1
            ;;
        *)
            log_error "更新类型无效：${update_type}"
            return 1
            ;;
    esac
}

# 用途：夜间挂机维护，或“更新并重启”按钮背后的实现。
auto_shutdown_update() {
    log_step "Ming OS 自动更新并重启"
    local notify_title="Ming OS 自动更新"

    _notify() {
        local msg="$1"
        log_info "${msg}"
        notify-send -i system-software-update "${notify_title}" "${msg}" 2>/dev/null || true
    }

    _notify "开始检查更新…"
    if ! MING_UPDATE_BACKGROUND_CHECK=1 check_update; then
        _notify "检查更新失败，已取消自动重启。"
        printf 'MING_UPDATE_RESULT=failed\n'
        return 1
    fi

    local manifest; manifest="$(find_cached_manifest 2>/dev/null || true)"
    if [[ -z "${manifest}" || ! -f "${manifest}" ]]; then
        _notify "当前已是最新版本，无需更新。不执行重启。"
        printf 'MING_UPDATE_RESULT=no_update\n'
        return 0
    fi

    local has_update
    has_update=$(ota_manifest_has_update "${manifest}" 2>/dev/null)
    if [[ "${has_update}" != "true" ]]; then
        _notify "当前已是最新版本，无需更新。不执行重启。"
        printf 'MING_UPDATE_RESULT=no_update\n'
        return 0
    fi

    local new_version
    new_version=$(jq -r '.version // "unknown"' "${manifest}" 2>/dev/null)
    _notify "发现新版本 ${new_version}，开始自动更新…"
    if ! apply_update --checked --restart-after-stage; then
        _notify "更新未能完成，已取消自动重启。"
        printf 'MING_UPDATE_RESULT=failed\n'
        return 1
    fi

    _notify "更新已准备完成，系统正在自动重启。"
    printf 'MING_UPDATE_RESULT=staged\n'
}

auto_restart_update() {
    auto_shutdown_update "$@"
}

case "${1:-help}" in
    check) check_update ;;
    apply)
        shift
        apply_update "$@"
        ;;
    patch) patch_update ;;
    download) shift; download_command "$@" ;;
    install) major_install_with_home_backup ;;
    auto-restart) auto_restart_update ;;
    # Backward-compatible command name.  Major OTA must reboot to continue.
    auto-shutdown) auto_restart_update ;;
    status) show_status "${2:-}" ;;
    offline-scan)
        shift
        [[ "${1:-}" == --json ]] && shift
        offline_bundle_scan "${1:-}"
        ;;
    offline-stage)
        shift
        [[ "${1:-}" == --json ]] && shift
        offline_bundle_path="${1:-}"
        shift || true
        [[ "${1:-}" == --sha256 ]] && shift
        offline_bundle_digest="${1:-}"
        offline_bundle_stage "${offline_bundle_path}" "${offline_bundle_digest}"
        ;;
    offline-status) offline_bundle_status ;;
    doctor) ota_doctor ;;
    config) configure_update ;;
    help|--help|-h) show_help ;;
    *) log_error "Unknown command: $1"; show_help; exit 1 ;;
esac
OTACLI

    chmod +x /usr/local/bin/ming-update
    bash -n /usr/local/bin/ming-update
}

deploy_systemd_services() {
    echo "Creating ming-update systemd services and timers..."

    # 每周一凌晨3点定期检查（原有）
    cat > /etc/systemd/system/ming-update-check.service << 'SYSTEMDSERVICE'
[Unit]
Description=Ming OS OTA Update Check
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Environment=MING_UPDATE_BACKGROUND_CHECK=1
ExecStart=/usr/local/bin/ming-ota-run check
TimeoutStartSec=180s
StandardOutput=journal
StandardError=journal
SYSTEMDSERVICE

    cat > /etc/systemd/system/ming-update-check.timer << 'SYSTEMDTIMER'
[Unit]
Description=Ming OS OTA Update Check Timer

[Timer]
OnCalendar=Mon *-*-* 03:00:00
RandomizedDelaySec=30m
Persistent=true

[Install]
WantedBy=timers.target
SYSTEMDTIMER

    # 开机联网后自动检查（新增）：静默检查，有更新则桌面通知
    cat > /etc/systemd/system/ming-update-boot-check.service << 'BOOTCHECK'
[Unit]
Description=Ming OS Boot-time Update Check
After=network-online.target graphical.target
Wants=network-online.target
ConditionPathExists=/usr/local/bin/ming-update

[Service]
Type=oneshot
ExecStart=/usr/local/bin/ming-boot-update-check
TimeoutStartSec=180s
StandardOutput=journal
StandardError=journal
# 检查失败不影响登录体验
SuccessExitStatus=0 1

BOOTCHECK

    cat > /etc/systemd/system/ming-update-boot-check.timer << 'BOOTCHECKTIMER'
[Unit]
Description=Ming OS delayed boot-time update check

[Timer]
OnBootSec=2min
Unit=ming-update-boot-check.service

[Install]
WantedBy=timers.target
BOOTCHECKTIMER

    cat > /usr/local/sbin/ming-ota-ab-health << 'ABHEALTH'
#!/usr/bin/env bash
set -euo pipefail

readonly HEALTH_READY_TIMEOUT_SECONDS=90

layout=/etc/ming-update/slots.json
transaction=/home/.ming-ota/ab-transaction.json
[[ -f "${layout}" && -f "${transaction}" ]] || exit 0

canonical_grub_entry() {
    case "${1:-}" in
        A|B) printf 'Ming OS 高级启动>Ming OS slot %s\n' "$1" ;;
        *) return 1 ;;
    esac
}

transaction_status="$(jq -r '.status // ""' "${transaction}" 2>/dev/null)" || exit 1
case "${transaction_status}" in pending|rollback_required) ;; *) exit 0 ;; esac
previous="$(jq -r '.previous_slot // ""' "${transaction}" 2>/dev/null)" || exit 1
previous_entry="$(jq -r '.previous_entry // ""' "${transaction}" 2>/dev/null)" || exit 1
expected_previous_entry="$(canonical_grub_entry "${previous}")" || exit 1
case "${previous_entry}" in
    "${expected_previous_entry}"|"Ming OS slot ${previous}") previous_entry="${expected_previous_entry}" ;;
    *) exit 1 ;;
esac

restore_previous_grub_entries() {
    local grub_env
    command -v grub-set-default >/dev/null 2>&1 || {
        printf 'ming-ota-ab-health: grub-set-default is unavailable\n' >&2
        return 1
    }
    command -v grub-reboot >/dev/null 2>&1 || {
        printf 'ming-ota-ab-health: grub-reboot is unavailable\n' >&2
        return 1
    }
    command -v grub-editenv >/dev/null 2>&1 || {
        printf 'ming-ota-ab-health: grub-editenv is unavailable\n' >&2
        return 1
    }
    grub-set-default "${previous_entry}" || {
        printf 'ming-ota-ab-health: failed to restore saved GRUB entry\n' >&2
        return 1
    }
    grub_env="$(grub-editenv list 2>/dev/null)" || {
        printf 'ming-ota-ab-health: failed to read GRUB environment\n' >&2
        return 1
    }
    grep -Fqx "saved_entry=${previous_entry}" <<<"${grub_env}" || {
        printf 'ming-ota-ab-health: saved GRUB entry readback mismatch\n' >&2
        return 1
    }
    grub-reboot "${previous_entry}" || {
        printf 'ming-ota-ab-health: failed to restore one-shot GRUB entry\n' >&2
        return 1
    }
    grub_env="$(grub-editenv list 2>/dev/null)" || {
        printf 'ming-ota-ab-health: failed to read GRUB environment after grub-reboot\n' >&2
        return 1
    }
    grep -Fqx "next_entry=${previous_entry}" <<<"${grub_env}" || {
        printf 'ming-ota-ab-health: next GRUB entry readback mismatch\n' >&2
        return 1
    }
}

save_target_grub_entry() {
    local grub_env
    command -v grub-set-default >/dev/null 2>&1 || return 1
    command -v grub-editenv >/dev/null 2>&1 || return 1
    grub-set-default "${target_entry}" || return 1
    grub_env="$(grub-editenv list 2>/dev/null)" || return 1
    grep -Fqx "saved_entry=${target_entry}" <<<"${grub_env}"
}

rollback_ab_boot() {
    local reason="${1:-A/B health check failed}"
    if ! ming-ota-ab --layout "${layout}" --transaction "${transaction}" \
        force-rollback --reason "${reason}" >/dev/null; then
        printf 'ming-ota-ab-health: failed to persist rollback state\n' >&2
        return 1
    fi
    if ! restore_previous_grub_entries; then
        printf 'ming-ota-ab-health: GRUB rollback was not confirmed; refusing reboot\n' >&2
        return 1
    fi
    if [[ -x /usr/bin/ming-session ]] && pgrep -x ming-session >/dev/null; then
        # Both GRUB entries are already verified. Avoid an involuntary reset
        # of a logged-in desktop, including during a temporarily failed check.
        install -m 0644 /dev/null /run/ming-rollback-required
        sync
        return 1
    fi
    sync
    if ! systemctl reboot --no-wall --message="${reason}; returning to the previous Ming OS slot."; then
        printf 'ming-ota-ab-health: reboot request failed\n' >&2
        return 1
    fi
    return 1
}

status="$(ming-ota-ab --layout "${layout}" --transaction "${transaction}" status)" \
    || { rollback_ab_boot "A/B slot identity check failed"; exit 1; }
current="$(jq -r '.active_slot' <<<"${status}")" \
    || { rollback_ab_boot "cannot read active A/B slot"; exit 1; }
target="$(jq -r '.target_slot // ""' "${transaction}")" \
    || { rollback_ab_boot "cannot read target A/B slot"; exit 1; }
target_entry="$(jq -r '.target_entry // ""' "${transaction}")" \
    || { rollback_ab_boot "cannot read target GRUB entry"; exit 1; }
expected_target_entry="$(canonical_grub_entry "${target}")" \
    || { rollback_ab_boot "target A/B slot identity is invalid"; exit 1; }
case "${target_entry}" in
    "${expected_target_entry}"|"Ming OS slot ${target}") target_entry="${expected_target_entry}" ;;
    *) rollback_ab_boot "target A/B slot identity is invalid"; exit 1 ;;
esac

target_build_id="$(jq -r '.build_id // empty' "${transaction}" 2>/dev/null || true)"
current_build_id="$(jq -r '.build_id // empty' /etc/ming-os-build.json 2>/dev/null || true)"
if [[ "${current}" == "${target}" ]]; then
    if [[ -x /usr/local/sbin/ming-slot-users ]] &&
       { [[ ! -f /etc/ming-update/account-migration.json ]] ||
         systemctl is-failed --quiet ming-slot-users.service; }; then
        cause="无法确认本地用户迁移，返回原系统"
        if [[ -f /run/ming-slot-compat-reason && ! -L /run/ming-slot-compat-reason ]]; then
            case "$(head -c 12 /run/ming-slot-compat-reason)" in
                login) cause+="。请先在原系统配置本机密码并关闭自动登录。" ;;
                group) cause+="。旧账户或文件访问权限无法无损迁移。" ;;
                state) cause+="。应用资料格式、版本或读写状态无法安全兼容。" ;;
            esac
        fi
        rollback_ab_boot "$cause"
        exit 1
    fi
    if [[ -z "${target_build_id}" || -z "${current_build_id}" ||
          "${current_build_id}" != "${target_build_id}" ]]; then
        rollback_ab_boot "当前系统 build_id 与 OTA 事务不匹配"
        exit 1
    fi
fi

if [[ "${current}" == "${previous}" ]]; then
    ming-ota-ab --layout "${layout}" --transaction "${transaction}" \
        observe-boot --health healthy >/dev/null || {
            rollback_ab_boot "rollback confirmation failed"
            exit 1
        }
    exit 0
fi
if [[ "${current}" != "${target}" ]]; then
    rollback_ab_boot "booted slot is outside the pending A/B transaction"
    exit 1
fi
if [[ "${transaction_status}" == rollback_required ]]; then
    rollback_ab_boot "Ming OS A/B rollback is still pending"
    exit 1
fi

# A oneshot health check can itself hold the global system state at
# "starting". Check the actual targets instead. Offline is fine, a missing
# network daemon is not. Every predicate is rechecked before committing.
desktop_services_ready() {
    local state="$1" unit
    case "$state" in
        running|degraded) ;;
        starting) [[ -x /usr/bin/ming-session ]] || return 1 ;;
        *) return 1 ;;
    esac
    systemctl is-active --quiet display-manager.service || return 1
    if [[ -x /usr/bin/ming-session ]]; then
        [[ -x /usr/bin/ming-shell && -x /usr/bin/ming-wm && -x /usr/local/bin/ming-files ]] || return 1
        for unit in local-fs.target multi-user.target graphical.target NetworkManager.service; do
            systemctl is-active --quiet "$unit" || return 1
        done
    fi
    return 0
}

desktop_login_ready() {
    local uid
    while read -r uid; do
        [[ $uid =~ ^[0-9]+$ && $uid -ge 1000 && $uid -lt 60000 ]] || continue
        if pgrep -u "$uid" -x ming-session >/dev/null && pgrep -u "$uid" -x ming-wm >/dev/null &&
           pgrep -u "$uid" -f '^((/usr/bin/)?python3[^ ]* )?(/usr/bin/)?ming-shell( |$)' >/dev/null; then
            return 0
        fi
    done < <(loginctl list-users --no-legend --no-pager | awk '{print $1}')
    return 1
}

healthy=false
if [[ "$(cat /etc/ming-version 2>/dev/null || true)" == "$(jq -r '.version' "${transaction}")" ]] \
   && [[ "$(findmnt -nro UUID -T /home 2>/dev/null || true)" == "$(jq -r '.home.uuid' "${layout}")" ]]; then
    health_deadline=$(( SECONDS + HEALTH_READY_TIMEOUT_SECONDS ))
    while (( SECONDS < health_deadline )); do
        system_state="$(systemctl is-system-running 2>/dev/null || true)"
        if desktop_services_ready "$system_state"; then
            healthy=true
            break
        fi
        sleep 2
    done
fi

# The greeter alone is not a successful login. Leave the previous default
# intact and retry on the timer if the user has not reached the desktop yet.
if [[ "${healthy}" == true && -x /usr/bin/ming-session ]]; then
    desktop_login_ready || exit 0
    sleep 4
    desktop_services_ready "$(systemctl is-system-running 2>/dev/null || true)" || exit 0
    desktop_login_ready || exit 0
fi
if [[ "${healthy}" == true ]] && save_target_grub_entry; then
    if ! ming-ota-ab --layout "${layout}" --transaction "${transaction}" \
        observe-boot --health healthy --build-id "${current_build_id}" >/dev/null; then
        rollback_ab_boot "A/B health confirmation state write failed"
        exit 1
    fi
    exit 0
fi

rollback_ab_boot "Ming OS A/B health check failed"
exit 1
ABHEALTH
    chmod 0755 /usr/local/sbin/ming-ota-ab-health
    bash -n /usr/local/sbin/ming-ota-ab-health

    cat > /etc/systemd/system/ming-ota-ab-health.service << 'ABHEALTHSERVICE'
[Unit]
Description=Ming OS A/B OTA boot health confirmation
After=multi-user.target graphical.target display-manager.service
Wants=display-manager.service
ConditionPathExists=/etc/ming-update/slots.json
ConditionPathExists=/home/.ming-ota/ab-transaction.json

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/ming-ota-ab-health
TimeoutStartSec=120

[Install]
WantedBy=graphical.target
ABHEALTHSERVICE

    # A public, root-owned presentation witness for the ordinary Settings user.
    # The private slots.json and privileged apply validation stay unchanged.
    cat > /etc/systemd/system/ming-ota-ab-public-status.service << 'ABPUBLICSTATUS'
[Unit]
Description=Publish read-only Ming OS A/B status for Settings
After=local-fs.target
Before=display-manager.service lightdm.service
RequiresMountsFor=/boot /home
ConditionPathExists=/etc/ming-update/slots.json

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/ming-ota-ab publish-status
RuntimeDirectory=ming-ota-ab
RuntimeDirectoryMode=0755
RemainAfterExit=yes
TimeoutStartSec=30
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
ABPUBLICSTATUS

    # 自动检查通知脚本（用户级，有更新弹 zenity/notify-send）
    cat > /usr/local/bin/ming-boot-update-check << 'BOOTCHECKSCRIPT'
#!/usr/bin/env bash
# Ming OS 开机自动检查更新（静默，有更新才弹通知）
set -uo pipefail

LOG="/tmp/ming-boot-check.log"
exec >> "${LOG}" 2>&1

echo "[$(date '+%F %T')] Boot update check started"

# 网络不通就退出，不阻塞；这个标记只由自动检查写入，供电源菜单判定。
MING_UPDATE_BACKGROUND_CHECK=1 /usr/local/bin/ming-ota-run check >/tmp/ming-update-check.log 2>&1
rc=$?
echo "[$(date '+%F %T')] ming-update check rc=${rc}"

# 没有 manifest 说明没有更新，静默退出。ming-update 的 root cache
# 固定放在 /var/cache/ming-update，不要拼接一个并不存在的 root 子目录。
manifest="/var/cache/ming-update/update_info.json"
[ -f "${manifest}" ] || exit 0

has_update=$(jq -r '.has_update // false' "${manifest}" 2>/dev/null)
[ "${has_update}" = "true" ] || exit 0

new_version=$(jq -r '.version // "新版本"' "${manifest}" 2>/dev/null)

# 找到当前登录用户的 DISPLAY
for user_home in /home/*; do
    uname=$(basename "${user_home}")
    display=$(cat /proc/*/environ 2>/dev/null | tr '\0' '\n' | grep "^DISPLAY=" | head -1 | cut -d= -f2)
    if [ -n "${display}" ]; then
        export DISPLAY="${display}"
        export DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$(id -u "${uname}" 2>/dev/null)/bus"
        break
    fi
done

# 桌面通知
notify-send \
    -i system-software-update \
    -a "Ming OS 更新" \
    "发现新版本 ${new_version}" \
    "打开「铭设置」→「系统更新」可一键更新；电源菜单也会提供“更新并关机”。" \
    2>/dev/null || true

echo "[$(date '+%F %T')] Notification sent for version ${new_version}"
BOOTCHECKSCRIPT
    chmod +x /usr/local/bin/ming-boot-update-check

    systemctl daemon-reload 2>/dev/null || true
    systemctl enable ming-update-check.timer 2>/dev/null || true
    systemctl disable ming-update-boot-check.service 2>/dev/null || true
    systemctl enable ming-update-boot-check.timer 2>/dev/null || true
    systemctl enable ming-ota-ab-health.service 2>/dev/null || true
    systemctl enable ming-ota-ab-public-status.service 2>/dev/null || true
    systemctl start ming-update-check.timer 2>/dev/null || true
}

deploy_gui_tool() {
    echo "Deploying ming-update compatibility redirect..."

    cat > /usr/local/bin/ming-update-gui << 'OTAGUIREDIRECT'
#!/usr/bin/env bash
# Compatibility command: the only update UI lives in Ming Settings.
exec /usr/local/bin/ming-control-center --page update "$@"
OTAGUIREDIRECT
    chmod +x /usr/local/bin/ming-update-gui
    bash -n /usr/local/bin/ming-update-gui

    # Remove standalone launchers left by older rootfs builds and users.
    rm -f /usr/share/applications/ming-update.desktop
    rm -f "/home/${MING_USER}/Desktop/ming-update.desktop"
    rm -f /home/*/Desktop/ming-update.desktop
    rm -f /home/*/.config/plank/dock1/launchers/ming-update.dockitem
    rm -f /etc/skel/Desktop/ming-update.desktop
    rm -f /etc/skel/.config/plank/dock1/launchers/ming-update.dockitem
    rm -f /usr/share/applications/ming-dock-ming-update.desktop
}


create_version_file() {
    echo "Creating Ming OS version files..."

    echo "${MING_OS_VERSION}" > /etc/ming-version
    chmod 644 /etc/ming-version

    cat > /etc/ming-release << RELEASEFILE
NAME="Ming OS"
VERSION="${MING_OS_VERSION} Home Edition"
ID=ming-os
ID_LIKE=debian
PRETTY_NAME="Ming OS ${MING_OS_VERSION} Home Edition"
VERSION_ID="${MING_OS_VERSION}"
HOME_URL="https://scallion.uno"
SUPPORT_URL="https://scallion.uno/support"
BUG_REPORT_URL="https://scallion.uno/bugs"
VERSION_CODENAME=ming
DEBIAN_CODENAME=trixie
OTA_ENABLED=true
OTA_VERSION=1.3.0
RELEASEFILE
    chmod 644 /etc/ming-release
}

main() {
    echo "=====> [06_ota_update] Deploying OTA update system <====="
    install_ota_dependencies
    deploy_ota_release_trust
    deploy_ota_backup_engine
    deploy_ota_ab_engine
    deploy_ota_bundle_engine || return 1
    deploy_ota_cli
    deploy_systemd_services
    deploy_gui_tool
    create_version_file
    echo "=====> [06_ota_update] OTA update system deployed <====="
}

main
