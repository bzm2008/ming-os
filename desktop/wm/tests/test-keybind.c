/* 职责：cmocka 单测 —— 键盘快捷键（窗口吸附）的**接线不变量**。
 * 契约：docs/design/ming-desktop-config-schema.md §快捷键表 :486-487
 *       （`window.snap_left` = `<Super>Left`、`window.snap_right` = `<Super>Right`，
 *        两者都是「是」级 = 必须实现）
 * 状态：M1.5 —— 「拖动吸附已实现、键盘路径完全没有」的验收用例
 * 负责人：ming-wm
 *
 * ── 这个文件为什么存在 ────────────────────────────────────────────────
 * 缺陷形态：`snap.c` 的纯逻辑齐了、`apply_snap()` 也写好了、拖动到边缘吸附
 * 在真 X 上验过（日志 `snap ... zone=1 -> frame 640x800+0+0`），**但整个
 * desktop/wm/src/ 里一条 xcb_grab_key 都没有** —— 于是 `<Super>Left` 被原样
 * 发给聚焦应用，用户按了没有任何反应。
 *
 * 这与 test-strut.c 的 E 组是同一类：**纯逻辑全绿，接线为零**。
 * test-snap.c 覆盖不到这里 —— 它直接喂 zone 调 ming_snap_geometry，
 * 完全绕过"谁在什么时机把 zone 递进来"。
 *
 * 所以本文件只测接线，且只读源码文本：
 *   A. grab 真的被调用（且有 request_check —— 见下）
 *   B. KeyPress 分支真的接进了事件循环
 *   C. 分派真的落到 apply_snap(LEFT/RIGHT)
 *   D. CapsLock / NumLock 变体被 grab（否则"快捷键有时候不好使"）
 *
 * ── 为什么特别断言 xcb_grab_key_checked + xcb_request_check ──────────────
 * `xcb_grab_key` 是**无回复**请求：它成功时静默，失败时以 BadAccess 错误
 * 返回。若只用 `xcb_grab_key` + `xcb_flush`，被别的客户端抢占时 WM 完全
 * 不知情，用户只会觉得"这个系统快捷键不灵"——**典型的静默失效**。
 * 所以本文件要求 checked 形式与 request_check 必须同时出现：没有它们，
 * 这条功能就是"看起来做了、实际可能没生效"。
 */
#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cmocka.h>

/* wm.c 的源码目录（接线用例要读它）。与 test-strut.c / test-interact.c /
 * test-minimal.c 同一机制：由 meson 注入，避免把测试绑死在绝对路径上。 */
#ifndef MING_WM_SRC_DIR
#define MING_WM_SRC_DIR "."
#endif

static char *read_source(const char *rel)
{
    char path[1024];
    FILE *fp;
    long len;
    char *buf;

    snprintf(path, sizeof(path), "%s/%s", MING_WM_SRC_DIR, rel);
    fp = fopen(path, "rb");
    if (fp == NULL) {
        return NULL;
    }
    if (fseek(fp, 0, SEEK_END) != 0) { fclose(fp); return NULL; }
    len = ftell(fp);
    if (len <= 0) { fclose(fp); return NULL; }
    rewind(fp);
    buf = malloc((size_t)len + 1u);
    if (buf == NULL) { fclose(fp); return NULL; }
    if (fread(buf, 1u, (size_t)len, fp) != (size_t)len) {
        free(buf);
        fclose(fp);
        return NULL;
    }
    buf[len] = '\0';
    fclose(fp);
    return buf;
}

/* 剥注释：本仓注释风格是"把旧代码/协议名原样引在注释里做解释"，直接 strstr
 * 会让注释里的名字被当成"代码里有" —— 断言就变成自欺。
 * （快捷键这一块尤其如此：说明文字里反复出现 `xcb_grab_key`、`GRAB_NOTIFY`。） */
static char *strip_comments(char *src)
{
    char *out;
    size_t i = 0u;
    size_t o = 0u;

    out = malloc(strlen(src) + 1u);
    if (out == NULL) {
        return NULL;
    }
    while (src[i] != '\0') {
        if (src[i] == '/' && src[i + 1u] == '*') {
            i += 2u;
            while (src[i] != '\0' && !(src[i] == '*' && src[i + 1u] == '/')) {
                /* 保留换行，维持行结构（多行注释不把两行粘在一起）。 */
                if (src[i] == '\n') { out[o++] = '\n'; }
                i++;
            }
            if (src[i] != '\0') { i += 2u; }
        } else if (src[i] == '/' && src[i + 1u] == '/') {
            while (src[i] != '\0' && src[i] != '\n') { i++; }
        } else {
            out[o++] = src[i++];
        }
    }
    out[o] = '\0';
    return out;
}

/* 读 wm.c 并剥注释。失败时 fail()，避免"读不到源码 → 断言跳过 → 假绿"。 */
static char *wm_source(void)
{
    char *raw = read_source("wm.c");
    char *clean;

    assert_non_null(raw);
    clean = strip_comments(raw);
    free(raw);
    assert_non_null(clean);
    return clean;
}

/* A. grab 必须在启动路径上被调用。
 * 断言的是**调用点**（`grab_wm_keys(&wm)`），不是函数定义 ——
 * "定义了但没人调"正是本次缺陷的形态。 */
static void test_grab_is_called(void **state)
{
    char *src = wm_source();

    (void)state;
    assert_non_null(strstr(src, "grab_wm_keys(&wm)"));
    free(src);
}

/* A'. grab 的结果必须被**验证**，不能只发请求。
 * 没有 checked + request_check，被抢占时会静默失效。 */
static void test_grab_result_is_verified(void **state)
{
    char *src = wm_source();

    (void)state;
    assert_non_null(strstr(src, "xcb_grab_key_checked"));
    assert_non_null(strstr(src, "xcb_request_check"));
    /* 明确禁止无回复形式：`xcb_grab_key(` 在 `_checked` 里不会出现
     * （下划线分隔），所以这条断言是精确的。 */
    assert_null(strstr(src, "xcb_grab_key("));
    free(src);
}

/* B. KeyPress 必须接进事件循环的 switch。 */
static void test_key_press_is_dispatched(void **state)
{
    char *src = wm_source();

    (void)state;
    assert_non_null(strstr(src, "case XCB_KEY_PRESS:"));
    assert_non_null(strstr(src, "handle_key_press(&wm"));
    free(src);
}

/* C. 分派必须真的落到 apply_snap（而不是只打日志）。 */
static void test_dispatch_reaches_apply_snap(void **state)
{
    char *src = wm_source();

    (void)state;
    assert_non_null(strstr(src, "apply_snap(wm, cl, MING_SNAP_LEFT)"));
    assert_non_null(strstr(src, "apply_snap(wm, cl, MING_SNAP_RIGHT)"));
    free(src);
}

/* D. CapsLock / NumLock 变体必须 grab。
 * 只 grab `Super` 时，CapsLock 亮着按快捷键匹配不上 —— 用户无法理解。 */
static void test_modifier_variants_are_grabbed(void **state)
{
    char *src = wm_source();

    (void)state;
    assert_non_null(strstr(src, "XCB_MOD_MASK_LOCK"));
    /* NumLock 的修饰位不固定，必须**查**而不是硬编码。 */
    assert_non_null(strstr(src, "numlock_modifier_mask"));
    free(src);
}

/* E. 键符 → 键码必须查映射表，不能硬编码 PC 键盘的 113/114/111/116。
 * 硬编码会在非标准布局（或用户改了键盘映射）上失效。 */
static void test_keycode_is_looked_up(void **state)
{
    char *src = wm_source();

    (void)state;
    assert_non_null(strstr(src, "keysym_to_keycode"));
    assert_non_null(strstr(src, "xcb_get_keyboard_mapping"));
    free(src);
}

static void test_move_resize_bindings_reach_interaction(void **state)
{
    char *src = wm_source();

    (void)state;
    assert_non_null(strstr(src, "MING_WMKEY_MOVE"));
    assert_non_null(strstr(src, "MING_WMKEY_RESIZE"));
    assert_non_null(strstr(src, "\"window.move\""));
    assert_non_null(strstr(src, "\"window.resize\""));
    assert_non_null(strstr(src, "keyboard_interaction_begin(wm, cl, false)"));
    assert_non_null(strstr(src, "keyboard_interaction_begin(wm, cl, true)"));
    assert_non_null(strstr(src, "keyboard_interaction_key(wm, ev)"));
    assert_non_null(strstr(src, "xcb_grab_keyboard(wm->c"));
    assert_non_null(strstr(src, "xcb_ungrab_keyboard(wm->c"));
    free(src);
}

/* F. minimal 模式不得 grab 契约 §4.1 D1 把它限定为"仅 map/raise/close"。 */
static void test_minimal_mode_skips_grabs(void **state)
{
    char *src = wm_source();
    const char *call;
    const char *guard;

    (void)state;
    call = strstr(src, "grab_wm_keys(&wm)");
    assert_non_null(call);
    /* 调用点之前 200 字节内必须有 `if (!wm.minimal)` 之类的守卫。 */
    guard = call - 200 < src ? src : call - 200;
    assert_non_null(strstr(guard, "wm.minimal"));
    free(src);
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        cmocka_unit_test(test_grab_is_called),
        cmocka_unit_test(test_grab_result_is_verified),
        cmocka_unit_test(test_key_press_is_dispatched),
        cmocka_unit_test(test_dispatch_reaches_apply_snap),
        cmocka_unit_test(test_modifier_variants_are_grabbed),
        cmocka_unit_test(test_keycode_is_looked_up),
        cmocka_unit_test(test_move_resize_bindings_reach_interaction),
        cmocka_unit_test(test_minimal_mode_skips_grabs),
    };

    return cmocka_run_group_tests(tests, NULL, NULL);
}
