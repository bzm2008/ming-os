#!/usr/bin/env bash
# 职责：greeter 关机/重启请求的**消费者**（以 root 运行的 systemd 单元）。
#
# ── 它补上的是哪条断链 ──────────────────────────────────────────────
# desktop/greeter/src/greeter-power.c（原子写、0600）会产出：
#     /run/ming/greeter-shutdown-request   内容 "shutdown\n"
#     /run/ming/greeter-reboot-request     内容 "reboot\n"
# 在本次改动之前**全仓没有任何消费者**，所以用户点"关机"后 greeter 只能诚实
# 地显示"请求已记录，但系统没有响应。请长按电源键关机。"。本脚本就是消费者：
# 把"请求文件"变成真的 `systemctl poweroff/reboot`。
#
# ── 契约依据（先说清楚：这套文件机制是**自研**的，冻结契约里没有规定它）──
# · docs/design/ming-desktop-ipc-summary.md §8 判断 4：
#     "关机/重启/注销/挂起只有 ming-session 能执行。并且必须带 token（除锁屏与
#      挂起）。"
#   greeter 阶段**没有** ming-session（见 desktop/session/prototype/FINDINGS.md:96-99，
#   greeter 是无特权用户、由 greetd 起）。因此本单元是 greeter 阶段唯一被授权把
#   "电源请求"变成"电源动作"的执行者 —— 即"greeter 阶段的 ming-session"。
# · docs/design/ming-desktop-dbus-api.md:492 明说 polkit 交互在 greeter 阶段不可用，
#   所以 greeter 不能直接调 logind 的 Manager.PowerOff。请求文件是唯一通路。
# · 已检索确认：契约（docs/design/*.md）**没有**规定 `/run/ming/greeter-*-request`
#   的格式、属主、消费语义、速率限制或清理责任；`/run/ming` 只被 update socket
#   （`/run/ming/update.sock`）提到过。因此下列语义全部由本单元自定，
#   并由 assets/ming-greeter-power-test.sh 固定（判定逻辑的 20+ 条单测）。
#
# ── 设计要点（为什么这样防）─────────────────────────────────────────
# 1. systemd.path 监听（不是 inotify 轮询、不是循环）：`.path` 天然"文件出现才
#    触发"，零轮询、零常驻进程；`inotifywait` 在镜像里不保证存在（03_desktop.sh:6772
#    还要 `command -v` 探测），所以不选它。
#    父目录 `/run/ming` 不存在时 systemd 会 watch 最近的存在祖先（src/core/path.c
#    path_spec_watch(): ENOENT → `incomplete` → 只装父目录的 IN_CREATE/IN_MOVED_TO），
#    目录一出现就重新布防；打包侧另有 tmpfiles.d 保证它每次启动就存在。
# 2. **文件必须被无条件消费（删除）**。systemd 在触发的服务退出后会
#    `path_enter_waiting(from_trigger_notify=true)` 重新 `path_check_good()`；
#    文件还在就会立刻再触发 → 无限循环。本脚本每条路径都删除请求文件。
# 3. 先"认领"再判定：`rename()` 把请求文件搬进 root-only 的私有目录
#    `/run/ming-greeter-power/claimed`（同一 tmpfs，原子）。rename 不跟随末级符号
#    链接，搬进去之后任何非 root 进程都无法再替换该目录项 —— 这就是 O_NOFOLLOW
#    语义的等价保证（比"open 时加 O_NOFOLLOW"更强：连 lstat→open 的窗口都没有）。
# 4. 判定逻辑（gp_decide）是**纯函数**，输入全部来自参数/全局变量，不碰文件系统，
#    因此不需要 root 就能单测（见 assets/ming-greeter-power-test.sh）。
#
# 负责人：ming-os 基础系统（本单元以 root 身份关机，任何放宽都要先过单测）

GP_TAG="ming-greeter-power"

# 请求目录：由 greeter 侧或 tmpfiles.d 创建；本脚本**不**创建它（避免用错的
# 属主/权限造出 /run/ming）。
GP_RUN_DIR="${MING_GREETER_POWER_RUN_DIR:-/run/ming}"
# 私有状态目录：0700 root:root。速率限制时间戳与"已认领"文件都在这里 ——
# 绝不能放在 greeter 组可写的 /run/ming 里，否则请求方可以篡改速率限制。
GP_STATE_DIR="${MING_GREETER_POWER_STATE_DIR:-/run/ming-greeter-power}"
GP_SYSTEMCTL="${MING_GREETER_POWER_SYSTEMCTL:-/usr/bin/systemctl}"
GP_DRY_RUN="${MING_GREETER_POWER_DRY_RUN:-0}"

GP_RATE_SECS_DEFAULT="${MING_GREETER_POWER_RATE_SECS:-20}"
# 残留窗口：超过这个年龄的请求视为"用户意图已过期"（greeter 自己只等 20s，
# 见 GREETER_POWER_RESPONSE_TIMEOUT_MS）。本单元正常由 .path 立刻触发，
# 只有"服务被停掉/后启动"时才会看到陈旧文件 —— 那时绝不能补一刀关机。
GP_STALE_SECS_DEFAULT="${MING_GREETER_POWER_STALE_SECS:-120}"
# greeter 写的是 "shutdown\n"/"reboot\n"，7~9 字节。给到 64 是给手写排障留余量，
# 同时保证读进内存的东西是有界的。
GP_MAX_REQUEST_BYTES=64

# ==================================================================
# 一、纯判定逻辑（无副作用、不碰文件系统、可在 macOS 上单测）
# ==================================================================

# kind → 文件名 token / 内容 token。非法 kind 返回非 0。
gp_kind_token() {
    case "${1:-}" in
    shutdown) printf 'shutdown' ;;
    reboot)   printf 'reboot' ;;
    *)        return 1 ;;
    esac
}

# 复位所有判定输入。测试里每个用例前调用。
gp_reset() {
    GP_KIND=""
    GP_EXISTS=0
    GP_OWNER_UID=""
    GP_ALLOWED_UIDS="0"
    GP_IS_SYMLINK=0
    GP_IS_REGULAR=1
    GP_FILE_MODE=600
    GP_DIR_MODE=""
    GP_DIR_GID=""
    GP_ALLOWED_GIDS="0"
    GP_LAST_EXEC=0
    GP_NOW=0
    GP_SIZE=0
    GP_CONTENT=""
    GP_RATE_SECS="$GP_RATE_SECS_DEFAULT"
    GP_VERDICT=""
    GP_REASON=""
}

gp_set_verdict() {
    GP_VERDICT="$1"
    GP_REASON="$2"
}

# 八进制权限位测试：gp_mode_bit 770 0020 → 0 表示"组可写"。
# 用 `0$m` 让 bash 按八进制解析；先吃掉一个前导 0 以免 `00$m` 这种写法歧义。
gp_mode_bit() {
    local m="${1:-0}" b="${2:-0}"
    m="${m#0}"; [ -n "$m" ] || m=0
    b="${b#0}"; [ -n "$b" ] || b=0
    (( (0$m & 0$b) != 0 ))
}

# 空格分隔的 uid 列表里有没有 want。
gp_uid_allowed() {
    local want="${1:-}" one
    [ -n "$want" ] || return 1
    for one in ${GP_ALLOWED_UIDS:-0}; do
        [ "$one" = "$want" ] && return 0
    done
    return 1
}

# 目录组可写时，组必须是 root(0) 或 greeter 相关的组。
# 理由：/run/ming 若 0775 root:root，只有 root 组能往里造文件，而文件属主检查
# 仍然生效，所以不构成伪造面；真正危险的是"任意第三方组可写"。
gp_gid_allowed() {
    local want="${1:-}" one
    [ -n "$want" ] || return 1
    for one in ${GP_ALLOWED_GIDS:-0}; do
        [ "$one" = "$want" ] && return 0
    done
    return 1
}

# 内容比对：容忍尾部 \n 与 \r（greeter 写 "shutdown\n"；手写排障可能没有换行）。
gp_content_matches() {
    local kind="${1:-}" content="${2:-}" want nl cr
    want=$(gp_kind_token "$kind") || return 1
    nl=$'\n'
    cr=$'\r'
    while :; do
        case "$content" in
        *"$nl") content="${content%"$nl"}" ;;
        *"$cr") content="${content%"$cr"}" ;;
        *) break ;;
        esac
    done
    [ "$content" = "$want" ]
}

# 该不该把某个残留请求删掉。0 = 删，1 = 留着。
gp_should_cleanup() {
    local mtime="${1:-0}" now="${2:-0}" stale="${3:-$GP_STALE_SECS_DEFAULT}"
    case "$mtime" in '' | *[!0-9]*) return 1 ;; esac
    case "$now" in '' | *[!0-9]*) return 1 ;; esac
    case "$stale" in '' | *[!0-9]*) stale="$GP_STALE_SECS_DEFAULT" ;; esac
    [ "$mtime" -gt 0 ] || return 1
    [ "$now" -ge "$mtime" ] || return 1
    [ $((now - mtime)) -gt "$stale" ]
}

# 核心判定。输入全部来自 GP_* ；输出 GP_VERDICT + GP_REASON。
#   EXECUTE → 返回 0   （可以执行）
#   DENY    → 返回 1   （拒绝，并删掉请求文件）
#   NOOP    → 返回 2   （无事可做：文件不存在）
# 顺序是刻意的：先排除"根本不是我们要的文件"的形状问题，再看授权，
# 最后才看"能不能执行"的时间/速率条件。
gp_decide() {
    local now last rate

    GP_VERDICT=""
    GP_REASON=""

    gp_kind_token "${GP_KIND:-}" >/dev/null || { gp_set_verdict DENY bad_kind; return 1; }

    if [ "${GP_EXISTS:-0}" != 1 ]; then
        gp_set_verdict NOOP absent
        return 2
    fi

    # ① 符号链接：绝不解引用。指向 /etc/shadow 的请求文件与"关机"毫无关系。
    if [ "${GP_IS_SYMLINK:-0}" = 1 ]; then
        gp_set_verdict DENY symlink
        return 1
    fi

    # ② 必须是普通文件。FIFO 会让 root 永久阻塞在 read 上，设备文件更糟。
    if [ "${GP_IS_REGULAR:-1}" != 1 ]; then
        gp_set_verdict DENY not_regular
        return 1
    fi

    # ③ 属主白名单：root 或 greeter 用户。同 uid 的其他进程伪造请求到此为止。
    gp_uid_allowed "${GP_OWNER_UID:-}" || { gp_set_verdict DENY bad_owner; return 1; }

    # ④ 请求文件本身不能组/其他可写：否则别人可以改写一个合法请求的内容。
    if gp_mode_bit "${GP_FILE_MODE:-600}" 0022; then
        gp_set_verdict DENY file_writable_by_others
        return 1
    fi

    # ⑤ 目录世界可写 = 任何本地用户都能伪造一次关机。
    if gp_mode_bit "${GP_DIR_MODE:-0}" 0002; then
        gp_set_verdict DENY dir_world_writable
        return 1
    fi

    # ⑥ 目录组可写时，组必须是 root 或 greeter。
    if gp_mode_bit "${GP_DIR_MODE:-0}" 0020; then
        gp_gid_allowed "${GP_DIR_GID:-}" || { gp_set_verdict DENY dir_group_writable_foreign; return 1; }
    fi

    # ⑦ 大小：1..GP_MAX_REQUEST_BYTES。0 字节 = 半截文件；过大 = 不是我们写的。
    case "${GP_SIZE:-0}" in
    '' | *[!0-9]*) gp_set_verdict DENY bad_size; return 1 ;;
    esac
    if [ "${GP_SIZE:-0}" -lt 1 ] || [ "${GP_SIZE:-0}" -gt "$GP_MAX_REQUEST_BYTES" ]; then
        gp_set_verdict DENY bad_size
        return 1
    fi

    # ⑧ 内容必须正好是 kind token（容忍尾部换行）。
    gp_content_matches "${GP_KIND:-}" "${GP_CONTENT:-}" || { gp_set_verdict DENY bad_content; return 1; }

    # ⑨ 速率限制：**按类型分开**。shutdown 刚执行过不该拦 reboot。
    # 注意用 ${GP_NOW-}（而不是 :-）：空值必须走到 bad_clock，而不是被当成 0。
    now="${GP_NOW-}"
    last="${GP_LAST_EXEC-0}"
    rate="${GP_RATE_SECS:-$GP_RATE_SECS_DEFAULT}"
    case "$now" in '' | *[!0-9]*) gp_set_verdict DENY bad_clock; return 1 ;; esac
    case "$last" in '' | *[!0-9]*) last=0 ;; esac
    case "$rate" in '' | *[!0-9]*) rate="$GP_RATE_SECS_DEFAULT" ;; esac
    # now < last 说明时钟被回拨：不拦（否则一次 NTP 纠偏就能把电源按钮永久锁死）。
    if [ "$last" -gt 0 ] && [ "$now" -ge "$last" ] && [ $((now - last)) -lt "$rate" ]; then
        gp_set_verdict DENY rate_limited
        return 1
    fi

    gp_set_verdict EXECUTE ok
    return 0
}

# ==================================================================
# 二、真机侧采集 / 认领 / 执行（需要 Linux + root，不做单测）
# ==================================================================

gp_log() {
    local pri="${1:-info}"
    shift
    printf '%s[%s] %s\n' "$GP_TAG" "$pri" "$*" >&2
    # stderr 已经进 journald（单元的 StandardError=journal 是默认值）；
    # logger 是给"脱离 systemd 手工跑"的情况兜底，失败不影响主流程。
    if command -v logger >/dev/null 2>&1; then
        logger -t "$GP_TAG" -p "daemon.$pri" -- "$*" 2>/dev/null || true
    fi
}

gp_now() {
    date +%s
}

# lstat 三项（**不解引用**）。GNU 优先，BSD 兜底 —— 让 macOS 上也能跑采集逻辑。
gp_stat3() {
    stat -c '%u %a %s' "$1" 2>/dev/null || stat -f '%u %Lp %z' "$1" 2>/dev/null
}

gp_mtime() {
    stat -c '%Y' "$1" 2>/dev/null || stat -f '%m' "$1" 2>/dev/null
}

gp_dir_gid() {
    stat -c '%g' "$1" 2>/dev/null || stat -f '%g' "$1" 2>/dev/null
}

# 允许的属主：root + greeter 用户（如果存在）。
gp_allowed_uids() {
    local uids="0" g
    g=$(id -u greeter 2>/dev/null) || g=""
    [ -n "$g" ] && uids="$uids $g"
    printf '%s' "$uids"
}

# 允许的组：root + greeter 组 + greeter 用户的主组。
gp_allowed_gids() {
    local gids="0" g
    g=$(getent group greeter 2>/dev/null | cut -d: -f3) || g=""
    [ -n "$g" ] && gids="$gids $g"
    g=$(id -g greeter 2>/dev/null) || g=""
    [ -n "$g" ] && gids="$gids $g"
    printf '%s' "$gids"
}

gp_last_exec_file() {
    printf '%s/last-%s' "$GP_STATE_DIR" "$1"
}

gp_read_last_exec() {
    local f v=""
    f=$(gp_last_exec_file "$1")
    [ -r "$f" ] && v=$(cat "$f" 2>/dev/null)
    case "$v" in '' | *[!0-9]*) v=0 ;; esac
    printf '%s' "$v"
}

gp_record_exec() {
    local f
    f=$(gp_last_exec_file "$1")
    printf '%s\n' "$2" >"$f" 2>/dev/null || gp_log warning "无法写入速率限制时间戳：$f"
}

# 私有目录：不存在就 0700 建，存在就**校验**属主与权限（防篡改）。
# 不用 `install -o root -g root`：chown 需要 CAP_CHOWN，而本单元刻意清空了
# capability 集合；目录由 root 自己创建，属主天然是 root，无需 chown。
gp_ensure_private_dir() {
    local d="$1" owner
    if [ ! -e "$d" ]; then
        mkdir -m 0700 "$d" 2>/dev/null || return 1
    fi
    [ -d "$d" ] || return 1
    owner=$(stat -c '%u' "$d" 2>/dev/null) || owner=$(stat -f '%u' "$d" 2>/dev/null) || owner=""
    [ "${owner:-x}" = "$(id -u)" ] || return 1
    # 组/其他人有任何权限位 → 速率限制状态与认领目录可被篡改 → 拒绝工作。
    gp_mode_bit "$(gp_mode_only "$d")" 0077 && return 1
    return 0
}

# 私有目录。注意 /run/ming 不在这里创建（它属于 greeter 侧 / tmpfiles.d）。
gp_prepare_dirs() {
    [ -d "$GP_RUN_DIR" ] || return 1
    gp_ensure_private_dir "$GP_STATE_DIR" || return 1
    gp_ensure_private_dir "$GP_STATE_DIR/claimed" || return 1
    return 0
}

# 清理 greeter 崩溃后留下的旧请求（否则本单元后启动会补一刀关机）。
gp_cleanup_stale() {
    local now f mtime
    now=$(gp_now)
    for f in "$GP_RUN_DIR/greeter-shutdown-request" "$GP_RUN_DIR/greeter-reboot-request"; do
        { [ -e "$f" ] || [ -L "$f" ]; } || continue
        mtime=$(gp_mtime "$f")
        if gp_should_cleanup "$mtime" "$now" "$GP_STALE_SECS_DEFAULT"; then
            gp_log warning "清理残留请求 ${f}（mtime=${mtime:-?} now=$now 超过 ${GP_STALE_SECS_DEFAULT}s，不执行）"
            rm -f "$f" 2>/dev/null || gp_log err "无法删除残留请求 $f"
        fi
    done
}

# 从真实文件系统填 GP_*。$1=kind $2=要读的文件（通常是已认领的私有副本）
gp_collect() {
    local kind="$1" file="$2" fields uid mode size content=""

    gp_reset
    GP_KIND="$kind"
    GP_ALLOWED_UIDS=$(gp_allowed_uids)
    GP_ALLOWED_GIDS=$(gp_allowed_gids)
    GP_NOW=$(gp_now)
    GP_RATE_SECS="$GP_RATE_SECS_DEFAULT"
    GP_LAST_EXEC=$(gp_read_last_exec "$kind")
    GP_DIR_MODE=$(gp_mode_only "$GP_RUN_DIR")
    GP_DIR_GID=$(gp_dir_gid "$GP_RUN_DIR")

    if [ ! -e "$file" ] && [ ! -L "$file" ]; then
        GP_EXISTS=0
        return 0
    fi

    GP_EXISTS=1

    # 符号链接优先判：`-L` 检查 + 后续 rename 不跟随末级链接 = O_NOFOLLOW 语义。
    if [ -L "$file" ]; then
        GP_IS_SYMLINK=1
        fields=$(gp_stat3 "$file")
        GP_OWNER_UID=${fields%% *}
        GP_SIZE=0
        GP_CONTENT=""
        return 0
    fi

    if [ ! -f "$file" ]; then
        # 目录 / FIFO / 设备 / socket：不是我们写的东西。
        GP_IS_REGULAR=0
        fields=$(gp_stat3 "$file")
        GP_OWNER_UID=${fields%% *}
        GP_SIZE=0
        GP_CONTENT=""
        return 0
    fi

    fields=$(gp_stat3 "$file")
    uid=${fields%% *}
    fields=${fields#* }
    mode=${fields%% *}
    size=${fields#* }
    GP_OWNER_UID="$uid"
    GP_FILE_MODE="${mode:-0}"
    GP_SIZE="${size:-0}"

    # 只有大小合法才读内容（有界读；反正已经认领到 root-only 目录里）。
    case "$GP_SIZE" in
    '' | *[!0-9]*) GP_CONTENT="" ;;
    *)
        if [ "$GP_SIZE" -ge 1 ] && [ "$GP_SIZE" -le "$GP_MAX_REQUEST_BYTES" ]; then
            content=$(cat "$file" 2>/dev/null) || content=""
        fi
        GP_CONTENT="$content"
        ;;
    esac
    return 0
}

# 只取权限位（八进制，去掉前导 0），给 gp_mode_bit 用。
gp_mode_only() {
    local m
    m=$(stat -c '%a' "$1" 2>/dev/null) || m=$(stat -f '%Lp' "$1" 2>/dev/null) || m=""
    printf '%s' "${m:-0}"
}

gp_execute() {
    local kind="$1" verb out rc
    case "$kind" in
    shutdown) verb=poweroff ;;
    reboot)   verb=reboot ;;
    *) return 2 ;;
    esac

    if [ "$GP_DRY_RUN" = 1 ]; then
        gp_log info "DRY-RUN：本应执行 $GP_SYSTEMCTL --no-block $verb"
        return 0
    fi
    if [ ! -x "$GP_SYSTEMCTL" ]; then
        gp_log err "找不到可执行的 systemctl：${GP_SYSTEMCTL}（关机请求无法执行）"
        return 1
    fi

    gp_log info "执行 $GP_SYSTEMCTL --no-block ${verb}（请求已通过全部校验）"
    out=$("$GP_SYSTEMCTL" --no-block "$verb" 2>&1)
    rc=$?
    [ -n "$out" ] && gp_log info "systemctl 输出：$out"
    if [ "$rc" -ne 0 ]; then
        gp_log err "$GP_SYSTEMCTL --no-block $verb 失败（rc=${rc}）"
        return 1
    fi
    return 0
}

gp_cleanup_on_exit() {
    if [ -n "${GP_CLAIMED:-}" ]; then
        rm -f "$GP_CLAIMED" 2>/dev/null || true
        GP_CLAIMED=""
    fi
}

# 消费一个请求。返回 0 表示"处理完毕"（含拒绝），非 0 表示自身出错。
gp_consume() {
    local kind="$1" token path claimed rc

    token=$(gp_kind_token "$kind") || { gp_log err "未知请求类型：$kind"; return 2; }

    if [ ! -d "$GP_RUN_DIR" ]; then
        gp_log info "$GP_RUN_DIR 不存在（greeter 从未写过请求），无事可做"
        return 0
    fi
    if ! gp_prepare_dirs; then
        # 私有状态目录被动了手脚（属主/权限不对）→ 硬失败并留痕，绝不"静默跳过"。
        gp_log err "私有状态目录 ${GP_STATE_DIR} 不可用或权限不安全，拒绝消费请求"
        return 1
    fi

    gp_cleanup_stale

    path="$GP_RUN_DIR/greeter-$token-request"
    if [ ! -e "$path" ] && [ ! -L "$path" ]; then
        gp_log info "$path 不存在，无事可做"
        return 0
    fi

    # 认领：rename 是原子且**不跟随末级符号链接**的，所以之后没人能再替换它。
    claimed="$GP_STATE_DIR/claimed/$token.$(gp_now).$$"
    if ! mv -f "$path" "$claimed" 2>/dev/null; then
        gp_log info "$path 已被另一个实例认领或已消失，跳过"
        return 0
    fi
    GP_CLAIMED="$claimed"

    gp_collect "$kind" "$claimed"
    gp_decide
    rc=$?

    case "$rc" in
    2)
        gp_log info "$path 在认领过程中消失，无事可做"
        gp_cleanup_on_exit
        return 0
        ;;
    1)
        # 拒绝也必须删除：否则 .path 会在服务退出后立刻再次触发 → 死循环。
        gp_log warning "拒绝 $kind 请求（${path}）：${GP_REASON}；已丢弃请求文件"
        gp_cleanup_on_exit
        return 0
        ;;
    esac

    # 先落速率限制再执行：即使 systemctl 卡住也不允许同类型请求再来一次。
    gp_record_exec "$kind" "$GP_NOW"
    if ! gp_execute "$kind"; then
        gp_log err "$kind 请求已通过校验但执行失败，见上面的 systemctl 输出"
        gp_cleanup_on_exit
        return 1
    fi
    gp_cleanup_on_exit
    return 0
}

# 只判定不执行：排障用（`ming-greeter-power status`）。
gp_status() {
    local kind path
    for kind in shutdown reboot; do
        path="$GP_RUN_DIR/greeter-$kind-request"
        gp_collect "$kind" "$path"
        gp_decide
        printf '%s: %s %s\n' "$kind" "$GP_VERDICT" "$GP_REASON"
    done
    return 0
}

gp_usage() {
    cat >&2 <<'USAGE'
用法：
  ming-greeter-power consume <shutdown|reboot>   # systemd 单元调用
  ming-greeter-power status                      # 只判定不执行（排障）
  ming-greeter-power version
环境变量（排障/测试用）：
  MING_GREETER_POWER_DRY_RUN=1        只记录"本应执行什么"，不真的关机
  MING_GREETER_POWER_RATE_SECS=N      同类型请求的速率限制窗口（默认 20）
  MING_GREETER_POWER_STALE_SECS=N     残留请求的过期窗口（默认 120）
USAGE
}

gp_main() {
    set -uo pipefail
    trap gp_cleanup_on_exit EXIT

    case "${1:-}" in
    consume)
        shift
        gp_consume "${1:-}"
        return $?
        ;;
    status)
        gp_status
        return $?
        ;;
    version)
        printf '%s 1.0\n' "$GP_TAG"
        return 0
        ;;
    *)
        gp_usage
        return 64
        ;;
    esac
}

# 只在"被执行"时跑 main；被测试脚本 source 时只导出上面的函数。
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    gp_main "$@"
fi
