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
    cd "$d" || return 1
    nohup python3 -B "$tmp/bench.py" >/tmp/bench.log 2>&1 </dev/null &
    disown "$!" 2>/dev/null || true
    # Do not send a separate "exit" from the host; this is the actual shell.
    exit
}
bench_start
