/* 职责：合盖 / 电源键 / 睡眠的**纯逻辑层**（无 D-Bus、无 libsystemd、无 IO、
 *       无进程操作）。
 *
 *       B22 缺陷（对抗性复盘发现，PM 已核实）：
 *         modules/01_base.sh 写了 HandleLidSwitch=lock，而 logind 的 `lock`
 *         动作**不是**"自己锁屏"，而是往会话的 system bus 对象
 *         /org/freedesktop/login1/session/<id> 上发 `Lock` 信号。
 *         ming-session 当时**没有任何 D-Bus 监听**（grep dbus main.c = 7，
 *         全是注释和日志字符串）→ 信号发出去了没人收 → 合盖关屏、会话不锁、
 *         开盖即见桌面。
 *
 *       为什么把策略与总线分开：
 *         策略 = 给定"收到哪个信号 / 当前处于什么状态" → 该做什么动作。
 *         这是纯函数，可以在 macOS 上用 cmocka 全量覆盖（幂等、未知信号、
 *         总线不可用、锁屏失败兜底、电源键各档）。
 *         总线 = sd-bus 连 system bus、订阅信号、把信号塞进队列。
 *         那部分只能在真 systemd + 真合盖上验证，且必须能优雅降级
 *         （见 session-logind.h）。
 *
 * 契约：docs/design/ming-desktop-dbus-api.md
 *         §2.1 Lock()（I-0 幂等）
 *         §7.2 logind 对接表（`Lock` 信号 = 合盖/电源键要求锁屏 → 必须响应；
 *              PrepareForSleep(b)：true=即将睡眠，false=已唤醒；
 *              PrepareForShutdown 见同节）
 *       docs/design/ming-desktop-config-schema.md
 *         §1.9 power.power_key（"ask"|"suspend"|"shutdown"|"nothing"，
 *              默认 "ask" = 弹确认框）
 *         §1.10 session.lock_timeout
 *       为什么不选"会话层拦截合盖"（Inhibit handle-lid-switch）：
 *         dbus-api.md §7.2 明写 "由 logind 的 HandleLidSwitch= 配置决定；
 *         ……而不是在会话层拦截——拦截会与 logind 的默认行为竞争"。
 *         合盖的**动作**（suspend/hibernate/shutdown）归 logind.conf.d +
 *         ming-settings 管；会话侧只负责把 logind 已经要求的"锁屏"落实。
 *         所以这里订阅 `Lock` 信号（方案 b），不接管合盖（方案 a）。
 *
 * 状态：de-ming-2650 B22
 * 负责人：ming-session（会话总管）
 */
#ifndef MING_SESSION_POWER_EVENTS_H
#define MING_SESSION_POWER_EVENTS_H

#include <stdbool.h>
#include <stddef.h>
#include <time.h>       /* struct timespec（电源键事件身份） */

/* ------------------------------------------------------------------ */
/* 一、信号分类                                                        */
/* ------------------------------------------------------------------ */

/* 我们关心的 logind 信号（其余一律 UNKNOWN → 忽略）。
 *
 * PrepareForSleep(true/false) 拆成两个枚举而不是"一个信号 + 一个 bool"：
 * 决策表对两者的处理**完全不对称**（true → 可能锁屏；false → 只清睡眠
 * 标记，绝不锁屏），拆开后决策函数里没有"忘记看 bool"的空间。 */
typedef enum {
    MING_POWER_SIGNAL_UNKNOWN = 0,        /* 不认识的信号：忽略（不猜） */
    MING_POWER_SIGNAL_LOCK,               /* Session.Lock：合盖 / loginctl lock-session */
    MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER, /* Manager.PrepareForSleep(true) */
    MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_LEAVE, /* Manager.PrepareForSleep(false) */
    MING_POWER_SIGNAL_PREPARE_FOR_SHUTDOWN,    /* Manager.PrepareForShutdown(true/false) */
} ming_power_signal;

/* D-Bus 成员名 + 可选 bool 参数 → 信号种类。
 *
 * member 为 NULL / 不认识 → UNKNOWN（**不**按前缀猜）。
 * 对 PrepareForSleep 来说 bool_arg 才有意义（true=进入睡眠，false=唤醒）；
 * 对 Lock 来说没有参数，bool_arg 被忽略 —— 但为了让调用方不必分支，
 * 这里接受它并且只对 PrepareForSleep 生效。 */
ming_power_signal ming_power_signal_from_member(const char *member, bool bool_arg);

/* 信号名（日志用，固定小写连字符词，便于 grep）。永不为 NULL。 */
const char *ming_power_signal_name(ming_power_signal sig);

/* ------------------------------------------------------------------ */
/* 二、动作与状态                                                      */
/* ------------------------------------------------------------------ */

/* 本轮要执行的动作。只有两种：
 *   NONE —— 忽略 / 幂等吞掉 / 功能已停用（原因写在 decision.reason 里）
 *   LOCK —— 调已有的 do_lock()（契约 §2.1，I-0 幂等）
 *
 * 为什么不把 SUSPEND/SHUTDOWN 放进来：合盖的挂起/休眠/关机是 logind 按
 * HandleLidSwitch= 自己做的（契约 §7.2），会话侧重复做会双触发。 */
typedef enum {
    MING_POWER_ACTION_NONE = 0,
    MING_POWER_ACTION_LOCK,
} ming_power_action;

const char *ming_power_action_name(ming_power_action action);

/* 锁屏失败时的兜底（D13）。**永远**给 LOGINCTL：do_lock() 起不来说明
 * ming-lock 这条路断了，但 loginctl 是另一条独立的路（它自己走 system bus
 * 调 Session.Lock()），值得一试。真正的"两条都失败"由调用方记日志。 */
typedef enum {
    MING_POWER_FALLBACK_NONE = 0,
    MING_POWER_FALLBACK_LOGINCTL, /* loginctl lock-session（D13） */
} ming_power_fallback;

const char *ming_power_fallback_name(ming_power_fallback fb);

/* 决策结果。reason 永远非 NULL（日志里直接打，不做 NULL 判断）。 */
typedef struct {
    ming_power_action action;
    const char *reason;
} ming_power_decision;

/* 跨信号累积的状态。**全部字段都由本模块维护**，调用方只读。
 *
 * lock_requested 的语义要精确：它表示"已经就'锁屏'下过一次决定，且
 * 这次锁屏还**没有被撤销**"。它不是 g_locked 的副本 —— g_locked 描述
 * 真实进程，lock_requested 描述"信号层面已经满足过要求"。两者分开的
 * 理由：合盖信号可能在 ming-lock 还没起来的 200ms 内连发两次（内核
 * 抖动、logind 重发），这时 g_locked 还是 false，但我们已经决定锁屏了，
 * 第二次必须被吞掉，否则会 spawn 两个锁屏进程。 */
typedef struct {
    bool enabled;         /* system bus + logind 可用（适配层给） */
    bool lock_requested;  /* 已要求锁屏，等待 notify_unlocked / lock_failed 复位 */
    bool sleeping;        /* 已收到 PrepareForSleep(true)，尚未收到 (false) */
    unsigned locks;       /* 实际下发的 LOCK 决定数 */
    unsigned suppressed;  /* 被幂等吞掉的重复信号数 */
    unsigned failures;    /* do_lock() 失败次数 */
} ming_power_state;

/* 初始状态：未启用、无任何请求（等价于全零，但显式成函数，
 * 免得调用方 memset 出 enabled=false 的巧合）。 */
void ming_power_state_init(ming_power_state *st);

/* 适配层告知总线是否可用。不可用时**只**停用本功能，
 * 会话其它部分不受影响（幂等：重复设置同一值不产生副作用）。 */
void ming_power_set_enabled(ming_power_state *st, bool enabled);

bool ming_power_available(const ming_power_state *st);

/* ------------------------------------------------------------------ */
/* 三、核心决策                                                        */
/* ------------------------------------------------------------------ */

/* 收到一个信号 → 该做什么。
 *
 * lock_on_suspend = 契约 §7.3 步骤 3 的 session.lock_on_suspend
 * （默认 true：带着未锁的屏幕休眠会泄露内容）。只影响
 * PREPARE_FOR_SLEEP_ENTER 这一条路径。
 *
 * 幂等（契约 §2.1 的 I-0 在信号层的对应物）：同一个"锁屏要求"重复到达
 * → action=NONE、reason="duplicate-..."，suppressed++。这样 1 秒内 20 次
 * 合盖抖动也只 spawn 一次 ming-lock。 */
ming_power_decision ming_power_decide(ming_power_state *st, ming_power_signal sig,
                                      bool lock_on_suspend);

/* 用户解锁（ming-lock 进程退出）→ 允许下一次锁屏要求重新生效。
 * 由 main.c 的 sync_locked_state() 调用。**不是**由唤醒触发的：
 * 唤醒后屏幕仍然是锁着的（契约 §7.3 步骤 7"恢复锁屏层"），
 * 在那里清标记会让开盖后立刻再锁一次（自己锁自己）。 */
void ming_power_notify_unlocked(ming_power_state *st);

/* do_lock() 失败 / 锁屏进程起不来 → 走 D13 兜底。
 * 返回值恒为 MING_POWER_FALLBACK_LOGINCTL（见上面枚举的说明）；
 * 同时清掉 lock_requested（**必须**清：否则一次失败会让本会话永久
 * 无法再锁屏 —— 幂等标记把后续所有合盖都吞掉，比不锁更糟）。
 * failures++ 供日志/诊断使用。 */
ming_power_fallback ming_power_lock_failed(ming_power_state *st);

/* ------------------------------------------------------------------ */
/* 四、电源键                                                          */
/* ------------------------------------------------------------------ */

/* 契约 §1.9 power.power_key 的四档。 */
typedef enum {
    MING_POWER_KEY_NONE = 0,  /* "nothing"：什么都不做 */
    MING_POWER_KEY_ASK,       /* "ask"：弹确认对话框（契约默认） */
    MING_POWER_KEY_SUSPEND,   /* "suspend" */
    MING_POWER_KEY_SHUTDOWN,  /* "shutdown" */
} ming_power_key_action;

/* 设置字符串 → 动作。
 *
 * NULL / "" / 不认识的值 → MING_POWER_KEY_ASK（契约默认值）。
 * 为什么不是 NONE：未知配置**绝不能**退化成"直接关机"，也不能退化成
 * "电源键失灵"（用户会以为机器坏了）。ASK 是最安全的语义 —— 要求确认。
 * 为什么不是 SHUTDOWN：schema 的默认值是 "ask"，且 §7.2 明写"小白不能
 * 误触直接关机"。 */
ming_power_key_action ming_power_key_decide(const char *setting);

/* 降级：确认对话框在 shell 里（os.ming.Shell1，M3 才实现）。
 *
 * shell 不可用（M2/M3 未实现 / shell 崩了 / 调用超时）时，
 * "ask" **降级为 NONE**，而不是降级为 shutdown：
 *   · 契约 §7.2 的唯一理由是"小白不能误触直接关机"；
 *     降级成关机正好违反这条，等于把保护措施变成事故；
 *   · 电源键不响应是**可感知且可恢复**的（用户改用菜单关机），
 *     误关机是**不可恢复**的。宁可少做一个动作，不做错一个动作。
 * 其余档位（suspend/shutdown/nothing）与 shell 无关，原样返回。 */
ming_power_key_action ming_power_key_degrade(ming_power_key_action action,
                                             bool shell_available);

/* 名字（日志用）。永不为 NULL。 */
const char *ming_power_key_action_name(ming_power_key_action action);

/* 动作 → 契约里的设置字符串（"ask"/"suspend"/"shutdown"/"nothing"）。 */
const char *ming_power_key_setting_name(ming_power_key_action action);

/* ------------------------------------------------------------------ */
/* 五、零依赖 JSON 取值（只为一个字符串键）                             */
/* ------------------------------------------------------------------ */

/* 从 settings.json 文本里取一个**字符串**键（"a.b.c" 点分路径）。
 *
 * 为什么不用 session-idle.c 的解析器：那里只有 u64/bool 两个取值器，
 * 且都是 static 实现。为一个字符串键把 session-idle 拖进本模块的链接
 * 单元（以及它带来的设置归一化语义）不划算；本模块要保持"零依赖、
 * 单文件可测"。解析规则与 session-idle.c 保持一致：扁平扫描、
 * 只认 "key" : "value" 这一种形态、找不到就返回 false（不猜默认值）。 */
bool ming_power_json_str(const char *text, const char *dotkey,
                         char *out, size_t out_len);

/* ------------------------------------------------------------------ */
/* 六、电源键事件文件的"该不该消费"判据（de-ming-2650）                  */
/* ------------------------------------------------------------------ */

/* 事件文件 = /run/ming-power/power-key-request。会话侧 100ms 轮询：
 *   stat 一次 → 用本函数判断该不该消费 → 该消费才 open/read/unlink。
 * 文件系统部分在 main.c 的 power_key_request_consume()（无法离线单测）；
 * 下面这个是**纯判据**，输入只有布尔结果与 mtime，cmocka 可穷举：
 *
 *   dir_ok    父目录可信（uid==0 且无组/其他写位）
 *   size_ok   0 < st_size <= 64
 *   cur_mtime 本次 stat 的 st_mtim（事件身份：每按一次键一个新 mtime）
 *   prev      上次**已消费**事件的身份；have=false = 从未消费过
 *
 * 规则：
 *   · dir_ok / size_ok 任何一条不满足 → false（坏文件绝不进动作分发）；
 *   · prev->have == false → true（第一次见到合法事件，直接消费）；
 *   · 否则只有 mtime 与上次已消费的**不同**才是新事件（同一事件在
 *     unlink 失败等情况下会连续多轮被 stat 到，不能重复消费 ——
 *     否则一次按键会被分发成两次 suspend/shutdown）。 */
typedef struct {
    struct timespec mtime;  /* 上次已消费事件的 st_mtim（have=true 时有意义） */
    bool have;              /* false = 从未消费过任何事件 */
} ming_power_key_seen;

bool ming_power_key_should_consume(const ming_power_key_seen *prev,
                                   const struct timespec *cur_mtime,
                                   bool dir_ok, bool size_ok);

#endif /* MING_SESSION_POWER_EVENTS_H */
