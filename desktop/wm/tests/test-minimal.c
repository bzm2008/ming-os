/* 职责：cmocka 单测 —— 契约 §4.1 D1（`--minimal` 内置最小 WM）与
 *       §4.1 D2（`--replace` 接管握手）的**纯逻辑**，外加 wm.c / main.c 的
 *       **接线不变量**。**不依赖 X server**。
 *
 * 契约：docs/design/ming-desktop-ipc-summary.md
 *   §4.1 D1「2s 内 _NET_SUPPORTING_WM_CHECK 无效 → 重试一次 → 仍失败则用
 *            内置最小 WM 模式（仅 map/raise/close，无装饰无合成）」
 *   §4.1 D2「运行中崩溃 → 立即 ming-wm --replace（保留 X 连接）；连续 3 次 → D1」
 *   §4.2 规则 1「桌面永远可用」/ 规则 5「不连锁」
 *
 * 状态：DE-MING-2650 P0（降级矩阵 D1–D4 的最后一个 P0）
 * 负责人：ming-wm
 *
 * 三层断言，缺一不可：
 *   ① 纯逻辑（A 组）：minimal 模式"该不该接管某事件 / 该不该做某动作"。
 *   ② 纯逻辑（B 组）：--replace 的接管决策（acquire / ask-old-wm / give-up）
 *      与"3 次上限"。
 *   ③ 接线不变量（C 组）：读 wm.c / main.c 的**源码文本**，断言
 *      "minimal 分支里真的没有建 frame / 没有初始化合成器"、
 *      "--replace 真的接到了 wm_run"、"--minimal 真的被解析"。
 *      为什么必须有这一层：把 wm.c 里整个 minimal 分支注释掉，①② 照样全绿
 *      （纯逻辑函数还在，只是没人调用）—— 那样的用例对本次缺陷零防护力。
 *      这一层的有效性由变异测试验证（见交付说明）。
 */
#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cmocka.h>

#include "ming-wm.h"

/* meson 注入：desktop/wm 的源码目录（读源码做接线断言用）。 */
#ifndef MING_WM_SRC_DIR
#define MING_WM_SRC_DIR "."
#endif

/* ------------------------------------------------------------------ */
/* 源码读取与剥注释（与 test-interact.c 同一套做法，理由见那里的说明）   */
/* ------------------------------------------------------------------ */

static char *read_source(const char *rel)
{
    char path[1024];
    FILE *f;
    long sz;
    char *buf;

    snprintf(path, sizeof(path), "%s/%s", MING_WM_SRC_DIR, rel);
    f = fopen(path, "rb");
    if (f == NULL) {
        return NULL;
    }
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); return NULL; }
    sz = ftell(f);
    if (sz < 0) { fclose(f); return NULL; }
    rewind(f);
    buf = malloc((size_t)sz + 1u);
    if (buf == NULL) { fclose(f); return NULL; }
    if (fread(buf, 1u, (size_t)sz, f) != (size_t)sz) {
        free(buf);
        fclose(f);
        return NULL;
    }
    buf[sz] = '\0';
    fclose(f);
    return buf;
}

/* 剥除块注释与行注释（保留换行，因此行号不变）。
 * 必须剥：本仓注释风格就是"把旧代码原样引在注释里做解释"，不剥会让
 * 反断言（"minimal 分支里没有 decorate_and_map"）命中注释里的说明文字。 */
static char *strip_comments(char *src)
{
    char *out = malloc(strlen(src) + 1u);
    size_t i = 0u, o = 0u;

    if (out == NULL) {
        return NULL;
    }
    while (src[i] != '\0') {
        if (src[i] == '/' && src[i + 1u] == '*') {
            i += 2u;
            while (src[i] != '\0' && !(src[i] == '*' && src[i + 1u] == '/')) {
                if (src[i] == '\n') {
                    out[o++] = '\n';
                }
                i++;
            }
            if (src[i] != '\0') {
                i += 2u;
            }
            out[o++] = ' ';
            continue;
        }
        if (src[i] == '/' && src[i + 1u] == '/') {
            while (src[i] != '\0' && src[i] != '\n') {
                i++;
            }
            out[o++] = ' ';
            continue;
        }
        out[o++] = src[i++];
    }
    out[o] = '\0';
    return out;
}

static char *read_code_only(const char *rel)
{
    char *raw = read_source(rel);
    char *code;

    if (raw == NULL) {
        return NULL;
    }
    code = strip_comments(raw);
    free(raw);
    return code;
}

/* 不用 memmem（GNU/BSD 扩展，-Wpedantic 下无声明）。手写十行更稳。 */
static const char *find_in_range(const char *hay, size_t len, const char *needle)
{
    size_t nlen = strlen(needle);
    size_t i;

    if (nlen == 0u || len < nlen) {
        return NULL;
    }
    for (i = 0u; i + nlen <= len; i++) {
        if (memcmp(hay + i, needle, nlen) == 0) {
            return hay + i;
        }
    }
    return NULL;
}

static void assert_source_has(const char *rel, const char *needle)
{
    char *code = read_code_only(rel);
    assert_non_null(code);
    if (strstr(code, needle) == NULL) {
        print_message("[wiring] 未在 %s 的生效代码里找到: %s\n", rel, needle);
        free(code);
        fail();
    }
    free(code);
}

/* 断言 needle 出现在 anchor 之后的 window 字节内 —— 把断言钉进具体函数。
 * 为什么需要：同一调用在文件里出现多次时，只搜全文会把"注释掉其中一处"
 * 漏过去（test-interact.c 的 F 组实测踩过这个坑）。 */
static void assert_source_has_after(const char *rel, const char *anchor,
                                    const char *needle, size_t window)
{
    char *code = read_code_only(rel);
    const char *a;
    size_t remain;

    assert_non_null(code);
    a = strstr(code, anchor);
    if (a == NULL) {
        print_message("[wiring] 未找到锚点: %s\n", anchor);
        free(code);
        fail();
    }
    a += strlen(anchor);
    remain = strlen(a);
    if (window < remain) {
        remain = window;
    }
    if (find_in_range(a, remain, needle) == NULL) {
        print_message("[wiring] 锚点 %s 之后 %zu 字节内未找到: %s\n",
                      anchor, window, needle);
        free(code);
        fail();
    }
    free(code);
}

/* 断言 anchor 之后 window 字节内**没有** needle（反断言：降级模式不许做）。 */
static void assert_source_lacks_after(const char *rel, const char *anchor,
                                      const char *needle, size_t window)
{
    char *code = read_code_only(rel);
    const char *a;
    size_t remain;

    assert_non_null(code);
    a = strstr(code, anchor);
    if (a == NULL) {
        print_message("[wiring] 未找到锚点: %s\n", anchor);
        free(code);
        fail();
    }
    a += strlen(anchor);
    remain = strlen(a);
    if (window < remain) {
        remain = window;
    }
    if (find_in_range(a, remain, needle) != NULL) {
        print_message("[wiring] 锚点 %s 之后 %zu 字节内不该出现: %s\n",
                      anchor, window, needle);
        free(code);
        fail();
    }
    free(code);
}

/* ------------------------------------------------------------------ */
/* A 组：minimal 模式的动作清单（契约"仅 map/raise/close，无装饰无合成"） */
/* ------------------------------------------------------------------ */

/* A1：契约点名的三件事 + 两个"必须有"（接管 redirect、写 WM check）。
 * 为什么 WM check 算"必须有"：上层（ming-session 的 session-probe-live.c）
 * 判 wm 就绪读的正是 _NET_SUPPORTING_WM_CHECK 且要求 _NET_WM_NAME=="ming-wm"。
 * minimal 模式不写它 → 被判定"没有 WM" → D1 的重试/降级逻辑会无限循环，
 * 桌面永远起不来。 */
static void test_minimal_does_required_ops(void **state)
{
    (void)state;
    assert_true(ming_minimal_does(MING_MINIMAL_OP_SUBSTRUCTURE_REDIRECT));
    assert_true(ming_minimal_does(MING_MINIMAL_OP_SUPPORTING_WM_CHECK));
    assert_true(ming_minimal_does(MING_MINIMAL_OP_MAP));
    assert_true(ming_minimal_does(MING_MINIMAL_OP_CONFIGURE_GEOMETRY));
    assert_true(ming_minimal_does(MING_MINIMAL_OP_CLOSE));
}

/* A2：契约明令**不做**的四件事。这是 D1 的定义本身：
 * "无装饰"不是"装饰得差一点"，而是完全不建 frame / 不画标题栏；
 * "无合成"是连合成器都不初始化。 */
static void test_minimal_forbids_frame_composite_focus_list(void **state)
{
    (void)state;
    assert_false(ming_minimal_does(MING_MINIMAL_OP_CREATE_FRAME));
    assert_false(ming_minimal_does(MING_MINIMAL_OP_COMPOSITE));
    assert_false(ming_minimal_does(MING_MINIMAL_OP_MANAGE_FOCUS));
    assert_false(ming_minimal_does(MING_MINIMAL_OP_KEEP_CLIENT_LIST));
}

/* A3：越界 op 必须 false。宁可少做一个动作，也不要因为越界读到垃圾值
 * 而在降级模式里"顺手"建了个 frame。 */
static void test_minimal_op_out_of_range_is_false(void **state)
{
    (void)state;
    assert_false(ming_minimal_does((ming_minimal_op)MING_MINIMAL_OP_COUNT));
    assert_false(ming_minimal_does((ming_minimal_op)999));
}

/* A4：只有 map / configure / client-message 三类事件被接管。 */
static void test_minimal_handles_only_three_events(void **state)
{
    (void)state;
    assert_true(ming_minimal_handles(MING_MINIMAL_EV_MAP_REQUEST));
    assert_true(ming_minimal_handles(MING_MINIMAL_EV_CONFIGURE_REQUEST));
    assert_true(ming_minimal_handles(MING_MINIMAL_EV_CLIENT_MESSAGE));
}

/* A5：其余事件一概不处理。特别是 BUTTON_PRESS / MOTION_NOTIFY ——
 * minimal 模式没有 frame 就没有标题栏拖动，客户区事件本来就该由客户端
 * 自己拿（不装被动 grab，不 replay pointer）。EXPOSE 也不处理：我们不画东西。 */
static void test_minimal_ignores_pointer_and_paint_events(void **state)
{
    (void)state;
    assert_false(ming_minimal_handles(MING_MINIMAL_EV_BUTTON_PRESS));
    assert_false(ming_minimal_handles(MING_MINIMAL_EV_BUTTON_RELEASE));
    assert_false(ming_minimal_handles(MING_MINIMAL_EV_MOTION_NOTIFY));
    assert_false(ming_minimal_handles(MING_MINIMAL_EV_EXPOSE));
    assert_false(ming_minimal_handles(MING_MINIMAL_EV_ENTER_NOTIFY));
    assert_false(ming_minimal_handles(MING_MINIMAL_EV_LEAVE_NOTIFY));
    assert_false(ming_minimal_handles(MING_MINIMAL_EV_DESTROY_NOTIFY));
    assert_false(ming_minimal_handles(MING_MINIMAL_EV_UNMAP_NOTIFY));
    assert_false(ming_minimal_handles(MING_MINIMAL_EV_OTHER));
}

/* A6：ConfigureRequest 的几何字段原样满足（尺寸位置是应用自己的事；
 * 拒绝它们等于把应用卡在错的尺寸上 —— 那正是"桌面不可用"）。 */
static void test_minimal_configure_applies_geometry(void **state)
{
    ming_minimal_configure_plan_t plan;
    (void)state;

    ming_minimal_configure_plan(XCB_MINIMAL_CFG_X | XCB_MINIMAL_CFG_Y
                                | XCB_MINIMAL_CFG_WIDTH | XCB_MINIMAL_CFG_HEIGHT,
                                &plan);
    assert_int_equal(plan.apply_mask,
                     XCB_MINIMAL_CFG_X | XCB_MINIMAL_CFG_Y
                     | XCB_MINIMAL_CFG_WIDTH | XCB_MINIMAL_CFG_HEIGHT);
    assert_false(plan.stacking_requested);
    assert_false(plan.stacking_refused);
    assert_true(plan.send_configure);
}

/* A7：叠放改动一律拒绝（契约"仅 map/raise/close"里的 raise 是**我们**
 * 决定谁在上层，不是客户端说了算）。但几何部分仍要照做 ——
 * 拒绝叠放不等于把整个 ConfigureRequest 丢掉。 */
static void test_minimal_configure_refuses_stacking_only(void **state)
{
    ming_minimal_configure_plan_t plan;
    (void)state;

    ming_minimal_configure_plan(XCB_MINIMAL_CFG_WIDTH
                                | XCB_MINIMAL_CFG_SIBLING
                                | XCB_MINIMAL_CFG_STACK_MODE, &plan);
    assert_true(plan.stacking_requested);
    assert_true(plan.stacking_refused);
    /* 几何（width）仍然满足 */
    assert_int_equal(plan.apply_mask, XCB_MINIMAL_CFG_WIDTH);
    assert_true(plan.send_configure);
}

/* A8：**只**发叠放字段的请求 → 什么都不发。
 * 发一个空 mask 的 configure 在某些服务器上会回 BadValue，而 minimal 模式
 * 是降级路径，最不该做的事就是制造新的错误。 */
static void test_minimal_configure_stacking_only_sends_nothing(void **state)
{
    ming_minimal_configure_plan_t plan;
    (void)state;

    ming_minimal_configure_plan(XCB_MINIMAL_CFG_SIBLING
                                | XCB_MINIMAL_CFG_STACK_MODE, &plan);
    assert_true(plan.stacking_refused);
    assert_int_equal(plan.apply_mask, 0u);
    assert_false(plan.send_configure);
}

/* A9：空 mask 与 NULL out 的安全性（防御性，但降级路径上不允许崩）。 */
static void test_minimal_configure_null_and_empty(void **state)
{
    ming_minimal_configure_plan_t plan;
    (void)state;

    ming_minimal_configure_plan(0u, &plan);
    assert_int_equal(plan.apply_mask, 0u);
    assert_false(plan.send_configure);
    assert_false(plan.stacking_refused);

    ming_minimal_configure_plan(0xFFFFu, NULL);   /* 不得崩 */
}

/* A10：名字表 —— 诊断日志与 degraded.json 都靠它，不能出现 "?"。 */
static void test_minimal_names_are_stable(void **state)
{
    (void)state;
    assert_string_equal(ming_minimal_op_name(MING_MINIMAL_OP_CREATE_FRAME),
                        "create-frame");
    assert_string_equal(ming_minimal_op_name(MING_MINIMAL_OP_COMPOSITE),
                        "composite");
    assert_string_equal(ming_minimal_event_name(MING_MINIMAL_EV_MAP_REQUEST),
                        "map-request");
    assert_string_equal(ming_minimal_event_name(MING_MINIMAL_EV_CLIENT_MESSAGE),
                        "client-message");
}

/* ------------------------------------------------------------------ */
/* B 组：--replace 接管握手（契约 §4.1 D2）                            */
/* ------------------------------------------------------------------ */

/* B1：干净桌面 → 直接 acquire（不需要握手）。 */
static void test_takeover_clean_desktop_acquires(void **state)
{
    ming_takeover_state st = { .replace = false, .wm_selection_owned = false,
                               .redirect_taken = false, .attempt = 0 };
    (void)state;
    assert_int_equal(ming_takeover_decide(&st), MING_TAKEOVER_ACQUIRE);
}

/* B2：**没有 --replace** 且已有 WM → 放弃（退出码 ALREADY_WM）。
 * 这是"用户手工再起一个 wm"时的正常行为，不是故障 ——
 * 绝不能因为"桌面永远可用"就去硬抢另一个 WM 的地盘。 */
static void test_takeover_without_replace_gives_up(void **state)
{
    ming_takeover_state st = { .replace = false, .wm_selection_owned = true,
                               .redirect_taken = true, .attempt = 0 };
    (void)state;
    assert_int_equal(ming_takeover_decide(&st), MING_TAKEOVER_GIVE_UP);
}

/* B3：有 --replace 且已有 WM → 先请旧 WM 退出（ICCCM 2.8 MANAGER），
 * 而不是硬抢。硬抢会 BadAccess 失败退出 → D2 的重启路径失效。 */
static void test_takeover_replace_asks_old_wm_first(void **state)
{
    ming_takeover_state st = { .replace = true, .wm_selection_owned = true,
                               .redirect_taken = true, .attempt = 0 };
    (void)state;
    assert_int_equal(ming_takeover_decide(&st), MING_TAKEOVER_ASK_OLD_WM);
}

/* B4：请过之后仍未释放 → 再试一次真正 acquire（旧进程可能正在退出）。 */
static void test_takeover_replace_retries_acquire(void **state)
{
    ming_takeover_state st = { .replace = true, .wm_selection_owned = true,
                               .redirect_taken = true, .attempt = 1 };
    (void)state;
    assert_int_equal(ming_takeover_decide(&st), MING_TAKEOVER_ACQUIRE);
}

/* B5：重试到上限 → 放弃（由 ming-session 走 D1 --minimal）。
 * 这条是"桌面永远可用"的最后一道闸：绝不允许无限循环重试，
 * 否则会话永远认为"wm 正在恢复"，连 minimal 兜底都到不了。 */
static void test_takeover_replace_gives_up_at_limit(void **state)
{
    ming_takeover_state st = { .replace = true, .wm_selection_owned = true,
                               .redirect_taken = true,
                               .attempt = MING_TAKEOVER_MAX_ATTEMPTS };
    (void)state;
    assert_int_equal(ming_takeover_decide(&st), MING_TAKEOVER_GIVE_UP);
    st.attempt = MING_TAKEOVER_MAX_ATTEMPTS + 5u;
    assert_int_equal(ming_takeover_decide(&st), MING_TAKEOVER_GIVE_UP);
}

/* B6：只有 selection 被占（redirect 空闲）也算"有人在管" → 要走握手。
 * 反之亦然（只有 redirect 被占、selection 空）—— 两个事实是"或"关系。 */
static void test_takeover_either_indicator_means_busy(void **state)
{
    ming_takeover_state st = { .replace = true, .wm_selection_owned = true,
                               .redirect_taken = false, .attempt = 0 };
    (void)state;
    assert_int_equal(ming_takeover_decide(&st), MING_TAKEOVER_ASK_OLD_WM);

    st.wm_selection_owned = false;
    st.redirect_taken = true;
    assert_int_equal(ming_takeover_decide(&st), MING_TAKEOVER_ASK_OLD_WM);
}

/* B7：NULL 状态 → 放弃（**不**乐观接管）。乐观接管会让两个 WM 同时以为
 * 自己拥有 redirect，表现是窗口随机加框/不加框 —— 比"没接管"更难排查。 */
static void test_takeover_null_gives_up(void **state)
{
    (void)state;
    assert_int_equal(ming_takeover_decide(NULL), MING_TAKEOVER_GIVE_UP);
}

/* B8：等待时长有上限，且超过重试上限时返回 0（不再等）。
 * 总预算（150ms × 3）必须显著小于 session 重启退避的首档 1000ms，
 * 否则监督循环会把"正在接管"误判成"又崩了"→ 崩溃计数虚增 → 误进 D1。 */
static void test_takeover_wait_budget_bounded(void **state)
{
    (void)state;
    assert_true(ming_takeover_wait_ms(0) > 0u);
    assert_true(ming_takeover_wait_ms(0) < 1000u);
    assert_int_equal(ming_takeover_wait_ms(MING_TAKEOVER_MAX_ATTEMPTS), 0u);
}

/* ------------------------------------------------------------------ */
/* C 组：接线不变量（读源码文本；有效性由变异测试验证）                  */
/* ------------------------------------------------------------------ */

/* C1：`--minimal` 参数真的被解析并传给 wm_run。
 * 只测纯逻辑抓不住"参数解析了但没传下去"——旧 `--replace` 正是这个缺陷
 * （赋值给 wm.replace 后从未被读取）。 */
static void test_wiring_minimal_flag_parsed_and_passed(void **state)
{
    (void)state;
    assert_source_has("main.c", "\"--minimal\"");
    assert_source_has("main.c", "bool minimal = false;");
    assert_source_has("main.c", "wm_run(c, &atoms, replace, minimal)");
    /* 合成器只在非 minimal 时初始化（D1"无合成"的接线点）。
     *
     * ⚠️ 这条断言曾经钉的是一个 bug：原实现写
     *     if (ming_minimal_does(MING_MINIMAL_OP_COMPOSITE) && !minimal)
     * 而 ming_minimal_does(OP_COMPOSITE) 恒为 false（minimal 本来就不做合成，
     * k_minimal_ops[COMPOSITE] = false）→ 整个条件恒假 → **合成器在任何
     * 模式下都不初始化**，包括正常模式。表现是启动日志恒定打
     * "minimal: compositor not initialized (D1)"，于是 P0-1（合成器画 OR
     * 窗口）、_NET_SHOWING_DESKTOP、透明/backdrop 全部静默失效。
     *
     * 已在 commit 1c7d991 把实现改成 `if (!minimal)`，但这条断言没跟着改，
     * 于是 test-minimal 从那天起一直是红的（此后再没人重跑完整 C 套件）。
     * 现在断言**正确**的条件：非 minimal 才初始化合成器。 */
    assert_source_has("main.c", "if (!minimal) {");
}

/* C2：`--replace` 真的被传进 wm_run 并参与接管决策。
 * 旧实现里 `--replace` 解析了、存了、然后**没人读** —— 这个缺陷必须被钉住。 */
static void test_wiring_replace_used_in_takeover(void **state)
{
    (void)state;
    assert_source_has("main.c", "\"--replace\"");
    assert_source_has("wm.c", "tst.replace = wm.replace;");
    assert_source_has("wm.c", "ming_takeover_decide(&tst)");
    assert_source_has("wm.c", "MING_TAKEOVER_ASK_OLD_WM");
    /* ICCCM 2.8 握手：MANAGER ClientMessage + WM_S0 */
    assert_source_has("wm.c", "msg.type = wm.atoms.v[MING_ATOM_MANAGER];");
    assert_source_has("wm.c", "xcb_set_selection_owner(c, wm.root, wm.atoms.v[MING_ATOM_WM_S0],");
}

/* C3（**核心反断言**）：minimal 模式的 map 分支里**不许**出现建 frame /
 * manage 流程 / 合成器。这是 D1 的定义 —— 变异测试会把
 * "if (wm->minimal) { ... }" 里的短路去掉，让 manage_window 被调用，
 * 本用例必须变红。 */
static void test_wiring_minimal_map_skips_manage(void **state)
{
    (void)state;
    /* 锚点：handle_map_request 的 minimal 短路。 */
    assert_source_has("wm.c", "if (wm->minimal) {");
    assert_source_has("wm.c", "xcb_map_window(wm->c, ev->window);");
    /* 反断言：minimal 短路分支整段（实测约 400 字节，剥注释后）内
     * **不许**出现 manage_window / decorate_and_map / composite_*。
     * 窗口取 400 = 从锚点到"cl = find_client(...)"（即分支结束）的距离：
     * 取太大就会跨进正常模式分支，把正常模式里合法出现的这些调用误判成
     * 降级泄漏；取太小则可能只覆盖半个分支。400 是实测的分支边界。 */
    assert_source_lacks_after("wm.c",
        "if (wm->minimal) {\n        if (ming_minimal_handles(MING_MINIMAL_EV_MAP_REQUEST)",
        "manage_window(wm, ev->window", 400u);
    assert_source_lacks_after("wm.c",
        "if (wm->minimal) {\n        if (ming_minimal_handles(MING_MINIMAL_EV_MAP_REQUEST)",
        "decorate_and_map(", 400u);
    assert_source_lacks_after("wm.c",
        "if (wm->minimal) {\n        if (ming_minimal_handles(MING_MINIMAL_EV_MAP_REQUEST)",
        "composite_track_window(", 400u);
}

/* C4：minimal 模式不初始化合成器、不初始化标题栏文字渲染器、不接管已有窗口。 */
static void test_wiring_minimal_skips_composite_and_titlebar(void **state)
{
    (void)state;
    /* 接管循环整段在 if (!wm.minimal) 里 */
    assert_source_has("wm.c", "if (!wm.minimal) {\n        xcb_query_tree_cookie_t tck");
    /* 标题栏文字渲染器同理：整段在 if (!wm.minimal) 里。
     * 锚点用代码而不是注释 —— strip_comments 之后注释不存在了
     * （这也是为什么反断言必须剥注释：否则会命中注释里的旧代码）。 */
    assert_source_has("wm.c",
        "if (!wm.minimal) {\n        g_title_text = ming_text_init(c, wm.screen->root_depth, title_px);");
    /* 事件循环里 ping 与 composite_poll 都被 !wm.minimal 挡住 */
    assert_source_has("wm.c", "if (!wm.minimal) {\n                wm_ping_sweep(&wm);");
    assert_source_has("wm.c", "if (!wm.minimal) {\n                composite_poll();");
}

/* C5：minimal 模式的事件循环里 PROPERTY_NOTIFY（标题栏刷新）被跳过。 */
static void test_wiring_minimal_skips_titlebar_refresh(void **state)
{
    (void)state;
    assert_source_has_after("wm.c",
        "case XCB_PROPERTY_NOTIFY: {",
        "if (wm.minimal) {", 700u);
}

/* C6：minimal 模式的 close 走 client_declares_delete 判定（复用现有能力），
 * 未声明则 kill_client —— 与正常模式行为一致（ICCCM 4.2.8）。 */
static void test_wiring_minimal_close_reuses_delete_check(void **state)
{
    (void)state;
    assert_source_has("wm.c", "if (client_declares_delete(wm, ev->window)) {");
    assert_source_has("wm.c", "xcb_kill_client(wm->c, ev->window);");
}

/* C7：minimal 模式的 raise 用 XRaiseWindow 语义（服务器侧搬叠放序），
 * 而不是我们的 raise_window()（后者会改 _NET_CLIENT_LIST_STACKING、
 * 重算层、动合成器 —— 全是 minimal 模式明确不做的事）。 */
static void test_wiring_minimal_raise_is_server_side(void **state)
{
    (void)state;
    assert_source_has("wm.c", "XCB_CONFIG_WINDOW_STACK_MODE");
    assert_source_has("wm.c", "XCB_STACK_MODE_ABOVE");
    assert_source_lacks_after("wm.c",
        "} else if (ev->type == wm->atoms.v[MING_ATOM_NET_ACTIVE_WINDOW]\n"
        "                   || ev->type == wm->atoms.v[MING_ATOM_NET_RESTACK_WINDOW]) {",
        "raise_window(wm", 400u);
}

/* C8：ConfigureRequest 在 minimal 模式下由纯逻辑分诊（几何满足、叠放拒绝）。 */
static void test_wiring_minimal_configure_uses_plan(void **state)
{
    (void)state;
    assert_source_has("wm.c", "ming_minimal_configure_plan(ev->value_mask, &plan);");
    assert_source_has("wm.c", "plan.stacking_requested");
    assert_source_has("wm.c", "plan.send_configure");
}

/* C9：退出时释放 WM_S0（让下一个 --replace 走无 owner 的快路径）。 */
static void test_wiring_wm_s0_released_on_exit(void **state)
{
    (void)state;
    assert_source_has("wm.c",
        "xcb_set_selection_owner(c, XCB_WINDOW_NONE, wm.atoms.v[MING_ATOM_WM_S0],");
}

/* C10：minimal 模式仍然写 _NET_SUPPORTING_WM_CHECK（否则上层判"没有 WM"，
 * D1 的降级循环会无限重试）。这一段在 wm_run 里、minimal 分支**之外**。 */
static void test_wiring_minimal_still_writes_wm_check(void **state)
{
    (void)state;
    assert_source_has("wm.c",
        "ewmh_set_window_list(c, wm.root, wm.atoms.v[MING_ATOM_NET_SUPPORTING_WM_CHECK], &check, 1u);");
    /* 反断言：WM check 那段**不在** if (!wm.minimal) 里面 ——
     * 用"锚点之后最近的一个 !wm.minimal 出现在 WM check 之后"来间接确认。 */
    assert_source_has_after("wm.c", "publish_supported(&wm);",
                            "if (!wm.minimal) {\n        xcb_query_tree_cookie_t tck",
                            600u);
}

/* ------------------------------------------------------------------ */
/* main                                                               */
/* ------------------------------------------------------------------ */

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* A 组：minimal 纯逻辑（10 条） */
        cmocka_unit_test(test_minimal_does_required_ops),
        cmocka_unit_test(test_minimal_forbids_frame_composite_focus_list),
        cmocka_unit_test(test_minimal_op_out_of_range_is_false),
        cmocka_unit_test(test_minimal_handles_only_three_events),
        cmocka_unit_test(test_minimal_ignores_pointer_and_paint_events),
        cmocka_unit_test(test_minimal_configure_applies_geometry),
        cmocka_unit_test(test_minimal_configure_refuses_stacking_only),
        cmocka_unit_test(test_minimal_configure_stacking_only_sends_nothing),
        cmocka_unit_test(test_minimal_configure_null_and_empty),
        cmocka_unit_test(test_minimal_names_are_stable),
        /* B 组：--replace 接管纯逻辑（8 条） */
        cmocka_unit_test(test_takeover_clean_desktop_acquires),
        cmocka_unit_test(test_takeover_without_replace_gives_up),
        cmocka_unit_test(test_takeover_replace_asks_old_wm_first),
        cmocka_unit_test(test_takeover_replace_retries_acquire),
        cmocka_unit_test(test_takeover_replace_gives_up_at_limit),
        cmocka_unit_test(test_takeover_either_indicator_means_busy),
        cmocka_unit_test(test_takeover_null_gives_up),
        cmocka_unit_test(test_takeover_wait_budget_bounded),
        /* C 组：接线不变量（10 条） */
        cmocka_unit_test(test_wiring_minimal_flag_parsed_and_passed),
        cmocka_unit_test(test_wiring_replace_used_in_takeover),
        cmocka_unit_test(test_wiring_minimal_map_skips_manage),
        cmocka_unit_test(test_wiring_minimal_skips_composite_and_titlebar),
        cmocka_unit_test(test_wiring_minimal_skips_titlebar_refresh),
        cmocka_unit_test(test_wiring_minimal_close_reuses_delete_check),
        cmocka_unit_test(test_wiring_minimal_raise_is_server_side),
        cmocka_unit_test(test_wiring_minimal_configure_uses_plan),
        cmocka_unit_test(test_wiring_wm_s0_released_on_exit),
        cmocka_unit_test(test_wiring_minimal_still_writes_wm_check),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
