/* 职责：`care.read_aloud`（读屏）的**启动决策** —— 纯逻辑，无 I/O、无 X、无 dbus。
 *
 *       26.5.0 的尴尬现状：设置界面**已经做对了**（`assets/ming-settings.py`
 *       检测 orca、置灰开关、显示安装命令），但会话侧**一处引用都没有**
 *       （`grep -rn read_aloud desktop/session/src` 为空）。
 *       ⇒ 用户装好 orca、打开开关，**什么都不会发生**。
 *
 *       这和对抗性复盘里 C 角批评的「界面对用户撒谎」是同一类：
 *       界面看起来完整，后端不做。本模块把"要不要拉起读屏"从 UI 里
 *       挪到会话总管，让它真的变成一条链路。
 *
 *       本模块只做两件事，全部纯逻辑：
 *         1. 把 (设置值, orca 是否存在) 决策成"拉起 / 跳过 / 未安装"；
 *         2. 给出该决策对应的日志事件名（调用方照它记，不自己拼字符串）。
 *
 *       真正"读屏能不能用"必须在装了 orca + AT-SPI 的机器上敲键验证
 *       （见 test-read-aloud.c 的"必须真机"清单）。
 *
 * 契约：docs/design/ming-desktop-config-schema.md:271
 *         `| care.read_aloud | b | false | | 读屏（依赖 orca，未安装时 NotSupported） |`
 *       docs/design/ming-desktop-config-schema.md:278
 *         `care.read_aloud = true 但 orca 未安装 → Set 返回 NotSupported，
 *          UI 显示"未安装读屏组件"。`
 * 状态：M7 Beta 硬化（契约键 0 后端）
 * 负责人：ming-session（会话总管）
 */
#ifndef MING_SESSION_READ_ALOUD_H
#define MING_SESSION_READ_ALOUD_H

#include <stdbool.h>

/* 读屏后端组件的名字（组件表里用、日志里用、RestartComponent 也用这个）。 */
#define MING_READ_ALOUD_COMPONENT "read-aloud"

/* 读屏后端的可执行名。**必须是 orca**：契约 :271 写死了依赖它。 */
#define MING_READ_ALOUD_BINARY "orca"

/* 启动决策。 */
typedef enum {
    /* 设置关闭 → 不拉起。**这是默认值**（契约 `false`），
     * 也是绝大多数用户的状态 —— 不能因为"读屏是个好功能"就默认开：
     * 读屏会持续朗读屏幕内容，对不需要的人是纯粹的骚扰。 */
    MING_READ_ALOUD_SKIP_DISABLED = 0,

    /* 设置开启 + orca 在 PATH 里 → 拉起，交给现有监督循环
     * （崩溃重启 + 1s/2s/4s/8s/16s 退避 + 连续 3 次放弃）。 */
    MING_READ_ALOUD_RUN,

    /* 设置开启 + orca **不在** PATH → 不拉起，记 warn。
     * **绝不崩、绝不假装成功**：契约要求这种情形是 NotSupported 语义，
     * 会话侧能达到的最低要求是"如实记一条日志，让排障有据"。 */
    MING_READ_ALOUD_NOT_INSTALLED,
} ming_read_aloud_action;

/* 决策：(设置值, orca 是否可执行) → 动作。**纯函数**。
 *
 * setting_true 只接受 true/false（调用方从 settings.json 的
 * `care.read_aloud` 读出；**读不到时调用方要传 false**，即契约默认值 ——
 * 本函数不去猜"缺键"和"显式 false"的区别，那是调用方的职责）。 */
ming_read_aloud_action ming_read_aloud_decide(bool setting_true,
                                              bool orca_present);

/* 动作 → 日志事件名（静态字符串，永不返回 NULL）。
 *
 * 统一在这里给名字，是为了让"跳过"和"未安装"在日志里**一眼可区分**：
 *   SKIP_DISABLED  → "read-aloud-disabled"   （正常，不是问题）
 *   RUN            → "read-aloud"            （正常）
 *   NOT_INSTALLED  → "read-aloud-missing"    （warn 级，需要用户装 orca）
 *
 * 调用方**不要**自己用三元表达式拼事件名 —— 那样改一处漏一处。 */
const char *ming_read_aloud_event(ming_read_aloud_action a);

/* 动作 → 是否应该记成 warn 级。只有 NOT_INSTALLED 是 warn。 */
bool ming_read_aloud_is_warn(ming_read_aloud_action a);

/* 动作 → 是否真的要拉起 orca。等价于 (a == MING_READ_ALOUD_RUN)，
 * 单独提供是为了让调用点读起来是"问一个问题"而不是"比较枚举"。 */
bool ming_read_aloud_should_spawn(ming_read_aloud_action a);

#endif /* MING_SESSION_READ_ALOUD_H */
