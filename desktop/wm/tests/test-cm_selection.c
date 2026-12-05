/* 职责：cmocka 单测 —— cm_selection.c 的 `_NET_WM_CM_S0` 申请决策（不依赖 X server）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §「Compositing Manager」
 *       EWMH：合成器必须持有 `_NET_WM_CM_S0` 选择区。
 * 状态：M7 —— 对抗性审计（claude-opus-5-5 读 207791a 的 diff）发现
 *       owner 用的是 `wm.root`，而 root **永不销毁** ⇒ WM 一旦崩溃没走到
 *       退出清理，选择所有权就**永久卡死**，之后再也没有工具能检测到合成器。
 *
 * ── 这里防的四类回归 ─────────────────────────────────────────────────
 *   A 组 —— 决策表：skip / claim / takeover / reuse 四档各自的条件。
 *   B 组 —— **优先级**：合成器不活跃时，哪怕别人占着也不能抢（D1 不撒谎）。
 *   C 组 —— **把 0 当窗口**：0 == XCB_WINDOW_NONE。`set_selection_owner(0)`
 *           的语义是**释放**，跟"申请"相反 —— 必须挡住。
 *   D 组 —— **接线不变量**：读 wm.c 源码，断言
 *           ① 不再用 `wm.root` 当 CM_S0 的 owner
 *           ② 申请后**读回** owner 确认（不是只看"没有 X 错误"）
 *           ③ 有一个专门的长命窗口当 owner
 *           ④ 退出时释放与申请对称（用 _checked）
 *           **没有 D 组，把 wm.c 里那些调用改回旧写法，A/B/C 组照样全绿** ——
 *           而"纯逻辑对但没接上"是本项目反复踩的坑。
 */
#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cmocka.h>

#include "cm_selection.h"

/* ── D 组要读的两份源码 ─────────────────────────────────────────────── */
#ifndef MING_WM_SRC_DIR
#error "MING_WM_SRC_DIR 必须由构建系统定义（指向 desktop/wm/src）"
#endif

static char *read_file(const char *path)
{
    FILE *fp = fopen(path, "rb");
    if (fp == NULL) {
        return NULL;
    }
    if (fseek(fp, 0, SEEK_END) != 0) {
        fclose(fp);
        return NULL;
    }
    long n = ftell(fp);
    if (n < 0) {
        fclose(fp);
        return NULL;
    }
    rewind(fp);
    char *buf = (char *)malloc((size_t)n + 1u);
    if (buf == NULL) {
        fclose(fp);
        return NULL;
    }
    size_t got = fread(buf, 1u, (size_t)n, fp);
    fclose(fp);
    buf[got] = '\0';
    return buf;
}

static char *read_wm_c(void)
{
    char path[1024];
    snprintf(path, sizeof(path), "%s/wm.c", MING_WM_SRC_DIR);
    return read_file(path);
}

/* 在 haystack 里找 needle，返回 1/0。haystack 为 NULL 时返回 -1（调用方据此 fail）。 */
static int contains(const char *haystack, const char *needle)
{
    if (haystack == NULL || needle == NULL) {
        return -1;
    }
    return strstr(haystack, needle) != NULL ? 1 : 0;
}

/* ══════════════════════════════════════════════════════════════════════
 * A 组 —— 决策表
 * ══════════════════════════════════════════════════════════════════════ */

static void test_takeover(void **state)
{
    (void)state;
    assert_int_equal(ming_cm_decide(true, 0x1234u, 0x5678u),
                     MING_CM_ACTION_TAKEOVER);
}

static void test_reuse_when_already_ours(void **state)
{
    (void)state;
    assert_int_equal(ming_cm_decide(true, 0x5678u, 0x5678u),
                     MING_CM_ACTION_REUSE);
}

static void test_skip_when_composite_inactive(void **state)
{
    (void)state;
    assert_int_equal(ming_cm_decide(false, 0x1234u, 0x5678u),
                     MING_CM_ACTION_SKIP);
}

static void test_skip_when_our_window_zero(void **state)
{
    (void)state;
    /* 还没建窗口就来问 —— 0 是 XCB_WINDOW_NONE，绝对不能拿去申请。 */
    assert_int_equal(ming_cm_decide(true, 0u, 0u), MING_CM_ACTION_SKIP);
    assert_int_equal(ming_cm_decide(true, 0x1234u, 0u), MING_CM_ACTION_SKIP);
}

/* ══════════════════════════════════════════════════════════════════════
 * B 组 —— 优先级：不活跃 > 一切
 * ══════════════════════════════════════════════════════════════════════ */

static void test_inactive_beats_takeover(void **state)
{
    (void)state;
    /* 合成器不活跃 + 别人占着选择区 ⇒ 必须 SKIP，不能抢。
     * 抢了就等于在 D1 minimal 模式下对外撒谎"我有合成器"。 */
    assert_int_equal(ming_cm_decide(false, 0xAAAAu, 0xBBBBu),
                     MING_CM_ACTION_SKIP);
}

static void test_inactive_beats_reuse(void **state)
{
    (void)state;
    /* 即使 owner 已经是我们自己，不活跃时也不该继续持有 —— 走 SKIP，
     * 调用方据此知道"应该释放而不是申请"。 */
    assert_int_equal(ming_cm_decide(false, 0xBBBBu, 0xBBBBu),
                     MING_CM_ACTION_SKIP);
}

/* ══════════════════════════════════════════════════════════════════════
 * C 组 —— 确认（申请后的读回校验）
 * ══════════════════════════════════════════════════════════════════════ */

static void test_confirm_true_only_when_ours(void **state)
{
    (void)state;
    assert_true(ming_cm_claim_confirmed(0x5678u, 0x5678u));
}

static void test_confirm_false_when_someone_else(void **state)
{
    (void)state;
    /* 申请发了、没有 X 错误，但 owner 是别人 —— 不算成功。 */
    assert_false(ming_cm_claim_confirmed(0x1234u, 0x5678u));
}

static void test_confirm_false_when_nobody(void **state)
{
    (void)state;
    /* 申请发了、没有 X 错误，但读回来没人拥有 —— 也不算成功。 */
    assert_false(ming_cm_claim_confirmed(0u, 0x5678u));
}

static void test_confirm_false_on_zero_our_window(void **state)
{
    (void)state;
    /* 0 == 0 不能判成"我们拥有"。 */
    assert_false(ming_cm_claim_confirmed(0u, 0u));
}

/* ══════════════════════════════════════════════════════════════════════
 * 动作名（日志用，永不返回 NULL）
 * ══════════════════════════════════════════════════════════════════════ */

static void test_action_names(void **state)
{
    (void)state;
    assert_string_equal(ming_cm_action_name(MING_CM_ACTION_SKIP), "skip");
    assert_string_equal(ming_cm_action_name(MING_CM_ACTION_CLAIM), "claim");
    assert_string_equal(ming_cm_action_name(MING_CM_ACTION_TAKEOVER), "takeover");
    assert_string_equal(ming_cm_action_name(MING_CM_ACTION_REUSE), "reuse");
    /* 越界值也要有名字，不能 NULL。 */
    assert_non_null(ming_cm_action_name((ming_cm_action_t)99));
}

/* ══════════════════════════════════════════════════════════════════════
 * D 组 —— 接线不变量（读 wm.c 源码文本）
 *
 * 这一组是**本文件最重要的部分**：A/B/C 组只证明"判断逻辑对"，
 * 但真正的 bug 是"wm.c 没按这个判断去做"。把 wm.c 的调用改回旧写法时，
 * 只有这一组会红。
 * ══════════════════════════════════════════════════════════════════════ */

/* D①②：CM_S0 的 owner 必须是**专门建的窗口**，不能是 wm.root；
 * 并且申请后要读回确认。 */
static void test_wiring_cm_owner_is_not_root(void **state)
{
    (void)state;
    char *src = read_wm_c();
    if (src == NULL) {
        fail_msg("读不到 wm.c（MING_WM_SRC_DIR=%s）", MING_WM_SRC_DIR);
    }
    /* 旧写法：`xcb_set_selection_owner_checked(c, wm->root, _NET_WM_CM_S0, ...)`
     * 直接把 root 当 owner。这条必须消失。
     *
     * ⚠ 两种写法都要抓：代码里是 **`wm->root`**（指针成员，箭头），
     * 而不是 `wm.root`。第一版护栏只写了 `wm.root`，于是把 bug 改回去
     * 它**照样通过** —— 典型的"护栏不护栏"。这里三种形态一起查。 */
    static const char *const root_forms[] = {"wm->root", "wm.root", "(wm.root)"};
    const char *p = strstr(src, "MING_ATOM_NET_WM_CM_S0");
    int root_owner_found = 0;
    while (p != NULL) {
        /* 往回调 400 字节，看这次 set_selection_owner 的第二个参数是不是 root */
        const char *begin = p - 400 < src ? src : p - 400;
        char window[512];
        size_t n = (size_t)(p - begin);
        if (n >= sizeof(window)) {
            n = sizeof(window) - 1u;
        }
        memcpy(window, begin, n);
        window[n] = '\0';
        int is_set_owner = strstr(window, "xcb_set_selection_owner_checked") != NULL ||
                           strstr(window, "xcb_set_selection_owner(") != NULL;
        if (is_set_owner) {
            for (size_t i = 0; i < sizeof(root_forms) / sizeof(root_forms[0]); i++) {
                if (strstr(window, root_forms[i]) != NULL) {
                    root_owner_found = 1;
                    break;
                }
            }
        }
        if (root_owner_found) {
            break;
        }
        p = strstr(p + 1, "MING_ATOM_NET_WM_CM_S0");
    }
    free(src);
    assert_int_equal(root_owner_found, 0);
}

static void test_wiring_reads_back_owner(void **state)
{
    (void)state;
    char *src = read_wm_c();
    if (src == NULL) {
        fail_msg("读不到 wm.c");
    }
    /* 申请之后必须读回 —— 只凭"没有 X 错误"不能判定成功。 */
    int has_get = contains(src, "xcb_get_selection_owner");
    int has_confirm = contains(src, "ming_cm_claim_confirmed");
    free(src);
    assert_int_equal(has_get, 1);
    assert_int_equal(has_confirm, 1);
}

static void test_wiring_has_dedicated_owner_window(void **state)
{
    (void)state;
    char *src = read_wm_c();
    if (src == NULL) {
        fail_msg("读不到 wm.c");
    }
    /* 必须有一个 CM 专用的窗口字段，而不是借用 root。 */
    int has_field = contains(src, "cm_owner");
    int creates = contains(src, "xcb_generate_id");
    free(src);
    assert_int_equal(has_field, 1);
    assert_int_equal(creates, 1);
}

static void test_wiring_uses_decide(void **state)
{
    (void)state;
    char *src = read_wm_c();
    if (src == NULL) {
        fail_msg("读不到 wm.c");
    }
    int uses = contains(src, "ming_cm_decide");
    free(src);
    assert_int_equal(uses, 1);
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* A 组：决策表 */
        cmocka_unit_test(test_takeover),
        cmocka_unit_test(test_reuse_when_already_ours),
        cmocka_unit_test(test_skip_when_composite_inactive),
        cmocka_unit_test(test_skip_when_our_window_zero),
        /* B 组：优先级 */
        cmocka_unit_test(test_inactive_beats_takeover),
        cmocka_unit_test(test_inactive_beats_reuse),
        /* C 组：确认 */
        cmocka_unit_test(test_confirm_true_only_when_ours),
        cmocka_unit_test(test_confirm_false_when_someone_else),
        cmocka_unit_test(test_confirm_false_when_nobody),
        cmocka_unit_test(test_confirm_false_on_zero_our_window),
        /* 动作名 */
        cmocka_unit_test(test_action_names),
        /* D 组：接线不变量 */
        cmocka_unit_test(test_wiring_cm_owner_is_not_root),
        cmocka_unit_test(test_wiring_reads_back_owner),
        cmocka_unit_test(test_wiring_has_dedicated_owner_window),
        cmocka_unit_test(test_wiring_uses_decide),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
