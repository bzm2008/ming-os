/* 职责：`care.read_aloud` 的启动决策（纯逻辑，见 session-read-aloud.h 的完整说明）。
 *
 *       本文件**不含任何 I/O / X / dbus**：所有决策都是布尔运算，所以能在
 *       Mac 上单测。真正读 settings.json 与扫 PATH 的那两步在 main.c，
 *       由它们把结果交进来。
 *
 * 契约：docs/design/ming-desktop-config-schema.md:271 / :278
 * 状态：M7 Beta 硬化（契约键 0 后端）
 * 负责人：ming-session（会话总管）
 */
#include <stddef.h>

#include "session-read-aloud.h"

ming_read_aloud_action ming_read_aloud_decide(bool setting_true,
                                              bool orca_present)
{
    /* 顺序很重要：**先看设置**，不先看 orca。
     *
     * 如果反过来（先查 orca 再查设置），那么"orca 没装 + 用户没开读屏"
     * 会记一条 warn —— 而这是**绝大多数机器的正常状态**。日志里天天有
     * 一条假告警，真告警就没人看了（今晚反复出现的"假失败"同款）。
     *
     * 关掉的时候连 orca 在不在都不该问：设置是用户意图，意图优先。 */
    if (!setting_true)
        return MING_READ_ALOUD_SKIP_DISABLED;
    if (!orca_present)
        return MING_READ_ALOUD_NOT_INSTALLED;
    return MING_READ_ALOUD_RUN;
}

const char *ming_read_aloud_event(ming_read_aloud_action a)
{
    switch (a) {
    case MING_READ_ALOUD_RUN:
        return "read-aloud";
    case MING_READ_ALOUD_NOT_INSTALLED:
        return "read-aloud-missing";
    case MING_READ_ALOUD_SKIP_DISABLED:
        break;
    }
    /* 默认分支同时兜住 SKIP_DISABLED 和任何被强转进来的非法值。 */
    return "read-aloud-disabled";
}

bool ming_read_aloud_is_warn(ming_read_aloud_action a)
{
    return a == MING_READ_ALOUD_NOT_INSTALLED;
}

bool ming_read_aloud_should_spawn(ming_read_aloud_action a)
{
    return a == MING_READ_ALOUD_RUN;
}
