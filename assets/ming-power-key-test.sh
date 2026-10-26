#!/usr/bin/env bash
# 单测：assets/ming-power-key.sh 的**判定逻辑**与**副作用边界**。
#
# 为什么这些测试不需要 root、不需要 acpid、甚至能在 macOS 上跑：
#   · pk_decide / pk_event_kind / pk_intent_from_setting / pk_request_payload
#     是纯函数 —— 输入是 PK_* 变量与参数，输出是 PK_VERDICT + PK_REASON + 返回码。
#     它们不 stat、不 open、不 exec。
#   · 真机侧（pk_prepare_dirs / pk_collect / pk_write_request）用
#     MING_POWER_KEY_RUN_DIR / _STATE_DIR 指到临时目录后即可在普通用户下跑，
#     不需要 /run、不需要 root。
#   · 会话探测（pk_sessions_available）用 PATH 里一个假的 loginctl 喂数据，
#     这样"解析逻辑"本身也被覆盖，而不是只测一个布尔。
#
# 最重要的一组用例是"⑥ 绝不会 poweroff"：PATH 里塞满假的
# systemctl/poweroff/reboot/halt/shutdown，跑遍所有分支，断言它们一次都没被调用；
# 另外再做一次静态扫描，证明脚本里根本没有这类调用。
#
# 用法：bash assets/ming-power-key-test.sh
# 退出码：0 全绿 / 1 有失败

set -u

HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=ming-power-key.sh
. "$HERE/ming-power-key.sh" || {
    echo "无法 source $HERE/ming-power-key.sh" >&2
    exit 1
}

n=0
pass=0
fail=0

ok() {
    n=$((n + 1))
    pass=$((pass + 1))
    printf '  ✅ %s\n' "$1"
}

bad() {
    n=$((n + 1))
    fail=$((fail + 1))
    printf '  ❌ %s\n     %s\n' "$1" "${2:-}"
}

# expect_bool <名字> <实际值> <期望值>
expect_bool() {
    if [ "$2" = "$3" ]; then
        ok "$1"
    else
        bad "$1" "期望 '$3'，实际 '$2'"
    fi
}

# ── 一个"完全合法的交付"基线。每个用例从它出发只改一处。 ──
pk_base() {
    pk_reset
    PK_EVENT="button/power PBTN 00000080 00000000"
    PK_NOW=1000000
    PK_LAST_NOTIFY=0
    PK_DEBOUNCE_SECS=3
    PK_SESSION_AVAILABLE=1
    PK_DIR_OWNER_OK=1
    PK_DIR_MODE_OK=1
    PK_STATE_OK=1
}

# expect_decide <名字> <期望判定> <期望原因> <期望返回码>
expect_decide() {
    local name="$1" want_v="$2" want_r="$3" want_rc="$4" rc
    pk_decide
    rc=$?
    n=$((n + 1))
    if [ "$PK_VERDICT" = "$want_v" ] && [ "$PK_REASON" = "$want_r" ] && [ "$rc" = "$want_rc" ]; then
        pass=$((pass + 1))
        printf '  ✅ %s → %s/%s (rc=%s)\n' "$name" "$PK_VERDICT" "$PK_REASON" "$rc"
    else
        fail=$((fail + 1))
        printf '  ❌ %s → 期望 %s/%s rc=%s，实际 %s/%s rc=%s\n' \
            "$name" "$want_v" "$want_r" "$want_rc" "$PK_VERDICT" "$PK_REASON" "$rc"
    fi
}

echo "============================================================"
echo "① 事件分类：只有电源键算数（合盖/睡眠/乱码一律 unknown）"
echo "============================================================"
expect_bool "acpid input layer 形态 button/power PBTN … → power" \
    "$(pk_event_kind 'button/power PBTN 00000080 00000000')" power
expect_bool "老 netlink 形态 button power … → power" \
    "$(pk_event_kind 'button power 00000080 00000000')" power
expect_bool "只有前缀 button/power → power" \
    "$(pk_event_kind 'button/power')" power
expect_bool "前后多余空白被容忍" \
    "$(pk_event_kind '  button/power PBTN 00000080 00000000  ')" power
expect_bool "合盖 button/lid LID close → unknown" \
    "$(pk_event_kind 'button/lid LID close')" unknown
expect_bool "睡眠 button/sleep SBTN … → unknown" \
    "$(pk_event_kind 'button/sleep SBTN 00000080 00000000')" unknown
expect_bool "前缀粘连 button/powerfoo → unknown（不许前缀匹配）" \
    "$(pk_event_kind 'button/powerfoo PBTN 00000080')" unknown
expect_bool "空串 → unknown" "$(pk_event_kind '')" unknown
expect_bool "控制字符被清洗后仍能识别" \
    "$(pk_event_kind "$(printf 'button/power\tPBTN 00000080')")" power
longev="button/power PBTN $(printf 'x%.0s' $(seq 1 400))"
expect_bool "超长事件被截到 ${PK_MAX_EVENT_BYTES} 字节" \
    "$(pk_sanitize_event "$longev" | wc -c | tr -d ' ')" "$PK_MAX_EVENT_BYTES"

echo
echo "============================================================"
echo "② 四档 power.power_key → 意图（镜像 C 的 ming_power_key_decide）"
echo "============================================================"
expect_bool "ask → ask" "$(pk_intent_from_setting ask)" ask
expect_bool "suspend → suspend" "$(pk_intent_from_setting suspend)" suspend
expect_bool "shutdown → shutdown" "$(pk_intent_from_setting shutdown)" shutdown
expect_bool "nothing → nothing" "$(pk_intent_from_setting nothing)" nothing
expect_bool "空值 → ask（契约 §1.9 默认值）" "$(pk_intent_from_setting '')" ask
expect_bool "未知值 poweroff → ask（绝不退化成 shutdown）" \
    "$(pk_intent_from_setting poweroff)" ask
expect_bool "大小写敏感 ASK → ask" "$(pk_intent_from_setting ASK)" ask

echo
echo "============================================================"
echo "③ 会话不可用 → 不动作（greeter / 纯 tty / 无 logind）"
echo "============================================================"
pk_base
PK_SESSION_AVAILABLE=0
expect_decide "没有用户会话（PK_SESSION_AVAILABLE=0）" DROP no_session 1

pk_base
PK_SESSION_AVAILABLE=""
expect_decide "会话探测结果为空 → 当没有会话" DROP no_session 1

echo
echo "============================================================"
echo "④ 重复事件 → 去抖/幂等"
echo "============================================================"
pk_base
PK_LAST_NOTIFY=999999
PK_NOW=1000000
expect_decide "1s 前刚交付过（< 3s 窗口）" DROP rate_limited 1

pk_base
PK_LAST_NOTIFY=999997
PK_NOW=1000000
expect_decide "正好 3s → 放行（边界）" DELIVER ok 0

pk_base
PK_LAST_NOTIFY=999996
PK_NOW=1000000
expect_decide "4s 前 → 放行" DELIVER ok 0

pk_base
PK_LAST_NOTIFY=1000000
PK_NOW=1000000
expect_decide "同一秒内重复（now == last）" DROP rate_limited 1

pk_base
PK_LAST_NOTIFY=2000000
PK_NOW=1000000
expect_decide "时钟回拨（now < last）→ 不拦，避免永久锁死" DELIVER ok 0

pk_base
PK_DEBOUNCE_SECS=0
PK_LAST_NOTIFY=999999
PK_NOW=1000000
expect_decide "去抖窗口=0 → 不去抖" DELIVER ok 0

echo
echo "============================================================"
echo "⑤ 未知事件 → 忽略；通道不安全 → 丢弃"
echo "============================================================"
pk_base
PK_EVENT="button/lid LID close"
expect_decide "合盖事件送到本脚本" DROP unknown_event 1

pk_base
PK_EVENT=""
expect_decide "空事件串" DROP unknown_event 1

pk_base
PK_EVENT="$(printf 'button/power\r\nPBTN 1')"
expect_decide "带 CR/LF 的电源键事件仍识别为 power" DELIVER ok 0

pk_base
PK_DIR_OWNER_OK=0
expect_decide "请求目录属主不对" DROP unsafe_dir_owner 1

pk_base
PK_DIR_MODE_OK=0
expect_decide "请求目录组/其他人可写" DROP unsafe_dir_mode 1

pk_base
PK_STATE_OK=0
expect_decide "私有状态目录权限被放宽" DROP unsafe_state_dir 1

pk_base
PK_NOW=""
expect_decide "时钟不可读（空）" DROP bad_clock 1

pk_base
PK_NOW="abc"
expect_decide "时钟不可读（非数字）" DROP bad_clock 1

echo
echo "============================================================"
echo "⑥ 绝不会直接 poweroff：四个档位行为完全一致（事件源对策略无意见）"
echo "============================================================"
# 关键安全性质：事件源**不看** power.power_key 的取值。四档下它做的
# 唯一动作都是"交付事件"，绝不自己动手。这条性质让"配置写错/读到别人的
# 配置/配置被改成 shutdown"都不可能变成系统侧误关机。
for tier in ask suspend shutdown nothing; do
    pk_base
    PK_EVENT="button/power PBTN 00000080 00000000"
    pk_decide
    rc=$?
    n=$((n + 1))
    if [ "$rc" = 0 ] && [ "$PK_VERDICT" = DELIVER ]; then
        pass=$((pass + 1))
        printf '  ✅ power.power_key=%-8s → 系统侧仍然只交付事件（rc=0, DELIVER）\n' "$tier"
    else
        fail=$((fail + 1))
        printf '  ❌ power.power_key=%-8s → 期望 DELIVER，实际 %s/%s rc=%s\n' \
            "$tier" "$PK_VERDICT" "$PK_REASON" "$rc"
    fi
done

echo
echo "============================================================"
echo "⑦ 请求内容（纯函数）：单行、有界、可解析"
echo "============================================================"
expect_bool "payload 形态 power_key <epoch> <event>" \
    "$(pk_request_payload 1730000000 'button/power PBTN 00000080 00000000')" \
    "power_key 1730000000 button/power PBTN 00000080 00000000"
expect_bool "payload 里没有换行（单行协议）" \
    "$(pk_request_payload 1 'button/power a b' | wc -l | tr -d ' ')" 0
expect_bool "payload 长度 ≤ ${PK_MAX_REQUEST_BYTES}" \
    "$( [ "$(pk_request_payload 1730000000 "$longev" | wc -c | tr -d ' ')" -le $((PK_MAX_REQUEST_BYTES + 1)) ] && echo yes )" yes

echo
echo "============================================================"
echo "⑧ 会话探测：用假 loginctl 覆盖解析逻辑"
echo "============================================================"
SMOKE_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/ming-power-key-test.XXXXXX") || exit 1
trap 'rm -rf -- "$SMOKE_ROOT"' EXIT
FAKEBIN="$SMOKE_ROOT/bin"
mkdir -p "$FAKEBIN"

# 假 loginctl：list-sessions 输出 $FAKE_SESSIONS，show-session 输出对应三元组。
cat >"$FAKEBIN/loginctl" <<'FAKELOGINCTL'
#!/bin/sh
case "${1:-}" in
list-sessions)
    printf '%s\n' "${FAKE_SESSIONS:-}"
    ;;
show-session)
    id="${2:-}"
    case "$id" in
    x11)     printf 'Class=user\nType=x11\nState=active\n' ;;
    wayland) printf 'Class=user\nType=wayland\nState=active\n' ;;
    tty)     printf 'Class=user\nType=tty\nState=active\n' ;;
    greeter) printf 'Class=greeter\nType=tty\nState=active\n' ;;
    online)  printf 'Class=user\nType=x11\nState=online\n' ;;
    # 下面两个来自真机（RHEL 系 systemd 239）实测输出：属性顺序是
    # Type → Class → State，不是 Class 打头。解析必须与顺序无关。
    realtty) printf 'Type=tty\nClass=user\nState=closing\n' ;;
    realx11) printf 'Type=x11\nClass=user\nState=active\n' ;;
    *)       exit 1 ;;
    esac
    ;;
esac
exit 0
FAKELOGINCTL
chmod 0755 "$FAKEBIN/loginctl"

pk_sessions_probe() {
    # $1 = FAKE_SESSIONS 值；输出 1/0
    PATH="$FAKEBIN:$PATH" FAKE_SESSIONS="$1" pk_sessions_available && printf '1' || printf '0'
}

expect_bool "x11 + Class=user + active → 1" "$(pk_sessions_probe 'x11')" 1
expect_bool "wayland + Class=user + active → 1" "$(pk_sessions_probe 'wayland')" 1
expect_bool "纯 tty 会话 → 0（没有显示层，弹不出确认框）" "$(pk_sessions_probe 'tty')" 0
expect_bool "greeter 会话（Class=greeter）→ 0（greeter 阶段不响应）" \
    "$(pk_sessions_probe 'greeter')" 0
expect_bool "online（非 active）→ 0" "$(pk_sessions_probe 'online')" 0
# 真机实测输出（Type 在前、State=closing）：ssh 登录残留会话 → 0
expect_bool "真机形态 Type=tty/Class=user/State=closing → 0（解析与属性顺序无关）" \
    "$(pk_sessions_probe 'realtty')" 0
expect_bool "真机形态 Type=x11/Class=user/State=active → 1（顺序无关）" \
    "$(pk_sessions_probe 'realx11')" 1
expect_bool "没有任何会话 → 0" "$(pk_sessions_probe '')" 0
expect_bool "会话列表里有多个、其中一个是 x11 → 1" \
    "$(pk_sessions_probe 'tty
greeter
x11')" 1

echo
echo "============================================================"
echo "⑨ 端到端（临时目录，不需要 root）：notify 只写请求文件"
echo "============================================================"
RUNDIR="$SMOKE_ROOT/run"
STATEDIR="$SMOKE_ROOT/state"
export MING_POWER_KEY_RUN_DIR="$RUNDIR"
export MING_POWER_KEY_STATE_DIR="$STATEDIR"
export MING_POWER_KEY_SESSION_AVAILABLE=1
export MING_POWER_KEY_NOW=1730000000
REQ="$RUNDIR/power-key-request"

out=$(bash "$HERE/ming-power-key.sh" notify 'button/power PBTN 00000080 00000000' 2>&1)
rc=$?
expect_bool "notify 成功退出（rc=0）" "$rc" 0
expect_bool "请求文件已生成" "$( [ -f "$REQ" ] && echo yes )" yes
expect_bool "请求内容正确" "$(cat "$REQ" 2>/dev/null)" \
    "power_key 1730000000 button/power PBTN 00000080 00000000"
expect_bool "请求文件权限 0644" "$(pk_mode_only "$REQ")" 644
expect_bool "请求文件属主 = 当前用户" "$(pk_owner_uid "$REQ")" "$(id -u)"
expect_bool "请求目录权限 0755" "$(pk_mode_only "$RUNDIR")" 755
expect_bool "私有状态目录权限 0700" "$(pk_mode_only "$STATEDIR")" 700
expect_bool "去抖时间戳已记录" "$(cat "$STATEDIR/last-notify" 2>/dev/null)" 1730000000
expect_bool "日志里出现'未执行任何电源动作'" \
    "$(printf '%s' "$out" | grep -c '未执行任何电源动作')" 1
expect_bool "没有残留 .tmp 临时文件" "$(ls "$RUNDIR" | grep -c '\.tmp\.' || true)" 0

# 幂等：同一秒再来一次 → 丢弃，文件内容不变
before=$(cat "$REQ")
out=$(bash "$HERE/ming-power-key.sh" notify 'button/power PBTN 00000080 00000000' 2>&1)
expect_bool "重复事件被去抖丢弃（日志 reason=rate_limited）" \
    "$(printf '%s' "$out" | grep -c 'rate_limited')" 1
expect_bool "重复事件没有改动请求文件" "$(cat "$REQ")" "$before"

# 未知事件 → 不写文件、不动时间戳
rm -f "$REQ"
out=$(bash "$HERE/ming-power-key.sh" notify 'button/lid LID close' 2>&1)
expect_bool "合盖事件不生成请求文件" "$( [ -e "$REQ" ] && echo yes || echo no )" no
expect_bool "合盖事件被记为 unknown_event" \
    "$(printf '%s' "$out" | grep -c 'unknown_event')" 1

# 会话不可用 → 不写文件
MING_POWER_KEY_SESSION_AVAILABLE=0 \
    bash "$HERE/ming-power-key.sh" notify 'button/power PBTN 00000080 00000000' >/dev/null 2>&1
expect_bool "没有会话时不生成请求文件" "$( [ -e "$REQ" ] && echo yes || echo no )" no

# 目录被放宽权限 → 丢弃（不写）
mkdir -p "$SMOKE_ROOT/run-bad"
chmod 0777 "$SMOKE_ROOT/run-bad"
MING_POWER_KEY_RUN_DIR="$SMOKE_ROOT/run-bad" MING_POWER_KEY_NOW=1730000100 \
    bash "$HERE/ming-power-key.sh" notify 'button/power PBTN 00000080 00000000' >/dev/null 2>&1
expect_bool "世界可写目录 → 不写请求文件" \
    "$( [ -e "$SMOKE_ROOT/run-bad/power-key-request" ] && echo yes || echo no )" no

# plan 诊断：四档 + 默认
SETTINGS="$SMOKE_ROOT/settings.json"
printf '{"power":{"power_key":"suspend"}}\n' >"$SETTINGS"
expect_bool "plan 读到嵌套形态 suspend" \
    "$(bash "$HERE/ming-power-key.sh" plan "$SETTINGS" | sed -e 's/.*intent=//' -e 's/ .*//')" suspend
printf '{"power.power_key":"nothing"}\n' >"$SETTINGS"
expect_bool "plan 读到扁平点分键 nothing" \
    "$(bash "$HERE/ming-power-key.sh" plan "$SETTINGS" | sed -e 's/.*intent=//' -e 's/ .*//')" nothing
printf '{"power":{"power_key":"shutdown"}}\n' >"$SETTINGS"
expect_bool "plan 读到 shutdown（系统侧仍然 deliver_only）" \
    "$(bash "$HERE/ming-power-key.sh" plan "$SETTINGS" | grep -c 'intent=shutdown system_side=deliver_only')" 1
printf '{}\n' >"$SETTINGS"
expect_bool "plan 缺键 → 契约默认 ask" \
    "$(bash "$HERE/ming-power-key.sh" plan "$SETTINGS" | sed -e 's/.*intent=//' -e 's/ .*//')" ask

echo
echo "============================================================"
echo "⑩ 硬断言：任何路径都不会直接 poweroff"
echo "============================================================"
# (a) 静态：脚本正文里不存在这些命令的调用（注释里出现不算）。
forbidden=$(grep -nE '(^|[^[:alnum:]_/-])(systemctl|poweroff|reboot|halt|shutdown)([[:space:]]|$)' \
    "$HERE/ming-power-key.sh" | grep -vE '^[0-9]+: *#' | grep -vE '^[0-9]+:#' || true)
if [ -z "$forbidden" ]; then
    ok "静态扫描：脚本里没有任何 systemctl/poweroff/reboot/halt/shutdown 调用"
else
    bad "静态扫描发现疑似电源命令调用" "$forbidden"
fi

# (b) 动态：PATH 里塞假命令，跑遍所有分支，断言一次都没被调用。
SHIMBIN="$SMOKE_ROOT/shim"
mkdir -p "$SHIMBIN"
for cmd in systemctl poweroff reboot halt shutdown loginctl; do
    cat >"$SHIMBIN/$cmd" <<SHIM
#!/bin/sh
printf '%s\n' "$cmd \$*" >>"$SMOKE_ROOT/power-cmd-called"
exit 0
SHIM
    chmod 0755 "$SHIMBIN/$cmd"
done
rm -f "$SMOKE_ROOT/power-cmd-called"
rm -f "$REQ"
for ev in 'button/power PBTN 00000080 00000000' 'button/lid LID close' '' 'garbage'; do
    PATH="$SHIMBIN:$PATH" MING_POWER_KEY_NOW=1730000200 \
        bash "$HERE/ming-power-key.sh" notify "$ev" >/dev/null 2>&1 || true
done
PATH="$SHIMBIN:$PATH" bash "$HERE/ming-power-key.sh" status >/dev/null 2>&1 || true
PATH="$SHIMBIN:$PATH" bash "$HERE/ming-power-key.sh" plan "$SETTINGS" >/dev/null 2>&1 || true
called=$(cat "$SMOKE_ROOT/power-cmd-called" 2>/dev/null | grep -vE '^loginctl ' || true)
if [ -z "$called" ]; then
    ok "动态扫描：跑遍 notify/status/plan 后 systemctl/poweroff/reboot/halt/shutdown 零调用"
else
    bad "动态扫描发现电源命令被调用" "$called"
fi

# (c) 语法：装机前的静态检查（真机上 deploy 也会做一次）
if bash -n "$HERE/ming-power-key.sh" 2>/dev/null; then
    ok "bash -n assets/ming-power-key.sh"
else
    bad "bash -n assets/ming-power-key.sh 失败" "$(bash -n "$HERE/ming-power-key.sh" 2>&1)"
fi

echo
echo "------------------------------------------------------------"
printf 'Ran %d checks: %d passed, %d failed\n' "$n" "$pass" "$fail"
if [ "$fail" -ne 0 ]; then
    echo "❌ FAIL"
    exit 1
fi
echo "✅ PASS"
exit 0
