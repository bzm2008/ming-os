/* 职责：ming-session 的启动顺序与降级决策 —— 纯逻辑层（无进程操作、无 IO）。
 *       把 ipc-summary §3 的启动顺序、§4 的 D1..D4 降级矩阵、监督循环的
 *       重启/退避决策全部抽成可在 cmocka 里直接验证的纯函数。
 * 契约：docs/design/ming-desktop-ipc-summary.md（§3 启动顺序、§4 失败与降级）
 *       docs/design/ming-desktop-config-schema.md（§4 session.json、§1.10 session.*）
 * 状态：M2 实现
 * 负责人：ming-session（会话总管）
 */
#ifndef MING_SESSION_LAUNCH_H
#define MING_SESSION_LAUNCH_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* ------------------------------------------------------------------ */
/* 组件定义                                                            */
/* ------------------------------------------------------------------ */

/* 启动批次：同一批次内的组件可并行，批次之间必须严格按序（§3 硬约束）。 */
typedef enum {
    PHASE_SETTINGS = 0,   /* ming-settings 后端：必须最先，其余组件要读配置 */
    PHASE_WM,             /* ming-wm：SHELL 需要 EWMH 属性 */
    PHASE_SHELL,          /* ming-shell：dock/顶栏要在应用恢复前就绪 */
    PHASE_PARALLEL,       /* store/updated/通知/输入法/音频/电源：可并行 */
    PHASE_OOBE,           /* OOBE 检查（独占前台，先于恢复） */
    PHASE_RESTORE,        /* 窗口恢复（渐进） */
    PHASE_STARTUP_APPS,   /* session.startup_apps */
    PHASE_COUNT
} ming_phase;

/* 组件 id（顺序即启动顺序；并发组内仍按此序 spawn）。 */
typedef enum {
    COMP_SETTINGS = 0,
    COMP_WM,
    COMP_SHELL,
    COMP_STORE,
    COMP_UPDATED,
    COMP_NOTIFICATIONS,
    COMP_INPUT_METHOD,
    COMP_AUDIO,
    COMP_POWER,
    /* 读屏（`care.read_aloud`，契约 :271）。**可选 + 条件式**：
     * 只有设置开启且 orca 在 PATH 里才真的 spawn（见 session-read-aloud.h）。
     * 排在 POWER 之后：读屏要读的是"已经就绪的桌面"，不是启动中的半成品。 */
    COMP_READ_ALOUD,
    COMP_OOBE,
    COMP_RESTORE,
    COMP_STARTUP_APPS,
    COMP_COUNT
} ming_component;

typedef enum {
    READY_PROBE_NONE = 0,   /* 无就绪探测：spawn 成功即视为就绪（可选项） */
    READY_PROBE_SETTINGS,   /* Settings1.Ready，上限 3s（§3 第 4 步） */
    READY_PROBE_WM,         /* _NET_SUPPORTING_WM_CHECK，上限 2s（§3 第 6 步） */
    READY_PROBE_SHELL,      /* Shell1.Ready，上限 5s（§3 第 8 步） */
} ming_ready_probe;

typedef struct {
    const char     *name;         /* 组件名（RestartComponent 用小写单词） */
    const char     *binary;       /* 可执行名 */
    ming_phase      phase;
    bool            critical;     /* true：失败走 D1/D3 关键路径；false：可选 */
    bool            essential;    /* true：必须存在 spawn 目标（缺失=启动失败）*/
    unsigned        ready_ms;     /* 就绪探测上限（毫秒），0 = READY_PROBE_NONE */
    ming_ready_probe probe;
} ming_component_spec;

/* 全组件规格表（const，进程内只读）。 */
const ming_component_spec *ming_component_table(size_t *count_out);

const ming_component_spec *ming_component_by_name(const char *name);

/* ------------------------------------------------------------------ */
/* 就绪探测决策（§3 第 4/6/8 步的超时→重试→降级链）                      */
/* ------------------------------------------------------------------ */

typedef enum {
    READY_ACTION_CONTINUE = 0,  /* 就绪，进入下一组件 */
    READY_ACTION_RETRY_ONCE,    /* 超时：按契约重试一次（wm/shell） */
    READY_ACTION_DEGRADE,       /* 重试仍失败：降级（D1 / D3） */
    READY_ACTION_PROCEED_WARN,  /* settings 超时：用默认值继续 + 记 warning */
    READY_ACTION_FATAL,         /* 关键组件且无降级路径（契约不允许；防御） */
} ming_ready_action;

/* 就绪探测失败一次时的决策。attempt 从 1 开始。
 * settings（PHASE_SETTINGS）：3s 超时 → 用默认值继续，记 warning（§3 第 4 步）。
 * wm（PHASE_WM）：2s 超时 → 重试一次 → 仍失败降级 D1（§4.1 D1）。
 * shell（PHASE_SHELL）：5s 超时 → 重试一次 → 仍失败降级 D3（§4.1 D3）。
 * 其余：无就绪探测，不会走到这里。 */
ming_ready_action ming_ready_decision(ming_component comp, unsigned attempt);

/* ------------------------------------------------------------------ */
/* 降级矩阵 D1..D4                                                     */
/* ------------------------------------------------------------------ */

typedef enum {
    DEGRADE_NONE = 0,
    DEGRADE_WM_BUILTIN,        /* D1：内置最小 WM 模式 + 通知 */
    DEGRADE_WM_BUILTIN_AFTER3, /* D2：wm 连续 3 次崩溃 → 进 D1 */
    DEGRADE_SHELL_NOBAR,       /* D3：无 dock/顶栏 + 常驻"应用"按钮 */
    DEGRADE_SHELL_RESTARTED,   /* D4：shell 运行中崩溃 → 立即重启（≤1s） */
    DEGRADE_RESTART,           /* D5..D8 类：可选组件崩溃 → 静默重启+日志 */
    DEGRADE_OOBE_SKIP,         /* D14：OOBE 连续 3 次失败 → 标记完成跳过 */
} ming_degrade;

/* 运行中崩溃（监督循环发现）时的降级决策。
 * - wm：立即 --replace 重启；连续 3 次崩溃 → D1（§4.1 D2）
 * - shell：立即重启（§4.1 D4）
 * - 其他可选组件：重启（D5..D8/D14 语义归并；OOBE 连续 3 次 → 跳过）
 * - settings：重启，其他组件继续用内存最后已知值，不连锁（§4.2 规则 5） */
ming_degrade ming_crash_decision(ming_component comp, unsigned crash_streak);

/* ------------------------------------------------------------------ */
/* 监督循环（10s 周期，仅检查存活，不做业务）                            */
/* ------------------------------------------------------------------ */

typedef struct {
    unsigned    restart_count;   /* 本组件累计重启次数 */
    unsigned    crash_streak;    /* 连续崩溃次数（成功渡过一个周期清零） */
    int64_t     last_restart_ms; /* 上次重启时刻（monotonic ms） */
    bool        degraded;        /* 已进入降级模式 */
    bool        given_up;        /* 退避到上限后放弃（不再自动重启） */
} ming_supervision_state;

/* 退避：1s、2s、4s、8s、16s 封顶；degraded/given_up 由 streak 决定。 */
#define MING_SUPERVISE_PERIOD_MS 10000
#define MING_RESTART_BACKOFF_MAX_MS 16000
#define MING_WM_CRASH_LIMIT 3   /* D2：连续 3 次 → D1 */
#define MING_OOBE_CRASH_LIMIT 3 /* D14：连续 3 次 → 跳过 OOBE */

/* 重启退避毫秒数（纯函数）。 */
int64_t ming_backoff_ms(unsigned crash_streak);

/* 单次监督周期的动作决策。component_dead = 探测时进程已退出。
 * alive → 清零 streak，给恢复机会；dead → 返回应执行的动作与退避。 */
typedef enum {
    SUPERVISE_OK = 0,      /* 存活，不动 */
    SUPERVISE_RESTART,     /* 需要重启（可能带退避延迟） */
    SUPERVISE_DEGRADE_WM,  /* wm 连续 3 次崩溃 → 进内置最小 WM 模式 */
    SUPERVISE_SKIP_OOBE,   /* OOBE 连续 3 次崩溃 → 标记完成跳过 */
    SUPERVISE_GIVE_UP,     /* 退避上限后再崩溃 → 放弃自动重启，仅记日志 */
} ming_supervise_action;

ming_supervise_action ming_supervise_decision(ming_component comp,
                                              const ming_supervision_state *st,
                                              bool component_dead);

/* ------------------------------------------------------------------ */
/* session.json 写入决策（§4.3 配置文档）                               */
/* ------------------------------------------------------------------ */

typedef enum {
    SAVE_REASON_LOGOUT = 0, SAVE_REASON_SHUTDOWN, SAVE_REASON_REBOOT,
    SAVE_REASON_SUSPEND, SAVE_REASON_CRASH,
} ming_save_reason;

const char *ming_save_reason_str(ming_save_reason reason);

/* 每 5 分钟自动快照仅在窗口集合变化时写（§4.3 写入时机）。 */
#define MING_SNAPSHOT_PERIOD_MS (5 * 60 * 1000)

/* ------------------------------------------------------------------ */
/* wm 的启动参数（缺陷 B23：崩溃后旧 WM 变孤儿 → 新会话必须"接管"）        */
/* ------------------------------------------------------------------ */

/* 契约 §3 第 5 步的原文是「启动 ming-wm（**--replace 若已有**）」——
 * 括号里那半句就是本节存在的理由：会话启动时桌面**可能**已经有一个 WM
 * （上一个会话崩溃后留下的孤儿）。此时不带 --replace 的话，新 WM 会在
 * 抢 WM_S0 / SubstructureRedirect 时失败并以 MING_WM_EXIT_ALREADY_WM
 * 退出 → 会话只能走 D1（--minimal）→ 而 minimal 那条路在"已有 WM 占着
 * 服务器侧独占资源"时同样起不来 → 用户看到**有窗口、无装饰、无合成的裸 X**。
 *
 * `desktop/wm/src/takeover.c` 已经实现了 ICCCM 2.8 的接管握手（请旧 WM
 * 释放 WM_S0 → 等待 → acquire + 设 SubstructureRedirect），所以会话这边
 * 唯一要做的事就是**把 --replace 传下去**（旧实现只启动裸 binary）。 */
typedef enum {
    MING_WM_ARGS_PLAIN = 0,       /* 干净桌面：裸 ming-wm */
    MING_WM_ARGS_REPLACE,         /* 已有 WM（孤儿/上个会话）→ --replace 接管 */
    MING_WM_ARGS_MINIMAL,         /* D1 降级：--minimal（仅 map/raise/close） */
    MING_WM_ARGS_MINIMAL_REPLACE, /* D1 + 已有 WM：--minimal --replace */
} ming_wm_args;

/* 纯逻辑：该给 wm 传什么参数。
 *   degraded_minimal=true 优先（D1 是契约强制的降级形态，不能被 --replace
 *   覆盖成"普通模式"——那等于悄悄取消降级，违反 §4.2 规则 3"降级必须可见"）。 */
ming_wm_args ming_wm_start_args(bool wm_already_running, bool degraded_minimal);

/* 参数表（以 NULL 结尾，可直接当 ming_spawn 的 argv_extra）。 */
const char *const *ming_wm_args_argv(ming_wm_args a);

const char *ming_wm_args_name(ming_wm_args a);

/* ming-wm 的"已有别的 WM 占着"退出码。数值来自 desktop/wm/include/ming-wm.h
 * 的 MING_WM_EXIT_ALREADY_WM = 5；这里不 include 那个头（session 不依赖 wm 的
 * 实现头），但用同一个数值，并在 session-launch.c 的注释里写明来源。 */
#define MING_WM_EXIT_ALREADY_WM_CODE 5

/* wm 启动失败后该怎么办（纯逻辑）。 */
typedef enum {
    MING_WM_EXIT_ACTION_RETRY_REPLACE = 0, /* 撞 ALREADY_WM 且还没用过 --replace → 用 --replace 重试（接管） */
    MING_WM_EXIT_ACTION_DEGRADE_D1,        /* 已经用过 --replace 仍撞 → 放弃，走 D1 */
    MING_WM_EXIT_ACTION_OTHER,             /* 不是 ALREADY_WM → 交给原有重试/降级链 */
} ming_wm_exit_action;

/* exit_code 为子进程退出码（被信号杀死是负数，由 ming_reap 给出）。
 * already_used_replace = 本次启动是否已经带过 --replace（防无限重试）。 */
ming_wm_exit_action ming_wm_exit_action_for(int exit_code,
                                            bool already_used_replace);

#endif /* MING_SESSION_LAUNCH_H */
