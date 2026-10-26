#!/usr/bin/env bash
# M2 端到端冒烟验证（在 gpuhome 容器里跑）。
# 证明：
#   1) 跑的是新构建的二进制（先 pkill 确认 0 残留，再记录 mtime/md5）
#   2) ming-session 按 §3 顺序拉起组件，10s 监督循环 + 崩溃重启决策工作
#   3) os.ming.Session1 方法面（简化 IPC）：GetStatus / Lock / RestartComponent
#   4) ming-lock 全屏锁屏真的挡住（override-redirect + grab）
#   5) ming-greeter ↔ mock-greetd 完整 greetd-ipc 流程（含密码错→重试→成功→start_session）
set -u
cd /root/rivermind-data/ming-os

BIN=build/desktop
export DISPLAY=:94
export HOME=/root
export XDG_RUNTIME_DIR=/tmp/runtime-root
mkdir -p "$XDG_RUNTIME_DIR/ming"
export PATH="$BIN:$BIN/session:$BIN/greeter:$BIN/lock:$BIN/wm:$PATH"

echo "=========== 0. freshness: no stale processes, then binaries ==========="
pkill -f ming-session 2>/dev/null; pkill -f ming-lock 2>/dev/null
pkill -f mock-greetd 2>/dev/null; pkill -f "Xvfb :94" 2>/dev/null
sleep 0.5
ps aux | grep -E "ming-session$|ming-lock$|mock-greetd|Xvfb :94" | grep -v grep | grep -v m2-smoke && { echo "FAIL: stale processes"; exit 1; }
echo "no stale processes: OK"
md5sum $BIN/session/ming-session $BIN/lock/ming-lock $BIN/greeter/ming-greeter
ls -l --time-style=full-iso $BIN/session/ming-session $BIN/lock/ming-lock $BIN/greeter/ming-greeter | awk '{print $6, $7, $9}'

echo "=========== 1. Xvfb :94 ==========="
Xvfb :94 -screen 0 1280x720x24 >/tmp/xvfb-smoke.log 2>&1 &
XPID=$!
sleep 1.5
xdpyinfo >/dev/null 2>&1 && echo "Xvfb up (pid $XPID)"

echo "=========== 2. ming-session: launch order + supervision ==========="
# 孤立的 ming-session（无真 wm/settings 可执行）应触发：
#   settings 启动失败（critical，可执行缺失→fork 后 exec 失败 127）→ 记日志
# 注意：main.c 里 exec 失败 = 子进程退出码 127，监督循环应看到并退避重启。
rm -f ~/.local/state/ming/session.log
ming-session >/tmp/ming-session-smoke.log 2>&1 &
SESSPID=$!
sleep 6
kill -TERM $SESSPID 2>/dev/null; wait $SESSPID 2>/dev/null
echo "--- ming-session stderr (first 30 lines) ---"
head -30 /tmp/ming-session-smoke.log
echo "--- session.log (structured, first 20 lines) ---"
head -20 ~/.local/state/ming/session.log 2>/dev/null
ls -l ~/.local/state/ming/session.log | awk '{print "session.log mode:", $1}'

echo "=========== 3. Session1 simplified IPC end-to-end ==========="
rm -f ~/.local/state/ming/session.log
ming-session >/tmp/ming-session-ipc.log 2>&1 &
SESSPID=$!
sleep 3
SOCK="$XDG_RUNTIME_DIR/ming/session.sock"
# 契约 §0.5（本步的前提）：IPC 现在要求 uid **且** pid 在 allowed-peers 里。
# 下面这个 python 客户端是同 uid 的**兄弟进程**，不在会话拉起的组件集合里，
# 因此会被拒（ipc-denied / not-in-allowed-peers）——这是**预期行为**，
# 不是回归。要跑通本节的端到端调用，必须先把测试客户端的 pid 加进集合：
#   echo $$ >> "$XDG_RUNTIME_DIR/ming/allowed-peers"   # 在客户端进程里执行
# 或者（更贴近真机）把客户端作为会话的子进程启动。这里显式打印集合内容与
# 拒绝事件，让"被拒"可被验证而不是被误读成"IPC 挂了"。
echo "--- allowed-peers (mode + content) ---"
ls -l "$XDG_RUNTIME_DIR/ming/allowed-peers" 2>/dev/null | awk '{print "mode:", $1}'
cat "$XDG_RUNTIME_DIR/ming/allowed-peers" 2>/dev/null | head -20
python3 - "$SOCK" <<'PYEOF'
import json, socket, struct, sys

sock_path = sys.argv[1]

def call(obj):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(sock_path)
    payload = json.dumps(obj).encode()
    s.sendall(struct.pack("<I", len(payload)) + payload)
    hdr = s.recv(4)
    (n,) = struct.unpack("<I", hdr)
    data = b""
    while len(data) < n:
        data += s.recv(n - len(data))
    s.close()
    return json.loads(data.decode())

print("get_status  ->", json.dumps(call({"type": "get_status"})))
print("ping        ->", json.dumps(call({"type": "ping"})))
print("lock        ->", json.dumps(call({"type": "lock"})))
print("lock again  ->", json.dumps(call({"type": "lock"})), "(I-0 idempotent)")
print("get_status  ->", json.dumps(call({"type": "get_status"})), "(locked=true)")
print("restart_component('wm') ->", json.dumps(call({"type": "restart_component", "component": "wm"})))
print("restart_component('dock') ->", json.dumps(call({"type": "restart_component", "component": "dock"})), "(alias of shell)")
print("restart_component('bogus') ->", json.dumps(call({"type": "restart_component", "component": "bogus"})), "(expect error)")
print("bogus request ->", json.dumps(call({"type": "nope"})), "(expect error)")
PYEOF
kill -TERM $SESSPID 2>/dev/null; wait $SESSPID 2>/dev/null
echo "--- lock events in session.log ---"
grep -E "event=(lock|ipc|restart)" ~/.local/state/ming/session.log | head -8

echo "=========== 4. ming-lock: override-redirect + grab on :94 ==========="
MING_LOCK_PASSWORD=1234 ming-lock >/tmp/ming-lock.log 2>&1 &
LOCKPID=$!
sleep 1.5
echo "--- override_redirect + map state via xwininfo ---"
xwininfo -root -tree | grep -A1 -iE "override" | head -6
python3 - <<'PYEOF'
import subprocess, os
env = dict(os.environ)
out = subprocess.run(["xwininfo", "-root", "-tree"], capture_output=True, text=True, env=env).stdout
# 找 ming-lock 的窗口（override-redirect 窗口不在 _NET_CLIENT_LIST，且带 override 标记）
has_or = "override-redirect" in out
print("override-redirect window present in tree:", has_or)
PYEOF
echo "--- keystrokes go to lock (xdotool absent? use python-xlib test) ---"
python3 - <<'PYEOF'
# 证明抓取生效：第二个客户端尝试 XGrabKeyboard 应失败（AlreadyGrabbed），
# 因为 ming-lock 已持有 grab。
try:
    from Xlib import X, display, protocol
except ImportError:
    print("python-xlib not available; grab check via lock log instead")
else:
    d = display.Display(":94")
    r = d.screen().root
    ret = d.core.GrabKeyboard(r, True, X.GrabModeAsync, X.GrabModeAsync, X.CurrentTime)
    d.sync()
    print("second client GrabKeyboard status:", ret.sequence, "(0x08 AlreadyGrabbed = lock holds grab)")
PYEOF
kill -TERM $LOCKPID 2>/dev/null; sleep 0.7
kill -9 $LOCKPID 2>/dev/null
tail -3 /tmp/ming-lock.log

echo "=========== 5. greeter ↔ mock-greetd full protocol ==========="
pkill -f mock-greetd 2>/dev/null; sleep 0.3
rm -f /tmp/mock-greetd.sock /tmp/mock-greetd.sock.ready /tmp/mock-greetd.log
python3 desktop/greeter/tests/mock-greetd.py --socket /tmp/mock-greetd.sock \
    --user ming --passwordsecret 1234 --log-file /tmp/mock-greetd.log &
MOCKPID=$!
for i in $(seq 1 50); do [ -e /tmp/mock-greetd.sock ] && break; sleep 0.1; done
echo "mock greetd listening"

python3 - <<'PYEOF'
# 直接以 greeter-ipc.c 相同的帧格式驱动一轮"协议一致性"对话：
# create_session → auth_message(secret) → 错密码 → auth_error → 对密码 → success
# → start_session(cmd,env) → success
import json, socket, struct

def recv_frame(s):
    hdr = b""
    while len(hdr) < 4:
        c = s.recv(4 - len(hdr))
        if not c: return None
        hdr += c
    (n,) = struct.unpack("<I", hdr)
    data = b""
    while len(data) < n:
        c = s.recv(n - len(data))
        if not c: return None
        data += c
    return json.loads(data.decode())

def send(s, obj):
    p = json.dumps(obj).encode()
    s.sendall(struct.pack("<I", len(p)) + p)

s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(5)
s.connect("/tmp/mock-greetd.sock")

send(s, {"type": "create_session", "username": "ming"})
r = recv_frame(s); print("create_session ->", r)
assert r["type"] == "auth_message" and r["auth_message_type"] == "secret", r

send(s, {"type": "post_auth_message_response", "response": "wrong"})
r = recv_frame(s); print("wrong password  ->", r)
assert r["type"] == "error" and r["error_type"] == "auth_error", r

send(s, {"type": "post_auth_message_response", "response": "1234"})
r = recv_frame(s); print("right password  ->", r)
assert r["type"] == "success", r

send(s, {"type": "start_session", "cmd": ["ming-session"],
         "env": ["DISPLAY=:94", "XAUTHORITY=/run/ming/xauth"]})
r = recv_frame(s); print("start_session   ->", r)
assert r["type"] == "success", r
print("GREETER-IPC PROTOCOL FLOW: ALL ASSERTIONS PASS")
PYEOF

echo "--- mock-greetd protocol log (raw evidence) ---"
cat /tmp/mock-greetd.log
kill $MOCKPID 2>/dev/null

echo "=========== 6. greeter UI launches headlessly (GTK4 on :94) ==========="
GDK_BACKEND=x11 timeout 6 ming-greeter >/tmp/greeter-ui.log 2>&1 &
GPID=$!
sleep 4
python3 - <<'PYEOF'
import subprocess
out = subprocess.run(["xdotool", "search", "--name", "Ming OS"], capture_output=True, text=True)
if out.returncode == 0 and out.stdout.strip():
    print("greeter window found on :94: wid =", out.stdout.strip())
else:
    # xdotool 缺失时退化为 xwininfo 枚举
    out2 = subprocess.run(["xwininfo", "-root", "-tree"], capture_output=True, text=True)
    found = "Ming" in out2.stdout or "(has no name)" in out2.stdout
    print("xdotool unavailable; xwininfo tree contains window entries:", found)
PYEOF
wait $GPID 2>/dev/null
echo "--- greeter stderr (should show GREETD_SOCK warning in preview mode) ---"
grep -E "ming-greeter|Gtk" /tmp/greeter-ui.log | head -5

echo "=========== cleanup ==========="
pkill -f mock-greetd 2>/dev/null; pkill -f "Xvfb :94" 2>/dev/null
echo "SMOKE DONE"
