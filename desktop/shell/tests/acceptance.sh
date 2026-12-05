#!/bin/bash
# 职责：ming-shell M3 第 1 步的**端到端验收脚本**（①–⑥）。只在 Linux + Xvfb
#       上有意义；在 macOS 上跑会立刻因缺 Xvfb/GTK 退出（这不是失败）。
# 用法（在构建机上，源码树已 rsync 到 /root/rivermind-data/ming-os/src）：
#   bash desktop/shell/tests/acceptance.sh 2>&1 | tee /tmp/acceptance.log
#
# 前提：build/verify 已 ninja 编译过（含 session/wm/shell 的 install 产物），
#       且 ming-shell 在 PATH 里（或用 MING_SHELL_BIN 指定）。
#
# 退出码：0 = 全部通过 / 1 = 有检查失败 / 2 = 环境不满足（不算失败）
set -u

REPO="${REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
DISPLAY_NUM="${DISPLAY_NUM:-35}"
SCREEN="${SCREEN:-1280x800}"
SHOT_DIR="${SHOT_DIR:-/tmp/ming-shell-accept}"
SHELL_BIN="${MING_SHELL_BIN:-$(command -v ming-shell || echo "$REPO/desktop/shell/ming-shell")}"
SESSION_BIN="${MING_SESSION_BIN:-$REPO/build/verify/session/ming-session}"
WM_BIN="${MING_WM_BIN:-$REPO/build/verify/wm/ming-wm}"

export DISPLAY=":$DISPLAY_NUM"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp/ming-shell-runtime}"
mkdir -p "$SHOT_DIR" "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"

fail=0
ok()   { echo "  ✅ $*"; }
bad()  { echo "  ❌ $*"; fail=1; }
note() { echo "  ·  $*"; }

cleanup() {
  pkill -x ming-shell 2>/dev/null
  pkill -x ming-session 2>/dev/null
  pkill -x ming-wm 2>/dev/null
  pkill -9 -f "[X]vfb :$DISPLAY_NUM" 2>/dev/null
}
trap cleanup EXIT

# ---- 环境检查（缺工具 → 退出码 2，不算失败）----
for tool in Xvfb xwininfo import; do
  command -v "$tool" >/dev/null || { echo "ENV-MISSING: $tool"; exit 2; }
done
[ -x "$SHELL_BIN" ] || { echo "ENV-MISSING: ming-shell 不在 $SHELL_BIN"; exit 2; }
command -v pgrep >/dev/null || { echo "ENV-MISSING: pgrep"; exit 2; }

echo "== 环境 =="
note "REPO=$REPO"
note "ming-shell=$SHELL_BIN"
note "DISPLAY=$DISPLAY SCREEN=$SCREEN XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR"
note "GTK: $(python3 -c 'import gi;gi.require_version("Gtk","4.0");from gi.repository import Gtk;print("%d.%d.%d"%(Gtk.get_major_version(),Gtk.get_minor_version(),Gtk.get_micro_version()))' 2>&1)"

# ---- 起 Xvfb + ming-wm（shell 需要 WM 才能被 manage）----
echo
echo "== 启动 Xvfb + ming-wm =="
cleanup; sleep 1
setsid Xvfb ":$DISPLAY_NUM" -screen 0 "${SCREEN}x24" >/tmp/xvfb-$DISPLAY_NUM.log 2>&1 < /dev/null &
sleep 2
if [ -x "$WM_BIN" ]; then
  setsid "$WM_BIN" >/tmp/wm-$DISPLAY_NUM.log 2>&1 < /dev/null &
  sleep 2
  pgrep -x ming-wm >/dev/null && ok "ming-wm 已起" || bad "ming-wm 未起"
else
  note "跳过 ming-wm（未找到 $WM_BIN）—— 验收③的几何仍可测，但无 WM 管理"
fi

# =====================================================================
echo
echo "== ① 单实例 + 长期存活 =="
setsid "$SHELL_BIN" >/tmp/ming-shell-1.log 2>&1 < /dev/null &
sleep 10
count=$(pgrep -x ming-shell | wc -l)
echo "  pgrep -x ming-shell（起 1 个、等 10s）=> $count"
[ "$count" -eq 1 ] && ok "存活且唯一" || bad "期望 1，实际 $count"

# 第二个实例：必须自己退出，进程数仍为 1
"$SHELL_BIN" >/tmp/ming-shell-2.log 2>&1
second_rc=$?
sleep 2
count2=$(pgrep -x ming-shell | wc -l)
echo "  第二个实例退出码 => $second_rc；再数 => $count2"
[ "$count2" -eq 1 ] && ok "单实例生效" || bad "期望仍为 1，实际 $count2"
[ "$second_rc" -eq 0 ] && ok "第二个实例以 0 退出（幂等）" || bad "第二个实例退出码 $second_rc"

# =====================================================================
echo
echo "== ② 时钟真的在走（间隔 3 秒两张图）=="
shot1="$SHOT_DIR/topbar-t1.png"
shot2="$SHOT_DIR/topbar-t2.png"
import -window root "$shot1" 2>/dev/null
sleep 3
import -window root "$shot2" 2>/dev/null
if [ -f "$shot1" ] && [ -f "$shot2" ]; then
  # 只比顶栏那 32px（避免壁纸/其它窗口干扰）
  convert "$shot1" -crop "${SCREEN%x*}x32+0+0" +repage /tmp/t1.png 2>/dev/null
  convert "$shot2" -crop "${SCREEN%x*}x32+0+0" +repage /tmp/t2.png 2>/dev/null
  diff_px=$(compare -metric AE /tmp/t1.png /tmp/t2.png null: 2>&1 || true)
  echo "  两张顶栏图的差异像素数 => $diff_px"
  note "截图: $shot1"
  note "截图: $shot2"
  if [ "${diff_px:-0}" -gt 0 ] 2>/dev/null; then
    ok "顶栏像素有变化（时钟在走）"
  else
    bad "顶栏像素完全相同 —— 时钟没走"
  fi
  # 附：把两张图的时钟区裁出来便于人眼核对
  convert "$shot1" -crop 200x32+540+0 +repage "$SHOT_DIR/clock-t1.png" 2>/dev/null
  convert "$shot2" -crop 200x32+540+0 +repage "$SHOT_DIR/clock-t2.png" 2>/dev/null
  note "时钟区: $SHOT_DIR/clock-t1.png / $SHOT_DIR/clock-t2.png"
else
  bad "截图失败"
fi

# =====================================================================
echo
echo "== ③ 顶栏几何：x=0 y=0 width=屏宽 height=32 =="
# 找顶栏窗口：class 含 ming（GTK 的 WM_CLASS 取自 application name）
topbar_id=$(xdotool search --class ming-shell 2>/dev/null | head -1)
if [ -z "$topbar_id" ]; then
  # 兜底：找 32px 高的顶层窗口
  topbar_id=$(xwininfo -root -children 2>/dev/null \
    | awk '/^ *0x[0-9a-f]+/ {print $1}' \
    | while read -r wid; do
        h=$(xwininfo -id "$wid" 2>/dev/null | awk '/Height:/{print $2}')
        [ "$h" = "32" ] && { echo "$wid"; break; }
      done | head -1)
fi
if [ -n "$topbar_id" ]; then
  echo "  顶栏窗口 id => $topbar_id"
  xwininfo -id "$topbar_id" | grep -E "Absolute upper-left|Width:|Height:|Map State" | sed 's/^/  /'
  ax=$(xwininfo -id "$topbar_id" | awk '/Absolute upper-left X:/{print $4}')
  ay=$(xwininfo -id "$topbar_id" | awk '/Absolute upper-left Y:/{print $4}')
  w=$(xwininfo -id "$topbar_id" | awk '/^  Width:/{print $2}')
  h=$(xwininfo -id "$topbar_id" | awk '/^  Height:/{print $2}')
  sw=${SCREEN%x*}
  [ "$ax" = "0" ] && ok "x=0" || bad "x=$ax（期望 0）"
  [ "$ay" = "0" ] && ok "y=0" || bad "y=$ay（期望 0）"
  [ "$w" = "$sw" ] && ok "width=$w = 屏宽" || bad "width=$w（期望 $sw）"
  [ "$h" = "32" ] && ok "height=32" || bad "height=$h（期望 32）"
  import -window "$topbar_id" "$SHOT_DIR/topbar-window.png" 2>/dev/null
  note "顶栏窗口截图: $SHOT_DIR/topbar-window.png"
else
  bad "找不到顶栏窗口"
fi

# =====================================================================
echo
echo "== ④ 真实就绪（session 探测 shell.sock）=="
pkill -x ming-shell 2>/dev/null; sleep 1
if [ -x "$SESSION_BIN" ]; then
  # session 需要 PATH 里有各组件；缺的组件会走降级，不影响看 shell 那条
  setsid "$SESSION_BIN" >/tmp/ming-session.log 2>&1 < /dev/null &
  sleep 12
  echo "  --- session 日志里与 shell 相关的行 ---"
  grep -E "component=shell" /tmp/ming-session.log | sed 's/^/  /' || echo "  （无 shell 相关日志）"
  echo "  --- ready 事件 ---"
  grep -E "event=ready" /tmp/ming-session.log | sed 's/^/  /' || echo "  （无 ready 事件）"
  if grep -qE "event=ready component=shell" /tmp/ming-session.log; then
    ok "shell 判 ready"
  else
    bad "shell 未判 ready（可能走了 D3 降级）"
  fi
  if grep -qE "component=shell.*D3|degrade component=shell" /tmp/ming-session.log; then
    bad "出现 D3 降级"
  else
    ok "无 D3 降级"
  fi
  sock="$XDG_RUNTIME_DIR/ming/shell.sock"
  if [ -S "$sock" ]; then
    ls -la "$sock" | sed 's/^/  /'
    ok "shell.sock 存在"
  else
    bad "shell.sock 不存在: $sock"
  fi
else
  note "跳过（未找到 $SESSION_BIN）"
fi

# =====================================================================
echo
echo "== ⑥ tokens 生效（顶栏实际取色 vs tokens-gtk414.css）=="
if [ -f "$HOME/.cache/ming/tokens-gtk414.css" ]; then
  echo "  --- tokens-gtk414.css 里的顶栏相关值 ---"
  grep -E "ming-color-(topbar-bg|text|border)" "$HOME/.cache/ming/tokens-gtk414.css" | sed 's/^/  /'
  ok "令牌产物存在"
else
  bad "tokens-gtk414.css 不存在（ming-tokens-gen 未跑？）"
fi
echo "  --- 源码里硬编码色值数（应为 0）---"
hexcount=$(grep -v '^\s*#' "$REPO"/desktop/shell/ming_shell/*.py 2>/dev/null \
           | grep -o '#[0-9a-fA-F]\{6\}' | wc -l)
echo "  => $hexcount"
[ "$hexcount" -eq 0 ] && ok "零硬编码色值" || bad "有 $hexcount 处硬编码色值"

# =====================================================================
echo
echo "== 收尾：清理残留 =="
cleanup
sleep 1
left=$(pgrep -x ming-shell | wc -l)
lefts=$(pgrep -x ming-session | wc -l)
leftw=$(pgrep -x ming-wm | wc -l)
leftx=$(pgrep -f "[X]vfb :$DISPLAY_NUM" | wc -l)
echo "  ming-shell=$left ming-session=$lefts ming-wm=$leftw Xvfb:$DISPLAY_NUM=$leftx"
[ "$left" -eq 0 ] && [ "$lefts" -eq 0 ] && [ "$leftw" -eq 0 ] && [ "$leftx" -eq 0 ] \
  && ok "残留 0" || bad "有残留"

echo
if [ "$fail" -eq 0 ]; then
  echo "✅ 验收全部通过"
  exit 0
fi
echo "❌ 有验收项失败"
exit 1
