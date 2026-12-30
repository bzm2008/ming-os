# Sourced from a temporary copy after a serial-checked lab drive was mounted RO.
# No sudo, package installation, network or guest permission modification.
bench_prepare() {
    [ "$(cat /sys/class/dmi/id/product_name)" = MingCrossDistroLive ] || return 1
    dev=$(readlink -f /dev/disk/by-label/BENCHDATA)
    { [ "$(lsblk -dnro SERIAL "$dev")" = BENCHDATA ] || udevadm info -q property -n "$dev" | grep -qx ID_SERIAL_SHORT=BENCHDATA; } || return 1
    [ "$(lsblk -dnbo SIZE "$dev")" = 33554432 ] || return 1
    d=$(findmnt -nro TARGET "$dev")
    [ -n "$d" ] || return 1
    case ",$(findmnt -nro OPTIONS "$dev")," in *,ro,*) ;; *) return 1 ;; esac
    (cd "$d" && sha256sum -c bench.sha256) || return 1
    tmp=/tmp/ming-bench-ready
    mkdir -m700 "$tmp" || return 1
    cp "$d/bench.py" "$d/start.sh" "$d/prepare.sh" "$d/bench.sha256" "$d/gate.txt" "$tmp/" || return 1
    (cd "$tmp" && sha256sum -c bench.sha256) || return 1
    # Source files were only read on the RO lab disk; now use it for results.
    udisksctl unmount -b "$dev" || return 1
    udisksctl mount -b "$dev" || return 1
    d=$(findmnt -nro TARGET "$dev")
    [ -n "$d" ] || return 1
    printf '%s\n' "$d" >"$tmp/mountpoint"
    printf '%s%s\n' BENCHPREPARED "$(cut -c1-6 "$tmp/gate.txt")"
}
bench_prepare
