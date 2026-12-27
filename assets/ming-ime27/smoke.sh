#!/bin/bash
# Run on Debian 13 with Xvfb. No access to the caller's display, bus or IME files.
set -euo pipefail
[[ $# == 1 && "$1" = /* && "$1" != / && ! -L "$1" ]]
mkdir -p "$1"
export PROOF=$(cd "$1" && pwd -P)
export IME_SRC=$(cd "$(dirname "$0")" && pwd -P)
work=$(mktemp -d)
trap 'rm -r -- "$work"' EXIT
export HOME="$work/home" XDG_RUNTIME_DIR="$work/runtime" ROOT="$work/root"
mkdir -m700 "$HOME" "$XDG_RUNTIME_DIR" "$ROOT"
unset DISPLAY DBUS_SESSION_BUS_ADDRESS WAYLAND_DISPLAY XAUTHORITY XDG_SESSION_TYPE
unset FCITX_CONFIG_HOME FCITX_DATA_HOME FCITX_CONFIG_DIRS FCITX_ADDON_DIRS
export XDG_CONFIG_HOME="$HOME/.config" XDG_DATA_HOME="$HOME/.local/share"
export XDG_STATE_HOME="$HOME/.local/state" XDG_CACHE_HOME="$HOME/.cache"
export XDG_DATA_DIRS="$ROOT/usr/share:/usr/local/share:/usr/share"
export FCITX_DATA_DIRS="$ROOT/usr/share/fcitx5:/usr/share/fcitx5"
export GTK_IM_MODULE=fcitx XMODIFIERS=@im=fcitx GDK_BACKEND=x11 GSK_RENDERER=cairo
export LC_ALL=C.UTF-8 GTK_A11Y=none PYTHONDONTWRITEBYTECODE=1
python3 "$IME_SRC/install.py" "$ROOT"
cp -R "$ROOT/etc/skel/." "$HOME/"
mkdir -p "$XDG_DATA_HOME/fcitx5/themes/Ink"
cat > "$XDG_DATA_HOME/fcitx5/themes/Ink/theme.conf" <<'THEME'
[Metadata]
Name=Ink
Name[zh_CN]=墨蓝
Version=1
[InputPanel]
NormalColor=#213451
HighlightCandidateColor=#ffffff
[InputPanel/Background]
Color=#edf5ff
[InputPanel/Highlight]
Color=#224987
THEME
export PATH="$ROOT/usr/local/bin:$PATH"
cd "$HOME"
timeout 90s dbus-run-session -- xvfb-run -a -s '-screen 0 1080x800x24' bash -eu -o pipefail <<'SESSION'
fcitx5 -D -u classicui >"$PROOF/fcitx.log" 2>&1 &
ime=$!
stop_engine() {
    fcitx5-remote --check -e >/dev/null 2>&1 || kill "$ime" 2>/dev/null || true
    wait "$ime" || true
}
trap stop_engine EXIT
trap 'echo "IME test failed at line $LINENO: $BASH_COMMAND" >&2' ERR
for _ in {1..80}; do
    if fcitx5-remote --check -n >/dev/null 2>&1; then break; fi
    sleep .1
done
ming-ime --repair --json | tee "$PROOF/repair.json"
dpkg-query -W -f='${Package}\t${Version}\n' fcitx5 fcitx5-pinyin fcitx5-table libime-bin libime-data \
    fcitx5-module-chttrans gir1.2-vte-3.91 >"$PROOF/engines.tsv"
test -s /usr/share/fcitx5/addon/chttrans.conf
sha256sum /usr/share/fcitx5/inputmethod/wbx.conf /usr/share/libime/wbx.main.dict >"$PROOF/wubi.sha256"
ming-ime >"$PROOF/gui.log" 2>&1 &
prefs=$!
for _ in {1..70}; do
    id=$(xdotool search --onlyvisible --name '铭言输入法' 2>/dev/null | head -1 || true)
    [[ -z "$id" ]] || break
    kill -0 "$prefs" || { cat "$PROOF/gui.log"; exit 1; }
    sleep .1
done
[[ -n "$id" ]] || { cat "$PROOF/gui.log"; exit 1; }
xdotool windowmove "$id" 120 38 windowfocus --sync "$id"
sleep .6
scrot "$PROOF/preferences.png"
# A second process must reuse the preferences window.
ming-ime
test "$(xdotool search --onlyvisible --name '铭言输入法' | wc -l)" -eq 1
# Exercise the actual user theme selector, in-memory preview and one-step undo.
ui="$XDG_CONFIG_HOME/fcitx5/conf/classicui.conf"
cp "$ui" before-theme
xdotool mousemove --window "$id" 530 385 click 1
sleep .3
scrot "$PROOF/themes.png"
xdotool key End Return
sleep .4
scrot "$PROOF/personal.png"
cmp before-theme "$ui"
xdotool mousemove --window "$id" 451 28 click 1
sleep .4
grep -Fxq 'Theme=Ink' "$ui"
xdotool mousemove --window "$id" 36 28 click 1
sleep .4
cmp before-theme "$ui"
xdotool mousemove --window "$id" 300 78 click 1
sleep .4
scrot "$PROOF/typing.png"
xdotool mousemove --window "$id" 445 78 click 1
sleep .4
scrot "$PROOF/privacy.png"
kill "$prefs"
wait "$prefs" || [[ $? == 143 ]]
export PYTHONPATH="$ROOT/usr/local/lib/ming-os"
cat > probe.py <<'PY'
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('GdkX11', '4.0')
from gi.repository import Gtk, GLib, GdkX11
from pathlib import Path
loop = GLib.MainLoop()
w = Gtk.Window(title='IME27-Probe', default_width=650)
text = Gtk.Entry(placeholder_text='输入 wangluo')
password = Gtk.PasswordEntry()
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
w.set_child(box)
box.append(text)
box.append(password)
# Compare synthetic input in memory, never persist password contents.
text.connect('changed', lambda entry: Path('converted').touch() if entry.get_text() == '网络' else None)
text.connect('changed', lambda entry: Path('simplified').touch() if entry.get_text() == '网络网络' else None)
text.connect('changed', lambda entry: Path('wubi').touch() if entry.get_text() == '网络网络你好' else None)
text.connect('changed', lambda entry: Path('english').touch() if entry.get_text() == 'abcdefghijklmnopqrstuvwxyz' else None)
text.connect('changed', lambda entry: Path('traditional').touch() if entry.get_text() in ('網絡', '網路') else None)
text.connect('changed', lambda entry: Path('punct').touch() if entry.get_text() == '网络。' else None)
password.connect('changed', lambda entry: Path('passed').touch() if entry.get_text() == 'wangluo' else None)
def announce_probe():
    if not w.get_mapped():
        return True
    surface=w.get_surface()
    assert isinstance(surface, GdkX11.X11Surface)
    Path('probe.xid.tmp').write_text(str(surface.get_xid()))
    Path('probe.xid.tmp').replace('probe.xid')
    return False
w.present()
text.grab_focus()
GLib.timeout_add(50,announce_probe)
loop.run()
PY
python3 probe.py &
probe=$!
# Query the private GTK window itself. Traversing XQueryTree while Fcitx
# removes a transient switch notification can fail with BadWindow.
for _ in {1..100}; do
    test ! -s probe.xid || break
    kill -0 "$probe"
    sleep .1
done
wid=$(cat probe.xid)
[[ $wid =~ ^[0-9]+$ && $(xdotool getwindowname "$wid") == IME27-Probe ]]
xdotool windowmove "$wid" 134 150 windowfocus --sync "$wid"
sleep .5
fcitx5-remote -c
# There is no window manager. Trigger a fresh GTK caret rectangle after xdotool moved the window.
xdotool type x
sleep .2
xdotool key BackSpace
sleep .2
xdotool key ctrl+space
sleep .15
scrot "$PROOF/switch.png"
test "$(fcitx5-remote -n)" = pinyin
xdotool type --delay 60 wangluo
sleep .3
scrot "$PROOF/candidates.png"
xdotool key space
sleep .3
test -f converted
python3 - <<'PY'
from ming_ime import Settings, DARK, reload_settings, controller, action, active_engines
from pathlib import Path
s = Settings.current()
assert s.private()
assert set(active_engines()) == {"pinyin", "rime", "wbx", "keyboard-us"}
assert any(a[-1] and a[0] == "chttrans" for a in controller("GetAddons")[0])
assert not any(a[-1] and a[0] in {"clipboard", "cloudpinyin"} for a in controller("GetAddons")[0])
assert s.options()["count"] == "5"
Path(".config/ming").mkdir(parents=True, exist_ok=True)
Path(".config/ming/settings.json").write_text('{"appearance":{"theme":"dark"}}')
assert reload_settings(s.sync_theme())
assert reload_settings(s.apply({"vertical": True, "size": 26}))
def config(addon):
    return controller("GetConfig", "(s)", "fcitx://config/addon/" + addon)[0]
assert config("classicui")["Theme"] == DARK
assert config("pinyin")["PageSize"] == "5"
Path("sample.txt").write_text("铭言 ming'yan -4\n")
assert s.import_dict(Path("sample.txt")) == 1
action("pinyin/dictmanager")
controller("Save")
PY
xdotool type --delay 60 wangluo
sleep .25
scrot "$PROOF/dark-vertical.png"
xdotool key Escape
fcitx5-remote -s rime
sleep .6
test "$(fcitx5-remote -n)" = rime
# A default.yaml can exist seconds before the first dictionary finishes.
# Wait for deployed schema and table data; only then type the one test phrase.
state="$XDG_DATA_HOME/fcitx5/rime/build"
for _ in {1..130}; do
    if [[ -s "$state/luna_pinyin_simp.schema.yaml" ]] && compgen -G "$state/*.prism.bin" >/dev/null; then
        break
    fi
    sleep .2
done
ls -1 "$state" >"$PROOF/deployed.txt"
test -s "$state/luna_pinyin_simp.schema.yaml"
sleep 2
test "$(fcitx5-remote -n)" = rime
xdotool type --delay 80 wangluo
sleep .4
scrot "$PROOF/rime.png"
xdotool key space
sleep .3
test -f simplified
fcitx5-remote -s wbx
sleep .45
test "$(fcitx5-remote -n)" = wbx
xdotool type --delay 70 wq
sleep .3
scrot "$PROOF/wubi-vertical-200.png"
xdotool type --delay 70 vb
sleep .3
test -f wubi || xdotool key space
sleep .3
test -f wubi
fcitx5-remote -c
sleep .2
xdotool key ctrl+a BackSpace
xdotool type --delay 30 abcdefghijklmnopqrstuvwxyz
sleep .3
test -f english
xdotool key ctrl+a BackSpace
fcitx5-remote -s pinyin
sleep .3
xdotool key ctrl+shift+f
sleep .3
xdotool type --delay 60 wangluo
sleep .25
scrot "$PROOF/traditional-candidates.png"
xdotool key space
sleep .3
scrot "$PROOF/traditional-committed.png"
test -f traditional
xdotool key ctrl+shift+f
sleep .3
xdotool key ctrl+a BackSpace
xdotool type --delay 60 wangluo
xdotool key space period
sleep .3
test -f punct
scrot "$PROOF/committed.png"
xdotool type --delay 70 shi
xdotool key equal
sleep .3
scrot "$PROOF/page-next.png"
xdotool key minus
sleep .3
scrot "$PROOF/page-prev.png"
xdotool key Escape
xdotool key Tab
sleep .3
xdotool type --delay 50 wangluo
sleep .3
test -f passed
ming-ime --status >"$PROOF/status.json"
python3 -c 'import json,sys; s=json.load(open(sys.argv[1])); assert s["preferences"]["preedit"]=="Commit preview" and s["offline_defaults"]' "$PROOF/status.json"
kill "$probe"
wait "$probe" || [[ $? == 143 ]]
# The production GTK4/VTE app runs a fixture reader instead of a real shell.
# Only compare synthetic strings and write pass markers; never execute input.
cat > "$HOME/fixture-reader" <<'PY'
#!/usr/bin/python3
from pathlib import Path
import sys
home = Path.home()
(home / "term-ready").touch()
for name, expected in (("pinyin", "网络"), ("wbx", "你好"), ("latin", "ming")):
    if sys.stdin.readline(128).strip() != expected:
        raise SystemExit(1)
    (home / ("term-" + name)).touch()
PY
chmod 700 "$HOME/fixture-reader"
test -x "$HOME/fixture-reader"
SHELL="$HOME/fixture-reader" python3 -B "$IME_SRC/../../desktop/terminal/ming_terminal.py" >"$PROOF/terminal.log" 2>&1 &
term=$!
for _ in {1..80}; do
    test ! -f term-ready || break
    kill -0 "$term"
    sleep .1
done
test -f term-ready
termid=$(xdotool search --onlyvisible --name '^Ming 终端$' 2>/dev/null | head -1 || true)
test -n "$termid"
xdotool windowmove "$termid" 145 84 windowfocus --sync "$termid"
sleep .5
fcitx5-remote -s pinyin
sleep .3
test "$(fcitx5-remote -n)" = pinyin
xdotool type --delay 70 wangluo
sleep .25
scrot "$PROOF/terminal-pinyin.png"
xdotool key space Return
sleep .4
test -f term-pinyin
fcitx5-remote -s wbx
sleep .3
test "$(fcitx5-remote -n)" = wbx
xdotool type --delay 70 wq
sleep .25
scrot "$PROOF/terminal-wubi.png"
xdotool type --delay 70 vb
xdotool key space Return
sleep .4
test -f term-wbx
fcitx5-remote -c
sleep .25
xdotool type --delay 70 ming
sleep .25
scrot "$PROOF/terminal-result.png"
xdotool key Return
wait "$term"
test -f term-latin
echo 'PASS GTK4 full Pinyin, punctuation, simplified/traditional, Rime, wbx, ASCII a-z, password fallback, live theme reload, local dictionary import and Ming Terminal PTY readback' | tee "$PROOF/passed.txt"
SESSION
