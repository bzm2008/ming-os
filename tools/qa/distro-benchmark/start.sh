# Sourced only after real graphical terminal output verified preparation.
bench_start() {
    [ "$(cat /sys/class/dmi/id/product_name)" = MingCrossDistroLive ] || return 1
    tmp=/tmp/ming-bench-ready
    dev=$(readlink -f /dev/disk/by-label/BENCHDATA)
    { [ "$(lsblk -dnro SERIAL "$dev")" = BENCHDATA ] || udevadm info -q property -n "$dev" | grep -qx ID_SERIAL_SHORT=BENCHDATA; } || return 1
    [ "$(lsblk -dnbo SIZE "$dev")" = 33554432 ] || return 1
    d=$(cat "$tmp/mountpoint") || return 1
    [ -n "$d" ] && [ "$(findmnt -nro TARGET "$dev")" = "$d" ] || return 1
    cmp -s "$d/gate.txt" "$tmp/gate.txt" || return 1
    case ",$(findmnt -nro OPTIONS "$dev")," in *,rw,*) ;; *) return 1 ;; esac
    cd "$d" || return 1
    # Diagnostic fields come only from the disposable, verified guest. This
    # tiny receipt is written before settle and makes a missing result
    # distinguishable from a malformed launch or failed FAT readback.
    {
        printf 'launcher_state=prepared\n'
        printf 'desktop=%s\nsession_desktop=%s\ndesktop_session=%s\ngdm_session=%s\n' "${XDG_CURRENT_DESKTOP-}" "${XDG_SESSION_DESKTOP-}" "${DESKTOP_SESSION-}" "${GDMSESSION-}"
        printf 'session_type=%s\ndisplay=%s\nwayland_display=%s\n' "${XDG_SESSION_TYPE-}" "${DISPLAY-}" "${WAYLAND_DISPLAY-}"
        printf 'proc_cmdline='; cat /proc/cmdline
        printf 'root_fstype='; findmnt -nro FSTYPE /
        printf 'lab_options='; findmnt -nro OPTIONS "$dev"
        printf 'python='; command -v python3 || true
        printf 'setsid='; command -v setsid || true
    } >"$d/launcher-status.txt" || return 1
    if ! command -v python3 >/dev/null || ! command -v setsid >/dev/null; then
        printf 'launcher_state=required_command_missing\n' >>"$d/launcher-status.txt"
        return 1
    fi
    # A fresh session also survives terminal servers terminating the original
    # shell process group. Errors are retained only on the guarded lab disk.
    nohup setsid -f python3 -B "$tmp/bench.py" >"$d/launcher-output.txt" 2>&1 </dev/null &
    pid=$!
    printf 'launcher_state=launch_requested\nwrapper_pid=%s\n' "$pid" >>"$d/launcher-status.txt" || return 1
    sync -f "$d/launcher-status.txt" 2>/dev/null || true
    disown "$pid" 2>/dev/null || true
    # Do not send a separate "exit" from the host; this is the actual shell.
    exit
}
bench_start
