/* 职责：ming-session 的进程管理薄壳 —— fork/exec、就绪探测、存活性检查。
 *       所有"决策"都在 session-launch.c（纯逻辑，可单测）；本文件只做
 *       真实进程操作，不含策略。
 *       就绪判据的**规则**在 session-probe.h（纯逻辑，可单测），真探针在
 *       session-probe-live.c（xcb / unix socket）。
 * 契约：docs/design/ming-desktop-ipc-summary.md §3/§4
 * 状态：P0 修复（de-ming-2650：就绪探测恒真 → 真实判据）
 */
#ifndef MING_SESSION_PROC_H
#define MING_SESSION_PROC_H

#include "session-launch.h"

#include <sys/types.h>
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>

typedef struct {
    pid_t   pid;
    pid_t   pgid;         /* 子进程自成的进程组（setpgid(0,0) → pgid == pid）。
                           * 0 = 未知/未设置 → 停止时退化为单 pid 信号。
                           * 有它才能 kill(-pgid) 连带收掉组件 fork 的孙进程。 */
    bool    running;
    bool    ready;        /* 已通过就绪判据（不是"进程还活着"的同义词） */
    int     last_exit;    /* 最近一次回收拿到的退出码（信号为负；127 = exec 失败） */
    bool    has_exit;     /* last_exit 是否有效 */
    int64_t spawned_ms;   /* spawn 时刻（monotonic ms），settle 判据要用 */
    ming_supervision_state sup;
} ming_child;

/* fork+exec 一个组件。argv0 为 binary 本身；envp 为 NULL 时继承环境。
 * argv_extra 为 NULL 或以 NULL 结尾的**附加参数**（不含 argv0），
 * 例如 wm 崩溃重启要带 {"--replace", NULL}、D1 降级要带 {"--minimal", NULL}。
 * 契约 §4.1 D1/D2 的降级路径全靠这个参数落地 —— 旧实现只能启动裸 binary，
 * 于是 --replace 从未被真正传下去（这正是 D2 重启失效的直接原因之一）。
 * 失败（fork 或 exec 前置错误）返回 -1。成功后 child->pid 有效。
 * 返回时已把 child->running 置 true、ready 置 false，监督状态清零。
 *
 * 进程组：子进程在 fork 之后、exec 之前调 setpgid(0, 0) 自成一组，
 * **父进程也调一次 setpgid(pid, pid)** —— 两边都调是避免竞态的标准做法
 * （谁先跑到就谁生效，重复调用无害），这样 ming_stop_child 能用
 * kill(-pgid) 把组件自己 fork 的孙进程一起收掉。
 *
 * 父死子亡（缺陷 B23）：子进程里还会调 `prctl(PR_SET_PDEATHSIG, SIGTERM)`
 * （仅 Linux；"该不该设"的判定在 session-lifecycle.c 的
 * ming_child_pdeathsig_should_set()，可单测）。父进程一死，内核给子进程
 * 发 SIGTERM —— 这样 ming-session 崩溃时 ming-wm 不会变成孤儿，下次登录
 * 也就不会撞 EXIT_ALREADY_WM → D1 → 裸 X。
 * 竞态兜底：prctl 之后复核一次"子进程的 getppid() 是否仍等于本进程 pid"，
 * 不相等（父在 fork 与 prctl 之间就死了）则 `_exit(125)`，绝不 exec 成孤儿。
 *
 * ⚠️ 这里的基准值必须是 `getpid()`（本进程 = 会话自己），**不能**是 `getppid()`。
 * 写成 getppid() 记的是"祖父"（greetd 等），而子进程里 getppid() 等于会话
 * 自己 —— 两者永不相等 → 检测恒真 → **每个子进程在 exec 前 _exit(125)**，
 * ming-session 一个组件都拉不起来。这个缺陷只在真 fork 时暴露，
 * 回归测试见 tests/test-proc-fork.c。 */
int ming_spawn(const ming_component_spec *spec, char *const envp[],
               const char *const argv_extra[], ming_child *child);

/* 非阻塞回收：waitpid(WNOHANG)。进程仍在 → 返回 0 并保持 running；
 * 已退出 → 返回退出码（被信号杀死为负的信号号）并置 running=false。
 * 可以反复调用（已回收过返回 0，不报错）。 */
int ming_reap(ming_child *child);

/* 就绪探测（真实判据）：
 *   COMP_WM                    → xcb 读 root 的 _NET_SUPPORTING_WM_CHECK，
 *                                非 0 且指向窗口的 _NET_WM_NAME == "ming-wm"
 *                                （构建时无 libxcb 才退化为存活 settle）
 *   COMP_SETTINGS/SHELL/
 *   COMP_NOTIFICATIONS         → $XDG_RUNTIME_DIR/ming/<name>.sock 存在且 ping 通；
 *                                拿不到则退化为"进程存活 ≥ 一个探测周期"
 *   其它                       → 进程存活超过一个探测周期（MING_PROBE_SETTLE_MS）
 * 因此 exec 失败（127）一定会在判 ready 之前被发现。
 * deadline_ms 为本次探测允许消耗的剩余毫秒数。 */
bool ming_probe_ready(ming_component comp, ming_child *child,
                      uint64_t deadline_ms);

/* 同上，并把判据的结论/失败原因写进 diag（诊断日志用，可为 NULL）。 */
bool ming_probe_ready_ex(ming_component comp, ming_child *child,
                         uint64_t deadline_ms, char *diag, size_t diag_len);

/* SIGTERM → 等 grace_ms → SIGKILL（契约 2.6 副作用）。
 * 信号发往**进程组**（kill(-pgid, …)）而不是单个 pid：组件自己 fork 的
 * 孙进程也必须被收掉，否则它们会变孤儿继续跑，下次登录撞 EXIT_ALREADY_WM。
 * pgid 不可用（0 / 与 pid 不一致）时退化为单 pid 信号 —— 绝不用 kill(-1)。 */
void ming_stop_child(ming_child *child, unsigned grace_ms);

/* 按列表顺序通知所有组件退出，再并行等待同一个宽限期。
 * children 是调用方提供的临时队列，每项必须是独立的运行中子进程。
 * 完成清理的槽位会置为 NULL。 */
void ming_stop_children(ming_child **children, size_t count, unsigned grace_ms);

#endif /* MING_SESSION_PROC_H */
