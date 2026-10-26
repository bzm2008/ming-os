#!/usr/bin/env bash
# 单测：assets/ming-greeter-power.sh 的**判定逻辑**（gp_decide / gp_should_cleanup /
# gp_content_matches / gp_mode_bit）。
#
# 为什么这些测试不需要 root、不需要 systemd、甚至能在 macOS 上跑：
#   gp_decide 是纯函数 —— 输入全部是 GP_* 变量（文件路径、属主、是否符号链接、
#   目录权限、上次执行时间、现在时间、大小、内容），输出是
#   GP_VERDICT ∈ {EXECUTE,DENY,NOOP} + GP_REASON，返回码 0/1/2。
#   它不 stat、不 open、不 rm、不 exec。真机侧的采集/认领/执行（gp_collect /
#   gp_consume / gp_execute）**故意**不在这里测：那部分必须真 systemd + 真 root。
#
# 用法：bash assets/ming-greeter-power-test.sh
# 退出码：0 全绿 / 1 有失败

set -u

HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=ming-greeter-power.sh
. "$HERE/ming-greeter-power.sh" || {
    echo "无法 source $HERE/ming-greeter-power.sh" >&2
    exit 1
}

n=0
pass=0
fail=0

# ── 一个"完全合法的 shutdown 请求"基线。每个用例从它出发只改一处。 ──
gp_base() {
    gp_reset
    GP_KIND=shutdown
    GP_EXISTS=1
    GP_OWNER_UID=0
    GP_ALLOWED_UIDS="0 995"
    GP_IS_SYMLINK=0
    GP_IS_REGULAR=1
    GP_FILE_MODE=600
    GP_DIR_MODE=770
    GP_DIR_GID=995
    GP_ALLOWED_GIDS="0 995"
    GP_LAST_EXEC=0
    GP_NOW=1000000
    GP_SIZE=9
    GP_CONTENT=shutdown
    GP_RATE_SECS=20
}

gp_base_reboot() {
    gp_base
    GP_KIND=reboot
    GP_SIZE=7
    GP_CONTENT=reboot
}

# expect <名字> <期望判定> <期望原因> <期望返回码>
expect() {
    local name="$1" want_v="$2" want_r="$3" want_rc="$4" rc
    n=$((n + 1))
    gp_decide
    rc=$?
    if [ "$GP_VERDICT" = "$want_v" ] && [ "$GP_REASON" = "$want_r" ] && [ "$rc" -eq "$want_rc" ]; then
        pass=$((pass + 1))
        printf 'ok   %2d  %-46s %s/%s rc=%d\n' "$n" "$name" "$GP_VERDICT" "$GP_REASON" "$rc"
    else
        fail=$((fail + 1))
        printf 'FAIL %2d  %-46s want=%s/%s rc=%d  got=%s/%s rc=%d\n' \
            "$n" "$name" "$want_v" "$want_r" "$want_rc" "$GP_VERDICT" "$GP_REASON" "$rc"
    fi
}

# expect_bool <名字> <实际返回码> <期望返回码>
expect_bool() {
    local name="$1" got="$2" want="$3"
    n=$((n + 1))
    if [ "$got" -eq "$want" ]; then
        pass=$((pass + 1))
        printf 'ok   %2d  %-46s rc=%d\n' "$n" "$name" "$got"
    else
        fail=$((fail + 1))
        printf 'FAIL %2d  %-46s want rc=%d got rc=%d\n' "$n" "$name" "$want" "$got"
    fi
}

echo "== gp_decide：正向 =="
gp_base
expect "① 正常 shutdown 请求（root 属主，目录 0770 root:greeter）" EXECUTE ok 0

gp_base_reboot
expect "② 正常 reboot 请求" EXECUTE ok 0

gp_base
GP_OWNER_UID=995
expect "③ 属主是 greeter 用户（白名单内）" EXECUTE ok 0

gp_base
GP_DIR_MODE=755
GP_DIR_GID=0
expect "④ 目录 0755 root:root（组不可写，无需判组）" EXECUTE ok 0

gp_base
GP_DIR_MODE=770
GP_DIR_GID=0
expect "⑤ 目录 0770 root:root（root 组可写，不算外来组）" EXECUTE ok 0

gp_base
GP_CONTENT="$(printf 'shutdown\r')"
expect "⑥ 内容带 CRLF（容忍 \\r\\n）" EXECUTE ok 0

gp_base
GP_SIZE=64
GP_CONTENT=shutdown
expect "⑦ 大小正好等于上限 64 字节" EXECUTE ok 0

echo
echo "== gp_decide：拒绝 =="
gp_base
GP_OWNER_UID=1000
expect "⑧ 属主不对（uid 1000 的普通用户伪造）" DENY bad_owner 1

gp_base
GP_IS_SYMLINK=1
GP_OWNER_UID=0
expect "⑨ 是符号链接（指向 /etc/shadow 之类）" DENY symlink 1

gp_base
GP_IS_REGULAR=0
expect "⑩ 不是普通文件（FIFO/目录/设备）" DENY not_regular 1

gp_base
GP_DIR_MODE=777
expect "⑪ 目录世界可写（任何本地用户都能伪造）" DENY dir_world_writable 1

gp_base
GP_DIR_MODE=770
GP_DIR_GID=1000
expect "⑫ 目录组可写且组是外来组（gid 1000）" DENY dir_group_writable_foreign 1

gp_base
GP_FILE_MODE=666
expect "⑬ 请求文件本身组/其他可写（内容可被改写）" DENY file_writable_by_others 1

gp_base
GP_SIZE=0
GP_CONTENT=""
expect "⑭ 大小 0 字节（半截文件）" DENY bad_size 1

gp_base
GP_SIZE=65
GP_CONTENT=shutdown
expect "⑮ 大小 65 字节（超过上限）" DENY bad_size 1

gp_base
GP_SIZE=12
GP_CONTENT="rm -rf /"
expect "⑯ 内容异常（不是 shutdown/reboot token）" DENY bad_content 1

gp_base
GP_KIND="poweroff"
expect "⑰ 非法 kind（不在 shutdown/reboot 之内）" DENY bad_kind 1

echo
echo "== gp_decide：速率限制（按类型分开）=="
gp_base
GP_LAST_EXEC=999995
GP_NOW=1000000
GP_RATE_SECS=20
expect "⑱ 5 秒前刚关过机 → 速率限制内" DENY rate_limited 1

gp_base
GP_LAST_EXEC=999979
GP_NOW=1000000
GP_RATE_SECS=20
expect "⑲ 21 秒前关过机 → 速率限制外" EXECUTE ok 0

gp_base
GP_LAST_EXEC=999980
GP_NOW=1000000
GP_RATE_SECS=20
expect "⑳ 正好 20 秒（>= 窗口边界即放行）" EXECUTE ok 0

gp_base_reboot
GP_LAST_EXEC=0
GP_NOW=1000000
GP_RATE_SECS=20
expect "㉑ shutdown 刚执行过，reboot 不受影响（不互相干扰）" EXECUTE ok 0

[ "$(gp_last_exec_file shutdown)" != "$(gp_last_exec_file reboot)" ]
expect_bool "㉑b 速率限制状态按类型分文件（reboot 读不到 shutdown 的时间戳）" $? 0

gp_base_reboot
GP_LAST_EXEC=999999
GP_NOW=1000000
GP_RATE_SECS=20
expect "㉑c reboot 自己也刚执行过 → 同样被限制" DENY rate_limited 1

gp_base
GP_LAST_EXEC=1000500
GP_NOW=1000000
GP_RATE_SECS=20
expect "㉒ 时钟回拨（last > now）不永久锁死" EXECUTE ok 0

gp_base
GP_NOW=""
expect "㉓ 时钟不可读（now 非数字）" DENY bad_clock 1

echo
echo "== gp_decide：无事可做 =="
gp_base
GP_EXISTS=0
expect "㉔ 文件不存在 → 不动作" NOOP absent 2

gp_base
GP_EXISTS=0
GP_KIND=reboot
expect "㉕ reboot 文件不存在 → 不动作" NOOP absent 2

echo
echo "== gp_should_cleanup：清理残留 =="
gp_should_cleanup 100 500 120
expect_bool "㉖ mtime 400s 前（超过 120s 窗口）→ 应清理" $? 0
gp_should_cleanup 400 500 120
expect_bool "㉗ mtime 100s 前（窗口内）→ 保留" $? 1
gp_should_cleanup 380 500 120
expect_bool "㉘ mtime 正好 120s → 保留（严格大于才清理）" $? 1
gp_should_cleanup 0 500 120
expect_bool "㉙ mtime 未知（0）→ 不清理" $? 1
gp_should_cleanup 600 500 120
expect_bool "㉚ mtime 在未来（时钟回拨）→ 不清理" $? 1
gp_should_cleanup "" "" ""
expect_bool "㉛ 参数缺失 → 不清理（不误删）" $? 1

echo
echo "== 纯辅助函数 =="
gp_mode_bit 770 0020
expect_bool "㉜ 0770 组可写位识别" $? 0
gp_mode_bit 755 0020
expect_bool "㉝ 0755 组可写位不误报" $? 1
gp_mode_bit 777 0002
expect_bool "㉞ 0777 世界可写位识别" $? 0
gp_mode_bit 0 0002
expect_bool "㉟ 权限位 0 不误报" $? 1

gp_content_matches shutdown "$(printf 'shutdown\n')"
expect_bool "㊱ 内容 'shutdown\\n' 匹配" $? 0
gp_content_matches reboot "$(printf 'shutdown\n')"
expect_bool "㊲ reboot 文件里写 shutdown → 不匹配" $? 1
gp_content_matches shutdown "shutdown "
expect_bool "㊳ 尾随空格不匹配（只容忍 \\n/\\r）" $? 1

gp_kind_token shutdown >/dev/null
expect_bool "㊴ kind_token shutdown 合法" $? 0
gp_kind_token bogus >/dev/null 2>&1
expect_bool "㊵ kind_token bogus 非法" $? 1

echo
echo "== 端到端 smoke：认领 / 消费一次 / 速率限制 / 残留清理（DRY-RUN，不需要 root）=="
SMOKE_ROOT=$(mktemp -d 2>/dev/null) || SMOKE_ROOT=""
if [ -z "$SMOKE_ROOT" ] || [ ! -d "$SMOKE_ROOT" ]; then
    echo "  ⏭  跳过（mktemp 不可用）"
else
    GP_RUN_DIR="$SMOKE_ROOT/run-ming"
    GP_STATE_DIR="$SMOKE_ROOT/state"
    GP_DRY_RUN=1
    # 本段只验证"认领 → 消费 → 速率限制 → 清理"的**接线**，不验证属主策略
    # （那是上面 ⑧ ⑨ ⑪ ⑫ ⑬ 的职责）。macOS 上无法造出 root 属主的文件，
    # 所以把"允许的属主/组"临时收窄成当前用户 —— 只影响这一段。
    gp_allowed_uids() { printf '0 %s' "$(id -u)"; }
    gp_allowed_gids() { printf '0 %s' "$(id -g)"; }
    mkdir -p "$GP_RUN_DIR" && chmod 700 "$GP_RUN_DIR"

    req="$GP_RUN_DIR/greeter-shutdown-request"
    printf 'shutdown\n' >"$req"
    chmod 600 "$req"

    out=$(gp_consume shutdown 2>&1)
    expect_bool "㊶ 合法请求被认领并进入 DRY-RUN 执行" $? 0
    case "$out" in
    *DRY-RUN*) expect_bool "㊷ 日志里出现 DRY-RUN（真的走到了执行分支）" 0 0 ;;
    *) expect_bool "㊷ 日志里出现 DRY-RUN（真的走到了执行分支）" 1 0 ;;
    esac
    { [ ! -e "$req" ] && [ ! -L "$req" ]; }
    expect_bool "㊸ 请求文件已被消费（一次只消费一次）" $? 0
    [ -s "$GP_STATE_DIR/last-shutdown" ]
    expect_bool "㊹ 已记录 shutdown 的执行时间戳" $? 0
    [ -z "$(ls -A "$GP_STATE_DIR/claimed" 2>/dev/null)" ]
    expect_bool "㊺ 认领目录没有残留" $? 0

    printf 'shutdown\n' >"$req"
    chmod 600 "$req"
    out=$(gp_consume shutdown 2>&1)
    case "$out" in
    *rate_limited*) expect_bool "㊻ 立刻再来一次 → 速率限制拒绝" 0 0 ;;
    *) expect_bool "㊻ 立刻再来一次 → 速率限制拒绝" 1 0 ;;
    esac
    [ ! -e "$req" ]
    expect_bool "㊼ 被拒绝的请求也必须删除（否则 .path 会死循环触发）" $? 0

    printf 'shutdown\n' >"$req"
    chmod 600 "$req"
    touch -t 200001010000 "$req" 2>/dev/null || true
    out=$(gp_consume shutdown 2>&1)
    [ ! -e "$req" ]
    expect_bool "㊽ 残留（mtime 2000 年）请求被清理，不执行关机" $? 0
    case "$out" in
    *清理残留*) expect_bool "㊾ 清理动作写进了日志" 0 0 ;;
    *) expect_bool "㊾ 清理动作写进了日志" 1 0 ;;
    esac

    ln -s /etc/passwd "$GP_RUN_DIR/greeter-reboot-request" 2>/dev/null
    out=$(gp_consume reboot 2>&1)
    [ ! -e "$GP_RUN_DIR/greeter-reboot-request" ] && [ ! -L "$GP_RUN_DIR/greeter-reboot-request" ]
    expect_bool "㊿ 符号链接请求被拒绝并移除（目标文件未被解引用）" $? 0
    [ -s /etc/passwd ]
    expect_bool "⑤① /etc/passwd 安然无恙（没有被读/写/删）" $? 0

    out=$(gp_status 2>/dev/null)
    case "$out" in
    *"shutdown: NOOP absent"*) expect_bool "⑤② status 子命令对不存在的请求报 NOOP" 0 0 ;;
    *) expect_bool "⑤② status 子命令对不存在的请求报 NOOP" 1 0 ;;
    esac

    # 私有状态目录被改成组/其他人可访问 → 必须硬失败（不静默跳过）。
    chmod 0755 "$GP_STATE_DIR"
    printf 'shutdown\n' >"$req"
    chmod 600 "$req"
    out=$(gp_consume shutdown 2>&1)
    rc=$?
    expect_bool "⑤③ 私有状态目录权限被放宽 → 拒绝工作（硬失败）" "$rc" 1
    chmod 0700 "$GP_STATE_DIR"

    case "$SMOKE_ROOT" in
    /var/folders/* | /tmp/* | /private/var/folders/*)
        rm -rf -- "$SMOKE_ROOT"
        ;;
    *)
        echo "  ⚠ 未清理 ${SMOKE_ROOT}（不在白名单临时路径下）" >&2
        ;;
    esac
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
