#!/usr/bin/env bash
set -Eeuo pipefail
out=${1:?output required}
mkdir -p "$out"
export LC_ALL=C.UTF-8 GDK_BACKEND=x11 LIBGL_ALWAYS_SOFTWARE=1
xsetroot -solid '#27a57f'
xwininfo -root -tree >"$out/root-before.txt"
for renderer in default cairo; do
  case "$renderer" in
    default) unset GSK_RENDERER;;
    *) export GSK_RENDERER="$renderer";;
  esac
  /usr/bin/python3 tools/qa/ming-launch-feedback-probe.py assets/ming-launch.py >"$out/$renderer.log" 2>&1 &
  launcher=$!
  for _ in $(seq 1 40); do
    xid=$(sed -n 's/^STARTUP_FEEDBACK_XID=\(0x[0-9a-f]*\) .*/\1/p' "$out/$renderer.log" | tail -1)
    if [[ -n "$xid" && "$xid" != 0x0 ]] && xwininfo -id "$xid" 2>/dev/null | grep -Fq IsViewable; then break; fi
    sleep .12
  done
  test -n "${xid:-}" && test "$xid" != 0x0 || { cat "$out/$renderer.log"; exit 1; }
  xwininfo -id "$xid" >"$out/$renderer-window.txt"
  xwininfo -root -tree >"$out/$renderer-root-active.txt"
  import -window root "$out/$renderer-early.png"
  sleep 1
  import -window root "$out/$renderer-steady.png"
  wait "$launcher"
  if xwininfo -id "$xid" >/dev/null 2>&1; then exit 1; fi
  xwininfo -root -tree >"$out/$renderer-root-after.txt"
  cat "$out/$renderer.log" "$out/$renderer-window.txt"
  if [[ "$renderer" == default ]]; then
    [[ "$(convert "$out/default-early.png" -crop 320x76+480+72 +repage -format %k info:)" -gt 10 ]] || exit 1
  fi
  for phase in early steady; do
    convert "$out/$renderer-$phase.png" -crop 320x76+480+72 +repage \
      -format "$renderer $phase center=%[pixel:p{160,38}] unique=%k\\n" info:
  done
done
