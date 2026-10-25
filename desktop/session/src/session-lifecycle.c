/* 职责：ming-session 生命周期决策的纯逻辑实现（见 session-lifecycle.h）。
 *       本文件**不得**引入任何 syscall / IO / 进程操作 —— 它要能在 macOS 上
 *       用 cmocka 直接验证。真实动作（logind / sysfs / kill）由 main.c 与
 *       session-proc.c 提供。
 * 状态：de-ming-2650 P1 修复（hibernate 假成功 / logout 不清子进程 / 进程组）
 */
#define _POSIX_C_SOURCE 200809L

#include "session-lifecycle.h"

#include <string.h>

/* ------------------------------------------------------------------ */
/* 1. 休眠后端顺序                                                      */
/* ------------------------------------------------------------------ */

ming_power_plan ming_hibernate_plan(const ming_power_availability *avail)
{
    ming_power_plan plan;
    memset(&plan, 0, sizeof(plan));
    if (avail == NULL)
        return plan; /* 全不可用：调用方必须回 Failed（fail closed） */

    /* 顺序固定：logind 优先（它是唯一会协调 inhibitor / 会话状态的路径），
     * sysfs 是最后兜底（直接写内核，绕过 logind 的协调）。 */
    if (avail->logind) {
        plan.order[plan.count++] = MING_POWER_BACKEND_LOGIND;
        if (avail->sysfs_disk)
            plan.order[plan.count++] = MING_POWER_BACKEND_SYSFS_DISK;
        return plan;
    }
    if (avail->sysfs_disk)
        plan.order[plan.count++] = MING_POWER_BACKEND_SYSFS_DISK;
    return plan;
}

power_action_result ming_power_reduce(const ming_power_plan *plan,
                                      const bool *attempt_ok)
{
    if (plan == NULL || plan->count == 0)
        return POWER_ACTION_FAILED;
    if (plan->count > sizeof(plan->order) / sizeof(plan->order[0]))
        return POWER_ACTION_FAILED; /* 越界的计划一律拒绝（防御） */
    if (attempt_ok == NULL)
        return POWER_ACTION_FAILED;
    for (size_t i = 0; i < plan->count; i++) {
        if (attempt_ok[i])
            return POWER_ACTION_OK;
    }
    return POWER_ACTION_FAILED;
}

const char *ming_power_backend_name(ming_power_backend b)
{
    switch (b) {
    case MING_POWER_BACKEND_LOGIND:     return "logind";
    case MING_POWER_BACKEND_SYSFS_DISK: return "sysfs-disk";
    case MING_POWER_BACKEND_NONE:       break;
    }
    return "none";
}

/* ------------------------------------------------------------------ */
/* 2. 登出顺序                                                          */
/* ------------------------------------------------------------------ */

const char *ming_logout_step_name(ming_logout_step step)
{
    switch (step) {
    case MING_LOGOUT_STEP_STOP_CHILDREN: return "stop-children";
    case MING_LOGOUT_STEP_REQUEST_EXIT:  return "request-exit";
    case MING_LOGOUT_STEP_COUNT:         break;
    }
    return "unknown";
}

bool ming_logout_run(const ming_logout_ops *ops, void *ud)
{
    if (ops == NULL)
        return false;
    bool complete = true;

    /* 顺序是这份编排的全部价值所在：先收子进程，再置退出标志。
     * 反过来的话主循环可能先看到标志退出，子进程（WM/shell/lock/greeter）
     * 就成了孤儿继续跑 —— 下次登录撞 EXIT_ALREADY_WM。 */
    for (int step = MING_LOGOUT_STEP_STOP_CHILDREN;
         step < (int)MING_LOGOUT_STEP_COUNT; step++) {
        switch ((ming_logout_step)step) {
        case MING_LOGOUT_STEP_STOP_CHILDREN:
            if (ops->stop_children != NULL)
                ops->stop_children(ud);
            else
                complete = false; /* 漏了这一步 = 登出不清理，必须记 warn */
            break;
        case MING_LOGOUT_STEP_REQUEST_EXIT:
            if (ops->request_exit != NULL)
                ops->request_exit(ud);
            else
                complete = false;
            break;
        case MING_LOGOUT_STEP_COUNT:
        default:
            break;
        }
    }
    return complete;
}

/* ------------------------------------------------------------------ */
/* 3. 进程组信号目标                                                    */
/* ------------------------------------------------------------------ */

bool ming_child_pgid_usable(pid_t pid, pid_t pgid)
{
    /* pgid <= 1：0 表示"未设置/未知"，1 是 init 的组 —— 两者都不能当目标，
     * 否则 kill(-0) 会打到**本进程自己的组**（会话把自己杀了），
     * kill(-1) 更是"杀所有进程"。 */
    if (pid <= 1 || pgid <= 1)
        return false;
    /* 组归属必须与 pid 一致（setpgid(0,0) 的语义就是 pgid == pid）。
     * 不一致说明组关系被外部改过/查错了，此时退回单 pid 更安全。 */
    return pgid == pid;
}

pid_t ming_child_kill_target(pid_t pid, pid_t pgid)
{
    if (pid <= 0)
        return 0; /* 没有子进程：调用方必须跳过 kill(2) */
    if (ming_child_pgid_usable(pid, pgid))
        return -pgid; /* 组信号：连带收掉组件 fork 的孙进程 */
    return pid;       /* 退化：只打这一个进程 */
}
