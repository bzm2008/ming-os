/* 职责：空闲检测 / 自动锁屏 / 息屏的**纯逻辑层**（无 IO、无 X、无进程操作）。
 *
 *       为什么必须把"策略"与"X 查询"分开：
 *         策略 = 给定当前空闲秒数 + 设置 → 该执行哪个动作。这是纯函数，
 *         可以在 macOS 上用 cmocka 全量覆盖边界（阈值差 1 秒、多阈值同时
 *         满足、0=禁用、抑制）。
 *         X 查询 = XScreenSaverQueryInfo（MIT-SCREEN-SAVER）拿空闲秒数、
 *         DPMS 扩展控制显示器。只能在真 X server 上验证，且必须能优雅降级。
 *       拆开后：本文件的每条规则都有离线用例；X 侧的失败只影响空闲功能，
 *       不影响会话其它部分（见 session-idle-x11.h）。
 *
 * 契约：docs/design/ming-desktop-config-schema.md
 *         §1.9 power.idle_dim(300) / power.idle_sleep_display(600) /
 *              power.idle_suspend(1800)
 *         §1.10 session.lock_timeout(300)
 *         §2.5 components.screensaver_inhibit（允许应用抑制锁屏）
 * 状态：de-ming-2650 P0（空闲检测/自动锁屏/息屏：此前 desktop/ 下 0 实现）
 * 负责人：ming-session（会话总管）
 */
#ifndef MING_SESSION_IDLE_H
#define MING_SESSION_IDLE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* ------------------------------------------------------------------ */
/* 动作级别                                                            */
/* ------------------------------------------------------------------ */

/* 数值即**严重度**（IDLE_NONE < DIM < BLANK < LOCK < SUSPEND）。
 * 顺序不是随手排的：ming_idle_decide() 的"取最严重"就是按这个序比较，
 * ming_idle_action_rank() 也直接返回枚举值 —— 两者必须永远一致。 */
typedef enum {
    IDLE_NONE = 0,     /* 无动作（或需要恢复到正常状态） */
    IDLE_DIM,          /* 变暗：power.idle_dim */
    IDLE_BLANK,        /* 息屏 / DPMS off：power.idle_sleep_display */
    IDLE_LOCK,         /* 自动锁屏：session.lock_timeout */
    IDLE_SUSPEND,      /* 挂起：power.idle_suspend */
} idle_action_t;

/* 严重度序号（= 枚举值，但显式成函数，调用方不依赖枚举的数值巧合）。 */
int ming_idle_action_rank(idle_action_t action);

/* 动作名（日志用，固定小写单词，便于 grep）。永不为 NULL。 */
const char *ming_idle_action_name(idle_action_t action);

/* 动作是否**升级**：next 比 prev 更严重。
 *
 * 为什么要这个函数：空闲策略每秒都会算出同一个结果（例如 idle=400 时
 * 每轮都算 IDLE_LOCK）。如果每轮都执行，就会每秒 spawn 一次 ming-lock、
 * 每秒发一次 DPMS ForceLevel —— 动作必须**幂等**。做法是调用方保存上次
 * 执行的动作，只在**升级**时执行（见 main.c 的 idle_apply）。
 * 同级别重复 → false（不重复执行）；降级 → false（由 restore 路径处理）。 */
bool ming_idle_action_is_upgrade(idle_action_t prev, idle_action_t next);

/* 动作是否**需要恢复**：从 prev 降到 next，且 prev 曾经改动过显示器
 * （DIM/BLANK 及以上）。有活动（idle 归零）时调用方据此把 DPMS 重新
 * 打开、撤销 DIM。 */
bool ming_idle_action_needs_restore(idle_action_t prev, idle_action_t next);

/* ------------------------------------------------------------------ */
/* 策略：给定空闲秒数 + 阈值 → 动作                                     */
/* ------------------------------------------------------------------ */

/* 阈值是否达到。**0 表示禁用该级**（契约 §1.9 的 idle_dim=0 "关"、
 * idle_suspend=0 "从不"；本实现对 lock_after 也取同一语义 —— 注意契约
 * §1.10 把 session.lock_timeout=0 写成"立即"，与"禁用"冲突，见
 * session-idle.c 顶部的说明）。 */
bool ming_idle_threshold_reached(uint64_t idle_seconds, uint64_t after);

/* 核心决策：返回该执行的**唯一**动作（多个阈值同时满足时取最严重者：
 * suspend > lock > blank > dim）。
 *
 * inhibited 的语义（**重要判断，见 session-idle.c 的详细论证**）：
 *   inhibited == true 时压制 DIM / BLANK / SUSPEND（省电与息屏属于
 *   "screensaver"语义，应用有权抑制），但**不压制 LOCK**。理由：锁屏是
 *   安全边界，而"全屏播视频"恰恰是最容易让用户离开工位后永不锁屏的场景
 *   —— 正是本次 P0 要修的缺陷。契约 §2.5 的 components.screensaver_inhibit
 *   关掉后（false）连这层抑制本身都不允许，等于强制全策略。 */
idle_action_t ming_idle_decide(uint64_t idle_seconds, uint64_t lock_after,
                               uint64_t dim_after, uint64_t blank_after,
                               uint64_t suspend_after, bool inhibited);

/* 显示器通道的子决策：只考虑 dim / blank 两级，与 lock / suspend **正交**。
 *
 * 为什么需要它：ming_idle_decide() 取最严重，于是 lock_after(300) 一旦先到，
 * LOCK(3) > BLANK(2) 会让 power.idle_sleep_display(600) **永远选不中** ——
 * 锁屏之后屏幕再也不息屏，等于把这次 P0 的另一半（息屏省电）废掉。
 * 真实桌面是两个独立通道：
 *   显示器通道 dim → blank → （保持 blank）
 *   系统通道   lock → suspend
 * 本函数给出显示器通道的动作，main.c 两个通道各自维护"上次动作"并各自
 * 只在升级时执行。返回 IDLE_NONE / IDLE_DIM / IDLE_BLANK 三者之一。 */
idle_action_t ming_idle_decide_display(uint64_t idle_seconds, uint64_t dim_after,
                                       uint64_t blank_after, bool inhibited);

/* ------------------------------------------------------------------ */
/* 设置：默认值 + 归一化（契约 §1.9 / §1.10）                            */
/* ------------------------------------------------------------------ */

typedef struct {
    uint64_t dim_after;       /* power.idle_dim            默认 300，0=关 */
    uint64_t blank_after;     /* power.idle_sleep_display  默认 600，0=关 */
    uint64_t suspend_after;   /* power.idle_suspend        默认 1800，0=从不 */
    uint64_t lock_after;      /* session.lock_timeout      默认 300 */
    bool inhibit_allowed;     /* components.screensaver_inhibit 默认 true */
} ming_idle_settings;

/* 契约默认值（含 schema_version 无关的那几个数）。 */
ming_idle_settings ming_idle_settings_default(void);

/* 归一化：
 *   1) 按契约范围钳位（dim 0–3600 / blank 0–7200 / suspend 0–14400 /
 *      lock 0–3600）；
 *   2) §1.9 硬规则：power.idle_suspend 必须 > power.idle_sleep_display，
 *      否则 suspend 归一化为 blank + 60。**仅当两者都非 0**（0=禁用/从不
 *      不能被这条规则"救活"成 60）。 */
ming_idle_settings ming_idle_settings_normalize(ming_idle_settings in);

/* ------------------------------------------------------------------ */
/* 抑制：全屏应用检测 + 契约开关                                        */
/* ------------------------------------------------------------------ */

/* 是否抑制空闲动作。fullscreen_count 来自 X（root 上带
 * _NET_WM_STATE_FULLSCREEN 的窗口数），inhibit_allowed 来自
 * components.screensaver_inhibit。负数（查询失败）按 0 处理 —— 查询失败
 * 不能反过来把用户锁死。 */
bool ming_idle_inhibited(int fullscreen_count, bool inhibit_allowed);

/* ------------------------------------------------------------------ */
/* 零依赖 JSON 取值（settings.json / shell.json 的两层键）              */
/* ------------------------------------------------------------------ */

/* 取 "section.key": <整数>。成功返回 true 并写 *out；缺键/非整数返回 false
 * （调用方用契约默认值）。值必须是纯十进制无符号整数（不认负数/小数/
 * 科学计数法 —— 这些在契约里都不合法，按"读到非法值回退默认"处理）。 */
bool ming_idle_json_u64(const char *text, const char *dotkey, uint64_t *out);

/* 取 "section.key": true|false。成功返回 true 并写 *out。 */
bool ming_idle_json_bool(const char *text, const char *dotkey, bool *out);

#endif /* MING_SESSION_IDLE_H */
