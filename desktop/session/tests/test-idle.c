/* 职责：空闲检测 / 自动锁屏 / 息屏的**纯逻辑**单测（cmocka）。
 *
 *       覆盖 session-idle.c 的全部决策边界：
 *         · idle=0 → NONE
 *         · 每一级阈值"刚好达到"与"刚好差 1 秒"
 *         · 多个阈值同时满足 → 取最严重（变异测试的目标）
 *         · inhibited=true 的语义（压制 DIM/BLANK/SUSPEND，**不**压制 LOCK）
 *         · 阈值设为 0（禁用该级）→ 永不被选中
 *         · 动作等级比较（幂等：同级别不重复执行、只在升级时执行）
 *         · 显示器通道与系统通道正交（锁屏后仍要能息屏）
 *         · 设置归一化（§1.9 的 suspend > blank 硬规则 + 范围钳位）
 *         · 零依赖 JSON 取值
 *
 *       这些用例不依赖 X、不依赖真锁屏/真挂起 —— 真 DPMS / 真空闲计时 /
 *       真锁屏触发只能在真 X server 上验证（见交付说明的"必须真机"清单）。
 *
 * 契约：docs/design/ming-desktop-config-schema.md §1.9 / §1.10 / §2.5
 * 状态：de-ming-2650 P0
 * 负责人：ming-session（会话总管）
 */
#define _POSIX_C_SOURCE 200809L

#include <setjmp.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cmocka.h>

#include "session-idle.h"

/* 契约默认阈值（300 / 600 / 1800 / 300），用例里反复用到。 */
#define D_DIM     300u
#define D_BLANK   600u
#define D_SUSPEND 1800u
#define D_LOCK    300u

/* ================================================================== */
/* 一、idle=0 与基础边界                                               */
/* ================================================================== */

/* idle=0（刚有输入）→ 绝不动作。这是"恢复"路径的触发条件，不能反过来
 * 变成"立即变暗"。 */
static void test_idle_zero_is_none(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(0, D_LOCK, D_DIM, D_BLANK, D_SUSPEND, false),
                     IDLE_NONE);
    /* 抑制与否都不改变 idle=0 的结果。 */
    assert_int_equal(ming_idle_decide(0, D_LOCK, D_DIM, D_BLANK, D_SUSPEND, true),
                     IDLE_NONE);
}

/* 阈值差 1 秒：idle=299 还没到 300 → 什么都不做。 */
static void test_dim_one_second_short(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(299, D_LOCK, D_DIM, D_BLANK, D_SUSPEND,
                                      false),
                     IDLE_NONE);
}

/* 阈值刚好达到：idle=300 → DIM（>= 而非 >，否则永远晚一秒）。 */
static void test_dim_exactly_at_threshold(void **state)
{
    (void)state;
    /* lock 故意设更大，隔离出"只有 dim 到期"。 */
    assert_int_equal(ming_idle_decide(300, 900, D_DIM, D_BLANK, D_SUSPEND, false),
                     IDLE_DIM);
}

/* 息屏差 1 秒：idle=599 → 仍是 DIM（不是 BLANK）。 */
static void test_blank_one_second_short_still_dim(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(599, 900, D_DIM, D_BLANK, D_SUSPEND, false),
                     IDLE_DIM);
}

/* 息屏刚好达到：idle=600 → BLANK（BLANK 比 DIM 严重，压过 dim）。 */
static void test_blank_exactly_at_threshold(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(600, 900, D_DIM, D_BLANK, D_SUSPEND, false),
                     IDLE_BLANK);
}

/* 锁屏差 1 秒：idle=299，lock=300 → 无动作。 */
static void test_lock_one_second_short(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(299, D_LOCK, D_DIM, D_BLANK, D_SUSPEND,
                                      false),
                     IDLE_NONE);
}

/* 锁屏刚好达到：idle=300，lock=300 → LOCK（LOCK 3 > DIM 1，取更严重）。 */
static void test_lock_exactly_at_threshold_wins_over_dim(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(300, D_LOCK, D_DIM, D_BLANK, D_SUSPEND,
                                      false),
                     IDLE_LOCK);
}

/* 挂起差 1 秒：idle=1799 → LOCK（lock 早已到期）。 */
static void test_suspend_one_second_short_still_lock(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(1799, D_LOCK, D_DIM, D_BLANK, D_SUSPEND,
                                      false),
                     IDLE_LOCK);
}

/* 挂起刚好达到：idle=1800 → SUSPEND。 */
static void test_suspend_exactly_at_threshold(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(1800, D_LOCK, D_DIM, D_BLANK, D_SUSPEND,
                                      false),
                     IDLE_SUSPEND);
}

/* ================================================================== */
/* 二、多个阈值同时满足 → 取最严重（变异测试目标）                       */
/* ================================================================== */

/* 四级阈值全部到期（idle=1800，四个阈值都 <= 1800）→ 必须 SUSPEND。
 * 变异「取最先匹配」会返回 DIM（dim 分支写在最前）或按参数顺序返回
 * dim → 本用例红。 */
static void test_all_thresholds_met_picks_suspend(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(1800, 300, 300, 600, 1800, false),
                     IDLE_SUSPEND);
}

/* 三级到期（dim/blank/lock，不含 suspend）→ LOCK，不是 BLANK。 */
static void test_dim_blank_lock_met_picks_lock(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(700, 300, 300, 600, 0, false), IDLE_LOCK);
}

/* 两级到期（dim + blank）→ BLANK，不是 DIM。 */
static void test_dim_blank_met_picks_blank(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(700, 0, 300, 600, 0, false), IDLE_BLANK);
}

/* 极端：idle 远大于所有阈值（一天）→ 仍是最严重的 SUSPEND，
 * 不会因为数值溢出/比较写错而回退。 */
static void test_huge_idle_still_suspend(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(86400u, 300, 300, 600, 1800, false),
                     IDLE_SUSPEND);
}

/* ================================================================== */
/* 三、inhibited 的语义                                                */
/* ================================================================== */

/* 抑制 + 只到 dim 级 → NONE（省电动作被压制）。 */
static void test_inhibited_suppresses_dim(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(300, 900, D_DIM, D_BLANK, D_SUSPEND, true),
                     IDLE_NONE);
}

/* 抑制 + 到 blank 级 → NONE（息屏也被压制：播放器/演示需要）。 */
static void test_inhibited_suppresses_blank(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(700, 900, D_DIM, D_BLANK, D_SUSPEND, true),
                     IDLE_NONE);
}

/* 抑制 + 到 lock 级 → **仍然 LOCK**。
 * 这是本实现的明确判断：锁屏是安全边界，全屏应用无权单方面取消它
 * （详见 session-idle.c 文件头的判断 1）。若有人把抑制写成"一律 NONE"，
 * 本用例红 —— 那正是"打开播放器 = 永久不锁屏"的漏洞。 */
static void test_inhibited_still_locks(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(300, D_LOCK, D_DIM, D_BLANK, D_SUSPEND,
                                      true),
                     IDLE_LOCK);
}

/* 抑制 + 到 suspend 级（lock 已过期）→ **LOCK**，不是 NONE。
 *
 * 这条用例是自查发现的真实缺陷的回归：
 *   第一版实现写的是
 *     if (达到 suspend) return inhibited ? IDLE_NONE : IDLE_SUSPEND;
 *   于是"抑制挂起"时直接 return NONE，**下面不可抑制的 LOCK 分支永远走
 *   不到** —— 全屏播视频的场景下（正是本次 P0 要修的成因）锁屏被静默
 *   跳过，直接违背判断 1。
 *   正确行为：suspend 被压制时**降级到次严重且允许的动作**（LOCK）。
 * 变异（改回 return inhibited ? NONE : SUSPEND）→ 本用例红。 */
static void test_inhibited_suspend_degrades_to_lock(void **state)
{
    (void)state;
    /* 先确认没有抑制时是 SUSPEND。 */
    assert_int_equal(ming_idle_decide(1800, D_LOCK, D_DIM, D_BLANK, D_SUSPEND,
                                      false),
                     IDLE_SUSPEND);
    /* 抑制时：挂起被压制 → 降级为 LOCK（锁屏不可被抑制）。 */
    assert_int_equal(ming_idle_decide(1800, D_LOCK, D_DIM, D_BLANK, D_SUSPEND,
                                      true),
                     IDLE_LOCK);
}

/* 抑制 + suspend 到期但 lock 已禁用（0）→ NONE：没有可降级的动作。 */
static void test_inhibited_suspend_without_lock_is_none(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(1800, 0, D_DIM, D_BLANK, D_SUSPEND, true),
                     IDLE_NONE);
}

/* 抑制 + lock 已禁用（0）→ 抑制期间仍然什么都不做。 */
static void test_inhibited_with_lock_disabled(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(1000, 0, D_DIM, D_BLANK, D_SUSPEND, true),
                     IDLE_NONE);
}

/* ming_idle_inhibited()：契约 §2.5 的开关。
 *   inhibit_allowed=false → 应用无权抑制（返回 false，强制全策略）
 *   fullscreen_count<=0（含查询失败的 -1）→ 不抑制 */
static void test_inhibit_flag_semantics(void **state)
{
    (void)state;
    assert_true(ming_idle_inhibited(1, true));
    assert_true(ming_idle_inhibited(3, true));
    /* 没有全屏窗口 → 不抑制。 */
    assert_false(ming_idle_inhibited(0, true));
    /* 查询失败（-1）按 0 处理：X 出问题不能让锁屏失效。 */
    assert_false(ming_idle_inhibited(-1, true));
    /* 契约开关关掉 → 应用无权抑制，即使有全屏窗口。 */
    assert_false(ming_idle_inhibited(2, false));
}

/* ================================================================== */
/* 四、阈值 0 = 禁用该级                                               */
/* ================================================================== */

/* dim=0（"关"）→ 即使 idle 很大也不会 DIM；到 blank 阈值就是 BLANK。 */
static void test_dim_disabled_never_selected(void **state)
{
    (void)state;
    /* idle=400 已过 blank(600)? 没有 → 但 dim 禁用，所以无动作。 */
    assert_int_equal(ming_idle_decide(400, 0, 0, D_BLANK, D_SUSPEND, false),
                     IDLE_NONE);
    /* 到 600 → BLANK（dim 禁用不影响 blank）。 */
    assert_int_equal(ming_idle_decide(600, 0, 0, D_BLANK, D_SUSPEND, false),
                     IDLE_BLANK);
}

/* suspend=0（"从不"）→ 一天也不会挂起。 */
static void test_suspend_disabled_never_selected(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(86400u, D_LOCK, D_DIM, D_BLANK, 0, false),
                     IDLE_LOCK);
}

/* 全部阈值 0 → 无论 idle 多大都 NONE（"全部关闭"必须真的什么都不做）。 */
static void test_all_disabled_always_none(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide(0, 0, 0, 0, 0, false), IDLE_NONE);
    assert_int_equal(ming_idle_decide(99999u, 0, 0, 0, 0, false), IDLE_NONE);
}

/* ming_idle_threshold_reached() 的 0 语义（唯一入口，别的分支都走它）。 */
static void test_threshold_zero_means_disabled(void **state)
{
    (void)state;
    assert_false(ming_idle_threshold_reached(0, 0));
    assert_false(ming_idle_threshold_reached(1000000u, 0));
    assert_true(ming_idle_threshold_reached(0, 0) == false);
    /* 非 0：>= 语义。 */
    assert_false(ming_idle_threshold_reached(299, 300));
    assert_true(ming_idle_threshold_reached(300, 300));
    assert_true(ming_idle_threshold_reached(301, 300));
}

/* ================================================================== */
/* 五、幂等：动作等级比较（调用方只在"升级"时执行）                      */
/* ================================================================== */

/* 同一动作重复调用 → is_upgrade 为 false。
 * 这是"idle 持续增长时不每秒 spawn 一次 ming-lock"的唯一保证。 */
static void test_is_upgrade_same_action_is_false(void **state)
{
    (void)state;
    assert_false(ming_idle_action_is_upgrade(IDLE_NONE, IDLE_NONE));
    assert_false(ming_idle_action_is_upgrade(IDLE_DIM, IDLE_DIM));
    assert_false(ming_idle_action_is_upgrade(IDLE_BLANK, IDLE_BLANK));
    assert_false(ming_idle_action_is_upgrade(IDLE_LOCK, IDLE_LOCK));
    assert_false(ming_idle_action_is_upgrade(IDLE_SUSPEND, IDLE_SUSPEND));
}

/* 逐级升级链 → 每一步都是 true（动作必须真的被执行）。 */
static void test_is_upgrade_chain_is_true(void **state)
{
    (void)state;
    assert_true(ming_idle_action_is_upgrade(IDLE_NONE, IDLE_DIM));
    assert_true(ming_idle_action_is_upgrade(IDLE_DIM, IDLE_BLANK));
    assert_true(ming_idle_action_is_upgrade(IDLE_BLANK, IDLE_LOCK));
    assert_true(ming_idle_action_is_upgrade(IDLE_LOCK, IDLE_SUSPEND));
    /* 跨级（不会发生，但语义必须一致）。 */
    assert_true(ming_idle_action_is_upgrade(IDLE_NONE, IDLE_SUSPEND));
}

/* 降级 → is_upgrade 为 false（降级由 restore 路径处理，不能当成"升级"再执行一遍）。 */
static void test_is_upgrade_downgrade_is_false(void **state)
{
    (void)state;
    assert_false(ming_idle_action_is_upgrade(IDLE_LOCK, IDLE_DIM));
    assert_false(ming_idle_action_is_upgrade(IDLE_SUSPEND, IDLE_NONE));
    assert_false(ming_idle_action_is_upgrade(IDLE_BLANK, IDLE_NONE));
}

/* 严重度序号必须与枚举顺序一致（策略与比较函数不能各说一套）。 */
static void test_action_rank_ordering(void **state)
{
    (void)state;
    assert_true(ming_idle_action_rank(IDLE_NONE) < ming_idle_action_rank(IDLE_DIM));
    assert_true(ming_idle_action_rank(IDLE_DIM) < ming_idle_action_rank(IDLE_BLANK));
    assert_true(ming_idle_action_rank(IDLE_BLANK) < ming_idle_action_rank(IDLE_LOCK));
    assert_true(ming_idle_action_rank(IDLE_LOCK) <
                ming_idle_action_rank(IDLE_SUSPEND));
    assert_int_equal(ming_idle_action_rank(IDLE_NONE), 0);
}

/* 动作名：日志可 grep，永不为 NULL。 */
static void test_action_names(void **state)
{
    (void)state;
    assert_string_equal(ming_idle_action_name(IDLE_NONE), "none");
    assert_string_equal(ming_idle_action_name(IDLE_DIM), "dim");
    assert_string_equal(ming_idle_action_name(IDLE_BLANK), "blank");
    assert_string_equal(ming_idle_action_name(IDLE_LOCK), "lock");
    assert_string_equal(ming_idle_action_name(IDLE_SUSPEND), "suspend");
    /* 非法值必须安全返回（不能返回 NULL 让日志崩）。 */
    assert_non_null(ming_idle_action_name((idle_action_t)99));
}

/* needs_restore：从"改动过显示器"的动作降下来 → true。 */
static void test_needs_restore(void **state)
{
    (void)state;
    /* 变暗后用户回来 → 必须撤销变暗。 */
    assert_true(ming_idle_action_needs_restore(IDLE_DIM, IDLE_NONE));
    assert_true(ming_idle_action_needs_restore(IDLE_BLANK, IDLE_NONE));
    /* 从 LOCK/SUSPEND 回到活动 → 也要恢复（息屏可能已经发生）。 */
    assert_true(ming_idle_action_needs_restore(IDLE_LOCK, IDLE_NONE));
    assert_true(ming_idle_action_needs_restore(IDLE_SUSPEND, IDLE_NONE));
    /* 同级 / 升级 → 不需要恢复。 */
    assert_false(ming_idle_action_needs_restore(IDLE_DIM, IDLE_DIM));
    assert_false(ming_idle_action_needs_restore(IDLE_DIM, IDLE_BLANK));
    assert_false(ming_idle_action_needs_restore(IDLE_NONE, IDLE_DIM));
    /* 从 NONE 降下来（不可能有动作）→ 不需要恢复。 */
    assert_false(ming_idle_action_needs_restore(IDLE_NONE, IDLE_NONE));
}

/* ================================================================== */
/* 六、显示器通道与系统通道正交                                        */
/* ================================================================== */

/* 这是"锁屏后屏幕再也不息屏"缺陷的回归用例：
 * 用 ming_idle_decide() 时 idle=700 → LOCK（3 > BLANK 2），于是
 * power.idle_sleep_display 永远选不中。ming_idle_decide_display() 必须
 * 在同样的输入下给出 BLANK，让两个通道各自升级。 */
static void test_display_channel_orthogonal_to_lock(void **state)
{
    (void)state;
    /* 主决策：取最严重 → LOCK。 */
    assert_int_equal(ming_idle_decide(700, D_LOCK, D_DIM, D_BLANK, D_SUSPEND,
                                      false),
                     IDLE_LOCK);
    /* 显示器通道：同一时刻 → BLANK（blank 600 已到）。 */
    assert_int_equal(ming_idle_decide_display(700, D_DIM, D_BLANK, false),
                     IDLE_BLANK);
}

/* 显示器通道的两级边界。 */
static void test_display_channel_boundaries(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide_display(0, D_DIM, D_BLANK, false), IDLE_NONE);
    assert_int_equal(ming_idle_decide_display(299, D_DIM, D_BLANK, false),
                     IDLE_NONE);
    assert_int_equal(ming_idle_decide_display(300, D_DIM, D_BLANK, false),
                     IDLE_DIM);
    assert_int_equal(ming_idle_decide_display(599, D_DIM, D_BLANK, false),
                     IDLE_DIM);
    assert_int_equal(ming_idle_decide_display(600, D_DIM, D_BLANK, false),
                     IDLE_BLANK);
}

/* 显示器通道也受抑制影响，也遵守 0=禁用。 */
static void test_display_channel_inhibit_and_disable(void **state)
{
    (void)state;
    assert_int_equal(ming_idle_decide_display(700, D_DIM, D_BLANK, true), IDLE_NONE);
    /* dim 禁用 + blank 未到 → NONE。 */
    assert_int_equal(ming_idle_decide_display(400, 0, D_BLANK, false), IDLE_NONE);
    /* 两个都禁用 → 永远 NONE。 */
    assert_int_equal(ming_idle_decide_display(99999u, 0, 0, false), IDLE_NONE);
}

/* ================================================================== */
/* 七、设置默认值与归一化                                              */
/* ================================================================== */

/* 契约默认值必须逐字一致：300 / 600 / 1800 / 300 / true。 */
static void test_settings_defaults_match_contract(void **state)
{
    (void)state;
    ming_idle_settings s = ming_idle_settings_default();
    assert_int_equal(s.dim_after, 300u);
    assert_int_equal(s.blank_after, 600u);
    assert_int_equal(s.suspend_after, 1800u);
    assert_int_equal(s.lock_after, 300u);
    assert_true(s.inhibit_allowed);
}

/* §1.9 硬规则：suspend 必须 > blank，否则归一化为 blank + 60。 */
static void test_normalize_suspend_must_exceed_blank(void **state)
{
    (void)state;
    ming_idle_settings s = ming_idle_settings_default();
    s.blank_after = 600u;
    s.suspend_after = 600u;              /* 相等 → 违规 */
    s = ming_idle_settings_normalize(s);
    assert_int_equal(s.suspend_after, 660u);

    s = ming_idle_settings_default();
    s.blank_after = 600u;
    s.suspend_after = 400u;              /* 更小 → 违规 */
    s = ming_idle_settings_normalize(s);
    assert_int_equal(s.suspend_after, 660u);

    /* 合法组合保持不动。 */
    s = ming_idle_settings_default();
    s.blank_after = 600u;
    s.suspend_after = 601u;
    s = ming_idle_settings_normalize(s);
    assert_int_equal(s.suspend_after, 601u);
}

/* 归一化不能把"从不"救活：suspend=0 或 blank=0 时不套用上面那条规则。 */
static void test_normalize_does_not_revive_disabled(void **state)
{
    (void)state;
    ming_idle_settings s = ming_idle_settings_default();
    s.suspend_after = 0u;                /* 从不挂起 */
    s.blank_after = 600u;
    s = ming_idle_settings_normalize(s);
    assert_int_equal(s.suspend_after, 0u);

    s = ming_idle_settings_default();
    s.suspend_after = 900u;
    s.blank_after = 0u;                  /* 不息屏 */
    s = ming_idle_settings_normalize(s);
    assert_int_equal(s.suspend_after, 900u);
}

/* 范围钳位：契约 §1.9 / §1.10 的 Range 列。 */
static void test_normalize_clamps_ranges(void **state)
{
    (void)state;
    ming_idle_settings s;
    s.dim_after = 99999u;
    s.blank_after = 99999u;
    s.suspend_after = 99999u;
    s.lock_after = 99999u;
    s.inhibit_allowed = false;
    s = ming_idle_settings_normalize(s);
    assert_int_equal(s.dim_after, 3600u);
    assert_int_equal(s.blank_after, 7200u);
    assert_int_equal(s.suspend_after, 14400u);
    assert_int_equal(s.lock_after, 3600u);
    assert_false(s.inhibit_allowed);
}

/* ================================================================== */
/* 八、零依赖 JSON 取值（settings.json / shell.json）                   */
/* ================================================================== */

/* 嵌套对象形态（契约标准形态）与点分字面键形态都要认。 */
static void test_json_u64_nested_and_dotted(void **state)
{
    (void)state;
    const char *nested =
        "{\n  \"power\": {\n    \"idle_dim\": 300,\n"
        "    \"idle_sleep_display\": 600\n  }\n}\n";
    uint64_t v = 0;
    assert_true(ming_idle_json_u64(nested, "power.idle_dim", &v));
    assert_int_equal(v, 300u);
    assert_true(ming_idle_json_u64(nested, "power.idle_sleep_display", &v));
    assert_int_equal(v, 600u);
    /* 缺键 → false（调用方回退契约默认值）。 */
    assert_false(ming_idle_json_u64(nested, "power.idle_suspend", &v));

    const char *dotted = "{\"session.lock_timeout\": 120}";
    assert_true(ming_idle_json_u64(dotted, "session.lock_timeout", &v));
    assert_int_equal(v, 120u);
}

/* 非法值必须被拒（回退默认），不能猜：负数/小数/科学计数法/字符串/垃圾。 */
static void test_json_u64_rejects_invalid(void **state)
{
    (void)state;
    uint64_t v = 0;
    assert_false(ming_idle_json_u64("{\"power\": {\"idle_dim\": -5}}",
                                    "power.idle_dim", &v));
    assert_false(ming_idle_json_u64("{\"power\": {\"idle_dim\": 12.5}}",
                                    "power.idle_dim", &v));
    assert_false(ming_idle_json_u64("{\"power\": {\"idle_dim\": 1e3}}",
                                    "power.idle_dim", &v));
    assert_false(ming_idle_json_u64("{\"power\": {\"idle_dim\": \"300\"}}",
                                    "power.idle_dim", &v));
    assert_false(ming_idle_json_u64("{\"power\": {\"idle_dim\": 12abc}}",
                                    "power.idle_dim", &v));
    /* NULL 安全。 */
    assert_false(ming_idle_json_u64(NULL, "power.idle_dim", &v));
    assert_false(ming_idle_json_u64("{}", NULL, &v));
    assert_false(ming_idle_json_u64("{}", "power.idle_dim", NULL));
}

/* 布尔：components.screensaver_inhibit（shell.json §2.5）。 */
static void test_json_bool(void **state)
{
    (void)state;
    bool b = true;
    assert_true(ming_idle_json_bool("{\"components\": {\"screensaver_inhibit\": false}}",
                                    "components.screensaver_inhibit", &b));
    assert_false(b);
    assert_true(ming_idle_json_bool("{\"components\": {\"screensaver_inhibit\": true}}",
                                    "components.screensaver_inhibit", &b));
    assert_true(b);
    /* 缺键 / 非布尔 → false（调用方回退默认 true）。 */
    assert_false(ming_idle_json_bool("{\"components\": {}}",
                                     "components.screensaver_inhibit", &b));
    assert_false(ming_idle_json_bool("{\"components\": {\"screensaver_inhibit\": 1}}",
                                     "components.screensaver_inhibit", &b));
}

/* ================================================================== */
/* 九、端到端序列：模拟 idle 从 0 长到 1800 再归零                       */
/* ================================================================== */

/* 下面两个用例**按 main.c 的真实用法**跑两个正交通道，而不是只用
 * ming_idle_decide()。这不是为了迁就用例 —— 而是单通道在默认配置下
 * 根本产不出 DIM/BLANK：
 *   默认 lock_timeout(300) == idle_dim(300)，LOCK(3) > DIM(1)
 *   → t=300 起一直是 LOCK；t=600 时 LOCK(3) > BLANK(2) 仍是 LOCK。
 * 也就是说"只用一个取最严重的函数"会让 power.idle_dim 与
 * power.idle_sleep_display **永远不生效**（这正是写这两个用例时
 * 第一次跑红发现的，见交付说明）。所以 main.c 用两个通道：
 *   显示器通道 ming_idle_decide_display() → dim / blank
 *   系统通道   ming_idle_decide()         → lock / suspend
 * 每个通道各自保存"上次动作"，各自只在升级时执行。 */

/* 这是"动作幂等 + 只在升级时执行"的行为级验证：
 * idle 每秒增长一次，若幂等写错，执行次数会等于采样次数（每轮都 spawn
 * 一次锁屏 / 每轮都发一次 DPMS）。 */
static void test_sequence_executes_only_on_upgrade(void **state)
{
    (void)state;
    ming_idle_settings s = ming_idle_settings_default();
    idle_action_t last_sys = IDLE_NONE;
    idle_action_t last_disp = IDLE_NONE;
    int exec_dim = 0, exec_blank = 0, exec_lock = 0, exec_suspend = 0;

    for (uint64_t t = 0; t <= 1800u; t++) {
        /* 显示器通道。 */
        idle_action_t d = ming_idle_decide_display(t, s.dim_after, s.blank_after,
                                                   false);
        if (ming_idle_action_is_upgrade(last_disp, d)) {
            if (d == IDLE_DIM)   exec_dim++;
            if (d == IDLE_BLANK) exec_blank++;
            last_disp = d;
        }
        /* 系统通道。 */
        idle_action_t a = ming_idle_decide(t, s.lock_after, s.dim_after,
                                           s.blank_after, s.suspend_after, false);
        if (ming_idle_action_is_upgrade(last_sys, a)) {
            if (a == IDLE_LOCK)    exec_lock++;
            if (a == IDLE_SUSPEND) exec_suspend++;
            last_sys = a;
        }
    }
    /* 1801 次采样，但每级动作只执行一次。 */
    assert_int_equal(exec_dim, 1);
    assert_int_equal(exec_blank, 1);
    assert_int_equal(exec_lock, 1);
    assert_int_equal(exec_suspend, 1);
    assert_int_equal(last_disp, IDLE_BLANK);
    assert_int_equal(last_sys, IDLE_SUSPEND);
}

/* 有活动（idle 归零）→ 两个通道都回到 NONE，且显示器通道需要恢复
 * （DPMS on / 撤销变暗）。 */
static void test_sequence_activity_restores(void **state)
{
    (void)state;
    ming_idle_settings s = ming_idle_settings_default();

    /* 走到 BLANK（显示器通道）。 */
    idle_action_t last_disp = IDLE_NONE;
    for (uint64_t t = 0; t <= 600u; t++) {
        idle_action_t d = ming_idle_decide_display(t, s.dim_after, s.blank_after,
                                                   false);
        if (ming_idle_action_is_upgrade(last_disp, d))
            last_disp = d;
    }
    assert_int_equal(last_disp, IDLE_BLANK);

    /* 用户动鼠标：idle 归零。 */
    idle_action_t now_disp = ming_idle_decide_display(0, s.dim_after,
                                                      s.blank_after, false);
    assert_int_equal(now_disp, IDLE_NONE);
    assert_true(ming_idle_action_needs_restore(last_disp, now_disp));

    /* 系统通道同理：LOCK → NONE 也要恢复（息屏可能已发生）。 */
    idle_action_t last_sys = IDLE_NONE;
    for (uint64_t t = 0; t <= 300u; t++) {
        idle_action_t a = ming_idle_decide(t, s.lock_after, s.dim_after,
                                           s.blank_after, s.suspend_after, false);
        if (ming_idle_action_is_upgrade(last_sys, a))
            last_sys = a;
    }
    assert_int_equal(last_sys, IDLE_LOCK);
    assert_true(ming_idle_action_needs_restore(
        last_sys, ming_idle_decide(0, s.lock_after, s.dim_after, s.blank_after,
                                   s.suspend_after, false)));
}

/* 反向证明：只用 ming_idle_decide() 单通道时，默认配置下 DIM/BLANK
 * **永远选不中**。这条用例把这个已知约束固定下来 —— 它是
 * ming_idle_decide_display() 存在的理由，也是代码审查时要看的证据。 */
static void test_single_channel_never_yields_dim_or_blank(void **state)
{
    (void)state;
    ming_idle_settings s = ming_idle_settings_default();
    bool saw_dim = false, saw_blank = false;
    for (uint64_t t = 0; t <= 3600u; t++) {
        idle_action_t a = ming_idle_decide(t, s.lock_after, s.dim_after,
                                           s.blank_after, s.suspend_after, false);
        if (a == IDLE_DIM)   saw_dim = true;
        if (a == IDLE_BLANK) saw_blank = true;
    }
    assert_false(saw_dim);
    assert_false(saw_blank);
}

/* ================================================================== */
/* runner                                                              */
/* ================================================================== */

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* 一、基础边界 */
        cmocka_unit_test(test_idle_zero_is_none),
        cmocka_unit_test(test_dim_one_second_short),
        cmocka_unit_test(test_dim_exactly_at_threshold),
        cmocka_unit_test(test_blank_one_second_short_still_dim),
        cmocka_unit_test(test_blank_exactly_at_threshold),
        cmocka_unit_test(test_lock_one_second_short),
        cmocka_unit_test(test_lock_exactly_at_threshold_wins_over_dim),
        cmocka_unit_test(test_suspend_one_second_short_still_lock),
        cmocka_unit_test(test_suspend_exactly_at_threshold),
        /* 二、取最严重 */
        cmocka_unit_test(test_all_thresholds_met_picks_suspend),
        cmocka_unit_test(test_dim_blank_lock_met_picks_lock),
        cmocka_unit_test(test_dim_blank_met_picks_blank),
        cmocka_unit_test(test_huge_idle_still_suspend),
        /* 三、抑制 */
        cmocka_unit_test(test_inhibited_suppresses_dim),
        cmocka_unit_test(test_inhibited_suppresses_blank),
        cmocka_unit_test(test_inhibited_still_locks),
        cmocka_unit_test(test_inhibited_suspend_degrades_to_lock),
        cmocka_unit_test(test_inhibited_suspend_without_lock_is_none),
        cmocka_unit_test(test_inhibited_with_lock_disabled),
        cmocka_unit_test(test_inhibit_flag_semantics),
        /* 四、0 = 禁用 */
        cmocka_unit_test(test_dim_disabled_never_selected),
        cmocka_unit_test(test_suspend_disabled_never_selected),
        cmocka_unit_test(test_all_disabled_always_none),
        cmocka_unit_test(test_threshold_zero_means_disabled),
        /* 五、幂等 / 等级比较 */
        cmocka_unit_test(test_is_upgrade_same_action_is_false),
        cmocka_unit_test(test_is_upgrade_chain_is_true),
        cmocka_unit_test(test_is_upgrade_downgrade_is_false),
        cmocka_unit_test(test_action_rank_ordering),
        cmocka_unit_test(test_action_names),
        cmocka_unit_test(test_needs_restore),
        /* 六、显示器通道正交 */
        cmocka_unit_test(test_display_channel_orthogonal_to_lock),
        cmocka_unit_test(test_display_channel_boundaries),
        cmocka_unit_test(test_display_channel_inhibit_and_disable),
        /* 七、设置 */
        cmocka_unit_test(test_settings_defaults_match_contract),
        cmocka_unit_test(test_normalize_suspend_must_exceed_blank),
        cmocka_unit_test(test_normalize_does_not_revive_disabled),
        cmocka_unit_test(test_normalize_clamps_ranges),
        /* 八、JSON */
        cmocka_unit_test(test_json_u64_nested_and_dotted),
        cmocka_unit_test(test_json_u64_rejects_invalid),
        cmocka_unit_test(test_json_bool),
        /* 九、序列 */
        cmocka_unit_test(test_sequence_executes_only_on_upgrade),
        cmocka_unit_test(test_sequence_activity_restores),
        cmocka_unit_test(test_single_channel_never_yields_dim_or_blank),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
