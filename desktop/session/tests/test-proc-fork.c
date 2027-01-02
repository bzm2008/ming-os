#ifndef _DEFAULT_SOURCE
#define _DEFAULT_SOURCE
#endif
/* 职责：ming_spawn 的**真 fork** 回归测试（cmocka）。
 *
 * 为什么需要这一份：`desktop/session/src/session-proc.c` 的父死子亡竞态复核
 * 曾经写成
 *     const pid_t parent_pid_before = getppid();   // ← 错：记的是"祖父"
 * 而子进程里 `getppid()` 等于**会话自己**，两者按定义永不相等 →
 * `ming_child_parent_gone()` 恒返回 true → **每个子进程在 exec 前 `_exit(125)`**。
 *
 * 后果：ming-session 是 M2 的会话 leader，负责拉起 settings / wm / shell /
 * store / updated / notifications / input-method / audio / power / oobe ——
 * 一次启动日志里 15 条全部 `exited with 125`，**M2 之后一个组件都没起来，
 * 整个桌面不可能工作**。
 *
 * 而当时所有单测都是绿的：`ming_child_parent_gone()` 的纯逻辑用例全过，
 * 因为错的是**传进去的参数**，不是函数本身。
 * ⇒ 结论：这个缺陷只能用**真 fork** 抓住。本文件就是那个测试。
 *
 * 契约：docs/design/ming-desktop-ipc-summary.md §3/§4（组件拉起）
 *       misc/ming-desktop-contract.md §2.6（会话所有权）
 * 状态：P0 修复（ming-session 从未成功拉起任何子进程）
 */
#include <setjmp.h>
#include <signal.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/wait.h>

#include <cmocka.h>

#include "session-launch.h"
#include "session-lifecycle.h"
#include "session-proc.h"

/* 子进程 exec 前因"父已死"自杀时的退出码（与 session-proc.c 保持一致） */
#define EXIT_PARENT_GONE 125
/* exec 失败时的退出码（_exit(127)） */
#define EXIT_EXEC_FAILED 127

/* ------------------------------------------------------------------ */
/* 工具                                                                */
/* ------------------------------------------------------------------ */

/* 构造一个临时 spec：跑 /bin/sh，用 argv_extra 传脚本。 */
static ming_component_spec shell_spec(void)
{
    ming_component_spec spec;
    memset(&spec, 0, sizeof(spec));
    spec.name = "proc-fork-test";
    spec.binary = "/bin/sh";
    spec.phase = PHASE_SETTINGS;
    spec.critical = false;
    spec.essential = false;
    spec.ready_ms = 0;
    spec.probe = READY_PROBE_NONE;
    return spec;
}

/* 等子进程退出并返回退出码（负 = 信号）。超时 5s 后强杀。 */
static int wait_child(ming_child *child)
{
    for (int i = 0; i < 500; i++) {
        int rc = ming_reap(child);
        if (!child->running)
            return child->has_exit ? child->last_exit : rc;
        usleep(10 * 1000);
    }
    ming_stop_child(child, 0);
    (void)ming_reap(child);
    return -9999; /* 超时 */
}

/* ------------------------------------------------------------------ */
/* 1. 核心回归：子进程必须能跑到 exec                                    */
/* ------------------------------------------------------------------ */

/* 这是本次 P0 的直接回归测试。
 *
 * 断言"退出码 == 0"，就同时排除了两种失败：
 *   125 = 父死子亡检测误杀（本次修的 bug）
 *   127 = exec 失败
 * 如果 getppid() 的写法回来，这里立刻变 125 → 测试红。 */
static void test_child_reaches_exec_and_exits_zero(void **state)
{
    (void)state;
    ming_component_spec spec = shell_spec();
    const char *extra[] = { "-c", "exit 0", NULL };
    ming_child child;

    assert_int_equal(ming_spawn(&spec, NULL, extra, &child), 0);
    assert_true(child.pid > 0);

    const int rc = wait_child(&child);
    assert_int_not_equal(rc, EXIT_PARENT_GONE); /* ← 本次 P0 的钉点 */
    assert_int_not_equal(rc, EXIT_EXEC_FAILED);
    assert_int_equal(rc, 0);
}

/* 子进程**真的执行了**脚本（不只是"退出码好看"）。
 * 用文件当凭据，避免依赖 stdout 重定向（ming_spawn 继承父进程的 stdout，
 * 在 cmocka 里重定向会干扰测试框架的输出捕获）。 */
static void test_child_actually_runs_its_program(void **state)
{
    (void)state;
    char tmpl[] = "/tmp/ming-proc-fork-XXXXXX";
    const int fd = mkstemp(tmpl);
    assert_true(fd >= 0);
    close(fd);
    (void)unlink(tmpl); /* 让 shell 去创建：这样"文件存在"就证明它跑了 */

    char script[512];
    (void)snprintf(script, sizeof(script), "printf CHILD_RAN > '%s'", tmpl);

    ming_component_spec spec = shell_spec();
    const char *extra[] = { "-c", script, NULL };
    ming_child child;

    assert_int_equal(ming_spawn(&spec, NULL, extra, &child), 0);
    const int rc = wait_child(&child);

    /* 先看凭据，再看退出码 —— 顺序重要：即使退出码异常也要能报出"跑没跑" */
    char got[64] = {0};
    FILE *fp = fopen(tmpl, "r");
    assert_non_null(fp); /* 文件不存在 = 子进程根本没跑到 exec */
    assert_non_null(fgets(got, sizeof(got), fp));
    fclose(fp);
    (void)unlink(tmpl);

    assert_string_equal(got, "CHILD_RAN");
    assert_int_equal(rc, 0);
}

/* 子进程真的拿到自己的进程组（setpgid(0,0) 生效）。
 * 这与本次 P0 无关，但同一个 fork 路径，顺手钉住：
 * 若 sh 的 pgid 不等于 pid，ming_stop_child 的 kill(-pgid) 会漏掉孙进程。 */
static void test_child_is_its_own_process_group(void **state)
{
    (void)state;
    ming_component_spec spec = shell_spec();
    const char *extra[] = { "-c", "sleep 2", NULL };
    ming_child child;

    assert_int_equal(ming_spawn(&spec, NULL, extra, &child), 0);
    /* 父进程侧也会 setpgid(pid, pid)；两边都调，成功者生效。 */
    assert_true(child.pgid == child.pid || child.pgid == 0);
    if (child.pgid != 0)
        assert_int_equal(child.pgid, child.pid);
    assert_int_equal(getpgid(child.pid), child.pid);

    ming_stop_child(&child, 200);
    (void)ming_reap(&child);
}

/* 第一个组件收到 TERM 后，要等第二个组件也收到 TERM 才能正常退出。
 * 串行等待会耗尽第一个组件的宽限期。用管道同步，避免依赖毫秒计时。 */
static void test_shutdown_signals_all_before_waiting(void **state)
{
    (void)state;
    sigset_t term, previous;
    sigemptyset(&term);
    sigaddset(&term, SIGTERM);
    int channel[2];
    assert_int_equal(pipe(channel), 0);
    assert_int_equal(sigprocmask(SIG_BLOCK, &term, &previous), 0);
    ming_child children[2] = {0};
    for (int i = 0; i < 2; i++) {
        pid_t pid = fork();
        if (pid == 0) {
            alarm(5);
            int sig;
            if (sigwait(&term, &sig) || sig != SIGTERM)
                _exit(1);
            char byte = 'x';
            if (i == 0)
                _exit(read(channel[0], &byte, 1) == 1 ? 0 : 2);
            _exit(write(channel[1], &byte, 1) == 1 ? 0 : 3);
        }
        assert_true(pid > 0);
        children[i].pid = pid;
        children[i].running = true;
    }
    assert_int_equal(sigprocmask(SIG_SETMASK, &previous, NULL), 0);
    close(channel[0]);
    close(channel[1]);
    ming_child *queue[] = {&children[0], &children[1]};
    ming_stop_children(queue, 2, 1500);
    for (int i = 0; i < 2; i++) {
        assert_false(children[i].running);
        assert_true(children[i].has_exit);
        assert_int_equal(children[i].last_exit, 0);
    }
}

/* exec 失败必须是 127，不能是 125。
 * 这两个码混起来会让人误判"父死子亡逻辑有问题"，实际是路径写错。 */
static void test_exec_failure_is_127_not_125(void **state)
{
    (void)state;
    ming_component_spec spec = shell_spec();
    spec.binary = "/nonexistent/ming-definitely-not-here";
    ming_child child;

    assert_int_equal(ming_spawn(&spec, NULL, NULL, &child), 0);
    const int rc = wait_child(&child);
    assert_int_equal(rc, EXIT_EXEC_FAILED);
    assert_int_not_equal(rc, EXIT_PARENT_GONE);
}

/* ------------------------------------------------------------------ */
/* 2. 对照：检测逻辑本身仍然"有牙"（没被改成恒 false 来绕过 bug）        */
/* ------------------------------------------------------------------ */

/* 本次修复只改了**传参**（getppid → getpid），函数本身必须保持原语义。
 * 这组用例保证：如果有人为了"让测试变绿"把 ming_child_parent_gone
 * 改成恒 false，这里会红。 */
static void test_parent_gone_detector_still_discriminates(void **state)
{
    (void)state;
    const pid_t self = getpid();

    /* 父 pid 变了 = 父进程已死 → true（这就是子进程分支要检的形态） */
    assert_true(ming_child_parent_gone(self + 1, self));
    assert_true(ming_child_parent_gone(1, self));
    /* 变成 1 = 被 init 收养 → true */
    assert_true(ming_child_parent_gone(self, 1));
    /* 父 pid 没变 = 父还活着 → false（正常路径必须放行） */
    assert_false(ming_child_parent_gone(self, self));
    /* 无效输入 → false（不据此杀人） */
    assert_false(ming_child_parent_gone(0, self));
    assert_false(ming_child_parent_gone(-1, self));
}

/* 把"子进程会拿到的两个值"显式算一遍，把本次 bug 的数学写死在测试里。
 *
 * 修复前：parent_pid_before = getppid() = 祖父；子进程 getppid() = 会话自己
 *         → 恒不相等 → 恒 true → 永远被杀
 * 修复后：parent_pid_before = getpid()  = 会话自己；子进程 getppid() = 会话自己
 *         → 相等 → false → 放行
 *
 * 这条不 fork，但它把"为什么是 getpid 不是 getppid"钉成可执行的算式，
 * 比注释更难被误改。 */
static void test_the_two_values_that_matter(void **state)
{
    (void)state;
    const pid_t session_pid = getpid();     /* 会话自己（修复后记录的值） */
    const pid_t grandparent_pid = getppid();/* 祖父（修复前误记的值） */

    /* 子进程的 getppid() 在正常路径下等于 session_pid */
    const pid_t child_would_see = session_pid;

    /* 修复后：放行 */
    assert_false(ming_child_parent_gone(session_pid, child_would_see));

    /* 修复前：若祖父 pid 恰好等于会话 pid 才会放行 —— 现实中不可能，
     * 所以是"恒 true"。这里只在两者确实不同时断言，避免在 pid 复用的
     * 极端情况下误报。 */
    if (grandparent_pid != session_pid)
        assert_true(ming_child_parent_gone(grandparent_pid, child_would_see));
}

/* ------------------------------------------------------------------ */
/* 3. argv_extra 真的被传下去（--replace / --minimal 的落地路径）        */
/* ------------------------------------------------------------------ */

/* D2 崩溃重启要带 --replace、D1 降级要带 --minimal —— 全靠这个通道。
 * 用一个回显参数的脚本证明它没被吞掉。 */
static void test_argv_extra_reaches_child(void **state)
{
    (void)state;
    char tmpl[] = "/tmp/ming-proc-argv-XXXXXX";
    const int fd = mkstemp(tmpl);
    assert_true(fd >= 0);
    close(fd);
    (void)unlink(tmpl);

    char script[512];
    (void)snprintf(script, sizeof(script),
                   "printf '%%s' \"$1\" > '%s'", tmpl);

    ming_component_spec spec = shell_spec();
    const char *extra[] = { "-c", script, "sh", "--replace", NULL };
    ming_child child;

    assert_int_equal(ming_spawn(&spec, NULL, extra, &child), 0);
    const int rc = wait_child(&child);
    assert_int_equal(rc, 0);

    char got[64] = {0};
    FILE *fp = fopen(tmpl, "r");
    assert_non_null(fp);
    assert_non_null(fgets(got, sizeof(got), fp));
    fclose(fp);
    (void)unlink(tmpl);
    assert_string_equal(got, "--replace");
}

/* ------------------------------------------------------------------ */

int main(void)
{
    const struct CMUnitTest tests[] = {
        cmocka_unit_test(test_child_reaches_exec_and_exits_zero),
        cmocka_unit_test(test_child_actually_runs_its_program),
        cmocka_unit_test(test_child_is_its_own_process_group),
        cmocka_unit_test(test_shutdown_signals_all_before_waiting),
        cmocka_unit_test(test_exec_failure_is_127_not_125),
        cmocka_unit_test(test_parent_gone_detector_still_discriminates),
        cmocka_unit_test(test_the_two_values_that_matter),
        cmocka_unit_test(test_argv_extra_reaches_child),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
