/* 职责：ming-session 生命周期决策的纯逻辑单测（cmocka）。覆盖 de-ming-2650
 *       的三条 P1 缺陷里**可离线验证**的部分：
 *
 *       缺陷 1（hibernate 假成功）：后端选择顺序
 *         logind 可用 → 先 logind；不可用 → sysfs(/sys/power/state=disk)；
 *         都不可用 → 计划为空 → 归约结果必须是 FAILED（绝不能是 OK）。
 *       缺陷 2（logout 不清子进程）：停止顺序
 *         先 stop_children 再 request_exit；漏掉任一步必须被检出。
 *       缺陷 2b（无进程组管理）：信号目标
 *         子进程自成组时用 -pgid；组未知时退化单 pid；**永不**产出 -1。
 *       缺陷 3（阻塞 accept 停摆）：帧读取超时
 *         用真 socketpair 验证 recv_frame_ex 在无数据时按超时返回
 *         MING_IPC_RECV_TIMEOUT，且耗时远小于监督周期。
 *
 *       这些用例不依赖 X、不依赖真组件、不依赖 logind。真休眠/真进程组回收
 *       仍需 Linux 真机（见交付说明的补跑清单）。
 * 契约：docs/design/ming-desktop-ipc-summary.md §2.5
 * 状态：de-ming-2650 P1 修复
 */
#define _POSIX_C_SOURCE 200809L   /* clock_gettime / CLOCK_MONOTONIC */

#include <setjmp.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <sys/socket.h>
#include <unistd.h>

#include <cmocka.h>

#include "session-ipc.h"
#include "session-lifecycle.h"

/* ------------------------------------------------------------------ */
/* 缺陷 1：休眠后端选择顺序                                             */
/* ------------------------------------------------------------------ */

/* logind 可用 → 第一个后端必须是 logind（它是唯一会协调 inhibitor /
 * 会话状态的路径；sysfs 只作兜底）。 */
static void test_hibernate_plan_prefers_logind(void **state)
{
    (void)state;
    ming_power_availability avail = { .logind = true, .sysfs_disk = false };
    ming_power_plan plan = ming_hibernate_plan(&avail);
    assert_int_equal(plan.count, 1);
    assert_int_equal(plan.order[0], MING_POWER_BACKEND_LOGIND);
}

/* logind 可用 + sysfs 可用 → 两条都在计划里，且 logind 在前。 */
static void test_hibernate_plan_logind_then_sysfs(void **state)
{
    (void)state;
    ming_power_availability avail = { .logind = true, .sysfs_disk = true };
    ming_power_plan plan = ming_hibernate_plan(&avail);
    assert_int_equal(plan.count, 2);
    assert_int_equal(plan.order[0], MING_POWER_BACKEND_LOGIND);
    assert_int_equal(plan.order[1], MING_POWER_BACKEND_SYSFS_DISK);
    assert_string_equal(ming_power_backend_name(plan.order[0]), "logind");
    assert_string_equal(ming_power_backend_name(plan.order[1]), "sysfs-disk");
}

/* logind 不可用（容器 / 无 dbus-send）→ 只剩 sysfs 兜底。 */
static void test_hibernate_plan_sysfs_when_no_logind(void **state)
{
    (void)state;
    ming_power_availability avail = { .logind = false, .sysfs_disk = true };
    ming_power_plan plan = ming_hibernate_plan(&avail);
    assert_int_equal(plan.count, 1);
    assert_int_equal(plan.order[0], MING_POWER_BACKEND_SYSFS_DISK);
}

/* 两个后端都不可用 → 空计划；归约必须是 FAILED（不是假成功）。 */
static void test_hibernate_plan_none_when_all_unavailable(void **state)
{
    (void)state;
    ming_power_availability avail = { .logind = false, .sysfs_disk = false };
    ming_power_plan plan = ming_hibernate_plan(&avail);
    assert_int_equal(plan.count, 0);
    bool ok[2] = { false, false };
    assert_int_equal(ming_power_reduce(&plan, ok), POWER_ACTION_FAILED);
    assert_int_equal(ming_power_reduce(&plan, NULL), POWER_ACTION_FAILED);
}

/* avail == NULL（探测失败）必须按"全不可用"处理：fail closed。 */
static void test_hibernate_plan_null_availability_fails_closed(void **state)
{
    (void)state;
    ming_power_plan plan = ming_hibernate_plan(NULL);
    assert_int_equal(plan.count, 0);
    bool ok[2] = { true, true }; /* 即使调用方乱报成功也不认 */
    assert_int_equal(ming_power_reduce(&plan, ok), POWER_ACTION_FAILED);
}

/* 归约：第一个后端成功 → OK；只有第二个成功 → 也 OK；全失败 → FAILED。 */
static void test_hibernate_reduce_semantics(void **state)
{
    (void)state;
    ming_power_availability avail = { .logind = true, .sysfs_disk = true };
    ming_power_plan plan = ming_hibernate_plan(&avail);
    assert_int_equal(plan.count, 2);

    bool both_failed[2] = { false, false };
    assert_int_equal(ming_power_reduce(&plan, both_failed), POWER_ACTION_FAILED);

    bool logind_ok[2] = { true, false };
    assert_int_equal(ming_power_reduce(&plan, logind_ok), POWER_ACTION_OK);

    bool only_sysfs_ok[2] = { false, true };
    assert_int_equal(ming_power_reduce(&plan, only_sysfs_ok), POWER_ACTION_OK);

    /* NULL 计划 / NULL 结果数组一律 FAILED（防御，不给假成功留缝）。 */
    assert_int_equal(ming_power_reduce(NULL, logind_ok), POWER_ACTION_FAILED);
    assert_int_equal(ming_power_reduce(&plan, NULL), POWER_ACTION_FAILED);
}

/* ------------------------------------------------------------------ */
/* 缺陷 2：登出顺序（先 stop_all_children 再置退出标志）                 */
/* ------------------------------------------------------------------ */

typedef struct {
    ming_logout_step seq[8];
    int              n;
} logout_spy;

static void spy_stop_children(void *ud)
{
    logout_spy *s = (logout_spy *)ud;
    if (s->n < (int)(sizeof(s->seq) / sizeof(s->seq[0])))
        s->seq[s->n++] = MING_LOGOUT_STEP_STOP_CHILDREN;
}

static void spy_request_exit(void *ud)
{
    logout_spy *s = (logout_spy *)ud;
    if (s->n < (int)(sizeof(s->seq) / sizeof(s->seq[0])))
        s->seq[s->n++] = MING_LOGOUT_STEP_REQUEST_EXIT;
}

/* 核心断言：两步都执行了，且**停止在前、置标志在后**。
 * 顺序反了 → 主循环可能先看到标志退出，子进程变孤儿继续跑 →
 * 下次登录撞 EXIT_ALREADY_WM。 */
static void test_logout_stops_children_before_exit_flag(void **state)
{
    (void)state;
    logout_spy spy;
    memset(&spy, 0, sizeof(spy));
    const ming_logout_ops ops = {
        .stop_children = spy_stop_children,
        .request_exit  = spy_request_exit,
    };
    assert_true(ming_logout_run(&ops, &spy));
    assert_int_equal(spy.n, 2);
    assert_int_equal(spy.seq[0], MING_LOGOUT_STEP_STOP_CHILDREN);
    assert_int_equal(spy.seq[1], MING_LOGOUT_STEP_REQUEST_EXIT);
    assert_string_equal(ming_logout_step_name(spy.seq[0]), "stop-children");
    assert_string_equal(ming_logout_step_name(spy.seq[1]), "request-exit");
}

/* 停止子进程必须**恰好调用一次**（重复 stop 会在宽限期里白等两轮，
 * 也可能把刚重启的组件又杀掉）。 */
static void test_logout_stops_children_exactly_once(void **state)
{
    (void)state;
    logout_spy spy;
    memset(&spy, 0, sizeof(spy));
    const ming_logout_ops ops = {
        .stop_children = spy_stop_children,
        .request_exit  = spy_request_exit,
    };
    (void)ming_logout_run(&ops, &spy);
    int stops = 0, exits = 0;
    for (int i = 0; i < spy.n; i++) {
        if (spy.seq[i] == MING_LOGOUT_STEP_STOP_CHILDREN)
            stops++;
        else if (spy.seq[i] == MING_LOGOUT_STEP_REQUEST_EXIT)
            exits++;
    }
    assert_int_equal(stops, 1);
    assert_int_equal(exits, 1);
}

/* 漏掉 stop_children（= 把 do_logout 里那行注释掉的等价形态）：
 * 编排必须报告不完整 —— 这是"缺陷 2 复发"能被检出的闸门。 */
static void test_logout_missing_stop_children_is_detected(void **state)
{
    (void)state;
    logout_spy spy;
    memset(&spy, 0, sizeof(spy));
    const ming_logout_ops broken = {
        .stop_children = NULL,      /* ← 变异：漏掉清理子进程 */
        .request_exit  = spy_request_exit,
    };
    assert_false(ming_logout_run(&broken, &spy));
    assert_int_equal(spy.n, 1);     /* 只有置标志被执行 */
    assert_int_equal(spy.seq[0], MING_LOGOUT_STEP_REQUEST_EXIT);

    /* ops 整个为 NULL 也不能崩，且必须报不完整。 */
    assert_false(ming_logout_run(NULL, &spy));
}

/* ------------------------------------------------------------------ */
/* 缺陷 2b：进程组信号目标                                              */
/* ------------------------------------------------------------------ */

/* 子进程 setpgid(0,0) 之后 pgid == pid → 必须用组信号 -pgid，
 * 这样组件自己 fork 的孙进程也会被收掉。 */
static void test_kill_target_uses_process_group(void **state)
{
    (void)state;
    assert_true(ming_child_pgid_usable(4242, 4242));
    assert_int_equal(ming_child_kill_target(4242, 4242), -4242);
    assert_int_equal(ming_child_kill_target(1, 1), 1); /* pid 1 不加组信号 */
}

/* pgid 未知（0）/ 与 pid 不一致 / 非法 → 退化单 pid。
 * 关键：**永不为 -1**（-1 = 杀掉所有进程，包括会话自己和 sshd）。 */
static void test_kill_target_falls_back_when_pgid_unknown(void **state)
{
    (void)state;
    assert_false(ming_child_pgid_usable(4242, 0));
    assert_int_equal(ming_child_kill_target(4242, 0), 4242);

    assert_false(ming_child_pgid_usable(4242, 99)); /* 组归属不一致 */
    assert_int_equal(ming_child_kill_target(4242, 99), 4242);

    assert_false(ming_child_pgid_usable(4242, -1));
    assert_int_equal(ming_child_kill_target(4242, -1), 4242);

    /* 没有子进程 → 0，调用方据此跳过 kill(2)。 */
    assert_int_equal(ming_child_kill_target(0, 0), 0);
    assert_int_equal(ming_child_kill_target(-5, -5), 0);

    /* 穷举一遍：任何输入都不许产出 -1（-1 = 杀掉所有进程，包括会话自己
     * 和同一台机器上的 sshd）。合法结果只有三种：0（无子进程）、
     * 正数 pid（退化单打）、-pgid（组信号）。 */
    const pid_t pids[] = { 0, 1, 2, 100, 4242 };
    const pid_t pgids[] = { -1, 0, 1, 2, 100, 4242, 9999 };
    for (size_t i = 0; i < sizeof(pids) / sizeof(pids[0]); i++) {
        for (size_t j = 0; j < sizeof(pgids) / sizeof(pgids[0]); j++) {
            pid_t t = ming_child_kill_target(pids[i], pgids[j]);
            assert_true(t != -1);
            bool legal = (t == 0) || (t == pids[i]) || (t == -pgids[j]);
            assert_true(legal);
        }
    }
}

/* ------------------------------------------------------------------ */
/* 缺陷 3：帧读取必须超时（不能一个客户端卡住整个会话）                   */
/* ------------------------------------------------------------------ */

static int64_t mono_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* 连上但不发帧的对端：recv_frame_ex 必须按超时返回 TIMEOUT，
 * 且耗时接近超时值（远小于 10s 监督周期）。以前这里是裸 read()，
 * 永久阻塞 → supervise_once() 再也不执行。 */
static void test_recv_frame_times_out_on_silent_peer(void **state)
{
    (void)state;
    int sv[2];
    assert_int_equal(socketpair(AF_UNIX, SOCK_STREAM, 0, sv), 0);

    ming_ipc_recv_status st = MING_IPC_RECV_OK;
    int64_t t0 = mono_ms();
    char *frame = ming_ipc_recv_frame_ex(sv[0], 120, &st);
    int64_t elapsed = mono_ms() - t0;

    assert_null(frame);
    assert_int_equal(st, MING_IPC_RECV_TIMEOUT);
    assert_true(elapsed >= 100);   /* 真的等过 */
    assert_true(elapsed < 3000);   /* 但绝没有永久阻塞 */

    close(sv[0]);
    close(sv[1]);
}

/* 对端连上就关：必须快速返回 PEER_CLOSED（不是超时，也不阻塞）。 */
static void test_recv_frame_detects_peer_closed(void **state)
{
    (void)state;
    int sv[2];
    assert_int_equal(socketpair(AF_UNIX, SOCK_STREAM, 0, sv), 0);
    close(sv[1]); /* 对端立刻关闭 */

    ming_ipc_recv_status st = MING_IPC_RECV_OK;
    int64_t t0 = mono_ms();
    char *frame = ming_ipc_recv_frame_ex(sv[0], 500, &st);
    int64_t elapsed = mono_ms() - t0;

    assert_null(frame);
    assert_int_equal(st, MING_IPC_RECV_PEER_CLOSED);
    assert_true(elapsed < 400); /* 不能等到超时才发现对端走了 */

    close(sv[0]);
}

/* 正常一帧仍必须读通（超时改造不能把正常路径改坏）。 */
static void test_recv_frame_still_reads_normal_frame(void **state)
{
    (void)state;
    int sv[2];
    assert_int_equal(socketpair(AF_UNIX, SOCK_STREAM, 0, sv), 0);
    const char *payload = "{\"type\":\"ping\"}";
    assert_int_equal(ming_ipc_send_frame(sv[1], payload), 0);

    ming_ipc_recv_status st = MING_IPC_RECV_OK;
    char *frame = ming_ipc_recv_frame_ex(sv[0], 500, &st);
    assert_non_null(frame);
    assert_int_equal(st, MING_IPC_RECV_OK);
    assert_string_equal(frame, payload);
    free(frame);

    close(sv[0]);
    close(sv[1]);
}

/* 非法长度前缀（0 / 超 4MiB）→ BAD_FRAME，不 malloc 巨块、不阻塞。 */
static void test_recv_frame_rejects_bad_length_prefix(void **state)
{
    (void)state;
    int sv[2];
    assert_int_equal(socketpair(AF_UNIX, SOCK_STREAM, 0, sv), 0);
    const unsigned char zero_hdr[4] = { 0, 0, 0, 0 };
    assert_int_equal((int)write(sv[1], zero_hdr, sizeof(zero_hdr)), 4);

    ming_ipc_recv_status st = MING_IPC_RECV_OK;
    char *frame = ming_ipc_recv_frame_ex(sv[0], 500, &st);
    assert_null(frame);
    assert_int_equal(st, MING_IPC_RECV_BAD_FRAME);

    close(sv[0]);
    close(sv[1]);
}

/* ------------------------------------------------------------------ */
/* 源码契约：main.c 里必须真的接上这三处（防"改了纯逻辑层但没接线"）        */
/* ------------------------------------------------------------------ */

/* 纯逻辑层的用例能证明"编排是对的"，但证明不了 main.c 真的调了它。
 * 这三条读 ../src/main.c 的源码文本做断言 —— 它们的作用正是**在
 * main.c 无法链接的环境里**（macOS 没有 SO_PEERCRED/sys/reboot.h，
 * Linux 构建机 gpuhome 又可能余额不足停机）抓住"回调被注释掉"这种变异。
 *
 * 这是补充手段，不是替代：真编译 + 真运行仍需 Linux 真机（见补跑清单）。 */

static char *read_source_file(const char *rel, size_t *len_out)
{
    /* 源码目录来源优先级：
     *   1. MING_SESSION_SRC_DIR 环境变量（本地/临时 harness 用，便于对
     *      **变异副本**跑同一套用例）；
     *   2. 编译期 -DMING_SESSION_SRC_DIR（meson 注入，CI/真机构建用）；
     *   3. "../src"（从构建目录直接跑时的兜底）。 */
    const char *dir = getenv("MING_SESSION_SRC_DIR");
#ifdef MING_SESSION_SRC_DIR
    if (dir == NULL || dir[0] == '\0')
        dir = MING_SESSION_SRC_DIR;
#endif
    char path[1024];
    snprintf(path, sizeof(path), "%s/%s", dir != NULL ? dir : "../src", rel);
    FILE *f = fopen(path, "rb");
    if (f == NULL)
        return NULL;
    if (fseek(f, 0, SEEK_END) != 0) {
        fclose(f);
        return NULL;
    }
    long n = ftell(f);
    if (n <= 0) {
        fclose(f);
        return NULL;
    }
    rewind(f);
    char *buf = malloc((size_t)n + 1);
    if (buf == NULL) {
        fclose(f);
        return NULL;
    }
    size_t got = fread(buf, 1, (size_t)n, f);
    fclose(f);
    buf[got] = '\0';
    if (len_out != NULL)
        *len_out = got;
    return buf;
}

/* 返回 s 里 needle 第一次出现的位置；跳过以 // 或 # 开头的注释行里出现的那种
 * 情况做不到（太脆），但这里断言的是**带分号/赋值的实调用形态**，
 * 注释掉之后文本里会多出块注释起始符，形态就对不上了。 */
static const char *find_live(const char *s, const char *needle)
{
    const char *p = s;
    while ((p = strstr(p, needle)) != NULL) {
        /* 检查本行前面没有块注释起始符（行内注释）：取行首。 */
        const char *line = p;
        while (line > s && line[-1] != '\n')
            line--;
        const char *c = line;
        while (c < p && (*c == ' ' || *c == '\t'))
            c++;
        bool commented = (c[0] == '/' && c[1] == '*') || (c[0] == '/' && c[1] == '/');
        if (!commented)
            return p;
        p++;
    }
    return NULL;
}

/* 缺陷 2：do_logout 里必须真的接上 stop_children 回调。
 * 变异（把 .stop_children = logout_stop_children 注释掉）→ 本用例红。 */
static void test_source_do_logout_wires_stop_children(void **state)
{
    (void)state;
    char *src = read_source_file("main.c", NULL);
    assert_non_null(src);

    /* 1) do_logout 函数体里出现 ming_logout_run(...) */
    const char *fn = strstr(src, "static void do_logout(void)");
    assert_non_null(fn);
    const char *fn_end = strstr(fn, "\n}\n");
    assert_non_null(fn_end);
    size_t body_len = (size_t)(fn_end - fn);
    char *body = malloc(body_len + 1);
    assert_non_null(body);
    memcpy(body, fn, body_len);
    body[body_len] = '\0';

    assert_non_null(find_live(body, "ming_logout_run(&ops, NULL)"));
    /* 2) 回调赋值必须存在且未被注释掉 */
    assert_non_null(find_live(body, ".stop_children = logout_stop_children"));
    assert_non_null(find_live(body, ".request_exit  = logout_request_exit"));
    free(body);
    free(src);
}

/* 缺陷 1：do_hibernate 必须真的调 logind Hibernate 与 sysfs 写入，
 * 且 IPC 分支必须按结果返回 ok/Failed（不能无条件 ok）。 */
static void test_source_do_hibernate_calls_backends(void **state)
{
    (void)state;
    char *src = read_source_file("main.c", NULL);
    assert_non_null(src);

    const char *fn = strstr(src, "static power_action_result do_hibernate(void)");
    assert_non_null(fn);
    const char *fn_end = strstr(fn, "\n}\n");
    assert_non_null(fn_end);
    size_t body_len = (size_t)(fn_end - fn);
    char *body = malloc(body_len + 1);
    assert_non_null(body);
    memcpy(body, fn, body_len);
    body[body_len] = '\0';

    /* 真后端调用（不是只记日志）。 */
    assert_non_null(find_live(body, "logind_call(\"Hibernate\", &rc)"));
    assert_non_null(find_live(body, "sysfs_hibernate_request(diag, sizeof(diag))"));
    /* 先锁屏再休眠：do_lock() 必须出现在两个后端调用之前。 */
    const char *lock_at = find_live(body, "do_lock();");
    assert_non_null(lock_at);
    assert_true(lock_at < find_live(body, "logind_call(\"Hibernate\", &rc)"));
    /* 失败必须归约为 FAILED（不是假成功）。 */
    assert_non_null(find_live(body, "return POWER_ACTION_FAILED;"));
    free(body);

    /* IPC 分支：hibernate 必须按结果回 ok / os.ming.Error.Failed。
     * 注意 "case MING_METHOD_HIBERNATE:" 在 main.c 里出现三次（方法名表、
     * 危险方法表、真正的分发），所以必须从 ipc_serve_once 里往后找。 */
    const char *serve = strstr(src, "static void ipc_serve_once(void)");
    assert_non_null(serve);
    const char *disp = strstr(serve, "case MING_METHOD_HIBERNATE:");
    assert_non_null(disp);
    const char *disp_end = strstr(disp, "case MING_METHOD_SUSPEND:");
    assert_non_null(disp_end);
    size_t dlen = (size_t)(disp_end - disp);
    char *dbody = malloc(dlen + 1);
    assert_non_null(dbody);
    memcpy(dbody, disp, dlen);
    dbody[dlen] = '\0';
    assert_non_null(find_live(dbody, "do_hibernate() == POWER_ACTION_OK"));
    assert_non_null(find_live(dbody, "ming_ipc_format_error(\"Failed\""));
    free(dbody);
    free(src);
}

/* 缺陷 2b / 缺陷 3：进程组与超时都必须在源码里真的接上。 */
static void test_source_process_group_and_nonblocking_accept(void **state)
{
    (void)state;
    char *proc = read_source_file("session-proc.c", NULL);
    assert_non_null(proc);
    /* setpgid 在 fork 之后、exec 之前（子进程侧）+ 父进程侧各一次。 */
    assert_non_null(find_live(proc, "(void)setpgid(0, 0);"));
    assert_non_null(find_live(proc, "setpgid(pid, pid)"));
    /* stop 走进程组信号。 */
    assert_non_null(find_live(proc, "ming_child_kill_target(child->pid, child->pgid)"));
    free(proc);

    char *main_src = read_source_file("main.c", NULL);
    assert_non_null(main_src);
    /* listen fd 设 O_NONBLOCK，且 EAGAIN 被当作正常。 */
    assert_non_null(find_live(main_src, "fl | O_NONBLOCK"));
    assert_non_null(find_live(main_src, "errno == EAGAIN || errno == EWOULDBLOCK"));
    /* 读帧带超时 + 超时事件名。 */
    assert_non_null(find_live(main_src,
                              "ming_ipc_recv_frame_ex(fd, MING_SESSION_IPC_READ_TIMEOUT_MS"));
    assert_non_null(find_live(main_src, "\"ipc-read-timeout\""));
    free(main_src);
}

/* 契约 §0.5 的接线检查：uid+pid 双条件必须真的接在 main.c 的 IPC 路径上。
 * 这里断言的是**实调用形态**（带分号/赋值），把调用注释掉就会失败 ——
 * 防止"纯逻辑层写好了、main.c 还在用旧的 uid 闸门"这种半截交付。 */
static void test_source_ipc_uses_uid_and_pid_gate(void **state)
{
    (void)state;
    char *main_src = read_source_file("main.c", NULL);
    assert_non_null(main_src);

    /* 判定走 session-peers.c 的双条件函数（uid + pid），不是只传 uid。
     * 断言**调用点**（ipc_serve_once 里的那一行），不是函数定义 —— 只匹配
     * 定义的话，把调用点改回 uid-only 也照样通过（实测踩过这个坑）。 */
    assert_non_null(find_live(main_src,
                              "ming_peer_auth auth = ipc_peer_authorize(&cred);"));
    assert_non_null(find_live(main_src, "bool authorized = (auth == MING_PEER_AUTH_OK);"));
    /* 旧的弱校验（"uid 对就放行"）必须彻底消失 —— 契约点名排除它。 */
    assert_null(strstr(main_src, "return uid == getuid() || uid == 0;"));
    assert_null(strstr(main_src, "ipc_peer_authorized(cred.uid)"));

    /* spawn 成功后 pid 入集合；收尸后 pid 出集合。 */
    assert_non_null(find_live(main_src, "peers_add_pid(c->pid, s->name);"));
    assert_non_null(find_live(main_src, "peers_remove_pid(p, ming_component_table(NULL)[i].name);"));
    /* 会话退出删文件。 */
    assert_non_null(find_live(main_src, "peers_shutdown();"));
    free(main_src);

    /* 原子写必须在文件层真的用 .tmp + rename。 */
    char *peers_src = read_source_file("session-peers.c", NULL);
    assert_non_null(peers_src);
    assert_non_null(find_live(peers_src, "snprintf(tmp, sizeof(tmp), \"%s.tmp\", path);"));
    assert_non_null(find_live(peers_src, "if (rename(tmp, path) != 0)"));
    assert_non_null(find_live(peers_src, "if (fchmod(fd, 0600) != 0)"));
    free(peers_src);
}

/* 空闲检测 / 自动锁屏 / 息屏的**接线检查**（de-ming-2650 P0）。
 *
 * 纯逻辑已经在 tests/test-idle.c 里覆盖到边界；这里断言的是
 * "策略写好了、main.c 真的接上了"—— 否则会出现"单测全绿但功能不存在"
 * 的半截交付（本仓库踩过：probe 恒真、hibernate 假成功）。
 *
 * 断言三件事：
 *   1) idle_tick() 在 main 的监督循环里被真的调用（不是只定义）
 *   2) IDLE_LOCK / IDLE_SUSPEND 复用已有的 do_lock() / do_suspend()
 *   3) 有活动时**恢复** DPMS（unblank）与撤销变暗（dim false） */
static void test_source_idle_engine_wired(void **state)
{
    (void)state;
    char *src = read_source_file("main.c", NULL);
    assert_non_null(src);

    /* 1) tick 在监督循环里被调用（实调用形态，带分号）。 */
    assert_non_null(find_live(src, "idle_tick();"));
    /* 退出路径必须收尾（DPMS 交还 On + 背光还原）。 */
    assert_non_null(find_live(src, "idle_shutdown();"));
    /* 首次打开失败 → 只记一次日志并停用（优雅降级）。 */
    assert_non_null(find_live(src, "\"idle-unavailable\""));

    /* 2) 动作复用已有函数，而不是另写一套锁屏/挂起。 */
    const char *sysfn = strstr(src, "static void idle_apply_system(idle_action_t action)");
    assert_non_null(sysfn);
    const char *sysend = strstr(sysfn, "\n}\n");
    assert_non_null(sysend);
    size_t slen = (size_t)(sysend - sysfn);
    char *sysbody = malloc(slen + 1);
    assert_non_null(sysbody);
    memcpy(sysbody, sysfn, slen);
    sysbody[slen] = '\0';
    assert_non_null(find_live(sysbody, "do_lock();"));
    assert_non_null(find_live(sysbody, "do_suspend()"));
    /* 挂起失败不能假装成功，也不能重试（重试会反复锁屏）。 */
    assert_non_null(find_live(sysbody, "do_suspend() != POWER_ACTION_OK"));
    free(sysbody);

    /* 3) 有活动时必须恢复：DPMS on + 撤销变暗。 */
    const char *restfn = strstr(src, "static void idle_restore_display(idle_action_t prev)");
    assert_non_null(restfn);
    const char *restend = strstr(restfn, "\n}\n");
    assert_non_null(restend);
    size_t rlen = (size_t)(restend - restfn);
    char *restbody = malloc(rlen + 1);
    assert_non_null(restbody);
    memcpy(restbody, restfn, rlen);
    restbody[rlen] = '\0';
    assert_non_null(find_live(restbody, "ming_idle_x11_unblank("));
    assert_non_null(find_live(restbody, "ming_idle_x11_dim(g_idle.x11, false"));
    free(restbody);

    /* 幂等：两个通道都必须只在**升级**时执行，不能每 tick 都执行。 */
    assert_non_null(find_live(src,
                              "ming_idle_action_is_upgrade(g_idle.last_display, disp)"));
    assert_non_null(find_live(src,
                              "ming_idle_action_is_upgrade(g_idle.last_system, sys)"));
    /* 两个正交通道都要在（单通道会让 dim/blank 永远选不中）。 */
    assert_non_null(find_live(src, "ming_idle_decide_display("));
    assert_non_null(find_live(src, "ming_idle_decide("));
    /* 抑制来源：全屏窗口 + 契约开关。 */
    assert_non_null(find_live(src, "ming_idle_x11_count_fullscreen("));
    assert_non_null(find_live(src, "ming_idle_inhibited(fullscreen,"));
    free(src);
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* 缺陷 1：hibernate 后端顺序 */
        cmocka_unit_test(test_hibernate_plan_prefers_logind),
        cmocka_unit_test(test_hibernate_plan_logind_then_sysfs),
        cmocka_unit_test(test_hibernate_plan_sysfs_when_no_logind),
        cmocka_unit_test(test_hibernate_plan_none_when_all_unavailable),
        cmocka_unit_test(test_hibernate_plan_null_availability_fails_closed),
        cmocka_unit_test(test_hibernate_reduce_semantics),
        /* 缺陷 2：logout 停止顺序 */
        cmocka_unit_test(test_logout_stops_children_before_exit_flag),
        cmocka_unit_test(test_logout_stops_children_exactly_once),
        cmocka_unit_test(test_logout_missing_stop_children_is_detected),
        /* 缺陷 2b：进程组信号目标 */
        cmocka_unit_test(test_kill_target_uses_process_group),
        cmocka_unit_test(test_kill_target_falls_back_when_pgid_unknown),
        /* 缺陷 3：帧读取超时 */
        cmocka_unit_test(test_recv_frame_times_out_on_silent_peer),
        cmocka_unit_test(test_recv_frame_detects_peer_closed),
        cmocka_unit_test(test_recv_frame_still_reads_normal_frame),
        cmocka_unit_test(test_recv_frame_rejects_bad_length_prefix),
        /* 源码契约：main.c / session-proc.c 里必须真的接上 */
        cmocka_unit_test(test_source_do_logout_wires_stop_children),
        cmocka_unit_test(test_source_do_hibernate_calls_backends),
        cmocka_unit_test(test_source_process_group_and_nonblocking_accept),
        /* 契约 §0.5：uid+pid 双条件接线 */
        cmocka_unit_test(test_source_ipc_uses_uid_and_pid_gate),
        /* de-ming-2650 P0：空闲检测/自动锁屏/息屏接线 */
        cmocka_unit_test(test_source_idle_engine_wired),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
