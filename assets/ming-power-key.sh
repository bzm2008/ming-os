#!/usr/bin/env bash
# 职责：**电源键事件源**（由 acpid 以 root 调用）。它只做一件事：
#       把"电源键被按了"这件事告诉用户会话。**它永远不会关机。**
#
# ── 它补的是哪条断链 ────────────────────────────────────────────────
# modules/01_base.sh 在 /etc/systemd/logind.conf.d/ming-lid.conf 里写
# `HandlePowerKey=ignore`（契约 docs/design/ming-desktop-dbus-api.md:818）。
# 改完之后 logind 收到电源键只会 log_debug 一句就返回
# （systemd src/login/logind-action.c:357-361："Handling of %s (%s) is
# disabled, taking no action."）—— 误触不再关机，但**也没人知道按键被按了**。
# 所以需要一个独立的事件源把事件交给会话，由会话去弹确认框。
#
# 会话侧的策略早就写好了，缺的正是事件源：
#   desktop/session/src/session-power-events.c  ming_power_key_decide()
#                                               ming_power_key_degrade()
#   desktop/session/src/main.c:1795-1804 原话：
#     "契约 §7.2 要求的是 logind 侧改成 HandlePowerKey=ignore + 由会话监听
#      ACPI —— 那是 modules/ 的改动……一旦 logind 侧配置到位，只需把事件源
#      接到一个'读 g_power.key_action 并调 do_suspend()/do_shutdown()'的
#      执行函数上，策略不用重写。"
# 本脚本就是那个事件源，交付物是 /run/ming-power/power-key-request 请求文件
# （见下"交付协议"）。会话侧接线是 desktop/session/ 的改动，不在本次范围。
#
# ── 为什么选 acpid（而不是自写 evdev 守护）─────────────────────────
# 1. acpid 已经在镜像里（modules/01_base.sh 的包列表有 acpid，
#    `systemctl enable acpid` 已存在），不引入新组件。
# 2. acpid 2.x 在 /proc/acpi/event 不存在时自动改用 input layer
#    （acpid.8："If the events file does not exist, acpid will attempt to
#    connect to the Linux kernel via the input layer and netlink"），并且
#    input_layer.c 的表里就有 `{ EV_KEY, KEY_POWER, 1,
#    "button/power PBTN 00000080 00000000" }`。
# 3. **它不会和 logind 抢设备**：acpid 用
#    `open(filename, O_RDONLY | O_NONBLOCK | O_CLOEXEC)`（input_layer.c:516），
#    systemd-logind 用 `open(p, O_RDWR|O_CLOEXEC|O_NOCTTY|O_NONBLOCK)`
#    （logind-button.c:578），两边都**没有 EVIOCGRAB**；内核 evdev 把事件
#    广播给 client_list 里的每个 client（drivers/input/evdev.c
#    evdev_events()："Pass incoming events to all connected clients"），
#    每个 fd 各有独立缓冲（struct evdev_client.buffer）。所以
#    HandlePowerKey=ignore 只让 logind"不处理"，不影响 acpid 收到事件。
# 4. 热插拔、权限、设备枚举都由 acpid 自己解决（inotify 监听 /dev/input，
#    IN_CREATE|IN_ATTRIB|IN_DELETE）。自写 evdev 守护要把这些重做一遍，
#    而"重做错了"的代价是电源键时灵时不灵。
#
# ── 安全设计（这是本脚本存在的全部意义）───────────────────────────
# A. **本脚本没有任何一条路径会关机/重启/挂起。** 它唯一的副作用是往
#    /run/ming-power/power-key-request 写一行文本 + 记一个时间戳。
#    单测用"PATH 里塞假的 systemctl/poweroff/reboot/halt/shutdown"证明
#    这些命令一次都没被调用（assets/ming-power-key-test.sh）。
# B. 会话不可用（没有 Class=user + State=active + Type=x11/wayland 的 logind
#    会话）→ **什么都不做**。宁可不响应，不可误关机。greeter 阶段
#    （greetd 的会话 Class=greeter）因此天然被排除；契约
#    （docs/design/*.md）对"greeter 阶段按电源键"没有任何规定，所以选"不响应"。
# C. 事件字符串必须逐字是电源键事件（button/power），其余一律丢弃 ——
#    acpid 的 action 是 `sh` 命令行，`%e` 展开的内容不能直接信。
# D. 去抖/幂等：同一次按键被重复投递（acpid 重连、脚本重试）只交付一次。
# E. 目录必须 root 拥有且组/其他人不可写，否则丢弃（防伪造请求文件）。
# F. 原子写：临时文件 + rename，会话要么读到完整的一行，要么什么都读不到。
#
# ── 交付协议（如实说明：契约里没有规定它，是本项目自定的）──────────
# 契约只在 dbus-api.md:818 规定"由 ming-session 监听 ACPI 事件"，没有规定
# 事件怎么送进会话；docs/design/*.md 里也没有 /run/ming-power 这个名字。
# 本脚本定的语义（并由单测固定）：
#   路径：/run/ming-power/power-key-request      0755 root:root 目录下
#   权限：0644 root:root（会话要能读；目录不可写 → 无法伪造）
#   内容：一行 `power_key <epoch> <原始事件>`，≤ 200 字节，UTF-8/ASCII
#   消费：会话读到后**自己删掉**；不删也不会堆积（同名覆盖，原子替换）
#   频率：默认 3s 内重复事件丢弃（MING_POWER_KEY_DEBOUNCE_SECS 可调）
# 会话侧接线（只列不改，属 desktop/session/）：
#   power_events_tick()（main.c:1806，每 100ms 跑一次）里 stat 这个文件，
#   epoch 变了就读走并 unlink，然后
#     ming_power_key_decide(setting) → ming_power_key_degrade(action, shell_available)
#   → ask 走 os.ming.Shell1 确认框，suspend 走 do_suspend()，shutdown 走
#   do_shutdown()（带 token），nothing 不动。**系统侧不替它做决定。**
#
# 负责人：ming-os 基础系统（本脚本会写 /run 下的请求文件，任何放宽先过单测）

PK_TAG="ming-power-key"

# 请求目录/文件。目录由 /etc/tmpfiles.d/ming-power-key.conf 在每次启动建好；
# 本脚本发现缺失时会自己补建（属主/权限由 root 自己决定，不依赖外部）。
PK_RUN_DIR="${MING_POWER_KEY_RUN_DIR:-/run/ming-power}"
# 私有状态目录（0700）：只放去抖时间戳。绝不能放在会话可写的位置。
PK_STATE_DIR="${MING_POWER_KEY_STATE_DIR:-/run/ming-power-state}"
PK_REQUEST_NAME="power-key-request"
PK_LAST_NOTIFY_NAME="last-notify"

PK_DEBOUNCE_SECS_DEFAULT="${MING_POWER_KEY_DEBOUNCE_SECS:-3}"
# 请求内容上限：一行 `power_key <epoch> <event>`。事件串本身被截到 120 字节，
# 加上前缀与 epoch 远小于 200；上限存在的意义是"读进内存的东西必须有界"。
PK_MAX_REQUEST_BYTES=200
PK_MAX_EVENT_BYTES=120

# ==================================================================
# 一、纯判定逻辑（无副作用、不碰文件系统、可在 macOS 上单测）
# ==================================================================

# 复位所有判定输入。测试里每个用例前调用。
pk_reset() {
    PK_EVENT=""
    PK_EVENT_SANITIZED=""
    PK_NOW=0
    PK_LAST_NOTIFY=0
    PK_DEBOUNCE_SECS="$PK_DEBOUNCE_SECS_DEFAULT"
    PK_SESSION_AVAILABLE=0
    PK_DIR_OWNER_OK=0
    PK_DIR_MODE_OK=0
    PK_STATE_OK=0
    PK_REQUEST_PATH="$PK_RUN_DIR/$PK_REQUEST_NAME"
    PK_VERDICT=""
    PK_REASON=""
}

# 事件串清洗：控制字符变空格（不是直接删掉 —— 删掉会把 "button/power\r\nPBTN"
# 粘成 "button/powerPBTN"，前缀检查就失效了）、把连续空白压成一个空格、
# 去首尾空白、截断到 PK_MAX_EVENT_BYTES。纯文本处理，不碰文件。
pk_sanitize_event() {
    local ev="${1:-}"
    ev=$(printf '%s' "$ev" | LC_ALL=C tr '[:cntrl:]' ' ' | LC_ALL=C tr -s ' ')
    ev="${ev# }"
    ev="${ev% }"
    ev="${ev:0:$PK_MAX_EVENT_BYTES}"
    printf '%s' "$ev"
}

# 事件分类：只有"电源键按下"算数。
#   "button/power PBTN 00000080 00000000"  ← acpid input layer（现代内核）
#   "button power 00000080 00000000"       ← 老 netlink/proc 形态
# 其他一切（合盖 button/lid、睡眠 button/sleep、乱码、空串）→ unknown。
# 前缀后面必须紧跟空格或结束，避免 "button/powerfoo" 这种被误收。
pk_event_kind() {
    local ev rest
    ev=$(pk_sanitize_event "${1:-}")
    case "$ev" in
    button/power*) rest="${ev#button/power}" ;;
    button\ power*) rest="${ev#button power}" ;;
    *)
        printf 'unknown'
        return 1
        ;;
    esac
    case "$rest" in
    '' | ' '*)
        printf 'power'
        return 0
        ;;
    *)
        printf 'unknown'
        return 1
        ;;
    esac
}

# 核心判定。输入全部来自 PK_*；输出 PK_VERDICT + PK_REASON。
#   DELIVER → 返回 0（唯一允许的"动作"= 写请求文件）
#   DROP    → 返回 1（丢弃事件，什么也不做）
# 顺序是刻意的：先排除"这根本不是电源键事件"，再看交付通道是否可信，
# 再看有没有人可交付，最后才看时间/去抖。
#
# **这里没有、也永远不会有"执行电源动作"的分支。**
pk_decide() {
    local now last deb

    PK_VERDICT=""
    PK_REASON=""

    # ① 事件必须是电源键，且清洗后仍非空。
    if [ "$(pk_event_kind "${PK_EVENT:-}")" != power ]; then
        PK_VERDICT=DROP
        PK_REASON=unknown_event
        return 1
    fi
    if [ -z "$(pk_sanitize_event "${PK_EVENT:-}")" ]; then
        PK_VERDICT=DROP
        PK_REASON=unknown_event
        return 1
    fi

    # ② 交付通道必须可信：目录属主、目录权限、私有状态目录。
    if [ "${PK_DIR_OWNER_OK:-0}" != 1 ]; then
        PK_VERDICT=DROP
        PK_REASON=unsafe_dir_owner
        return 1
    fi
    if [ "${PK_DIR_MODE_OK:-0}" != 1 ]; then
        PK_VERDICT=DROP
        PK_REASON=unsafe_dir_mode
        return 1
    fi
    if [ "${PK_STATE_OK:-0}" != 1 ]; then
        PK_VERDICT=DROP
        PK_REASON=unsafe_state_dir
        return 1
    fi

    # ③ 必须真的有用户会话可交付（greeter 阶段 / 纯 tty / 没有 logind → 不响应）。
    if [ "${PK_SESSION_AVAILABLE:-0}" != 1 ]; then
        PK_VERDICT=DROP
        PK_REASON=no_session
        return 1
    fi

    # ④ 时钟必须可读（用 ${PK_NOW-}：空值要走到 bad_clock，不能被当成 0）。
    now="${PK_NOW-}"
    case "$now" in
    '' | *[!0-9]*)
        PK_VERDICT=DROP
        PK_REASON=bad_clock
        return 1
        ;;
    esac

    # ⑤ 去抖：默认 3s 内的重复事件只交付第一次。
    # now < last 说明时钟被回拨：不拦（否则一次 NTP 纠偏就能把电源键锁死）。
    last="${PK_LAST_NOTIFY-0}"
    case "$last" in
    '' | *[!0-9]*) last=0 ;;
    esac
    deb="${PK_DEBOUNCE_SECS-}"
    case "$deb" in
    '' | *[!0-9]*) deb="$PK_DEBOUNCE_SECS_DEFAULT" ;;
    esac
    if [ "$last" -gt 0 ] && [ "$now" -ge "$last" ] && [ $((now - last)) -lt "$deb" ]; then
        PK_VERDICT=DROP
        PK_REASON=rate_limited
        return 1
    fi

    PK_VERDICT=DELIVER
    PK_REASON=ok
    return 0
}

# 请求文件内容（纯函数）。单行、有界、可解析。
pk_request_payload() {
    local now="${1:-0}" ev
    ev=$(pk_sanitize_event "${2:-}")
    printf 'power_key %s %s' "$now" "$ev"
}

# `power.power_key` 四档 → 意图标签。
# 这是 desktop/session/src/session-power-events.c 里 ming_power_key_decide()
# 的**只读镜像**，仅供 `plan` 诊断输出用 —— 真正的策略权威仍是那份 C 代码。
# 镜像规则与 C 逐条一致：空值/未知值 → ask（契约 §1.9 默认值），
# **绝不退化成 shutdown**。
pk_intent_from_setting() {
    case "${1:-}" in
    nothing) printf 'nothing' ;;
    suspend) printf 'suspend' ;;
    shutdown) printf 'shutdown' ;;
    ask) printf 'ask' ;;
    *) printf 'ask' ;;
    esac
}

# 八进制权限位测试：pk_mode_bit 755 0022 → 0 表示"组/其他人不可写"。
pk_mode_bit() {
    local m="${1:-0}" b="${2:-0}"
    m="${m#0}"
    [ -n "$m" ] || m=0
    b="${b#0}"
    [ -n "$b" ] || b=0
    (( (0$m & 0$b) != 0 ))
}

# ==================================================================
# 二、真机侧采集 / 写入（需要 Linux + root，不做单测的那部分）
# ==================================================================

pk_log() {
    local pri="${1:-info}"
    shift
    printf '%s[%s] %s\n' "$PK_TAG" "$pri" "$*" >&2
    # acpid 会把 action 的 stdout/stderr 记进 syslog；logger 是给
    # "脱离 acpid 手工跑"的情况兜底，失败不影响主流程。
    if command -v logger >/dev/null 2>&1; then
        logger -t "$PK_TAG" -p "daemon.$pri" -- "$*" 2>/dev/null || true
    fi
}

pk_now() {
    date +%s
}

pk_mode_only() {
    local m
    m=$(stat -c '%a' "$1" 2>/dev/null) || m=$(stat -f '%Lp' "$1" 2>/dev/null) || m=""
    printf '%s' "${m:-0}"
}

pk_owner_uid() {
    local u
    u=$(stat -c '%u' "$1" 2>/dev/null) || u=$(stat -f '%u' "$1" 2>/dev/null) || u=""
    printf '%s' "${u:-x}"
}

# 有没有"真的能弹框的用户会话"？
# 判定条件（三条同时满足）：
#   Class=user      → 排除 greetd 的 Class=greeter（greeter 阶段 = 不响应）
#   State=active    → 排除 online/closing（切换用户时不该抢事件）
#   Type=x11|wayland→ 排除纯 tty 登录（没有显示层，弹不出确认框）
# loginctl 缺失或出错 → 返回 1（= 没有会话 → 不响应，安全侧）。
pk_sessions_available() {
    local ids id out cls type state line
    command -v loginctl >/dev/null 2>&1 || return 1
    ids=$(loginctl list-sessions --no-legend 2>/dev/null | awk '{print $1}') || return 1
    [ -n "$ids" ] || return 1
    for id in $ids; do
        out=$(loginctl show-session "$id" -p Class -p Type -p State 2>/dev/null) || continue
        cls=""
        type=""
        state=""
        while IFS= read -r line; do
            case "$line" in
            Class=*) cls="${line#Class=}" ;;
            Type=*) type="${line#Type=}" ;;
            State=*) state="${line#State=}" ;;
            esac
        done <<PKSHOWSESSION
$out
PKSHOWSESSION
        [ "$cls" = user ] || continue
        [ "$state" = active ] || continue
        case "$type" in
        x11 | wayland) return 0 ;;
        esac
    done
    return 1
}

pk_sessions_available_flag() {
    case "${MING_POWER_KEY_SESSION_AVAILABLE:-auto}" in
    1 | yes | true)
        printf '1'
        return 0
        ;;
    0 | no | false)
        printf '0'
        return 0
        ;;
    esac
    if pk_sessions_available; then
        printf '1'
    else
        printf '0'
    fi
}

pk_read_last_notify() {
    local f v=""
    f="$PK_STATE_DIR/$PK_LAST_NOTIFY_NAME"
    [ -r "$f" ] && v=$(cat "$f" 2>/dev/null)
    case "$v" in '' | *[!0-9]*) v=0 ;; esac
    printf '%s' "$v"
}

pk_record_notify() {
    printf '%s\n' "$1" >"$PK_STATE_DIR/$PK_LAST_NOTIFY_NAME" 2>/dev/null ||
        pk_log warning "无法写入去抖时间戳：$PK_STATE_DIR/$PK_LAST_NOTIFY_NAME"
}

# 建目录 + 校验。失败返回 1（调用方据此丢弃事件）。
pk_prepare_dirs() {
    local me
    me=$(id -u)

    if [ ! -d "$PK_RUN_DIR" ]; then
        mkdir -m 0755 -p "$PK_RUN_DIR" 2>/dev/null || return 1
    fi
    if [ ! -d "$PK_STATE_DIR" ]; then
        mkdir -m 0700 -p "$PK_STATE_DIR" 2>/dev/null || return 1
    fi
    [ -d "$PK_RUN_DIR" ] || return 1
    [ -d "$PK_STATE_DIR" ] || return 1

    # 请求目录：属主必须是 root 或当前用户（root 在真机上），且组/其他人不可写。
    [ "$(pk_owner_uid "$PK_RUN_DIR")" = "$me" ] || return 1
    pk_mode_bit "$(pk_mode_only "$PK_RUN_DIR")" 0022 && return 1
    # 私有状态目录：组/其他人有任何权限位 → 去抖时间戳可被篡改 → 拒绝工作。
    [ "$(pk_owner_uid "$PK_STATE_DIR")" = "$me" ] || return 1
    pk_mode_bit "$(pk_mode_only "$PK_STATE_DIR")" 0077 && return 1
    return 0
}

# 从真实文件系统填 PK_*（不判定）。
pk_collect() {
    local ev="${1:-}" me mode
    me=$(id -u)

    pk_reset
    PK_EVENT="$ev"
    PK_EVENT_SANITIZED=$(pk_sanitize_event "$ev")
    PK_NOW="${MING_POWER_KEY_NOW:-$(pk_now)}"
    PK_DEBOUNCE_SECS="${MING_POWER_KEY_DEBOUNCE_SECS:-$PK_DEBOUNCE_SECS_DEFAULT}"
    PK_SESSION_AVAILABLE=$(pk_sessions_available_flag)
    PK_REQUEST_PATH="$PK_RUN_DIR/$PK_REQUEST_NAME"

    [ "$(pk_owner_uid "$PK_RUN_DIR")" = "$me" ] && PK_DIR_OWNER_OK=1
    mode=$(pk_mode_only "$PK_RUN_DIR")
    pk_mode_bit "$mode" 0022 || PK_DIR_MODE_OK=1

    if [ "$(pk_owner_uid "$PK_STATE_DIR")" = "$me" ]; then
        pk_mode_bit "$(pk_mode_only "$PK_STATE_DIR")" 0077 || PK_STATE_OK=1
    fi

    PK_LAST_NOTIFY=$(pk_read_last_notify)
    return 0
}

# 原子写请求文件：同目录临时文件 → chmod 0644 → rename。
# rename 不跟随末级符号链接，会话读到的永远是完整的一行。
pk_write_request() {
    local payload="${1:-}" tmp
    tmp="$PK_REQUEST_PATH.tmp.$$"
    if ! printf '%s\n' "$payload" >"$tmp" 2>/dev/null; then
        rm -f "$tmp" 2>/dev/null
        return 1
    fi
    if ! chmod 0644 "$tmp" 2>/dev/null; then
        rm -f "$tmp" 2>/dev/null
        return 1
    fi
    if ! mv -f "$tmp" "$PK_REQUEST_PATH" 2>/dev/null; then
        rm -f "$tmp" 2>/dev/null
        return 1
    fi
    return 0
}

# acpid 调用的入口。**成功路径的最后一个动作是"写一行文本"。**
pk_notify() {
    local ev="${1:-}" payload

    if ! pk_prepare_dirs; then
        pk_log warning "请求目录 ${PK_RUN_DIR} / ${PK_STATE_DIR} 不可用或权限不安全，丢弃本次电源键事件（不做任何动作）"
        return 0
    fi

    pk_collect "$ev"
    if ! pk_decide; then
        pk_log info "丢弃电源键事件（reason=${PK_REASON}, event='${PK_EVENT_SANITIZED}'），不做任何动作"
        return 0
    fi

    payload=$(pk_request_payload "$PK_NOW" "$PK_EVENT_SANITIZED")
    if [ "${#payload}" -gt "$PK_MAX_REQUEST_BYTES" ]; then
        pk_log warning "请求内容超过 ${PK_MAX_REQUEST_BYTES} 字节，丢弃本次事件"
        return 0
    fi
    if ! pk_write_request "$payload"; then
        pk_log err "写入 ${PK_REQUEST_PATH} 失败，事件已丢弃"
        return 1
    fi
    # 先落去抖时间戳再记日志：即使日志写失败也不允许重复交付。
    pk_record_notify "$PK_NOW"
    pk_log info "已通知用户会话：电源键按下（${PK_REQUEST_PATH}）；未执行任何电源动作"
    return 0
}

# 只判定不写：排障用（`ming-power-key status`）。**不建目录、不写文件。**
pk_status() {
    local ev="${1:-button/power PBTN 00000080 00000000}"
    if [ ! -d "$PK_RUN_DIR" ] || [ ! -d "$PK_STATE_DIR" ]; then
        printf 'dirs: missing (%s / %s) —— 下次启动由 tmpfiles 创建；status 不创建\n' \
            "$PK_RUN_DIR" "$PK_STATE_DIR"
        return 1
    fi
    pk_collect "$ev"
    pk_decide
    printf 'event=%s kind=%s verdict=%s reason=%s session_available=%s now=%s last_notify=%s debounce=%ss\n' \
        "'${PK_EVENT_SANITIZED}'" "$(pk_event_kind "$ev")" "$PK_VERDICT" "$PK_REASON" \
        "$PK_SESSION_AVAILABLE" "$PK_NOW" "$PK_LAST_NOTIFY" "$PK_DEBOUNCE_SECS"
    printf 'action=none（本脚本永远不执行电源动作；唯一副作用是写 %s）\n' "$PK_REQUEST_PATH"
    return 0
}

# 从 settings.json 取 power.power_key（扁平点分键或嵌套对象两种形态）。
# 只用于 `plan` 诊断；解析失败返回 1（调用方按契约默认 ask 处理）。
pk_read_setting() {
    local file="${1:-}" key
    [ -n "$file" ] && [ -r "$file" ] || return 1
    key=$(LC_ALL=C awk '
        { buf = buf $0 }
        END {
            if (match(buf, /"power\.power_key"[ \t\r\n]*:[ \t\r\n]*"[A-Za-z]+"/)) {
                s = substr(buf, RSTART, RLENGTH)
                sub(/.*:[ \t\r\n]*"/, "", s); sub(/"$/, "", s); print s; exit
            }
            if (match(buf, /"power_key"[ \t\r\n]*:[ \t\r\n]*"[A-Za-z]+"/)) {
                s = substr(buf, RSTART, RLENGTH)
                sub(/.*:[ \t\r\n]*"/, "", s); sub(/"$/, "", s); print s; exit
            }
        }' "$file" 2>/dev/null)
    [ -n "$key" ] || return 1
    printf '%s' "$key"
}

# 诊断：按 settings.json 算出会话侧会做什么（只读，不改任何状态）。
pk_plan() {
    local file="${1:-}" setting intent
    if [ -z "$file" ]; then
        file="${HOME:-/root}/.config/ming/settings.json"
    fi
    if setting=$(pk_read_setting "$file"); then
        intent=$(pk_intent_from_setting "$setting")
        printf 'settings=%s power.power_key=%s intent=%s system_side=deliver_only\n' \
            "$file" "$setting" "$intent"
    else
        intent=$(pk_intent_from_setting "")
        printf 'settings=%s power.power_key=(default) intent=%s system_side=deliver_only\n' \
            "$file" "$intent"
    fi
    return 0
}

pk_usage() {
    cat >&2 <<'USAGE'
用法：
  ming-power-key notify "<acpid 事件串>"   # acpid 规则调用（只通知会话，绝不关机）
  ming-power-key status [事件串]           # 只判定不写（排障）
  ming-power-key plan [settings.json]      # 按 power.power_key 四档算会话侧意图
  ming-power-key version
环境变量（排障/测试用）：
  MING_POWER_KEY_RUN_DIR=DIR              请求目录（默认 /run/ming-power）
  MING_POWER_KEY_STATE_DIR=DIR            私有状态目录（默认 /run/ming-power-state）
  MING_POWER_KEY_DEBOUNCE_SECS=N          去抖窗口（默认 3）
  MING_POWER_KEY_NOW=EPOCH                覆盖"现在"（测试用）
  MING_POWER_KEY_SESSION_AVAILABLE=0|1    覆盖会话探测（测试用）
USAGE
}

pk_main() {
    set -uo pipefail
    umask 022

    case "${1:-}" in
    notify)
        shift
        pk_notify "${1:-}"
        return $?
        ;;
    status)
        shift
        pk_status "${1:-}"
        return $?
        ;;
    plan)
        shift
        pk_plan "${1:-}"
        return $?
        ;;
    version)
        printf '%s 1.0\n' "$PK_TAG"
        return 0
        ;;
    *)
        pk_usage
        return 64
        ;;
    esac
}

# 只在"被执行"时跑 main；被测试脚本 source 时只导出上面的函数。
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    pk_main "$@"
fi
