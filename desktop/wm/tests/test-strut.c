/* 职责：cmocka 单测 —— strut.c 的收集/汇总逻辑（不依赖 X server）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §2.8（_NET_WORKAREA）、
 *       §5.1（裁剪）、§5.2（同侧取 max、partial 优先）、§5.3、
 *       §0.2 规则 5（长度不符不得部分采用）、ADR-01/ADR-04、§4.2（DOCK）、
 *       §8.2/§8.3（全屏不扣 strut / 最大化扣 strut）。
 * 状态：DE-MING-2650 P0 修复的验收用例（"strut 从未被收集"）
 * 负责人：ming-wm
 *
 * ── 这个文件为什么存在 ────────────────────────────────────────────────
 * 缺陷形态是"解析函数有、扣减函数有、**没人收集**"：
 *     wm->workarea = geometry_workarea(&wm->monitor, NULL, 0u);   ← struts 恒 NULL
 * 于是 geometry_workarea 的 strut 分支一次都没被执行过，而它自己的单测
 * （test-ewmh.c 的 test_workarea）**照样全绿** —— 那些用例直接喂 struts 数组，
 * 完全绕过了"谁来收集"这一层。
 *
 * 所以本文件测的是**新的一层**：
 *   A. 单个 strut → workarea 各边扣减（底/顶/左/右）
 *   B. 多 strut 共存、同侧取 max、超屏钳制、畸形值忽略、无 strut
 *   C. **OR 窗口的 strut 必须能收到**（关键场景：候选窗口是并集，不是
 *      "只收集 managed client"）
 *   D. 多显示器跨度（partial 的 start/end 限定该屏；旧式 strut 只贴屏边）
 *   E. 接线不变量（读 wm.c 源码文本）：抓"纯逻辑对但没接上"——
 *      这正是原缺陷的形态（解析了、存了、没人读）。
 */
#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cmocka.h>

#include "ming-wm.h"

/* wm.c 的源码目录（接线用例要读它）。与 test-interact.c / test-minimal.c 同一
 * 机制：由 meson 注入，避免把测试绑死在某个绝对路径上。 */
#ifndef MING_WM_SRC_DIR
#define MING_WM_SRC_DIR "."
#endif

/* 标准夹具：1280×800 单屏（与契约 T-SUP-26/T-SUP-28 的 Xvfb 尺寸一致）。 */
static const ming_rect_t SCREEN = { 0, 0, 1280, 800 };

static ming_rect_t single_monitor(void)
{
    return SCREEN;
}

/* 构造 partial 的 12 个值。只填关心的边，其余（含跨度）由调用方决定。 */
static void make_partial(uint32_t out[12], uint32_t left, uint32_t right,
                         uint32_t top, uint32_t bottom)
{
    memset(out, 0, 12u * sizeof(uint32_t));
    out[0] = left;
    out[1] = right;
    out[2] = top;
    out[3] = bottom;
}

/* 底部 dock 的标准写法：bottom=64，跨度覆盖整条底边（0..1279）。 */
static void make_bottom_dock(uint32_t out[12], uint32_t height)
{
    make_partial(out, 0u, 0u, 0u, height);
    out[10] = 0u;              /* bottom_start_x */
    out[11] = 1279u;           /* bottom_end_x */
}

/* 顶部顶栏：top=28，跨度覆盖整条顶边。 */
static void make_top_panel(uint32_t out[12], uint32_t height)
{
    make_partial(out, 0u, 0u, height, 0u);
    out[8] = 0u;               /* top_start_x */
    out[9] = 1279u;            /* top_end_x */
}

/* ===========================================================================
 * A. 单个 strut 的扣减（底 / 顶 / 左 / 右）
 * =========================================================================== */

/* A1 契约 T-SUP-26：底部 dock 高 64 → workarea 高度减少 64，原点不动。 */
static void test_single_dock_bottom(void **state)
{
    ming_strut_set_t set;
    uint32_t partial[12];
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    ming_strut_set_reset(&set);
    make_bottom_dock(partial, 64u);
    assert_true(ming_strut_set_update(&set, 0x1001u, partial, 12u, NULL, 0u));
    assert_int_equal(ming_strut_set_size(&set), 1u);

    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.x, 0);
    assert_int_equal(area.y, 0);
    assert_int_equal(area.w, 1280);
    assert_int_equal(area.h, 800 - 64);       /* 736 */
}

/* A2 顶部顶栏 → workarea 的 y 下移、高度减少（这是"顶栏可用"的核心断言）。 */
static void test_top_panel_shifts_y(void **state)
{
    ming_strut_set_t set;
    uint32_t partial[12];
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    ming_strut_set_reset(&set);
    make_top_panel(partial, 28u);
    assert_true(ming_strut_set_update(&set, 0x1002u, partial, 12u, NULL, 0u));

    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.x, 0);
    assert_int_equal(area.y, 28);             /* 下移一个顶栏高度 */
    assert_int_equal(area.w, 1280);
    assert_int_equal(area.h, 800 - 28);       /* 772 */
}

/* A3 左侧 dock → x 右移、宽度减少。 */
static void test_left_dock(void **state)
{
    ming_strut_set_t set;
    uint32_t partial[12];
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    ming_strut_set_reset(&set);
    make_partial(partial, 72u, 0u, 0u, 0u);
    partial[4] = 0u;      /* left_start_y */
    partial[5] = 799u;    /* left_end_y */
    assert_true(ming_strut_set_update(&set, 0x1003u, partial, 12u, NULL, 0u));

    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.x, 72);
    assert_int_equal(area.y, 0);
    assert_int_equal(area.w, 1280 - 72);
    assert_int_equal(area.h, 800);
}

/* A4 右侧 dock → 宽度减少，原点不动（扣的是右边）。 */
static void test_right_dock(void **state)
{
    ming_strut_set_t set;
    uint32_t partial[12];
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    ming_strut_set_reset(&set);
    make_partial(partial, 0u, 72u, 0u, 0u);
    partial[6] = 0u;      /* right_start_y */
    partial[7] = 799u;    /* right_end_y */
    assert_true(ming_strut_set_update(&set, 0x1004u, partial, 12u, NULL, 0u));

    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.x, 0);
    assert_int_equal(area.w, 1280 - 72);
    assert_int_equal(area.h, 800);
}

/* ===========================================================================
 * B. 多 strut / 取 max / 钳制 / 畸形 / 无 strut
 * =========================================================================== */

/* B1 契约 T-SUP-28：顶栏 + dock 同时存在 → 两者都扣，互不重叠。 */
static void test_top_panel_plus_dock(void **state)
{
    ming_strut_set_t set;
    uint32_t top[12];
    uint32_t bottom[12];
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    ming_strut_set_reset(&set);
    make_top_panel(top, 28u);
    make_bottom_dock(bottom, 64u);
    assert_true(ming_strut_set_update(&set, 0x2001u, top, 12u, NULL, 0u));
    assert_true(ming_strut_set_update(&set, 0x2002u, bottom, 12u, NULL, 0u));
    assert_int_equal(ming_strut_set_size(&set), 2u);

    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.y, 28);
    assert_int_equal(area.h, 800 - 28 - 64);   /* 708 */
    assert_int_equal(area.w, 1280);
}

/* B2 契约 §5.2/T-GEO-06：同侧多个 strut 取 max，**不是求和**。
 * 两个底部 dock（64 与 48）→ 扣 64（若误写成求和会是 112）。 */
static void test_same_side_takes_max(void **state)
{
    ming_strut_set_t set;
    uint32_t a[12];
    uint32_t b[12];
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    ming_strut_set_reset(&set);
    make_bottom_dock(a, 64u);
    make_bottom_dock(b, 48u);
    assert_true(ming_strut_set_update(&set, 0x3001u, a, 12u, NULL, 0u));
    assert_true(ming_strut_set_update(&set, 0x3002u, b, 12u, NULL, 0u));

    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.h, 800 - 64);       /* max(64,48)，不是 64+48 */
}

/* B3 契约 §5.1/T-GEO-02：strut 超过屏幕尺寸 → 裁剪，workarea 不得为负/回绕。
 * 构造"上下各占 99999"这种配置：裁剪后两侧之和 >= 屏高 → 退化为整屏。 */
static void test_oversize_strut_is_clamped(void **state)
{
    ming_strut_set_t set;
    uint32_t partial[12];
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    ming_strut_set_reset(&set);
    /* 单边超屏：bottom = 99999 → 裁剪到屏高 800 → 与 top 0 相加仍 >= 800
     * → geometry_workarea 的退化分支生效，返回整屏（绝不留 0 或负数）。 */
    make_bottom_dock(partial, 99999u);
    assert_true(ming_strut_set_update(&set, 0x4001u, partial, 12u, NULL, 0u));

    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_true(area.w >= 1);
    assert_true(area.h >= 1);
    assert_int_equal(area.w, 1280);
    assert_int_equal(area.h, 800);            /* 退化回整屏，不是 0/负数 */

    /* 单边刚好占一半以下：正常扣减（钳制不是"一律退化"）。 */
    make_bottom_dock(partial, 400u);
    assert_true(ming_strut_set_update(&set, 0x4001u, partial, 12u, NULL, 0u));
    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.h, 800 - 400);
}

/* B4 畸形 strut 值 → 整项忽略（契约 §0.2 规则 5：不得部分采用）。
 * 构造 bottom=64 但 bottom_end_x < bottom_start_x（倒挂）的项：
 * 若被"部分采用"，workarea 高度会变成 736 —— 那是错的，必须仍是 800。 */
static void test_malformed_partial_is_ignored(void **state)
{
    ming_strut_set_t set;
    uint32_t bad[12];
    uint32_t short_partial[8];
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    ming_strut_set_reset(&set);
    /* ① 跨度倒挂：start=1000, end=10 */
    make_partial(bad, 0u, 0u, 0u, 64u);
    bad[10] = 1000u;      /* bottom_start_x */
    bad[11] = 10u;        /* bottom_end_x */
    assert_false(ming_strut_set_update(&set, 0x5001u, bad, 12u, NULL, 0u));
    assert_int_equal(ming_strut_set_size(&set), 0u);
    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.h, 800);            /* 整屏：畸形项没被采用 */

    /* ② partial 长度不足 12 且没有旧式 strut → 无效，不占位。 */
    memset(short_partial, 0, sizeof(short_partial));
    short_partial[3] = 64u;                   /* 想表达 bottom=64，但只有 8 项 */
    assert_false(ming_strut_set_update(&set, 0x5002u, short_partial, 8u, NULL, 0u));
    assert_int_equal(ming_strut_set_size(&set), 0u);
    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.h, 800);
}

/* B5 没有 strut → workarea == 屏幕（契约 T-SUP-27 的基线）。 */
static void test_no_strut_equals_screen(void **state)
{
    ming_strut_set_t set;
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    ming_strut_set_reset(&set);
    assert_int_equal(ming_strut_set_size(&set), 0u);
    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.x, SCREEN.x);
    assert_int_equal(area.y, SCREEN.y);
    assert_int_equal(area.w, SCREEN.w);
    assert_int_equal(area.h, SCREEN.h);

    /* 全 0 的属性 = "不占位"（契约 §5.1：隐藏 dock 写 0，不是删属性）。
     * 不能当成一条"扣 0 的 strut"留在集合里 —— 项数会骗人。 */
    {
        uint32_t zeros[12];

        memset(zeros, 0, sizeof(zeros));
        assert_false(ming_strut_set_update(&set, 0x6001u, zeros, 12u, NULL, 0u));
        assert_int_equal(ming_strut_set_size(&set), 0u);
    }
}

/* B6 契约 T-GEO-07：partial 与旧式 strut 冲突时以 partial 为准。
 * 构造 strut=64、partial=32 → workarea 扣 32（不是 64）。 */
static void test_partial_wins_over_basic(void **state)
{
    ming_strut_set_t set;
    uint32_t partial[12];
    uint32_t basic[4];
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    ming_strut_set_reset(&set);
    make_bottom_dock(partial, 32u);
    basic[0] = 0u; basic[1] = 0u; basic[2] = 0u; basic[3] = 64u;
    assert_true(ming_strut_set_update(&set, 0x7001u, partial, 12u, basic, 4u));

    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.h, 800 - 32);       /* partial 权威 */

    /* partial 缺失 → 退回旧式 strut（4 个 CARDINAL）。 */
    assert_true(ming_strut_set_update(&set, 0x7001u, NULL, 0u, basic, 4u));
    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.h, 800 - 64);
}

/* B7 窗口撤掉 strut（写 0 或属性消失）→ 集合项被移除，workarea 恢复整屏。
 * 这是"dock 自动隐藏"的纯逻辑形态（契约 T-TYP-06 / T-SUP-27）。 */
static void test_strut_removed_restores_screen(void **state)
{
    ming_strut_set_t set;
    uint32_t partial[12];
    uint32_t zeros[12];
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    ming_strut_set_reset(&set);
    make_bottom_dock(partial, 64u);
    assert_true(ming_strut_set_update(&set, 0x8001u, partial, 12u, NULL, 0u));
    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.h, 736);

    /* ① 写全 0（契约要求的"隐藏"写法） */
    memset(zeros, 0, sizeof(zeros));
    assert_false(ming_strut_set_update(&set, 0x8001u, zeros, 12u, NULL, 0u));
    assert_int_equal(ming_strut_set_size(&set), 0u);
    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.h, 800);

    /* ② 显式移除（窗口销毁） */
    assert_true(ming_strut_set_update(&set, 0x8001u, partial, 12u, NULL, 0u));
    assert_true(ming_strut_set_remove(&set, 0x8001u));
    assert_int_equal(ming_strut_set_size(&set), 0u);
    assert_false(ming_strut_set_remove(&set, 0x8001u));   /* 幂等 */
}

/* ===========================================================================
 * C. 关键场景：OR 窗口（override-redirect）的 strut 必须能收到
 * =========================================================================== */

/* C1 **这是本文件最重要的一条**。
 *
 * 缺陷的根因不是"解析错了"或"扣减错了"，而是**候选集合选错了**：dock 与
 * 顶栏是 override-redirect 窗口，WM 不 manage 它们，所以它们不在
 * wm->clients 里。若收集逻辑写成"只收集 managed client"，这个场景就收不到
 * 任何 strut —— 而单屏纯几何用例（A/B 组）**全部照样通过**。
 *
 * 断言：一个**只在 root 子窗口列表里**出现的窗口（= 未 manage 的 OR 窗口）
 * 必须进候选清单；一个只在 clients 里的窗口（= 受管退化路径）也必须进。
 * 变异测试的靶点：把 ming_strut_candidate_windows 改成只拷 client_wins →
 * 本用例必须 FAIL。 */
static void test_or_window_strut_is_collected(void **state)
{
    const xcb_window_t root_children[2] = { 0x0A01u, 0x0A02u };  /* OR dock + OR 顶栏 */
    const xcb_window_t client_wins[1] = { 0x0B01u };             /* 受管退化路径的 dock */
    xcb_window_t out[8];
    size_t n;
    ming_strut_set_t set;
    uint32_t dock[12];
    uint32_t panel[12];
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    /* ① 候选清单 = 并集（root 子窗口 + clients），保序。 */
    n = ming_strut_candidate_windows(root_children, 2u, client_wins, 1u, out, 8u);
    assert_int_equal(n, 3u);
    assert_int_equal(out[0], 0x0A01u);
    assert_int_equal(out[1], 0x0A02u);
    assert_int_equal(out[2], 0x0B01u);

    /* ② 这两条 OR 窗口的 strut 真的能算进 workarea。
     *    注意这里**没有任何 managed client 参与** —— 与真实桌面一致
     *    （dock/顶栏都是 OR，wm->clients 里只有普通应用窗口）。 */
    ming_strut_set_reset(&set);
    make_bottom_dock(dock, 64u);
    make_top_panel(panel, 28u);
    assert_true(ming_strut_set_update(&set, 0x0A01u, dock, 12u, NULL, 0u));
    assert_true(ming_strut_set_update(&set, 0x0A02u, panel, 12u, NULL, 0u));

    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.y, 28);
    assert_int_equal(area.h, 800 - 28 - 64);

    /* ③ 去重：同一 XID 同时出现在两边时只算一次（reparent 未生效的那一瞬）。 */
    {
        const xcb_window_t dup_root[1] = { 0x0C01u };
        const xcb_window_t dup_client[1] = { 0x0C01u };

        n = ming_strut_candidate_windows(dup_root, 1u, dup_client, 1u, out, 8u);
        assert_int_equal(n, 1u);
    }

    /* ④ 空集 / NULL / 容量为 0 都不崩，且返回 0。 */
    assert_int_equal(ming_strut_candidate_windows(NULL, 0u, NULL, 0u, out, 8u), 0u);
    assert_int_equal(ming_strut_candidate_windows(root_children, 2u, client_wins, 1u,
                                                  out, 0u), 0u);
}

/* ===========================================================================
 * D. 多显示器：partial 的 start/end 限定该屏；旧式 strut 只贴屏边
 * =========================================================================== */

/* D1 契约 T-GEO-04/T-GEO-05：双屏并排（0..1279 + 1280..2559），dock 只在
 * **右屏**底部 → 右屏 workarea 高度减少，左屏不变。 */
static void test_multimonitor_partial_scoped(void **state)
{
    const ming_rect_t screen = { 0, 0, 2560, 800 };
    const ming_rect_t left = { 0, 0, 1280, 800 };
    const ming_rect_t right = { 1280, 0, 1280, 800 };
    ming_strut_set_t set;
    uint32_t dock[12];
    ming_rect_t larea;
    ming_rect_t rarea;
    (void)state;

    ming_strut_set_reset(&set);
    make_partial(dock, 0u, 0u, 0u, 64u);
    dock[10] = 1280u;     /* bottom_start_x = 右屏左边界 */
    dock[11] = 2559u;     /* bottom_end_x   = 右屏右边界 */
    assert_true(ming_strut_set_update(&set, 0xD001u, dock, 12u, NULL, 0u));

    larea = ming_strut_workarea(&set, &screen, &left);
    rarea = ming_strut_workarea(&set, &screen, &right);

    assert_int_equal(larea.h, 800);           /* 左屏不受影响 */
    assert_int_equal(rarea.h, 800 - 64);      /* 右屏扣 64 */
    assert_int_equal(rarea.y, 0);
}

/* D2 旧式 _NET_WM_STRUT 没有跨度信息 → 只对**贴着对应屏边**的显示器生效。
 * 主屏底部 dock 的 64px 不该去扣一块不挨着底边的副屏（这里是"上下叠放"的
 * 场景，副屏在主屏上方）。 */
static void test_basic_strut_only_on_screen_edge(void **state)
{
    const ming_rect_t screen = { 0, 0, 1280, 1600 };   /* 上下两块 800 高的屏 */
    const ming_rect_t upper = { 0, 0, 1280, 800 };
    const ming_rect_t lower = { 0, 800, 1280, 800 };
    ming_strut_set_t set;
    uint32_t basic[4];
    ming_rect_t uarea;
    ming_rect_t larea;
    (void)state;

    ming_strut_set_reset(&set);
    basic[0] = 0u; basic[1] = 0u; basic[2] = 0u; basic[3] = 64u;   /* bottom=64 */
    assert_true(ming_strut_set_update(&set, 0xD101u, NULL, 0u, basic, 4u));

    uarea = ming_strut_workarea(&set, &screen, &upper);
    larea = ming_strut_workarea(&set, &screen, &lower);

    /* upper 不贴整个 X screen 的底边（它的底边是 y=800，屏底是 y=1599）
     * → 不扣。lower 贴底边 → 扣 64。 */
    assert_int_equal(uarea.h, 800);
    assert_int_equal(larea.h, 800 - 64);
}

/* D3 partial 的跨度为 0（客户端没填）→ 兼容处理成整条边。
 * 真实 dock 都会填满跨度；填 0 的只能是老客户端/实现不全的面板，
 * 把它们当成"不占位"会让整个 dock 消失（代价远大于收益）。 */
static void test_partial_zero_span_means_whole_edge(void **state)
{
    ming_strut_set_t set;
    uint32_t partial[12];
    ming_rect_t mon = single_monitor();
    ming_rect_t area;
    (void)state;

    ming_strut_set_reset(&set);
    make_partial(partial, 0u, 0u, 0u, 64u);   /* 跨度全 0（没填） */
    assert_true(ming_strut_set_update(&set, 0xD201u, partial, 12u, NULL, 0u));

    area = ming_strut_workarea(&set, &SCREEN, &mon);
    assert_int_equal(area.h, 800 - 64);
}

/* ===========================================================================
 * E. 接线不变量（读 wm.c 源码文本）—— 抓"纯逻辑对但根本没接上"
 * =========================================================================== */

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

/* 剥注释：本仓注释风格是"把旧代码原样引在注释里做解释"，直接 strstr 会让
 * 注释掉的历史代码被当成"还在生效" —— 接线断言与变异测试都会变成自欺。 */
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

static void assert_source_lacks(const char *rel, const char *needle)
{
    char *code = read_code_only(rel);
    assert_non_null(code);
    if (strstr(code, needle) != NULL) {
        print_message("[wiring] %s 的生效代码里**不应**再出现: %s\n", rel, needle);
        free(code);
        fail();
    }
    free(code);
}

/* E1 **原缺陷的形态本身**：workarea 绝不能再从 struts=NULL 算出来。
 * 修复前 wm.c 里是 `geometry_workarea(&wm->monitor, NULL, 0u)`。
 * 变异测试靶点：把这行改回去 → 本用例 FAIL。 */
static void test_wiring_no_null_struts(void **state)
{
    (void)state;
    assert_source_lacks("wm.c", "geometry_workarea(&wm->monitor, NULL, 0u)");
    assert_source_lacks("wm.c", "geometry_workarea(&wm.monitor, NULL, 0u)");
    /* 必须走汇总函数（它内部才带 strut 集合）。 */
    assert_source_has("wm.c", "ming_strut_workarea(");
}

/* E2 收集必须扫 root 子树（OR 窗口的来源）**且**扫 clients（受管退化路径）。
 * 变异测试靶点：把 root 那半段删掉（只收集 managed client）→ 本用例 FAIL。 */
static void test_wiring_collects_root_and_clients(void **state)
{
    (void)state;
    /* root 子树的 X 请求（OR dock/顶栏只有这里能看见） */
    assert_source_has("wm.c", "xcb_query_tree(wm->c, wm->root)");
    /* 判定交给纯逻辑（并集 + 去重都在那里） */
    assert_source_has("wm.c", "ming_strut_candidate_windows(");
    /* 两个属性都要读，且 partial 优先 */
    assert_source_has("wm.c", "MING_ATOM_NET_WM_STRUT_PARTIAL");
    assert_source_has("wm.c", "MING_ATOM_NET_WM_STRUT]");
}

/* E3 重算后必须重发 _NET_WORKAREA（契约 §2.8：strut 变化时重算并整体重写）。
 * 变异测试靶点：删掉 workarea_recompute 里的 publish_workarea 调用 → FAIL。 */
static void test_wiring_republishes_workarea(void **state)
{
    char *code = read_code_only("wm.c");
    const char *fn;
    (void)state;

    assert_non_null(code);
    fn = strstr(code, "static void workarea_recompute(ming_wm_t *wm)");
    assert_non_null(fn);
    /* 在该函数体内（下一个 static 函数之前）必须出现 publish_workarea。 */
    {
        const char *next = strstr(fn + 1, "\nstatic ");
        size_t span = (next != NULL) ? (size_t)(next - fn) : strlen(fn);
        char *body = malloc(span + 1u);

        assert_non_null(body);
        memcpy(body, fn, span);
        body[span] = '\0';
        if (strstr(body, "publish_workarea(wm)") == NULL) {
            print_message("[wiring] workarea_recompute 里没有 publish_workarea\n");
            free(body);
            free(code);
            fail();
        }
        free(body);
    }
    free(code);
}

/* E4 已最大化的窗口必须按新 workarea 重新约束（否则"改了 dock 大小窗口不跟着变"）。 */
static void test_wiring_reapplies_maximized(void **state)
{
    char *code = read_code_only("wm.c");
    const char *fn;
    (void)state;

    assert_non_null(code);
    fn = strstr(code, "static void workarea_recompute(ming_wm_t *wm)");
    assert_non_null(fn);
    {
        const char *next = strstr(fn + 1, "\nstatic ");
        size_t span = (next != NULL) ? (size_t)(next - fn) : strlen(fn);
        char *body = malloc(span + 1u);

        assert_non_null(body);
        memcpy(body, fn, span);
        body[span] = '\0';
        if (strstr(body, "apply_maximized(wm, it)") == NULL) {
            print_message("[wiring] workarea_recompute 里没有重新约束最大化窗口\n");
            free(body);
            free(code);
            fail();
        }
        free(body);
    }
    free(code);
}

/* E5 最大化必须用 workarea（而不是显示器完整矩形）—— 否则最大化窗口盖住 dock。
 * 全屏则相反：仍用完整矩形（契约 §8.2 步骤 2 / T-SUP-29）。 */
static void test_wiring_maximize_uses_workarea(void **state)
{
    char *code = read_code_only("wm.c");
    const char *fn;
    (void)state;

    assert_non_null(code);
    /* 锚点必须带 "\n{"：文件里还有一处**前向声明**（同一个签名 + 分号），
     * 只匹配签名会锚到声明上，函数体断言就变成空范围恒真 —— 变异测试失效。 */
    fn = strstr(code,
                "static void apply_maximized(ming_wm_t *wm, ming_client_t *cl)\n{");
    assert_non_null(fn);
    {
        const char *next = strstr(fn + 1, "\nstatic ");
        size_t span = (next != NULL) ? (size_t)(next - fn) : strlen(fn);
        char *body = malloc(span + 1u);

        assert_non_null(body);
        memcpy(body, fn, span);
        body[span] = '\0';
        if (strstr(body, "ming_strut_workarea(") == NULL) {
            print_message("[wiring] apply_maximized 没有扣 strut（会盖住 dock）\n");
            free(body);
            free(code);
            fail();
        }
        free(body);
    }
    free(code);
    /* 全屏仍不扣 strut（契约 §8.2 步骤 2）。 */
    assert_source_has("wm.c", "geometry_fullscreen_rect(client_monitor(wm, cl))");
}

/* E6 重算的触发点必须齐全：PropertyNotify（strut 属性）、Map/Unmap/Destroy
 * （OR 窗口出现/隐藏/退出）、显示器布局变化、启动接管完成。
 * 变异测试靶点：删掉主循环里的 PropertyNotify 分支 → FAIL。 */
static void test_wiring_recompute_triggers(void **state)
{
    (void)state;
    /* ① strut 属性的 PropertyNotify 分支 */
    assert_source_has("wm.c", "MING_ATOM_NET_WM_STRUT_PARTIAL]");
    assert_source_has("wm.c", "pn->atom == wm.atoms.v[MING_ATOM_NET_WM_STRUT_PARTIAL]");
    /* ② 事件分支里的重算调用（Map/Unmap/Destroy 至少各一处 + 主循环） */
    assert_source_has("wm.c", "case XCB_MAP_NOTIFY:");
    assert_source_has("wm.c", "case XCB_UNMAP_NOTIFY:");
    assert_source_has("wm.c", "case XCB_DESTROY_NOTIFY:");
    /* ③ 显示器布局变化路径 */
    assert_source_has("wm.c", "monitors_apply_layout_change");
    /* ④ 启动接管完成后 */
    assert_source_has("wm.c", "workarea_recollect(&wm);");
    /* ⑤ 统一入口存在（struts_recollect + workarea_recompute 组合） */
    assert_source_has("wm.c", "static void workarea_recollect(ming_wm_t *wm)");
    assert_source_has("wm.c", "struts_recollect(wm);");
}

/* E7 minimal 模式（契约 §4.1 D1）不维护 workarea → 触发点必须被 !wm.minimal 挡住。 */
static void test_wiring_minimal_guarded(void **state)
{
    (void)state;
    assert_source_has("wm.c", "if (!wm.minimal) {\n        workarea_recollect(&wm);");
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* A 单 strut */
        cmocka_unit_test(test_single_dock_bottom),
        cmocka_unit_test(test_top_panel_shifts_y),
        cmocka_unit_test(test_left_dock),
        cmocka_unit_test(test_right_dock),
        /* B 多 strut / 取 max / 钳制 / 畸形 / 无 strut */
        cmocka_unit_test(test_top_panel_plus_dock),
        cmocka_unit_test(test_same_side_takes_max),
        cmocka_unit_test(test_oversize_strut_is_clamped),
        cmocka_unit_test(test_malformed_partial_is_ignored),
        cmocka_unit_test(test_no_strut_equals_screen),
        cmocka_unit_test(test_partial_wins_over_basic),
        cmocka_unit_test(test_strut_removed_restores_screen),
        /* C 关键场景：OR 窗口的 strut */
        cmocka_unit_test(test_or_window_strut_is_collected),
        /* D 多显示器 */
        cmocka_unit_test(test_multimonitor_partial_scoped),
        cmocka_unit_test(test_basic_strut_only_on_screen_edge),
        cmocka_unit_test(test_partial_zero_span_means_whole_edge),
        /* E 接线不变量 */
        cmocka_unit_test(test_wiring_no_null_struts),
        cmocka_unit_test(test_wiring_collects_root_and_clients),
        cmocka_unit_test(test_wiring_republishes_workarea),
        cmocka_unit_test(test_wiring_reapplies_maximized),
        cmocka_unit_test(test_wiring_maximize_uses_workarea),
        cmocka_unit_test(test_wiring_recompute_triggers),
        cmocka_unit_test(test_wiring_minimal_guarded),
    };

    return cmocka_run_group_tests(tests, NULL, NULL);
}
