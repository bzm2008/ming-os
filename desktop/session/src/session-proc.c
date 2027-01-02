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

/* ------------------------------------------------------------------ */
/* 缺陷 B23：父死子亡绑定（PR_SET_PDEATHSIG）                            */
/* ------------------------------------------------------------------ */
/* prctl(2) 只在 Linux 有（<sys/prctl.h>）。这里用编译期常量喂给纯逻辑谓词
 * ming_child_pdeathsig_should_set()，让"该不该设"这件事在 macOS 上也能被
 * 单测穷举；真正的 prctl 调用整段包在 #ifdef __linux__ 里，
 * 因此 macOS / Debian 交叉类型检查都不会碰到未声明的符号。 */
#ifdef __linux__
#include <sys/prctl.h>
#define MING_CHILD_BIND_IS_LINUX 1
#else
#define MING_CHILD_BIND_IS_LINUX 0
#endif

/* ming-session 是**单线程**的（全程一个 main 循环，无 pthread_create；
 * `grep -c pthread_create desktop/session/src/` = 0）。这一条是
 * PR_SET_PDEATHSIG 的前提：pdeathsig 绑的是**设置时那个父线程**，
 * 多线程下 fork 线程先退会把子进程一起带走。将来若引入线程，必须把这里
 * 改成运行时探测（读 /proc/self/status 的 Threads），否则会埋雷。 */
#define MING_SESSION_PARENT_SINGLE_THREADED 1

/* 子进程发现"父进程在 fork 与 prctl 之间就死了"时的退出码。
 * 不复用 127（那是 exec 失败的约定），单独给 125 便于在会话日志里区分：
 * 出现 125 = 会话在上一次 spawn 期间崩了，子进程主动自杀而不是变孤儿。 */
#define MING_CHILD_EXIT_PARENT_GONE 125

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

    /* fork 之前记下**会话自己的** pid（不是父 pid）。
     *
     * PR_SET_PDEATHSIG 有一个经典竞态 —— 若父进程在 fork 与 prctl 之间就死了，
     * 信号永远不会发（pdeathsig 只对"设完之后"的父进程死亡生效），子进程照样
     * 变孤儿。所以 prctl 之后必须复核一次，见下面的 ming_child_parent_gone。
     *
     * **复核的是什么**：子进程的 getppid() 是否仍等于本进程（会话）的 pid。
     * 子进程刚 fork 出来时 getppid() 必定是本进程的 pid；若它变成了 1
     * （被 init 收养）或别的值，说明本进程在 fork 与 prctl 之间已经死了。
     *
     * ⚠️ 这里必须用 getpid()，不能用 getppid()。
     * 曾经写成 getppid()（记下的是"祖父"= 会话的父进程，如 greetd），
     * 而子进程里 getppid() 等于**会话自己** —— 两者按定义永不相等 →
     * 检测恒 true → **每个子进程在 exec 前 _exit(125)**，
     * 于是 ming-session 一个组件都拉不起来（日志一次 15 条 "exited with 125"）。
     *
     * 这个 bug **只在真 fork 时暴露**，纯逻辑单测全绿也发现不了 ——
     * 回归测试见 tests/test-proc-fork.c。 */
    const pid_t parent_pid_before = getpid();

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

        /* 缺陷 B23 的根因修复：父死子亡绑定。
         *
         * 没有这一段的后果（缺陷原形）：ming-session 崩溃后 ming-wm 变成
         * 孤儿继续跑；下次登录新 WM 撞 EXIT_ALREADY_WM → D1 → minimal 也
         * 起不来 → 有窗口、无装饰、无合成的裸 X。
         *
         * 条件判定在纯逻辑层（session-lifecycle.c），所以"该不该设"能被
         * 单测穷举；这里只负责在**子进程分支**里真的调 prctl。
         * 注意：pdeathsig 在 exec 后**保留**（不随 exec 清除），除非被
         * setuid 提权（我们没有 setuid 组件）。 */
        {
            const ming_child_bind_ctx bind = {
                .linux_kernel = (MING_CHILD_BIND_IS_LINUX != 0),
                .in_child = true,   /* 我们在 fork 之后、exec 之前的子进程分支里 */
                .single_threaded_parent =
                    (MING_SESSION_PARENT_SINGLE_THREADED != 0),
            };
            if (ming_child_pdeathsig_should_set(&bind)) {
#ifdef __linux__
                if (prctl(PR_SET_PDEATHSIG, SIGTERM) == 0) {
                    /* 竞态复核：父进程已经死了 → 立刻自杀，绝不 exec 成孤儿。 */
                    if (ming_child_parent_gone(parent_pid_before, getppid()))
                        _exit(MING_CHILD_EXIT_PARENT_GONE);
                }
                /* prctl 失败（极老内核/被 seccomp 拦）：不致命 —— 只是退回
                 * 修复前的行为（靠 setpgid + 监督循环兜底），不阻塞启动。 */
#endif
            }
        }

        /* 重置信号处置，然后 exec。exec 失败必须 _exit(127)。
         * 顺序有讲究：**先** prctl 再重置 SIGTERM —— 若父进程在这两步之间
         * 死掉，SIGTERM 的处置还是继承来的（可能是 SIG_IGN），子进程会漏掉
         * 这次父死信号；先设 pdeathsig 后重置，最坏情况是信号在默认处置下
         * 送达（正是我们要的）。 */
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

static void finish_stop(ming_child *child)
{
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
    if (child->running) {
        while (waitpid(child->pid, NULL, 0) < 0 && errno == EINTR)
            continue;
    }
    child->running = false;
    child->ready = false;
}

void ming_stop_children(ming_child **children, size_t count, unsigned grace_ms)
{
    /* 先按原顺序发送 TERM。最后一个收到通知的组件也有完整宽限期，
     * 多个慢组件不会让退出时间叠加成 N × grace_ms。 */
    for (size_t i = 0; i < count; i++) {
        if (children[i] && children[i]->running)
            (void)kill_child(children[i], SIGTERM);
        else
            children[i] = NULL;
    }
    const int64_t deadline = now_ms() + (int64_t)grace_ms;
    for (;;) {
        bool waiting = false;
        for (size_t i = 0; i < count; i++) {
            ming_child *child = children[i];
            if (!child)
                continue;
            (void)ming_reap(child);
            if (child->running && now_ms() < deadline) {
                waiting = true;
                continue;
            }
            finish_stop(child);
            children[i] = NULL;
        }
        if (!waiting)
            return;
        usleep(50 * 1000);
    }
}

void ming_stop_child(ming_child *child, unsigned grace_ms)
{
    ming_stop_children(&child, 1, grace_ms);
}
