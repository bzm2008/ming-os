/* 职责：cmocka 单测 —— snap.c 的吸附判定与几何计算（不依赖 X server）。
 * 契约：docs/design/ming-desktop-config-schema.md 快捷键表
 *         `window.snap_left  <Super>Left  吸附左半屏  是`
 *         `window.snap_right <Super>Right 吸附右半屏  是`
 *       docs/design/ming-desktop-ewmh-matrix.md §2.8（_NET_WORKAREA）、
 *         §2.6（_NET_WM_STATE_MAXIMIZED_VERT/HORZ）
 * 状态：M7 —— 契约标为「是」级但实现前全仓 0 处吸附代码
 * 负责人：ming-wm
 *
 * ── 为什么这些用例长这样 ─────────────────────────────────────────────
 * 缺陷形态是"契约写了、代码没有"：`window.snap_left/right` 标「是」，
 * 而 src/ 里 grep `tile`/`snap` 空空如也。所以本文件要防的是**两类**回归：
 *
 *   A/B 组 —— 数学本身：指针落在哪条边、目标矩形是多少。
 *            这些在任何机器上都能跑（不碰 xcb 连接）。
 *   C 组   —— **接线不变量**：读 wm.c 源码文本，断言 ming_snap_geometry()
 *            与 apply_snap() 真的被调用。没有这一组，把 wm.c 里那一行
 *            注释掉，A/B 组照样全绿 —— 而"纯逻辑对但没接上"正是我们
 *            反复踩过的坑（strut 收集、ShowDesktop 状态机、B19 迁移、
 *            oobe 没 subdir）。
 */
#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cmocka.h>

#include "ming-wm.h"

/* wm.c 的源码目录（C 组接线用例要读它）。由 meson 注入，
 * 与 test-interact.c / test-strut.c / test-minimal.c 同一机制。 */
#ifndef MING_WM_SRC_DIR
#define MING_WM_SRC_DIR "."
#endif

/* 把整个源文件读进内存（调用方 free）。读不到返回 NULL 并让用例失败。 */
static char *read_source(const char *name)
{
    char path[1024];
    FILE *fp;
    long len;
    char *buf;

    snprintf(path, sizeof(path), "%s/%s", MING_WM_SRC_DIR, name);
    fp = fopen(path, "rb");
    if (fp == NULL) {
        return NULL;
    }
    if (fseek(fp, 0, SEEK_END) != 0) {
        fclose(fp);
        return NULL;
    }
    len = ftell(fp);
    if (len < 0) {
        fclose(fp);
        return NULL;
    }
    rewind(fp);
    buf = (char *)malloc((size_t)len + 1u);
    if (buf == NULL) {
        fclose(fp);
        return NULL;
    }
    if (fread(buf, 1u, (size_t)len, fp) != (size_t)len) {
        free(buf);
        fclose(fp);
        return NULL;
    }
    buf[len] = '\0';
    fclose(fp);
    return buf;
}

/* 一块"带顶栏与 dock"的工作区：屏幕 1280×800，顶栏 32，dock 左 56。
 * 用非零原点，防止实现里悄悄假设 workarea.x==0 / y==0。 */
static ming_rect_t workarea_with_chrome(void)
{
    ming_rect_t wa;

    wa.x = 56;          /* dock 在左边 */
    wa.y = 32;          /* 顶栏在上面 */
    wa.w = 1280 - 56;
    wa.h = 800 - 32;
    return wa;
}

/* ============================================================ A 组：区域判定 */

/* 屏幕正中不吸附 —— 最容易被写错的一条（把"离边近"写反成"在边内"）。 */
static void test_zone_at_center_is_none(void **state)
{
    ming_rect_t wa = workarea_with_chrome();
    int32_t cx = wa.x + wa.w / 2;
    int32_t cy = wa.y + wa.h / 2;

    (void)state;
    assert_int_equal(ming_snap_zone_at(cx, cy, wa, 8), MING_SNAP_NONE);
}

/* 四条边各自命中 —— 契约「是」级的两个方向（左/右）必须单独断言。 */
static void test_zone_at_four_edges(void **state)
{
    ming_rect_t wa = workarea_with_chrome();
    int32_t cx = wa.x + wa.w / 2;
    int32_t cy = wa.y + wa.h / 2;

    (void)state;
    assert_int_equal(ming_snap_zone_at(wa.x, cy, wa, 8), MING_SNAP_LEFT);
    assert_int_equal(ming_snap_zone_at(wa.x + wa.w - 1, cy, wa, 8), MING_SNAP_RIGHT);
    assert_int_equal(ming_snap_zone_at(cx, wa.y, wa, 8), MING_SNAP_TOP);
    assert_int_equal(ming_snap_zone_at(cx, wa.y + wa.h - 1, wa, 8), MING_SNAP_BOTTOM);
}

/* 四个角 —— 同时满足两条边时必须优先返回角（见 snap.c 决定 ②）。
 * 若实现里先判单边，这里会得到 LEFT/RIGHT/TOP/BOTTOM 而不是角。 */
static void test_zone_at_corners_win_over_edges(void **state)
{
    ming_rect_t wa = workarea_with_chrome();
    int32_t rx = wa.x + wa.w - 1;
    int32_t by = wa.y + wa.h - 1;

    (void)state;
    assert_int_equal(ming_snap_zone_at(wa.x, wa.y, wa, 8), MING_SNAP_TOP_LEFT);
    assert_int_equal(ming_snap_zone_at(rx, wa.y, wa, 8), MING_SNAP_TOP_RIGHT);
    assert_int_equal(ming_snap_zone_at(wa.x, by, wa, 8), MING_SNAP_BOTTOM_LEFT);
    assert_int_equal(ming_snap_zone_at(rx, by, wa, 8), MING_SNAP_BOTTOM_RIGHT);
}

/* 触发边距的边界语义：距离 edge_px-1 命中、edge_px 不命中。
 * 这条钉死"用 < 而不是 <="的选择，避免以后改成 <= 而悄悄缩小热区。 */
static void test_zone_at_edge_threshold_is_exclusive(void **state)
{
    ming_rect_t wa = workarea_with_chrome();
    int32_t cy = wa.y + wa.h / 2;

    (void)state;
    /* 左边：距离 7 → 命中（7 < 8） */
    assert_int_equal(ming_snap_zone_at(wa.x + 7, cy, wa, 8), MING_SNAP_LEFT);
    /* 左边：距离 8 → 不命中（8 < 8 为假） */
    assert_int_equal(ming_snap_zone_at(wa.x + 8, cy, wa, 8), MING_SNAP_NONE);
    /* 右边同理：right 是开区间，距右边界 1px 即 x = right-1 */
    assert_int_equal(ming_snap_zone_at(wa.x + wa.w - 8, cy, wa, 8), MING_SNAP_RIGHT);
    assert_int_equal(ming_snap_zone_at(wa.x + wa.w - 9, cy, wa, 8), MING_SNAP_NONE);
}

/* edge_px <= 0 = 关掉边缘吸附（只留快捷键）。
 * 这是 settings 里把 snap_edge 设 0 的语义，必须真的不触发。 */
static void test_zone_at_zero_edge_disables(void **state)
{
    ming_rect_t wa = workarea_with_chrome();
    int32_t cy = wa.y + wa.h / 2;

    (void)state;
    assert_int_equal(ming_snap_zone_at(wa.x, cy, wa, 0), MING_SNAP_NONE);
    assert_int_equal(ming_snap_zone_at(wa.x, cy, wa, -5), MING_SNAP_NONE);
}

/* 退化 workarea（宽或高 <= 0）不得判成"四角全中"。
 * 若不特判，x 既 <= wa.x 又 >= wa.x+wa.w 会让四个角同时成立。 */
static void test_zone_at_degenerate_workarea_is_none(void **state)
{
    ming_rect_t zero = { 0, 0, 0, 0 };
    ming_rect_t neg = { 10, 10, -5, -5 };

    (void)state;
    assert_int_equal(ming_snap_zone_at(0, 0, zero, 8), MING_SNAP_NONE);
    assert_int_equal(ming_snap_zone_at(10, 10, neg, 8), MING_SNAP_NONE);
}

/* 指针在 workarea 之外（顶栏里、dock 上）一律不吸附 ——
 * 否则用户在顶栏上拖窗口会被莫名吸附。 */
static void test_zone_at_outside_workarea_is_none(void **state)
{
    ming_rect_t wa = workarea_with_chrome();

    (void)state;
    /* y = 10 在顶栏里（workarea.y = 32） */
    assert_int_equal(ming_snap_zone_at(wa.x + wa.w / 2, 10, wa, 8), MING_SNAP_NONE);
    /* x = 10 在 dock 上（workarea.x = 56） */
    assert_int_equal(ming_snap_zone_at(10, wa.y + wa.h / 2, wa, 8), MING_SNAP_NONE);
    /* 右下都超出 */
    assert_int_equal(ming_snap_zone_at(5000, 5000, wa, 8), MING_SNAP_NONE);
}

/* ============================================================ B 组：几何计算 */

/* 左半屏：原点贴 workarea 左上、宽一半、高全高。
 * 关键是 y 必须是 workarea.y（32）而不是 0 —— 这正是不用屏幕矩形的理由。 */
static void test_geometry_left_half(void **state)
{
    ming_rect_t wa = workarea_with_chrome();
    ming_rect_t r = ming_snap_geometry(MING_SNAP_LEFT, wa, 400, 300);

    (void)state;
    assert_int_equal(r.x, wa.x);
    assert_int_equal(r.y, wa.y);
    assert_int_equal(r.w, wa.w / 2);
    assert_int_equal(r.h, wa.h);
}

/* 右半屏：贴在**右边界**上（x + w 必须等于 workarea 右边界），
 * 而不是"从中间开始、宽度一半"就算完 —— 奇数宽时两者不等。 */
static void test_geometry_right_half(void **state)
{
    ming_rect_t wa = workarea_with_chrome();
    ming_rect_t r = ming_snap_geometry(MING_SNAP_RIGHT, wa, 400, 300);

    (void)state;
    assert_int_equal(r.x + r.w, wa.x + wa.w);
    assert_int_equal(r.y, wa.y);
    assert_int_equal(r.h, wa.h);
}

/* 奇数宽的 workarea：左右两半宽度之和**必须恰好等于全长**。
 * 1366 宽减 dock 后常见 1310 这类偶数，但 HiDPI 分数缩放会出现奇数。
 * 若实现各自取 floor(w/2)，这里会差 1px（中间一条缝）。 */
static void test_geometry_odd_width_halves_sum_exactly(void **state)
{
    ming_rect_t wa = { 1, 3, 1281, 1001 };
    ming_rect_t l = ming_snap_geometry(MING_SNAP_LEFT, wa, 400, 300);
    ming_rect_t r = ming_snap_geometry(MING_SNAP_RIGHT, wa, 400, 300);

    (void)state;
    assert_int_equal(l.w + r.w, wa.w);
    assert_int_equal(l.h + 0, wa.h);
    assert_int_equal(r.x, l.x + l.w);        /* 中间不留缝 */
    assert_int_equal(r.x + r.w, wa.x + wa.w);
}

/* TOP = 整个 workarea（最大化语义）。 */
static void test_geometry_top_is_full_workarea(void **state)
{
    ming_rect_t wa = workarea_with_chrome();
    ming_rect_t r = ming_snap_geometry(MING_SNAP_TOP, wa, 400, 300);

    (void)state;
    assert_int_equal(r.x, wa.x);
    assert_int_equal(r.y, wa.y);
    assert_int_equal(r.w, wa.w);
    assert_int_equal(r.h, wa.h);
}

/* 四个角 = 四分之一屏，且互不重叠、拼起来正好是 workarea。 */
static void test_geometry_quarters_tile_exactly(void **state)
{
    ming_rect_t wa = workarea_with_chrome();
    ming_rect_t tl = ming_snap_geometry(MING_SNAP_TOP_LEFT, wa, 400, 300);
    ming_rect_t tr = ming_snap_geometry(MING_SNAP_TOP_RIGHT, wa, 400, 300);
    ming_rect_t bl = ming_snap_geometry(MING_SNAP_BOTTOM_LEFT, wa, 400, 300);
    ming_rect_t br = ming_snap_geometry(MING_SNAP_BOTTOM_RIGHT, wa, 400, 300);

    (void)state;
    assert_int_equal(tl.w + tr.w, wa.w);
    assert_int_equal(bl.w + br.w, wa.w);
    assert_int_equal(tl.h + bl.h, wa.h);
    assert_int_equal(tr.h + br.h, wa.h);
    assert_int_equal(tr.x, tl.x + tl.w);
    assert_int_equal(bl.y, tl.y + tl.h);
}

/* BOTTOM = 还原：尺寸回到 base，且**居中在 workarea 内**
 * （不是回到屏幕原点）—— 否则还原后窗口会跑到顶栏后面。 */
static void test_geometry_bottom_restores_centered(void **state)
{
    ming_rect_t wa = workarea_with_chrome();
    ming_rect_t r = ming_snap_geometry(MING_SNAP_BOTTOM, wa, 640, 480);

    (void)state;
    assert_int_equal(r.w, 640);
    assert_int_equal(r.h, 480);
    assert_int_equal(r.x, wa.x + (wa.w - 640) / 2);
    assert_int_equal(r.y, wa.y + (wa.h - 480) / 2);
    /* 还原后的矩形必须仍完全落在 workarea 内 */
    assert_true(r.x >= wa.x && r.y >= wa.y);
    assert_true(r.x + r.w <= wa.x + wa.w);
    assert_true(r.y + r.h <= wa.y + wa.h);
}

/* base 尺寸非法（0 / 负数）要被钳到 1 —— 绝不能把负宽高交给 xcb
 * （xcb_configure_window 的 width 是 uint32_t，-1 会变成 4294967295，
 * 窗口直接消失或让 X server 报错）。 */
static void test_geometry_clamps_invalid_base(void **state)
{
    ming_rect_t wa = workarea_with_chrome();
    ming_rect_t r0 = ming_snap_geometry(MING_SNAP_BOTTOM, wa, 0, 0);
    ming_rect_t rn = ming_snap_geometry(MING_SNAP_NONE, wa, -100, -100);

    (void)state;
    assert_true(r0.w >= 1 && r0.h >= 1);
    assert_true(rn.w >= 1 && rn.h >= 1);
}

/* 退化 workarea 不得产生负宽高（除零/负数保护）。
 * 这种 workarea 只在畸形 settings 或多屏错配时出现，但一旦发生
 * 窗口会"消失"，用户找不回来 —— 所以宁可回退到 base 尺寸。 */
static void test_geometry_degenerate_workarea_never_negative(void **state)
{
    ming_rect_t zero = { 0, 0, 0, 0 };
    ming_rect_t r = ming_snap_geometry(MING_SNAP_LEFT, zero, 500, 400);

    (void)state;
    assert_true(r.w >= 1);
    assert_true(r.h >= 1);
}

/* ============================================================ C 组：语义与状态 */

/* 契约 §2.6：吸附后必须让应用知道自己被最大化，否则 GTK 的 CSD 阴影、
 * LibreOffice 滚动条、浏览器响应式布局都会按"普通窗口"排版。
 * 左/右半屏只发 HORZ —— 发 VERT 会让应用画成最大化标题栏（与实际不符）。 */
static void test_wm_state_bits(void **state)
{
    bool v, h;

    (void)state;
    ming_snap_wm_state(MING_SNAP_LEFT, &v, &h);
    assert_false(v);
    assert_true(h);

    ming_snap_wm_state(MING_SNAP_RIGHT, &v, &h);
    assert_false(v);
    assert_true(h);

    ming_snap_wm_state(MING_SNAP_TOP, &v, &h);
    assert_true(v);
    assert_true(h);

    /* 四角：两个都不发 */
    ming_snap_wm_state(MING_SNAP_TOP_LEFT, &v, &h);
    assert_false(v);
    assert_false(h);

    /* NONE：两个都不发 */
    ming_snap_wm_state(MING_SNAP_NONE, &v, &h);
    assert_false(v);
    assert_false(h);
}

/* out_v/out_h 允许为 NULL（调用方只关心一个）。不得崩。 */
static void test_wm_state_null_out_params(void **state)
{
    bool h;

    (void)state;
    ming_snap_wm_state(MING_SNAP_LEFT, NULL, &h);
    assert_true(h);
    ming_snap_wm_state(MING_SNAP_LEFT, &h, NULL);   /* 不崩即可 */
}

/* BOTTOM 的语义是"还原"，不是"吸附到下半屏"。
 * 这条钉死语义，防止以后有人把 BOTTOM 改成下半屏而破坏"拖到底还原"的退路。 */
static void test_is_restore_semantics(void **state)
{
    (void)state;
    assert_true(ming_snap_is_restore(MING_SNAP_BOTTOM));
    assert_false(ming_snap_is_restore(MING_SNAP_LEFT));
    assert_false(ming_snap_is_restore(MING_SNAP_TOP));
    assert_false(ming_snap_is_restore(MING_SNAP_TOP_LEFT));
    assert_false(ming_snap_is_restore(MING_SNAP_NONE));
}

/* 已吸附的窗口被拖走：位移小于阈值**不**解除（防手抖），
 * 达到阈值才解除。阈值是 24px（见 snap.c）。 */
static void test_should_break_threshold(void **state)
{
    (void)state;
    /* 没吸附过 → 永远不"解除" */
    assert_false(ming_snap_should_break(MING_SNAP_NONE, 500, 500));
    /* 手抖 3px → 不解除 */
    assert_false(ming_snap_should_break(MING_SNAP_LEFT, 3, -2));
    /* 23px → 不解除 */
    assert_false(ming_snap_should_break(MING_SNAP_LEFT, 23, 0));
    /* 24px → 解除 */
    assert_true(ming_snap_should_break(MING_SNAP_LEFT, 24, 0));
    /* 只在一个方向大幅移动也算 */
    assert_true(ming_snap_should_break(MING_SNAP_RIGHT, 0, -40));
    /* 取绝对值：负方向同样触发 */
    assert_true(ming_snap_should_break(MING_SNAP_TOP, -30, 0));
}

/* snap_edge 钳制：负 → 0，>64 → 64，中间原样。
 * 上限存在的理由：edge 太大时正常拖动会频繁误吸附。 */
static void test_clamp_edge(void **state)
{
    (void)state;
    assert_int_equal(ming_snap_clamp_edge(-5), 0);
    assert_int_equal(ming_snap_clamp_edge(0), 0);
    assert_int_equal(ming_snap_clamp_edge(8), 8);
    assert_int_equal(ming_snap_clamp_edge(64), 64);
    assert_int_equal(ming_snap_clamp_edge(200), 64);
}

/* 四分之一屏在极小 workarea 上应当被判定为"不可用"（调用方据此退化）。 */
static void test_quarter_viable(void **state)
{
    ming_rect_t big = { 0, 0, 1920, 1080 };
    ming_rect_t small = { 0, 0, 600, 400 };

    (void)state;
    assert_true(ming_snap_quarter_viable(big));
    assert_false(ming_snap_quarter_viable(small));
}

/* ==================================================== D 组：接线不变量（关键） */

/* 这组用例读 wm.c 的**源码文本**，断言吸附真的被接上了。
 *
 * 为什么必须有：本项目反复出现"纯逻辑对但没接上"——
 *   · strut 解析与扣减都在，wm.c 恒传 NULL/0（从未收集）
 *   · showing_desktop 字段与属性都在，无一处赋值
 *   · migrate_legacy_settings 定义了，从未被调用
 *   · desktop/oobe/meson.build 写了，没 subdir
 * 没有这一组，把 wm.c 里调用 ming_snap_geometry 的那一行删掉，
 * A/B/C 组全部照绿 —— 那样的用例对"功能没实现"零防护力。 */
static void test_wiring_wm_calls_snap_geometry(void **state)
{
    char *src = read_source("wm.c");

    (void)state;
    assert_non_null(src);
    assert_non_null(strstr(src, "ming_snap_geometry"));
    free(src);
}

/* 吸附必须落到"真的 configure 窗口"和"发 EWMH 状态"两件事上。
 * 只算出矩形不 configure = 用户看不到任何变化。 */
static void test_wiring_apply_snap_exists(void **state)
{
    char *src = read_source("wm.c");

    (void)state;
    assert_non_null(src);
    assert_non_null(strstr(src, "apply_snap"));
    free(src);
}

/* 拖动路径必须真的调用"松手 → 吸附"的判定，否则拖到边缘没反应。 */
static void test_wiring_drag_release_consults_snap(void **state)
{
    char *src = read_source("wm.c");

    (void)state;
    assert_non_null(src);
    /* 松手路径里出现吸附区域判定 */
    assert_non_null(strstr(src, "ming_snap_zone_at"));
    free(src);
}

/* snap.c 必须被编进 ming-wm 与测试目标（meson 层接线）。 */
static void test_wiring_snap_c_registered(void **state)
{
    char *meson = read_source("../meson.build");

    (void)state;
    /* 从上两级目录读 desktop/wm/meson.build */
    if (meson == NULL) {
        meson = read_source("meson.build");
    }
    assert_non_null(meson);
    assert_non_null(strstr(meson, "src/snap.c"));
    free(meson);
}

static int group_setup(void **state)
{
    (void)state;
    return 0;
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* A 组：区域判定 */
        cmocka_unit_test(test_zone_at_center_is_none),
        cmocka_unit_test(test_zone_at_four_edges),
        cmocka_unit_test(test_zone_at_corners_win_over_edges),
        cmocka_unit_test(test_zone_at_edge_threshold_is_exclusive),
        cmocka_unit_test(test_zone_at_zero_edge_disables),
        cmocka_unit_test(test_zone_at_degenerate_workarea_is_none),
        cmocka_unit_test(test_zone_at_outside_workarea_is_none),
        /* B 组：几何计算 */
        cmocka_unit_test(test_geometry_left_half),
        cmocka_unit_test(test_geometry_right_half),
        cmocka_unit_test(test_geometry_odd_width_halves_sum_exactly),
        cmocka_unit_test(test_geometry_top_is_full_workarea),
        cmocka_unit_test(test_geometry_quarters_tile_exactly),
        cmocka_unit_test(test_geometry_bottom_restores_centered),
        cmocka_unit_test(test_geometry_clamps_invalid_base),
        cmocka_unit_test(test_geometry_degenerate_workarea_never_negative),
        /* C 组：语义与状态 */
        cmocka_unit_test(test_wm_state_bits),
        cmocka_unit_test(test_wm_state_null_out_params),
        cmocka_unit_test(test_is_restore_semantics),
        cmocka_unit_test(test_should_break_threshold),
        cmocka_unit_test(test_clamp_edge),
        cmocka_unit_test(test_quarter_viable),
        /* D 组：接线不变量 */
        cmocka_unit_test(test_wiring_wm_calls_snap_geometry),
        cmocka_unit_test(test_wiring_apply_snap_exists),
        cmocka_unit_test(test_wiring_drag_release_consults_snap),
        cmocka_unit_test(test_wiring_snap_c_registered),
    };

    return cmocka_run_group_tests(tests, group_setup, NULL);
}
