/* 职责：cmocka 单测 —— interact.c 的纯逻辑（拖动坐标 / 点击命中 / 点击意图 /
 *       焦点转移 / 叠放序映射），外加 wm.c 与 titlebar-text.c 的**接线不变量**。
 *       **不依赖 X server**（gpuhome 构建机不可用时唯一的验证手段）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §2.3（STACKING 反映真实叠放序）、
 *       §2.4（_NET_ACTIVE_WINDOW）、§5.3（frame extents）、
 *       ICCCM 4.1.7（WM_TAKE_FOCUS）、ICCCM 4.2.8（WM_DELETE_WINDOW）
 * 状态：DE-MING-2650 P0（窗口不能拖动 / 不能点选切换 / 不能 raise）
 * 负责人：ming-wm
 *
 * 两层断言，缺一不可：
 *   ① 纯逻辑（A–E 组）：坐标数学与状态判定。抽成纯函数就是为了能在没有 X
 *      server 的机器上把这些跑满。
 *   ② 接线不变量（F 组）：读 wm.c / titlebar-text.c 的**源码文本**，断言关键
 *      调用/掩码真的写在文件里。为什么需要这一层：P0 的四个缺陷里有三个是
 *      "纯逻辑都对、但根本没接上"（MOTION_NOTIFY 0 处、STACK_MODE 0 处、
 *      PROPERTY_CHANGE 没加）。只测纯逻辑的话，把 wm.c 里的 raise 调用整段
 *      注释掉，测试**照样全绿** —— 那样的测试对这次的缺陷没有防护力。
 *      这层是**必要但不充分**的：它能抓住"忘了接"，抓不住"接错了"（比如
 *      allow_events 的参数写错），后者必须等真 X（见交付的待补跑清单）。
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

/* 标准夹具：1280×800 屏，一个 400×328 的 SSD frame（client 400×300 + 28 顶栏
 * + 左右下各 1）。frame 原点 (100,200) → client 原点 (101,228)。 */
static const ming_rect_t SCREEN = { 0, 0, 1280, 800 };

static ming_rect_t std_frame(void)
{
    ming_rect_t f = { 100, 200,
                      400 + (int32_t)(MING_FRAME_LEFT + MING_FRAME_RIGHT),
                      300 + (int32_t)(MING_FRAME_TOP + MING_FRAME_BOTTOM) };
    return f;
}

/* 关闭控件热区（frame 内坐标，与 titlebar_close_rect 的算法一致）。 */
static ming_rect_t std_close_rect(int32_t frame_w)
{
    ming_rect_t r;
    r.w = 20;
    r.h = 20;
    r.x = (int32_t)MING_FRAME_LEFT + (frame_w - (int32_t)(MING_FRAME_LEFT + MING_FRAME_RIGHT))
          - 8 - 20;
    r.y = ((int32_t)MING_FRAME_TOP - 20) / 2;
    return r;
}

/* ===========================================================================
 * A. 拖动（缺陷 1-A）—— 起始偏移、新位置、最大化处理、裁剪
 * =========================================================================== */

/* A1 普通窗口允许拖动（基线：禁止逻辑不能把所有窗口都禁掉） */
static void test_drag_allowed_normal(void **state)
{
    (void)state;
    assert_true(ming_drag_allowed(false, false, false));
}

/* A2/A3/A4 最大化或全屏 → 禁止拖动。
 * 选择的是"禁止拖动"而不是"先取消最大化再拖"（理由见 interact.c 顶部）：
 * 最大化是 frame == 显示器矩形 的强不变量，拖一下就破坏它。 */
static void test_drag_allowed_maximized_v(void **state)
{
    (void)state;
    assert_false(ming_drag_allowed(true, false, false));
}

static void test_drag_allowed_maximized_h(void **state)
{
    (void)state;
    assert_false(ming_drag_allowed(false, true, false));
}

static void test_drag_allowed_fullscreen(void **state)
{
    (void)state;
    assert_false(ming_drag_allowed(false, false, true));
}

/* A5 起始偏移 = 指针根坐标 − frame 根坐标。
 * frame 在 (100,200)，指针按在 (150,220) → 偏移 (50,20)。
 * 这个偏移是**固定**的：拖动过程中指针会移动，偏移不变。 */
static void test_drag_begin_offset(void **state)
{
    ming_rect_t f = std_frame();
    int32_t dx = -1, dy = -1;
    (void)state;

    assert_true(ming_drag_begin(&f, 150, 220, &dx, &dy));
    assert_int_equal(dx, 50);
    assert_int_equal(dy, 20);
}

/* A6 拖动后新位置 = 指针当前位置 − 固定偏移（不是增量累加）。
 * 指针从 (150,220) 移到 (300,120) → frame 新原点 (250,100)。 */
static void test_drag_target_new_position(void **state)
{
    ming_rect_t f = std_frame();
    ming_rect_t out;
    (void)state;

    ming_drag_target(f.w, f.h, 50, 20, 300, 120, &SCREEN, &out);
    assert_int_equal(out.x, 250);
    assert_int_equal(out.y, 100);
    /* 尺寸在拖动中不变（拖动只改位置，不改几何） */
    assert_int_equal(out.w, f.w);
    assert_int_equal(out.h, f.h);
}

/* A7 **无漂移**：这是"用绝对位置而不是增量累加"的核心证据。
 * 同一指针位置不管中途经历过多少个中间点，结果必须完全相同。
 * 增量累加的实现在这里会因为"少算一次中间位移"而偏离 —— 而 X 合并
 * MotionNotify 时那种偏离是必然的。 */
static void test_drag_target_no_accumulation_drift(void **state)
{
    ming_rect_t f = std_frame();
    ming_rect_t direct, via_moves;
    (void)state;

    /* 直接跳到 (300,120) */
    ming_drag_target(f.w, f.h, 50, 20, 300, 120, &SCREEN, &direct);
    /* 经过 5 个中间点再回到同一位置（模拟 MotionNotify 被合并/丢弃） */
    ming_drag_target(f.w, f.h, 50, 20, 140, 210, &SCREEN, &via_moves);
    ming_drag_target(f.w, f.h, 50, 20, 900, 700, &SCREEN, &via_moves);
    ming_drag_target(f.w, f.h, 50, 20, 3, 3, &SCREEN, &via_moves);
    ming_drag_target(f.w, f.h, 50, 20, 640, 400, &SCREEN, &via_moves);
    ming_drag_target(f.w, f.h, 50, 20, 300, 120, &SCREEN, &via_moves);

    assert_int_equal(via_moves.x, direct.x);
    assert_int_equal(via_moves.y, direct.y);
    assert_int_equal(via_moves.x, 250);
    assert_int_equal(via_moves.y, 100);
}

/* A8 水平裁剪：至少留 MING_DRAG_MIN_VISIBLE(48) 宽在屏内。
 * 往右拖到指针 5000 → x 不能超过 screen.w - 48。 */
static void test_drag_target_clamp_right(void **state)
{
    ming_rect_t out;
    (void)state;

    ming_drag_target(402, 328, 0, 0, 5000, 300, &SCREEN, &out);
    assert_int_equal(out.x, SCREEN.w - 48);
}

/* At both scales retain three complete controls plus 24px to drag back. */
static void test_drag_target_clamp_left(void **state)
{
    ming_rect_t out;
    (void)state;

    ming_drag_target(402, 328, 0, 0, -5000, 300, &SCREEN, &out);
    assert_int_equal(out.x, SCREEN.x - 402 + 4 + 28 * 3 + 24);
    ming_frame_height = 54;
    ming_drag_target(402, 328, 0, 0, -5000, 300, &SCREEN, &out);
    ming_frame_height = MING_FRAME_TOP;
    assert_int_equal(out.x, SCREEN.x - 402 + 4 + 40 * 3 + 24);
}

/* A10 垂直裁剪：**标题栏必须完整留在屏内**（不可恢复状态的硬闸）。
 * 往上拖到指针 -5000 → y 只能到屏顶；往下拖到 5000 → 标题栏贴屏底。 */
static void test_drag_target_clamp_titlebar_visible(void **state)
{
    ming_rect_t up, down;
    (void)state;

    ming_drag_target(402, 328, 0, 0, 300, -5000, &SCREEN, &up);
    assert_int_equal(up.y, SCREEN.y);          /* 标题栏不会被推出屏顶 */

    ming_drag_target(402, 328, 0, 0, 300, 5000, &SCREEN, &down);
    assert_int_equal(down.y, SCREEN.y + SCREEN.h - (int32_t)MING_FRAME_TOP);
}

/* A11 screen == NULL 时不裁剪（纯计算路径，供上面各条断言原始值）。 */
static void test_drag_target_no_screen_no_clamp(void **state)
{
    ming_rect_t out;
    (void)state;

    ming_drag_target(402, 328, 10, 10, 5000, -5000, NULL, &out);
    assert_int_equal(out.x, 4990);
    assert_int_equal(out.y, -5010);
}

/* A12 非法入参不崩（frame 指针 / 输出指针为 NULL）。 */
static void test_drag_begin_null_guard(void **state)
{
    ming_rect_t f = std_frame();
    int32_t dx, dy;
    (void)state;

    assert_false(ming_drag_begin(NULL, 0, 0, &dx, &dy));
    assert_false(ming_drag_begin(&f, 0, 0, NULL, NULL));
}

/* ===========================================================================
 * B. 点击命中（缺陷 1-B）—— 关闭控件 / 标题栏 / 客户区 / 越界
 * =========================================================================== */

/* B1 关闭控件：它**落在标题栏带内**（y=4..24 < 28），所以必须**先**判它。
 * 顺序反了这条会返回 TITLEBAR → 关闭按钮永远点不到。 */
static void test_hit_close_button(void **state)
{
    ming_rect_t f = std_frame();
    ming_rect_t cr = std_close_rect(f.w);
    (void)state;

    assert_true(cr.y < (int32_t)MING_FRAME_TOP);      /* 前提：确实在标题栏带内 */
    assert_int_equal(ming_hit_test(f.w, f.h, &cr, cr.x + 5, cr.y + 5), MING_HIT_CLOSE);
}

/* B2 标题栏左侧空白 = 可拖动区。 */
static void test_hit_titlebar(void **state)
{
    ming_rect_t f = std_frame();
    ming_rect_t cr = std_close_rect(f.w);
    (void)state;

    assert_int_equal(ming_hit_test(f.w, f.h, &cr, 40, 10), MING_HIT_TITLEBAR);
}

/* B3 客户区（y >= MING_FRAME_TOP）。 */
static void test_hit_client_area(void **state)
{
    ming_rect_t f = std_frame();
    ming_rect_t cr = std_close_rect(f.w);
    (void)state;

    assert_int_equal(ming_hit_test(f.w, f.h, &cr, 100, (int32_t)MING_FRAME_TOP),
                     MING_HIT_CLIENT);
    assert_int_equal(ming_hit_test(f.w, f.h, &cr, 100, f.h - 1), MING_HIT_CLIENT);
}

/* B4 frame 外（含负坐标与正好等于宽高的边界）。 */
static void test_hit_outside(void **state)
{
    ming_rect_t f = std_frame();
    ming_rect_t cr = std_close_rect(f.w);
    (void)state;

    assert_int_equal(ming_hit_test(f.w, f.h, &cr, -1, 10), MING_HIT_NONE);
    assert_int_equal(ming_hit_test(f.w, f.h, &cr, 10, -1), MING_HIT_NONE);
    assert_int_equal(ming_hit_test(f.w, f.h, &cr, f.w, 10), MING_HIT_NONE);
    assert_int_equal(ming_hit_test(f.w, f.h, &cr, 10, f.h), MING_HIT_NONE);
    /* 退化尺寸（未完成布局的 frame）一律 NONE，不崩 */
    assert_int_equal(ming_hit_test(0, 0, &cr, 0, 0), MING_HIT_NONE);
}

/* B5 close_rect 为 NULL（防御）：标题栏带仍判标题栏。 */
static void test_hit_close_rect_null(void **state)
{
    ming_rect_t f = std_frame();
    (void)state;

    assert_int_equal(ming_hit_test(f.w, f.h, NULL, 40, 10), MING_HIT_TITLEBAR);
}

/* B6 客户区事件（event == client 窗口）：SSD 窗口要换算成 frame 内坐标再判，
 * 因此客户区的 (0,0) 落在 frame 的 (LEFT, TOP) —— 是客户区，不是标题栏。
 * 这条防的是"客户区第一行被误判成标题栏 → 点击被吞"。 */
static void test_hit_client_event_ssd(void **state)
{
    ming_rect_t f = std_frame();
    ming_rect_t cr = std_close_rect(f.w);
    (void)state;

    /* 客户窗口内 (0,0) → frame 内 (1,28) → 客户区 */
    assert_int_equal(ming_hit_test_client_event(true, &cr, f.w, f.h, 0, 0),
                     MING_HIT_CLIENT);
    /* 客户窗口内很深处仍是客户区 */
    assert_int_equal(ming_hit_test_client_event(true, &cr, f.w, f.h, 200, 200),
                     MING_HIT_CLIENT);
}

/* B7 CSD 窗口（没有 frame）→ **一律**客户区。
 * 这是必须的：CSD 应用自己画标题栏，若照搬 SSD 的 28px 偏移逻辑，应用自绘的
 * 顶部 28px 会被判成我们的标题栏 → 不转发 → 那片区域变成点不动的死区。 */
static void test_hit_client_event_csd(void **state)
{
    ming_rect_t f = std_frame();
    ming_rect_t cr = std_close_rect(f.w);
    (void)state;

    assert_int_equal(ming_hit_test_client_event(false, &cr, f.w, f.h, 0, 0),
                     MING_HIT_CLIENT);
    assert_int_equal(ming_hit_test_client_event(false, &cr, f.w, f.h, 5, 5),
                     MING_HIT_CLIENT);
    assert_int_equal(ming_hit_test_client_event(false, &cr, f.w, f.h, 100, 10),
                     MING_HIT_CLIENT);
}

/* ===========================================================================
 * C. 点击意图（缺陷 1-B/C）—— raise / 聚焦 / 拖动 / 转发 / 关闭
 * =========================================================================== */

/* C1 标题栏（未最大化）：raise + 聚焦 + 开始拖动，不转发、不关窗。 */
static void test_plan_titlebar_drags(void **state)
{
    ming_press_plan_t p;
    (void)state;

    ming_press_plan(MING_HIT_TITLEBAR, true, &p);
    assert_true(p.raise);
    assert_true(p.focus);
    assert_true(p.begin_drag);
    assert_false(p.forward);
    assert_false(p.close_click);
}

/* C2 标题栏但窗口已最大化：**仍然 raise + 聚焦**，只是不拖动。
 * 这条防止"禁止拖动"被实现成"最大化窗口点不动" —— 那会退化成新的可用性缺陷。 */
static void test_plan_titlebar_maximized_no_drag(void **state)
{
    ming_press_plan_t p;
    (void)state;

    ming_press_plan(MING_HIT_TITLEBAR, false, &p);
    assert_true(p.raise);
    assert_true(p.focus);
    assert_false(p.begin_drag);
}

/* C3 客户区：raise + 聚焦 + **forward**（allow_events REPLAY_POINTER）。
 * forward 是"应用能收到这次点击"的唯一保证 —— 少了它应用表现为点不动。 */
static void test_plan_client_forwards(void **state)
{
    ming_press_plan_t p;
    (void)state;

    ming_press_plan(MING_HIT_CLIENT, true, &p);
    assert_true(p.raise);
    assert_true(p.focus);
    assert_true(p.forward);
    assert_false(p.begin_drag);        /* 客户区不拖动（那是应用的选区操作） */
    assert_false(p.close_click);
}

/* C4 关闭控件：关窗 + raise/聚焦，**不拖动**（按住关闭键拖不是用户预期，
 * 且松手就关窗）。 */
static void test_plan_close_button(void **state)
{
    ming_press_plan_t p;
    (void)state;

    ming_press_plan(MING_HIT_CLOSE, true, &p);
    assert_true(p.close_click);
    assert_true(p.raise);
    assert_true(p.focus);
    assert_false(p.begin_drag);
    assert_false(p.forward);
}

/* C5 什么都没命中：什么都不做（绝不能顺手 raise 一个不属于任何客户端的窗口）。 */
static void test_plan_none(void **state)
{
    ming_press_plan_t p;
    (void)state;

    p.raise = true;            /* 先污染，确认函数真的清零 */
    p.focus = true;
    p.begin_drag = true;
    p.forward = true;
    p.close_click = true;
    ming_press_plan(MING_HIT_NONE, true, &p);
    assert_false(p.raise);
    assert_false(p.focus);
    assert_false(p.begin_drag);
    assert_false(p.forward);
    assert_false(p.close_click);
}

/* ===========================================================================
 * D. 焦点转移（缺陷 1-C）—— active 更新 + WM_TAKE_FOCUS
 * =========================================================================== */

/* D1 焦点真的变了 → changed=true（触发重画所有标题栏）+ 强设 input focus。 */
static void test_focus_changes_active(void **state)
{
    ming_focus_transition_t ft;
    (void)state;

    ming_focus_transition(0x1000001u, 0x1000002u, false, &ft);
    assert_int_equal(ft.active, 0x1000002u);
    assert_true(ft.changed);
    assert_int_equal(ft.mode, MING_FOCUS_SET_INPUT);
}

/* D2 点的是当前焦点窗口 → active 不变、changed=false（不白重画一遍标题栏）。 */
static void test_focus_same_window_not_changed(void **state)
{
    ming_focus_transition_t ft;
    (void)state;

    ming_focus_transition(0x1000002u, 0x1000002u, false, &ft);
    assert_int_equal(ft.active, 0x1000002u);
    assert_false(ft.changed);
}

/* D3 ICCCM 4.1.7：声明了 WM_TAKE_FOCUS → 发 ClientMessage；直接焦点另查 InputHint。
 * GTK/Qt 依赖这条把键盘焦点交给内部真正要收键盘的子控件。 */
static void test_focus_take_focus_protocol(void **state)
{
    ming_focus_transition_t ft;
    (void)state;

    ming_focus_transition(XCB_WINDOW_NONE, 0x2000001u, true, &ft);
    assert_int_equal(ft.active, 0x2000001u);
    assert_true(ft.changed);
    assert_int_equal(ft.mode, MING_FOCUS_SEND_TAKE_FOCUS);
}

/* D4 从"无焦点"到有焦点算变化（首个窗口 manage 时必须重画所有标题栏）。 */
static void test_focus_from_none(void **state)
{
    ming_focus_transition_t ft;
    (void)state;

    ming_focus_transition(XCB_WINDOW_NONE, 0x3000001u, false, &ft);
    assert_true(ft.changed);
    /* clicked 为 NONE（焦点退回 PointerRoot）不算"变了" */
    ming_focus_transition(0x3000001u, XCB_WINDOW_NONE, false, &ft);
    assert_false(ft.changed);
}

/* ===========================================================================
 * E. 叠放序（缺陷 4）—— query_tree children → _NET_CLIENT_LIST_STACKING
 * =========================================================================== */

/* E1 SSD 客户端：children 里是 frame XID，要映射回 client XID，且保持
 * query_tree 的 bottom→top 顺序（**不是** manage 顺序）。 */
static void test_stack_order_ssd(void **state)
{
    /* manage 顺序：A, B, C；真实叠放序（底→顶）：C, A, B */
    const ming_stack_client_t clients[3] = {
        { 0x1000u, 0x2000u },   /* A: client 0x1000, frame 0x2000 */
        { 0x1001u, 0x2001u },   /* B */
        { 0x1002u, 0x2002u },   /* C */
    };
    const uint32_t children[3] = { 0x2002u, 0x2000u, 0x2001u };  /* C, A, B */
    uint32_t out[3] = { 0u, 0u, 0u };
    size_t n;
    (void)state;

    n = ming_stack_order(children, 3u, clients, 3u, out, 3u);
    assert_int_equal(n, 3u);
    assert_int_equal(out[0], 0x1002u);      /* 底 = C */
    assert_int_equal(out[1], 0x1000u);      /* 中 = A */
    assert_int_equal(out[2], 0x1001u);      /* 顶 = B */
}

/* E2 CSD 客户端（frame == NONE）：children 里就是 client 自身 XID。 */
static void test_stack_order_csd(void **state)
{
    const ming_stack_client_t clients[2] = {
        { 0x1000u, XCB_WINDOW_NONE },
        { 0x1001u, XCB_WINDOW_NONE },
    };
    const uint32_t children[2] = { 0x1001u, 0x1000u };
    uint32_t out[2] = { 0u, 0u };
    size_t n;
    (void)state;

    n = ming_stack_order(children, 2u, clients, 2u, out, 2u);
    assert_int_equal(n, 2u);
    assert_int_equal(out[0], 0x1001u);
    assert_int_equal(out[1], 0x1000u);
}

/* E3 树里没有的客户端（尚未 reparent / 已 unmap）→ 追加到末尾。
 * 契约 §2.3 要求 set(STACKING) == set(CLIENT_LIST)：漏掉一个窗口会让面板
 * 把它整条丢掉，比顺序错更糟。 */
static void test_stack_order_missing_appended(void **state)
{
    const ming_stack_client_t clients[3] = {
        { 0x1000u, 0x2000u },
        { 0x1001u, 0x2001u },
        { 0x1002u, 0x2002u },   /* 不在树里 */
    };
    const uint32_t children[2] = { 0x2001u, 0x2000u };
    uint32_t out[3] = { 0u, 0u, 0u };
    size_t n;
    (void)state;

    n = ming_stack_order(children, 2u, clients, 3u, out, 3u);
    assert_int_equal(n, 3u);
    assert_int_equal(out[0], 0x1001u);
    assert_int_equal(out[1], 0x1000u);
    assert_int_equal(out[2], 0x1002u);      /* 补在末尾 */
}

/* E4 树里混入非客户端窗口（桌面/OR 窗口）→ 忽略，不写进列表。 */
static void test_stack_order_ignores_foreign(void **state)
{
    const ming_stack_client_t clients[1] = { { 0x1000u, 0x2000u } };
    const uint32_t children[3] = { 0x9999u, 0x2000u, 0x8888u };
    uint32_t out[1] = { 0u };
    size_t n;
    (void)state;

    n = ming_stack_order(children, 3u, clients, 1u, out, 1u);
    assert_int_equal(n, 1u);
    assert_int_equal(out[0], 0x1000u);
}

/* E5 容量不足 → 只返回需要数、**不写** out（与 ewmh_supported_atoms 的约定
 * 一致，调用方据此判断要不要截断而不是写半截列表）。 */
static void test_stack_order_cap_too_small(void **state)
{
    const ming_stack_client_t clients[2] = {
        { 0x1000u, 0x2000u },
        { 0x1001u, 0x2001u },
    };
    const uint32_t children[2] = { 0x2000u, 0x2001u };
    uint32_t out[1] = { 0xDEADu };
    size_t n;
    (void)state;

    n = ming_stack_order(children, 2u, clients, 2u, out, 1u);
    assert_int_equal(n, 2u);
    assert_int_equal(out[0], 0xDEADu);       /* 未被写 */
    /* 空客户端列表 → 0 条（不崩） */
    assert_int_equal(ming_stack_order(children, 2u, NULL, 0u, out, 1u), 0u);
}

/* ===========================================================================
 * F. 接线不变量（读源码文本）—— 抓"纯逻辑对但根本没接上"
 * =========================================================================== */

/* 把整个文件读进内存；失败返回 NULL（测试会 assert 失败，不会静默跳过）。 */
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

/* 断言源码里出现 needle —— **注释掉的代码不算**。
 *
 * 为什么必须剥注释：本仓的注释风格是"把旧代码原样引在注释里做解释"（例如
 * titlebar-text.c 里就引了修掉的那行 `if (gids[i] == 0u)`）。如果直接对原文
 * strstr，注释里的历史代码会被当成"还在生效"，接线断言就变成自欺。
 * 更关键的是**变异测试**：把 raise 那几行注释掉必须让用例失败 —— 不剥注释
 * 的话注释掉的调用照样命中，变异测试永远抓不到东西。
 *
 * 剥除规则（够用的最小实现，不做词法分析的完整状态机）：
 *   - 块注释（斜杠星号开头、星号斜杠结尾）整体替换成空格，保留换行，
 *     因此不影响行号；
 *   - 行注释（双斜杠到行尾）替换成空格；
 *   - 字符串/字符字面量**不特殊处理**：本仓源码里没有含注释起始标记的
 *     字面量，过度工程反而引入新的误判。若将来出现，测试会在自己身上报错
 *     （这是可接受的失败方向：宁可测试响，不可测试哑）。 */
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
                    out[o++] = '\n';        /* 保留行结构 */
                }
                i++;
            }
            if (src[i] != '\0') {
                i += 2u;                    /* 跳过注释的结尾标记 */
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

/* 读源码 + 剥注释，返回**生效代码**文本（调用方 free）。 */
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
    assert_non_null(code);                   /* 读不到源码 = 测试自身坏了 */
    if (strstr(code, needle) == NULL) {
        /* 失败信息带上 needle，便于一眼看出是哪条接线断了 */
        print_message("[wiring] 未在 %s 的生效代码里找到: %s\n", rel, needle);
        free(code);
        fail();
    }
    free(code);
}

/* 在 [hay, hay+len) 范围内找 needle（不用 memmem：那是 GNU/BSD 扩展，
 * -std=c11 -Wpedantic 下不保证有声明。手写十行更稳）。 */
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

/* 断言 needle 出现在 anchor **之后**的 window 字节内。
 *
 * 为什么需要：`raise_window(wm, cl)` 在 wm.c 里出现两次（点击路径
 * handle_pointer_press 与 _NET_ACTIVE_WINDOW 外部激活路径）。只搜全文的话，
 * 把**点击路径**那处注释掉，用例照样通过 —— 变异测试直接失效（实测踩到）。
 * 用"锚点 + 邻近窗口"把断言钉在具体函数里，变异才抓得住。 */
static void assert_source_has_after(const char *rel, const char *anchor,
                                    const char *needle, size_t window)
{
    char *code = read_code_only(rel);
    const char *a;
    const char *hit;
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
    hit = find_in_range(a, remain, needle);
    if (hit == NULL) {
        print_message("[wiring] 锚点 %s 之后 %zu 字节内未找到: %s\n",
                      anchor, window, needle);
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

/* F1 拖动状态机的三个事件都订阅了（缺陷 1-A 的根因就是掩码里没有它们）。 */
static void test_wiring_frame_event_mask(void **state)
{
    (void)state;
    assert_source_has("wm.c", "XCB_EVENT_MASK_BUTTON_1_MOTION");
    assert_source_has("wm.c", "XCB_EVENT_MASK_BUTTON_RELEASE");
    assert_source_has("wm.c", "XCB_EVENT_MASK_BUTTON_PRESS");
}

/* F2 主循环里真的有 MOTION_NOTIFY 分支（修复前 grep 计数为 0）。 */
static void test_wiring_motion_notify_branch(void **state)
{
    (void)state;
    assert_source_has("wm.c", "case XCB_MOTION_NOTIFY:");
    assert_source_has("wm.c", "case XCB_BUTTON_RELEASE:");
    assert_source_has("wm.c", "drag_motion(&wm, cl, mo->root_x, mo->root_y)");
}

/* F3 点击 raise 真的接上了（**变异测试的靶点**：把 handle_pointer_press 里
 * 的 raise_window 调用注释掉，这条必须失败）。
 *
 * 必须用锚点定位：raise_window(wm, cl) 在 wm.c 里出现两次（点击路径 +
 * _NET_ACTIVE_WINDOW 外部激活路径），只搜全文的话注释掉点击那处也会通过
 * —— 实测第一版变异测试就是这么漏掉的。 */
static void test_wiring_click_raise(void **state)
{
    (void)state;
    assert_source_has("wm.c", "XCB_CONFIG_WINDOW_STACK_MODE");
    assert_source_has("wm.c", "XCB_STACK_MODE_ABOVE");
    /* 锚点 = 点击决策那一行（全文唯一），之后 1200 字节内必须出现 raise 调用 */
    assert_source_has_after("wm.c", "ming_press_plan(hit, can_drag, &plan);",
                            "raise_window(wm, cl);", 1200u);
    /* 同一窗口内也必须出现焦点转移（点击 = raise + 聚焦，缺一不可） */
    assert_source_has_after("wm.c", "ming_press_plan(hit, can_drag, &plan);",
                            "focus_window(wm, cl);", 1200u);
}

/* F4 客户区点击转交给客户端（allow_events + REPLAY_POINTER）。
 * 少了这条，客户区的点击会被 WM 吞掉 —— 应用点不动。 */
static void test_wiring_allow_events_replay(void **state)
{
    (void)state;
    assert_source_has("wm.c", "xcb_allow_events(wm.c, XCB_ALLOW_REPLAY_POINTER");
}

/* F4b 客户区点击能到 WM，靠的是**被动 grab**（不是掩码 —— 客户端自己
 * select 了 ButtonPress，掩码这条路轮不到 WM）。断言：
 *   ① xcb_grab_button 真的调用；
 *   ② 对 cl->win 装（不是 frame）；
 *   ③ 两条 decorate 分支都装了（SSD 与 CSD —— CSD 没有 frame，只能靠 grab）。 */
static void test_wiring_client_button_grab(void **state)
{
    char *code;
    (void)state;

    assert_source_has("wm.c", "xcb_grab_button(wm->c,");
    assert_source_has("wm.c", "static void grab_client_buttons(");
    code = read_code_only("wm.c");
    assert_non_null(code);
    {
        const char *p = code;
        int count = 0;

        while ((p = strstr(p, "grab_client_buttons(wm, cl);")) != NULL) {
            count++;
            p++;
        }
        print_message("[wiring] grab_client_buttons 调用点: %d 处（期望 >= 2）\n", count);
        assert_true(count >= 2);
    }
    free(code);
}

/* F4c 拖动期间必须独占指针（主动 grab_pointer），并且**每条退出路径**都
 * ungrab。漏 ungrab 是死机级 bug：grab 会一直挂到连接结束，整个桌面点不动。
 * 三条退出路径：BUTTON_RELEASE / unmanage（窗口中途被销毁）/ 正常拖动结束。 */
static void test_wiring_drag_pointer_grab(void **state)
{
    char *code;
    (void)state;

    assert_source_has("wm.c", "xcb_grab_pointer(");
    assert_source_has("wm.c", "xcb_ungrab_pointer(");
    code = read_code_only("wm.c");
    assert_non_null(code);
    {
        const char *p = code;
        int grabs = 0;
        int ungrabs = 0;

        while ((p = strstr(p, "xcb_grab_pointer(")) != NULL) { grabs++; p++; }
        p = code;
        while ((p = strstr(p, "xcb_ungrab_pointer(")) != NULL) { ungrabs++; p++; }
        print_message("[wiring] grab_pointer=%d 处, ungrab_pointer=%d 处\n",
                      grabs, ungrabs);
        /* ungrab 至少两处：BUTTON_RELEASE + unmanage 兜底 */
        assert_true(grabs >= 1);
        assert_true(ungrabs >= 2);
    }
    free(code);
}

/* F5 焦点：input focus + WM_TAKE_FOCUS 两条路径都在，且都在 focus_window 里
 * 按 ming_focus_transition 的结论分派协议，再按 InputHint 决定是否协助。 */
static void test_wiring_focus_paths(void **state)
{
    (void)state;
    assert_source_has("wm.c", "MING_ATOM_WM_TAKE_FOCUS");
    assert_source_has_after("wm.c", "ming_focus_transition(wm->active",
                            "xcb_set_input_focus", 1500u);
    assert_source_has_after("wm.c", "ming_focus_transition(wm->active",
                            "MING_ATOM_WM_TAKE_FOCUS", 1500u);
    assert_source_has_after("wm.c", "tf.data.data32[1] = wm->click_time;",
                            "ming_click_focus_unowned(wm->c, wm->root)", 550u);
    assert_source_has_after("wm.c", "ming_click_focus_unowned(wm->c, wm->root)",
                            "client_accepts_direct_focus(wm, cl)", 100u);
}

/* F6 缺陷 2：**客户端窗口**订阅 PROPERTY_CHANGE（否则改标题永不刷新）。
 *
 * 断言必须钉在"给 cl->win 设掩码"这件事上，不能只搜
 * XCB_EVENT_MASK_PROPERTY_CHANGE —— 修复前 root 窗口的掩码里**本来就有**
 * 这个常量（wm_run 的 change_window_attributes），只搜常量的话这条用例在
 * HEAD 上也通过，等于零防护。所以要搜"设掩码的调用 + 目标是 cl->win"这个
 * 组合形态。 */
static void test_wiring_property_change_mask(void **state)
{
    char *code;
    (void)state;

    assert_source_has("wm.c", "case XCB_PROPERTY_NOTIFY:");
    code = read_code_only("wm.c");
    assert_non_null(code);
    /* 两处都要有：SSD 分支（reparent 之后）与 CSD 分支（不加框的窗口）。
     * 数一数"给 cl->win 设 EVENT_MASK"出现几次，必须 >= 2。 */
    {
        const char *p = code;
        int count = 0;

        while ((p = strstr(p, "xcb_change_window_attributes(wm->c, cl->win")) != NULL) {
            count++;
            p++;
        }
        print_message("[wiring] 给 cl->win 设掩码的调用点: %d 处（期望 >= 2）\n", count);
        assert_true(count >= 2);
    }
    free(code);
}

/* F7 缺陷 3：gids[] 初始化 + 组装段只遍历 nvalid（不再依赖 UB 哨兵）。
 * 两条都要：正断言（新写法在）+ 反断言（旧 UB 哨兵不在**生效代码**里）。
 * 反断言依赖 strip_comments —— 源码注释里**特意引了**那行旧代码做解释，
 * 不剥注释的话这条反断言会误报，接线断言也会失去变异测试的意义。 */
static void test_wiring_gids_initialized(void **state)
{
    (void)state;
    assert_source_has("titlebar-text.c",
                      "uint32_t gids[MING_TEXT_MAX_CODEPOINTS + 1u] = { 0u };");
    assert_source_has("titlebar-text.c",
                      "int16_t advs[MING_TEXT_MAX_CODEPOINTS + 1u] = { 0 };");
    assert_source_has("titlebar-text.c", "gids[nvalid] = gid;");
    assert_source_has("titlebar-text.c", "for (i = 0u; i < nvalid; i++)");
    assert_source_lacks("titlebar-text.c", "if (gids[i] == 0u)");
}

/* F8 缺陷 4：publish_client_list 用 query_tree 的真实叠放序。 */
static void test_wiring_stacking_uses_query_tree(void **state)
{
    (void)state;
    assert_source_has("wm.c", "xcb_query_tree(wm->c, wm->root)");
    assert_source_has("wm.c", "ming_stack_order(tree_children");
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* A 拖动 */
        cmocka_unit_test(test_drag_allowed_normal),
        cmocka_unit_test(test_drag_allowed_maximized_v),
        cmocka_unit_test(test_drag_allowed_maximized_h),
        cmocka_unit_test(test_drag_allowed_fullscreen),
        cmocka_unit_test(test_drag_begin_offset),
        cmocka_unit_test(test_drag_target_new_position),
        cmocka_unit_test(test_drag_target_no_accumulation_drift),
        cmocka_unit_test(test_drag_target_clamp_right),
        cmocka_unit_test(test_drag_target_clamp_left),
        cmocka_unit_test(test_drag_target_clamp_titlebar_visible),
        cmocka_unit_test(test_drag_target_no_screen_no_clamp),
        cmocka_unit_test(test_drag_begin_null_guard),
        /* B 命中 */
        cmocka_unit_test(test_hit_close_button),
        cmocka_unit_test(test_hit_titlebar),
        cmocka_unit_test(test_hit_client_area),
        cmocka_unit_test(test_hit_outside),
        cmocka_unit_test(test_hit_close_rect_null),
        cmocka_unit_test(test_hit_client_event_ssd),
        cmocka_unit_test(test_hit_client_event_csd),
        /* C 点击意图 */
        cmocka_unit_test(test_plan_titlebar_drags),
        cmocka_unit_test(test_plan_titlebar_maximized_no_drag),
        cmocka_unit_test(test_plan_client_forwards),
        cmocka_unit_test(test_plan_close_button),
        cmocka_unit_test(test_plan_none),
        /* D 焦点 */
        cmocka_unit_test(test_focus_changes_active),
        cmocka_unit_test(test_focus_same_window_not_changed),
        cmocka_unit_test(test_focus_take_focus_protocol),
        cmocka_unit_test(test_focus_from_none),
        /* E 叠放序 */
        cmocka_unit_test(test_stack_order_ssd),
        cmocka_unit_test(test_stack_order_csd),
        cmocka_unit_test(test_stack_order_missing_appended),
        cmocka_unit_test(test_stack_order_ignores_foreign),
        cmocka_unit_test(test_stack_order_cap_too_small),
        /* F 接线不变量 */
        cmocka_unit_test(test_wiring_frame_event_mask),
        cmocka_unit_test(test_wiring_motion_notify_branch),
        cmocka_unit_test(test_wiring_click_raise),
        cmocka_unit_test(test_wiring_allow_events_replay),
        cmocka_unit_test(test_wiring_client_button_grab),
        cmocka_unit_test(test_wiring_drag_pointer_grab),
        cmocka_unit_test(test_wiring_focus_paths),
        cmocka_unit_test(test_wiring_property_change_mask),
        cmocka_unit_test(test_wiring_gids_initialized),
        cmocka_unit_test(test_wiring_stacking_uses_query_tree),
    };

    return cmocka_run_group_tests(tests, NULL, NULL);
}
