/* 职责：ming-session 进程管理薄壳的实现（见 session-proc.h）。
 *       就绪判据的**规则**委托给 session-probe.c（纯逻辑），真实资源探测
 *       委托给 session-probe-live.c（xcb / unix socket）；本文件负责
 *       "把两者串起来 + 真正等待 + 等待期间持续 reap"。
 * 状态：P0 修复（de-ming-2650：就绪探测恒真 → 真实判据）
 */
#define _GNU_SOURCE
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE

#include "session-proc.h"

#include "session-lifecycle.h"
#include "session-probe.h"
#include "session-probe-live.h"

#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

/* 单轮探测之间的间隔（毫秒）。 */
#define MING_PROBE_POLL_MS 100

static int64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

int ming_spawn(const ming_component_spec *spec, char *const envp[],
               const char *const argv_extra[], ming_child *child)
{
    if (spec == NULL || child == NULL)
        return -1;

    /* 构造 argv：argv0 = binary，随后是附加参数。上限 8 个足够
     * （目前最多 1 个："--replace" 或 "--minimal"），有上限才能保证
     * 栈上数组不会被将来的调用方写越界。 */
    char *argv[9];
    size_t argc = 0;
    argv[argc++] = (char *)spec->binary;
    if (argv_extra != NULL) {
        for (size_t k = 0; argv_extra[k] != NULL; k++) {
            if (argc + 1u >= sizeof(argv) / sizeof(argv[0]))
                break;
            argv[argc++] = (char *)argv_extra[k];
        }
    }
    argv[argc] = NULL;

    pid_t pid = fork();
    if (pid < 0)
        return -1;
    if (pid == 0) {
        /* 子进程：自成进程组（fork 之后、exec 之前）。
         * 这样 ming_stop_child 的 kill(-pgid) 能连带收掉本组件自己 fork 的
         * 孙进程（WM 的合成器、shell 的子面板…）。父进程下面也调一次
         * setpgid(pid, pid)：两边都调是避免"父进程在子进程还没跑到 setpgid
         * 之前就发信号"的竞态的标准做法，重复调用是无害的幂等操作。
         * 失败不致命（极少数环境 EACCES/EPERM），此时 pgid 记 0，
         * 停止路径自动退化为单 pid 信号。 */
        (void)setpgid(0, 0);
        /* 重置信号处置，然后 exec。exec 失败必须 _exit(127)。 */
        signal(SIGTERM, SIG_DFL);
        signal(SIGINT, SIG_DFL);
        signal(SIGPIPE, SIG_DFL);
        if (envp != NULL)
            execvpe(spec->binary, argv, envp);
        else
            execvp(spec->binary, argv);
        _exit(127);
    }

    /* 父进程侧：与子进程竞态无关地也设一次（子进程可能还没跑到自己的
     * setpgid）。成功 → pgid == pid。EACCES 表示子进程已经 exec 完成、
     * 组已由它自己那次 setpgid 定好（同样等价于 pgid == pid）。
     * ESRCH（子进程已退出）/ EPERM 等 → 组关系未知，记 0，
     * 停止路径自动退化为单 pid 信号。 */
    pid_t pgid = 0;
    if (setpgid(pid, pid) == 0 || errno == EACCES)
        pgid = pid;

    child->pid = pid;
    child->pgid = pgid;
    child->running = true;
    child->ready = false;
    child->last_exit = 0;
    child->has_exit = false;
    child->spawned_ms = now_ms();
    child->sup.restart_count = 0;
    child->sup.crash_streak = 0;
    child->sup.last_restart_ms = child->spawned_ms;
    child->sup.degraded = false;
    child->sup.given_up = false;
    return 0;
}

int ming_reap(ming_child *child)
{
    if (child == NULL)
        return -1;
    if (!child->running)
        return 0; /* 已回收过：幂等（监督循环每轮都调，不能报错） */

    int status = 0;
    pid_t r = waitpid(child->pid, &status, WNOHANG);
    if (r == 0)
        return 0; /* 仍在运行 */
    if (r < 0) {
        if (errno == ECHILD) {
            child->running = false;
            child->ready = false;
            return 0;
        }
        return -1;
    }

    child->running = false;
    child->ready = false;
    int rc = -1;
    if (WIFEXITED(status))
        rc = WEXITSTATUS(status);
    else if (WIFSIGNALED(status))
        rc = -WTERMSIG(status); /* 被信号杀死：负信号号 */
    child->last_exit = rc;
    child->has_exit = true;
    return rc;
}

/* ------------------------------------------------------------------ */
/* 就绪探测                                                            */
/* ------------------------------------------------------------------ */

/* 对一个**仍然存活**的 child 做一次判据求值（不含等待）。 */
static bool probe_once(ming_component comp, const ming_child *child, char *diag,
                       size_t diag_len)
{
    int64_t elapsed = now_ms() - child->spawned_ms;
    if (elapsed < 0)
        elapsed = 0;
    uint64_t elapsed_ms = (uint64_t)elapsed;

    switch (ming_probe_kind_for(comp)) {
    case MING_PROBE_KIND_WM: {
        char wdiag[160] = "";
        if (ming_live_probe_wm_ready(wdiag, sizeof(wdiag))) {
            snprintf(diag, diag_len, "probe ok: %s", wdiag);
            return true;
        }
        /* 无 libxcb 的构建：xcb 探针恒 false，退化为存活 settle。这是唯一
         * 例外，且 diag 里明说，不会假装成"真判据通过"。 */
        if (strstr(wdiag, "built without libxcb") != NULL) {
            bool ok = ming_probe_settle_ok(elapsed_ms);
            snprintf(diag, diag_len, "probe degraded to settle(%s): %s",
                     ok ? "alive" : "too-early", wdiag);
            return ok;
        }
        snprintf(diag, diag_len, "probe not ready: %s", wdiag);
        return false;
    }
    case MING_PROBE_KIND_IPC: {
        const char *runtime = getenv("XDG_RUNTIME_DIR");
        const ming_component_spec *t = ming_component_table(NULL);
        char idiag[200] = "";
        char path[600];
        bool present = ming_probe_sock_path(path, sizeof(path), runtime,
                                            t[comp].name) != NULL
                       && access(path, F_OK) == 0;
        bool ipc_ok = false;
        if (present)
            ipc_ok = ming_live_probe_ipc_ready(runtime, t[comp].name, idiag,
                                              sizeof(idiag));
        else
            snprintf(idiag, sizeof(idiag), "socket absent (%s.sock)", t[comp].name);
        bool ok = ming_probe_ipc_or_settle(present, ipc_ok, elapsed_ms);
        snprintf(diag, diag_len, "probe %s: %s", ok ? "ok" : "not ready", idiag);
        return ok;
    }
    case MING_PROBE_KIND_NONE:
        /* 无判据：调用方不该走到这里（internal 步骤不 spawn）。 */
        snprintf(diag, diag_len, "probe not ready: no criterion");
        return false;
    case MING_PROBE_KIND_SETTLE:
    default: {
        bool ok = ming_probe_settle_ok(elapsed_ms);
        snprintf(diag, diag_len, "probe %s: settle %llums of %dms",
                 ok ? "ok" : "not ready", (unsigned long long)elapsed_ms,
                 MING_PROBE_SETTLE_MS);
        return ok;
    }
    }
}

bool ming_probe_ready_ex(ming_component comp, ming_child *child,
                         uint64_t deadline_ms, char *diag, size_t diag_len)
{
    if (diag != NULL && diag_len > 0)
        diag[0] = '\0';
    if (child == NULL) {
        if (diag != NULL && diag_len > 0)
            snprintf(diag, diag_len, "probe not ready: no child");
        return false;
    }

    /* 真正等待：在 deadline 内反复求值，每轮先判据、再 reap（发现 exec 127 /
     * 崩溃），判据成立才返回 true。子进程"还没来得及 exec 失败"时不会判 ready。 */
    int64_t deadline = now_ms() + (int64_t)deadline_ms;
    for (;;) {
        if (!child->running) {
            if (diag != NULL && diag_len > 0)
                snprintf(diag, diag_len, "probe not ready: process already exited");
            return false;
        }

        /* 先求判据：WM/IPC 判据是权威的（组件可能由外部实例提供，
         * 例如 --replace 之前已存在的 ming-wm）。 */
        if (probe_once(comp, child, diag, diag_len))
            return true;

        /* 再回收：进程已死 → 立刻失败，不必等满 deadline。 */
        (void)ming_reap(child);
        if (!child->running) {
            if (diag != NULL && diag_len > 0) {
                if (child->has_exit && child->last_exit == 127)
                    snprintf(diag, diag_len,
                             "probe not ready: exec failed (exit 127) — binary "
                             "missing or not executable");
                else if (child->has_exit)
                    snprintf(diag, diag_len, "probe not ready: exited with %d",
                             child->last_exit);
                else
                    snprintf(diag, diag_len, "probe not ready: process exited during probe");
            }
            return false;
        }

        if (now_ms() >= deadline)
            return false;
        usleep(MING_PROBE_POLL_MS * 1000);
    }
}

bool ming_probe_ready(ming_component comp, ming_child *child, uint64_t deadline_ms)
{
    return ming_probe_ready_ex(comp, child, deadline_ms, NULL, 0);
}

/* 给子进程发信号：目标是**进程组**（kill(-pgid)），不是单个 pid。
 * 原因：组件自己会 fork 孙进程（WM 的合成器、shell 的子面板、输入法引擎…）。
 * 只杀 leader 的话，孙进程会变孤儿继续跑 —— 下次登录撞 EXIT_ALREADY_WM
 * 就是这么来的。目标值由纯逻辑 ming_child_kill_target() 决定：
 * pgid 可用 → -pgid；pgid 未知/不可信 → 退回单 pid。
 * 返回 kill(2) 的结果（-1 + errno 由调用方决定是否在意）。 */
static int kill_child(const ming_child *child, int sig)
{
    pid_t target = ming_child_kill_target(child->pid, child->pgid);
    if (target == 0)
        return -1; /* 没有子进程：不发信号（绝不能是 kill(-1)） */
    return kill(target, sig);
}

void ming_stop_child(ming_child *child, unsigned grace_ms)
{
    if (child == NULL || !child->running)
        return;
    (void)kill_child(child, SIGTERM);
    int64_t deadline = now_ms() + (int64_t)grace_ms;
    for (;;) {
        (void)ming_reap(child);
        if (!child->running)
            break;
        if (now_ms() >= deadline)
            break;
        usleep(50 * 1000);
    }
    /* 两种情况都要补一次组 SIGKILL：
     *   a) 宽限期到了 leader 还活着 → 升级 KILL；
     *   b) leader 已经退出，但**组里还有残留**（孙进程忽略了 SIGTERM）。
     *      leader 一死 child->running 就变 false，若只按 a) 判断就会直接返回，
     *      把忽略 SIGTERM 的孙进程留成孤儿 —— 这正是 EXIT_ALREADY_WM 的来源。
     * kill(-pgid, 0) 用来探测组里是否还有人（组信号 0 不发信号，只做存在性检查）。 */
    pid_t target = ming_child_kill_target(child->pid, child->pgid);
    if (target != 0) {
        bool group_alive = (target < 0) ? (kill(target, 0) == 0) : false;
        if (child->running || group_alive) {
            (void)kill_child(child, SIGKILL);
            /* 组信号发出后给内核一点时间落地，再回收 leader。 */
            if (!child->running)
                usleep(20 * 1000);
        }
    }
    /* 最后回收一次（阻塞，防止僵尸）。 */
    int status = 0;
    waitpid(child->pid, &status, 0);
    child->running = false;
    child->ready = false;
}
