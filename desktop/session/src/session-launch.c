/* 职责：ming-session 启动顺序与降级决策的纯逻辑实现（见 session-launch.h）。
 * 契约：docs/design/ming-desktop-ipc-summary.md（§3 启动顺序、§4 失败与降级）
 * 状态：M2 实现
 */
#include "session-launch.h"

#include <string.h>

/* 组件表里的读屏条目要引用常量（不重复写字面量，改一处漏一处的老毛病）。 */
#include "session-read-aloud.h"

/* ------------------------------------------------------------------ */
/* 组件表：顺序即启动顺序（§3 硬约束，不可交换）                         */
/* ------------------------------------------------------------------ */

static const ming_component_spec ming_components[COMP_COUNT] = {
    /* 按 §3 的冻结顺序排列。phase/是否关键/就绪上限见 ipc-summary §3。 */
    [COMP_SETTINGS] = { .name = "settings", .binary = "ming-settings",
                        .phase = PHASE_SETTINGS, .critical = true, .essential = true,
                        .ready_ms = 3000, .probe = READY_PROBE_SETTINGS },
    [COMP_WM]       = { .name = "wm", .binary = "ming-wm",
                        .phase = PHASE_WM, .critical = true, .essential = true,
                        .ready_ms = 2000, .probe = READY_PROBE_WM },
    [COMP_SHELL]    = { .name = "shell", .binary = "ming-shell",
                        .phase = PHASE_SHELL, .critical = true, .essential = true,
                        .ready_ms = 5000, .probe = READY_PROBE_SHELL },
    [COMP_STORE]    = { .name = "store", .binary = "ming-store",
                        .phase = PHASE_PARALLEL, .critical = false },
    [COMP_UPDATED]  = { .name = "updated", .binary = "ming-updated",
                        .phase = PHASE_PARALLEL, .critical = false },
    /* 通知守护最后注册（§3：避免桌面就绪前弹启动期通知）——归入 PARALLEL 批次
     * 的末位启动顺序由 COMP 表顺序保证：通知在输入法/音频/电源之前。 */
    [COMP_NOTIFICATIONS] = { .name = "notifications", .binary = "ming-shell",
                             .phase = PHASE_PARALLEL, .critical = false },
    [COMP_INPUT_METHOD]  = { .name = "input-method", .binary = "fcitx5",
                             .phase = PHASE_PARALLEL, .critical = false },
    [COMP_AUDIO]         = { .name = "audio", .binary = "pipewire",
                             .phase = PHASE_PARALLEL, .critical = false },
    [COMP_POWER]         = { .name = "power", .binary = "ming-powerd",
                             .phase = PHASE_PARALLEL, .critical = false },
    /* 读屏（契约 :271 `care.read_aloud`）。**可选 + 条件式**：
     * 名字/可执行名与会话侧常量同源（session-read-aloud.h），不在这里
     * 重复写字面量 —— 否则改一处漏一处。`.essential = false` 表示
     * orca 不存在是**正常状态**（绝大多数机器没装），不是启动失败。
     * 真正的启停决策在 launch_component() 里由 ming_read_aloud_decide() 做。 */
    [COMP_READ_ALOUD]    = { .name = MING_READ_ALOUD_COMPONENT,
                             .binary = MING_READ_ALOUD_BINARY,
                             .phase = PHASE_PARALLEL, .critical = false },
    [COMP_OOBE]     = { .name = "oobe", .binary = "ming-oobe",
                        .phase = PHASE_OOBE, .critical = false },
    [COMP_RESTORE]  = { .name = "restore", .binary = "(internal)",
                        .phase = PHASE_RESTORE, .critical = false },
    [COMP_STARTUP_APPS] = { .name = "startup-apps", .binary = "(internal)",
                            .phase = PHASE_STARTUP_APPS, .critical = false },
};

const ming_component_spec *ming_component_table(size_t *count_out)
{
    if (count_out != NULL)
        *count_out = (size_t)COMP_COUNT;
    return ming_components;
}

const ming_component_spec *ming_component_by_name(const char *name)
{
    if (name == NULL)
        return NULL;
    for (int i = 0; i < COMP_COUNT; i++) {
        if (strcmp(ming_components[i].name, name) == 0)
            return &ming_components[i];
    }
    return NULL;
}

/* ------------------------------------------------------------------ */
/* 就绪探测决策                                                        */
/* ------------------------------------------------------------------ */

ming_ready_action ming_ready_decision(ming_component comp, unsigned attempt)
{
    switch (comp) {
    case COMP_SETTINGS:
        /* §3 第 4 步：超时 → 用默认值继续，记 warning（不阻塞会话）。 */
        return READY_ACTION_PROCEED_WARN;
    case COMP_WM:
        /* D1：2s 超时 → 重试一次 → 仍失败降级内置最小 WM。 */
        return (attempt <= 1) ? READY_ACTION_RETRY_ONCE : READY_ACTION_DEGRADE;
    case COMP_SHELL:
        /* D3：5s 超时 → 重试一次 → 仍失败无 dock/顶栏运行。 */
        return (attempt <= 1) ? READY_ACTION_RETRY_ONCE : READY_ACTION_DEGRADE;
    default:
        /* 无就绪探测的组件不会进入此函数；防御性返回。 */
        return READY_ACTION_FATAL;
    }
}

/* ------------------------------------------------------------------ */
/* 降级矩阵 D1..D4（+ 可选组件归并）                                    */
/* ------------------------------------------------------------------ */

ming_degrade ming_crash_decision(ming_component comp, unsigned crash_streak)
{
    switch (comp) {
    case COMP_WM:
        /* D2：立即 --replace（保留 X 连接）；连续 3 次崩溃 → 进 D1。 */
        if (crash_streak >= MING_WM_CRASH_LIMIT)
            return DEGRADE_WM_BUILTIN_AFTER3;
        return DEGRADE_RESTART;
    case COMP_SHELL:
        /* D4：立即重启（≤1s），dock/顶栏 300ms 内恢复。 */
        return DEGRADE_SHELL_RESTARTED;
    case COMP_OOBE:
        /* D14：连续 3 次失败 → 标记 oobe.completed=true 跳过（不卡用户）。 */
        if (crash_streak >= MING_OOBE_CRASH_LIMIT)
            return DEGRADE_OOBE_SKIP;
        return DEGRADE_RESTART;
    default:
        /* D5..D8：可选组件崩溃 → 重启；不连锁（§4.2 规则 5）。 */
        return DEGRADE_RESTART;
    }
}

/* ------------------------------------------------------------------ */
/* 监督循环                                                            */
/* ------------------------------------------------------------------ */

int64_t ming_backoff_ms(unsigned crash_streak)
{
    /* 1s, 2s, 4s, 8s, 16s 封顶。streak 从 1 计。 */
    int64_t ms = 1000;
    for (unsigned i = 1; i < crash_streak && ms < MING_RESTART_BACKOFF_MAX_MS; i++)
        ms *= 2;
    if (ms > MING_RESTART_BACKOFF_MAX_MS)
        ms = MING_RESTART_BACKOFF_MAX_MS;
    return ms;
}

ming_supervise_action ming_supervise_decision(ming_component comp,
                                              const ming_supervision_state *st,
                                              bool component_dead)
{
    if (st == NULL)
        return SUPERVISE_OK;

    if (!component_dead) {
        /* 存活：连续崩溃计数清零（§4.2 规则 4 的"给恢复机会"）。 */
        return SUPERVISE_OK;
    }

    if (st->given_up) {
        /* 已放弃自动重启的组件不再拉起（只记日志，等 RestartComponent）。 */
        return SUPERVISE_GIVE_UP;
    }

    switch (comp) {
    case COMP_WM:
        if (st->crash_streak + 1 >= MING_WM_CRASH_LIMIT)
            return SUPERVISE_DEGRADE_WM;
        return SUPERVISE_RESTART;
    case COMP_OOBE:
        if (st->crash_streak + 1 >= MING_OOBE_CRASH_LIMIT)
            return SUPERVISE_SKIP_OOBE;
        return SUPERVISE_RESTART;
    default:
        return st->degraded ? SUPERVISE_GIVE_UP : SUPERVISE_RESTART;
    }
}

/* ------------------------------------------------------------------ */
/* session.json                                                        */
/* ------------------------------------------------------------------ */

const char *ming_save_reason_str(ming_save_reason reason)
{
    switch (reason) {
    case SAVE_REASON_LOGOUT:  return "logout";
    case SAVE_REASON_SHUTDOWN: return "shutdown";
    case SAVE_REASON_REBOOT:  return "reboot";
    case SAVE_REASON_SUSPEND: return "suspend";
    case SAVE_REASON_CRASH:   return "crash";
    }
    return "unknown";
}

/* ------------------------------------------------------------------ */
/* wm 的启动参数（缺陷 B23）                                            */
/* ------------------------------------------------------------------ */

ming_wm_args ming_wm_start_args(bool wm_already_running, bool degraded_minimal)
{
    /* 顺序即优先级：D1 是契约强制的降级形态，不能被 --replace 覆盖成普通模式
     * （那等于悄悄取消降级，违反 §4.2 规则 3）。 */
    if (degraded_minimal)
        return wm_already_running ? MING_WM_ARGS_MINIMAL_REPLACE
                                  : MING_WM_ARGS_MINIMAL;
    return wm_already_running ? MING_WM_ARGS_REPLACE : MING_WM_ARGS_PLAIN;
}

const char *const *ming_wm_args_argv(ming_wm_args a)
{
    /* 静态常量表：ming_spawn 只读不写，且会在 fork 之后立刻 exec。 */
    static const char *const plain[]   = { NULL };
    static const char *const replace[] = { "--replace", NULL };
    static const char *const minimal[] = { "--minimal", NULL };
    static const char *const minimal_replace[] = { "--minimal", "--replace", NULL };

    switch (a) {
    case MING_WM_ARGS_PLAIN:           return plain;
    case MING_WM_ARGS_REPLACE:         return replace;
    case MING_WM_ARGS_MINIMAL:         return minimal;
    case MING_WM_ARGS_MINIMAL_REPLACE: return minimal_replace;
    }
    return plain;
}

const char *ming_wm_args_name(ming_wm_args a)
{
    switch (a) {
    case MING_WM_ARGS_PLAIN:           return "plain";
    case MING_WM_ARGS_REPLACE:         return "--replace";
    case MING_WM_ARGS_MINIMAL:         return "--minimal";
    case MING_WM_ARGS_MINIMAL_REPLACE: return "--minimal --replace";
    }
    return "?";
}

ming_wm_exit_action ming_wm_exit_action_for(int exit_code,
                                            bool already_used_replace)
{
    /* MING_WM_EXIT_ALREADY_WM = 5（desktop/wm/include/ming-wm.h）。
     * 这个分支就是 B23 的第二半：新会话撞上孤儿 WM 时**接管**（--replace），
     * 而不是立刻失败进 D1（D1 的 minimal 在服务器侧独占资源被占着时也起不来
     * → 裸 X）。只允许重试一次：already_used_replace 为真说明接管也失败了，
     * 此时如实走 D1，绝不无限重试（§4.2 规则 1 的"桌面永远可用"要求有上限）。 */
    if (exit_code != MING_WM_EXIT_ALREADY_WM_CODE)
        return MING_WM_EXIT_ACTION_OTHER;
    if (already_used_replace)
        return MING_WM_EXIT_ACTION_DEGRADE_D1;
    return MING_WM_EXIT_ACTION_RETRY_REPLACE;
}
