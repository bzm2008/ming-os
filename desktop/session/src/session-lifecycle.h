/* 职责：ming-session 的**生命周期决策**——纯逻辑层（无 syscall、无 IO、无进程）。
 *       把三件以前藏在 main.c 里、只能靠肉眼审查的行为抽成可直接单测的函数：
 *
 *       1. 休眠（Hibernate）的后端尝试顺序：logind → /sys/power/state(disk)
 *          → 全失败。以前 do_hibernate() 只记日志 + 锁屏就回 ok（假成功）。
 *       2. 登出（Logout）的停止顺序：先 stop_all_children 再置退出标志。
 *          以前只置标志，子进程变孤儿 → 下次登录撞 EXIT_ALREADY_WM。
 *       3. 给子进程发信号的目标：子进程自成进程组 → kill(-pgid) 才能连带
 *          收掉组件自己 fork 的孙进程。
 *
 *       真实的 logind 调用 / sysfs 写入 / kill(2) 在 main.c 与 session-proc.c，
 *       本文件只回答"该按什么顺序、用哪个目标"，因此可在 macOS 上直接验证。
 * 契约：docs/design/ming-desktop-ipc-summary.md §2.5（Hibernate/Suspend）、
 *       docs/design/ming-desktop-dbus-api.md §2（os.ming.Session1）
 * 状态：de-ming-2650 P1 修复（hibernate 假成功 / logout 不清子进程 / 进程组）
 * 负责人：ming-session（会话总管）
 */
#ifndef MING_SESSION_LIFECYCLE_H
#define MING_SESSION_LIFECYCLE_H

#include <stdbool.h>
#include <stddef.h>
#include <sys/types.h>

/* ------------------------------------------------------------------ */
/* 1. 电源后端与休眠顺序                                                */
/* ------------------------------------------------------------------ */

/* 后端调用的结论：IPC 必须把"真的下发了"和"后端不可用"区分开 ——
 * 只记日志就回 ok 是假成功（P0-3 与本次 P1 的共同教训）。 */
typedef enum {
    POWER_ACTION_OK = 0,   /* 后端已受理（真机上机器随后就下去了） */
    POWER_ACTION_FAILED,   /* 所有后端都失败 → os.ming.Error.Failed */
} power_action_result;

/* 休眠可用的后端。顺序即尝试顺序。 */
typedef enum {
    MING_POWER_BACKEND_NONE = 0,
    MING_POWER_BACKEND_LOGIND,      /* dbus-send → login1.Manager.Hibernate */
    MING_POWER_BACKEND_SYSFS_DISK,  /* 写 "disk" 到 /sys/power/state */
} ming_power_backend;

/* 后端可用性（由调用方探测后填入）。探测本身要 IO，故不在纯逻辑层做。 */
typedef struct {
    bool logind;      /* dbus-send 可达且 logind 接受 Hibernate */
    bool sysfs_disk;  /* /sys/power/state 的状态表里有 "disk" 且可写 */
} ming_power_availability;

/* 尝试计划：order[0..count-1] 依次尝试，第一个成功即止。 */
typedef struct {
    ming_power_backend order[2];
    size_t             count;
} ming_power_plan;

/* 纯逻辑：休眠的后端尝试顺序。
 *   logind 可用          → [LOGIND]（还有 sysfs 兜底 → [LOGIND, SYSFS_DISK]）
 *   logind 不可用、sysfs 可用 → [SYSFS_DISK]
 *   两者都不可用          → []（count == 0 → 调用方必须返回 Failed）
 * avail 为 NULL 时按"全部不可用"处理（fail closed，绝不假成功）。 */
ming_power_plan ming_hibernate_plan(const ming_power_availability *avail);

/* 纯逻辑：把"每个后端试过没有/成没成"归约成 IPC 结论。
 * attempt_ok[i] 对应 plan->order[i]。任一个 true → OK；全 false（或 count==0）
 * → FAILED。plan 为 NULL 视为 FAILED。 */
power_action_result ming_power_reduce(const ming_power_plan *plan,
                                      const bool *attempt_ok);

/* 后端名的稳定字符串（日志与单测断言共用，避免各写一份字面量）。 */
const char *ming_power_backend_name(ming_power_backend b);

/* ------------------------------------------------------------------ */
/* 2. 登出顺序                                                          */
/* ------------------------------------------------------------------ */

/* 登出的步骤（顺序即执行顺序，**不可交换**）：
 *   STOP_CHILDREN 先 —— 否则子进程变孤儿继续跑，下次登录撞 EXIT_ALREADY_WM；
 *   REQUEST_EXIT 后 —— 置 g_shutdown_requested，主循环退出。 */
typedef enum {
    MING_LOGOUT_STEP_STOP_CHILDREN = 0,
    MING_LOGOUT_STEP_REQUEST_EXIT,
    MING_LOGOUT_STEP_COUNT
} ming_logout_step;

const char *ming_logout_step_name(ming_logout_step step);

/* 登出用到的真实动作。main.c 提供实现（stop_all_children / 置标志），
 * 单测提供间谍（记录调用顺序）—— 同一份编排代码被两边共用，
 * 所以"顺序写反了"或"漏调一步"都会在单测里立刻红。 */
typedef struct {
    void (*stop_children)(void *ud);
    void (*request_exit)(void *ud);
} ming_logout_ops;

/* 登出的**唯一**实现。按 ming_logout_step 的顺序调用 ops。
 * ops 为 NULL 或某个回调为 NULL 时：该步跳过（不崩），但返回 false 表示
 * 编排不完整 —— 调用方应记 warn。返回 true = 全部步骤都执行了。 */
bool ming_logout_run(const ming_logout_ops *ops, void *ud);

/* ------------------------------------------------------------------ */
/* 3. 子进程的信号目标（进程组）                                          */
/* ------------------------------------------------------------------ */

/* 纯逻辑：给子进程发信号时该传给 kill(2) 的目标值。
 * 子进程在 ming_spawn 里 setpgid(0,0) 自成进程组 → 传 -pgid，这样组件
 * 自己 fork 的孙进程（WM 的合成器、shell 的子面板…）也会被一起收掉。
 * 退化条件（任一成立就退回单 pid，绝不 -1 之外的负数乱杀）：
 *   pgid <= 1（0/未设置/init 的组）或 pgid != pid（组归属不明确）。
 * 返回正数 pid 或负的 -pgid；永不为 0，也永不为 -1（-1 = 杀全部进程）。 */
pid_t ming_child_kill_target(pid_t pid, pid_t pgid);

/* ------------------------------------------------------------------ */
/* 4. 进程是否属于"可以安全回收的组"—— 供 stop 路径做一致性判断           */
/* ------------------------------------------------------------------ */

/* 纯逻辑：pgid 是否可用作组信号目标（见 ming_child_kill_target 的退化条件）。 */
bool ming_child_pgid_usable(pid_t pid, pid_t pgid);

#endif /* MING_SESSION_LIFECYCLE_H */
