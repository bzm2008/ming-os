/* 职责：cmocka 单测 —— monitor.c 的**纯逻辑**部分（窗口→显示器归属）与
 *       geometry_fullscreen_rect（按屏全屏矩形）。**不依赖 X server**。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §8.2/§8.3/§9（多显示器几何、
 *       窗口归属、全屏只覆盖所在显示器）
 * 状态：DE-MING-2650 P1-7 补测（多显示器无法在 Xvfb 行为验证的缺口）
 * 负责人：ming-wm
 *
 * 为什么要这份单测（而不是 Xvfb 集成测试）：
 *   Xvfb 的 RandR **不支持 1.5 的 monitor 对象**——`xrandr --setmonitor` 静默
 *   无效，`--listmonitors` 永远只列出 1 个显示器。因此"右屏全屏只覆盖右屏"
 *   这件事在容器里无法行为验证；`ming_monitor_for_rect` /
 *   `geometry_fullscreen_rect` 的纯逻辑单测是唯一能覆盖它的手段。
 *
 * 被测源文件直接 #include 进来（而非链接 ming-wm 目标），原因：
 *   ming_monitor_for_rect 所在的 monitor.c 与 ming_monitors_query 在同一 TU，
 *   后者引用 xcb-randr 符号；把 monitor.c 整文件编进测试目标即可（单测仍然
 *   不连 X server，只是符号解析）。geometry_fullscreen_rect 在 geometry.c，
 *   已经是纯逻辑、无 X 依赖，同样直接编入。
 */
#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <string.h>

#include <cmocka.h>

#include "../src/monitor.c"   /* ming_monitor_for_rect / ming_rect_center_in / overlap_area */
#include "../src/geometry.c"  /* geometry_fullscreen_rect */

/* 标准双屏夹具：左屏 1280x800+0+0（主），右屏 1280x800+1280+0。
 * 合并屏幕 2560x800 —— 测试里反复用到这两个数，故给名字。 */
static const ming_rect_t MON_L = { 0, 0, 1280, 800 };
static const ming_rect_t MON_R = { 1280, 0, 1280, 800 };

static void dual_setup(ming_rect_t out[2])
{
    out[0] = MON_L;
    out[1] = MON_R;
}

/* ===========================================================================
 * A. ming_monitor_for_rect —— 归属判定
 * =========================================================================== */

/* A1 窗口完全在左屏内 → 0 */
static void test_mon_for_rect_left_only(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win = { 100, 100, 400, 300 };
    (void)state;

    dual_setup(mons);
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 0);
}

/* A2 窗口完全在右屏内 → 1（这是"右屏窗口不会被算到主屏"的最小证据） */
static void test_mon_for_rect_right_only(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win = { 1400, 100, 400, 300 };
    (void)state;

    dual_setup(mons);
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 1);
}

/* A3 横跨两屏但中心在左（x=1100,w=300 → 中心 1250 < 1280）→ 0
 * 注意：左边缘 1100 也在左屏内，所以这条对"中心优先"与"左上角优先"无区分力；
 * 真正的区分力在 A4/A9（见反向验证）。 */
static void test_mon_for_rect_straddle_center_left(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win = { 1100, 100, 300, 300 }; /* 覆盖 1100..1400，中心 1250 */
    (void)state;

    dual_setup(mons);
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 0);
}

/* A4 横跨两屏但中心在右（x=1200,w=300 → 中心 1350 > 1280）→ 1
 * 关键用例：窗口左上角仍在左屏（1200 < 1280），只有"中心点优先"才会返回 1。 */
static void test_mon_for_rect_straddle_center_right(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win = { 1200, 100, 300, 300 }; /* 覆盖 1200..1500，中心 1350 */
    (void)state;

    dual_setup(mons);
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 1);
}

/* A5 完全在屏外（x=-5000）→ 兜底 0（主屏），保证窗口能被找回 */
static void test_mon_for_rect_offscreen(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win = { -5000, -5000, 400, 300 };
    (void)state;

    dual_setup(mons);
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 0);

    /* 右侧屏外也一样兜底到 0，而不是"最右边那块" */
    win.x = 9000;
    win.y = 100;
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 0);
}

/* A6 count == 0 → 0（且不得读 monitors） */
static void test_mon_for_rect_zero_count(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win = { 100, 100, 400, 300 };
    (void)state;

    dual_setup(mons);
    assert_int_equal(ming_monitor_for_rect(&win, mons, 0u), 0);
    /* monitors 传 NULL 且 count==0 也不得崩（先判 count 还是先判 NULL 都安全） */
    assert_int_equal(ming_monitor_for_rect(&win, NULL, 0u), 0);
}

/* A7 rect == NULL 或 monitors == NULL → 0（不崩） */
static void test_mon_for_rect_null_args(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win = { 1400, 100, 400, 300 }; /* 非 0 的期望值，防止"总是 0"混过 */
    (void)state;

    dual_setup(mons);
    assert_int_equal(ming_monitor_for_rect(NULL, mons, 2u), 0);
    assert_int_equal(ming_monitor_for_rect(&win, NULL, 2u), 0);
    assert_int_equal(ming_monitor_for_rect(NULL, NULL, 2u), 0);
}

/* A8 三块屏时中间那块（monitors[1]）能被正确选中 */
static void test_mon_for_rect_middle_of_three(void **state)
{
    ming_rect_t mons[3];
    ming_rect_t win = { 1500, 200, 500, 400 }; /* 中心 1750，落在 1280..2560 */
    (void)state;

    mons[0] = MON_L;
    mons[1] = MON_R;
    mons[2] = (ming_rect_t){ 2560, 0, 1280, 800 };
    assert_int_equal(ming_monitor_for_rect(&win, mons, 3u), 1);

    /* 最右那块（下标 2）同样要能选中，证明不是"永远返回 0 或 1" */
    win.x = 2700;
    assert_int_equal(ming_monitor_for_rect(&win, mons, 3u), 2);

    /* 也验证一下换顺序后仍然按几何判断（monitors[1] 换成最右屏） */
    mons[1] = (ming_rect_t){ 2560, 0, 1280, 800 };
    mons[2] = MON_R;
    win.x = 2700;
    assert_int_equal(ming_monitor_for_rect(&win, mons, 3u), 1);
}

/* A9 中心点正好落在两屏交界（x=1280）→ **确定**返回 1
 * 契约 ming_rect_center_in 是"含左/上，不含右/下"，所以 x=1280 属于右屏
 * （它的左边界），不属于左屏（它的右边界是开区间）。这里把实际行为钉死，
 * 不让测试依赖"实现恰好先遍历到谁"这种未定义行为。 */
static void test_mon_for_rect_center_on_boundary(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win = { 1180, 100, 200, 300 }; /* 覆盖 1180..1380，中心正好 1280 */
    ming_rect_t pt;
    (void)state;

    dual_setup(mons);

    /* 先固定边界语义本身：左屏右边界开、右屏左边界闭 */
    pt = win;
    assert_false(ming_rect_center_in(&pt, &MON_L));
    assert_true(ming_rect_center_in(&pt, &MON_R));

    /* 于是归属确定是 1（右屏），不是 0 */
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 1);

    /* 垂直方向同样的边界语义：上下叠放两屏，中心 y 正好 800 → 归下面那块 */
    mons[0] = (ming_rect_t){ 0, 0, 1280, 800 };
    mons[1] = (ming_rect_t){ 0, 800, 1280, 800 };
    win.x = 100;
    win.y = 650;   /* 覆盖 650..950，中心 y = 800 */
    win.w = 400;
    win.h = 300;
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 1);
}

/* A10 两块屏重叠时 → 取重叠面积最大的那块
 * 构造：A=1000x800+0+0，B=1000x800+800+0（800..1000 重叠 200px）。
 * 窗口故意放低到中心点落在两块屏之外（y 中心 800 ≥ 屏高），
 * 从而**只能**走"重叠面积"分支；两块的面积不等，结论才唯一。 */
static void test_mon_for_rect_overlap_picks_max_area(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win = { 700, 700, 600, 200 }; /* 700..1300 × 700..900 */
    ming_rect_t probe;
    (void)state;

    mons[0] = (ming_rect_t){ 0, 0, 1000, 800 };
    mons[1] = (ming_rect_t){ 800, 0, 1000, 800 };

    /* 前提自检：中心点不在任何一块屏内 → 走的确实是面积分支 */
    probe = win;
    assert_false(ming_rect_center_in(&probe, &mons[0]));
    assert_false(ming_rect_center_in(&probe, &mons[1]));

    /* 重叠 A: 700..1000 → 300×100；重叠 B: 800..1300 → 500×100 → 选 B */
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 1);

    /* 镜像位置：窗口偏左时该选 A（防止"永远返回 1"混过） */
    win.x = 0; /* 0..600 × 700..900：重叠 A=600×100，重叠 B=0 */
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 0);
}

/* A13 等面积重叠 → 取下标小的（确定性，避免热插拔后归属漂移） */
static void test_mon_for_rect_tie_prefers_lowest_index(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win = { 500, 700, 1000, 200 }; /* 500..1500 × 700..900 */
    ming_rect_t probe;
    (void)state;

    mons[0] = (ming_rect_t){ 0, 0, 1000, 800 };
    mons[1] = (ming_rect_t){ 1000, 0, 1000, 800 };

    probe = win;
    assert_false(ming_rect_center_in(&probe, &mons[0]));
    assert_false(ming_rect_center_in(&probe, &mons[1]));

    /* 各重叠 500×100，面积完全相等 → 必须选下标 0 */
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 0);

    /* 交换数组顺序后，仍然选"下标 0"（即现在的右屏）——证明平局规则是
     * 下标序而不是"左边那块"，同一布局下结果不随枚举顺序漂移 */
    mons[0] = (ming_rect_t){ 1000, 0, 1000, 800 };
    mons[1] = (ming_rect_t){ 0, 0, 1000, 800 };
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 0);
}

/* A14 负坐标（左屏在 x=-1280）→ 正确处理 */
static void test_mon_for_rect_negative_coords(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win;
    (void)state;

    mons[0] = (ming_rect_t){ -1280, 0, 1280, 800 }; /* 主屏在左侧负坐标区 */
    mons[1] = (ming_rect_t){ 0, 0, 1280, 800 };

    win = (ming_rect_t){ -1200, 100, 400, 300 }; /* 中心 -1000 → 0 */
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 0);

    win = (ming_rect_t){ 100, 100, 400, 300 };   /* 中心 300 → 1 */
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 1);

    /* 负坐标 + 屏外兜底：完全在 -1280 左侧 → 0 */
    win = (ming_rect_t){ -9000, 100, 400, 300 };
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 0);

    /* 负 y 同样要成立（显示器在屏幕上方） */
    mons[0] = (ming_rect_t){ 0, -800, 1280, 800 };
    mons[1] = (ming_rect_t){ 0, 0, 1280, 800 };
    win = (ming_rect_t){ 100, -700, 400, 300 }; /* 中心 y = -550 → 0 */
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 0);
}

/* 附加：窗口比两块屏加起来还大、中心落在两块屏之间的缝里（多屏带间隙布局） */
static void test_mon_for_rect_gap_between_monitors(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win;
    ming_rect_t probe;
    (void)state;

    /* 两屏之间留 200px 空隙（x=1280..1480 无显示器） */
    mons[0] = (ming_rect_t){ 0, 0, 1280, 800 };
    mons[1] = (ming_rect_t){ 1480, 0, 1280, 800 };

    /* 中心正好落在缝里（x=1380）→ 走面积分支，左屏重叠 1480-1000=480 … 实际
     * 取重叠更大者；这里窗口 1000..1760，重叠左屏 280×300，重叠右屏 280×300
     * 相等 → 下标小的 0。 */
    win = (ming_rect_t){ 1000, 250, 760, 300 };
    probe = win;
    assert_false(ming_rect_center_in(&probe, &mons[0]));
    assert_false(ming_rect_center_in(&probe, &mons[1]));
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 0);

    /* 中心在右屏内（x=1380 不行，改成 1600）→ 1 */
    win = (ming_rect_t){ 1400, 250, 400, 300 }; /* 中心 1600 → 右屏 */
    assert_int_equal(ming_monitor_for_rect(&win, mons, 2u), 1);
}

/* 附加：ming_rect_center_in 自身语义（NULL / 退化 area / 含左不含右） */
static void test_rect_center_in_semantics(void **state)
{
    ming_rect_t area = { 0, 0, 1280, 800 };
    ming_rect_t r;
    (void)state;

    assert_false(ming_rect_center_in(NULL, &area));
    r = (ming_rect_t){ 0, 0, 10, 10 };
    assert_false(ming_rect_center_in(&r, NULL));

    /* 宽/高为 0 或负的 area 视为"不存在"，不得把中心判进去 */
    r = (ming_rect_t){ 0, 0, 10, 10 };
    assert_false(ming_rect_center_in(&r, &(ming_rect_t){ 0, 0, 0, 800 }));
    assert_false(ming_rect_center_in(&r, &(ming_rect_t){ 0, 0, 1280, -1 }));

    /* 含左/上 */
    r = (ming_rect_t){ 0, 0, 1, 1 };            /* 中心 (0,0) → 在 area 内 */
    assert_true(ming_rect_center_in(&r, &area));
    /* 不含右/下：中心正好在右边界 1280 */
    r = (ming_rect_t){ 1279, 0, 2, 2 };         /* 中心 x = 1280 */
    assert_false(ming_rect_center_in(&r, &area));
    /* 1px 窗口不会因为 w/2 取整被判错 */
    r = (ming_rect_t){ 1279, 799, 1, 1 };       /* 中心 (1279, 799) → 在 */
    assert_true(ming_rect_center_in(&r, &area));
}

/* ===========================================================================
 * B. geometry_fullscreen_rect —— 全屏矩形 = 所在显示器矩形
 * =========================================================================== */

/* B11 传入右屏矩形 → 返回的矩形等于右屏（x=1280,w=1280），**不是**合并屏幕 */
static void test_fullscreen_rect_right_monitor(void **state)
{
    ming_rect_t fs;
    (void)state;

    fs = geometry_fullscreen_rect(&MON_R);
    assert_int_equal(fs.x, 1280);
    assert_int_equal(fs.y, 0);
    assert_int_equal(fs.w, 1280);
    assert_int_equal(fs.h, 800);

    /* 反面证据：绝不能是合并屏幕（这是"右屏全屏覆盖整块桌面"那个 bug 的形状） */
    assert_int_not_equal(fs.w, 2560);
    assert_int_not_equal(fs.x, 0);

    /* 负坐标显示器同样原样返回（不归一化到 0,0） */
    fs = geometry_fullscreen_rect(&(ming_rect_t){ -1280, -100, 1280, 800 });
    assert_int_equal(fs.x, -1280);
    assert_int_equal(fs.y, -100);
    assert_int_equal(fs.w, 1280);
    assert_int_equal(fs.h, 800);
}

/* B12 传入任意矩形的宽高 → 返回的 w/h 与输入一致（不伸缩、不扣 strut） */
static void test_fullscreen_rect_preserves_size(void **state)
{
    ming_rect_t in[4] = {
        { 37, 42, 333, 777 },
        { 1280, 0, 1, 1 },
        { 0, 0, 3840, 2160 },
        { -500, 900, 800, 600 },
    };
    size_t i;
    (void)state;

    for (i = 0u; i < sizeof(in) / sizeof(in[0]); i++) {
        ming_rect_t fs = geometry_fullscreen_rect(&in[i]);
        assert_int_equal(fs.x, in[i].x);
        assert_int_equal(fs.y, in[i].y);
        assert_int_equal(fs.w, in[i].w);
        assert_int_equal(fs.h, in[i].h);
    }
}

/* 附加：monitor == NULL → 退化 1x1（契约实现的兜底，不得返回 0x0 让窗口消失） */
static void test_fullscreen_rect_null(void **state)
{
    ming_rect_t fs;
    (void)state;

    fs = geometry_fullscreen_rect(NULL);
    assert_int_equal(fs.w, 1);
    assert_int_equal(fs.h, 1);
    assert_int_equal(fs.x, 0);
    assert_int_equal(fs.y, 0);
}

/* 附加：与 ming_monitor_for_rect 串起来跑一遍"右屏窗口全屏"的完整纯逻辑链
 * （契约 §8.3：全屏只覆盖窗口所在显示器）——这就是 Xvfb 里验不了的那件事。 */
static void test_fullscreen_rect_follows_ownership(void **state)
{
    ming_rect_t mons[2];
    ming_rect_t win = { 1500, 200, 500, 400 }; /* 完全在右屏 */
    ming_rect_t fs;
    int idx;
    (void)state;

    dual_setup(mons);
    idx = ming_monitor_for_rect(&win, mons, 2u);
    assert_int_equal(idx, 1);

    fs = geometry_fullscreen_rect(&mons[idx]);
    assert_int_equal(fs.x, 1280);
    assert_int_equal(fs.w, 1280);
    assert_int_equal(fs.h, 800);
    /* 全屏矩形必须完整覆盖右屏且不越界到左屏 */
    assert_true(fs.x >= MON_R.x);
    assert_true(fs.x + fs.w == MON_R.x + MON_R.w);
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* A. ming_monitor_for_rect 归属判定 */
        cmocka_unit_test(test_mon_for_rect_left_only),
        cmocka_unit_test(test_mon_for_rect_right_only),
        cmocka_unit_test(test_mon_for_rect_straddle_center_left),
        cmocka_unit_test(test_mon_for_rect_straddle_center_right),
        cmocka_unit_test(test_mon_for_rect_offscreen),
        cmocka_unit_test(test_mon_for_rect_zero_count),
        cmocka_unit_test(test_mon_for_rect_null_args),
        cmocka_unit_test(test_mon_for_rect_middle_of_three),
        cmocka_unit_test(test_mon_for_rect_center_on_boundary),
        cmocka_unit_test(test_mon_for_rect_overlap_picks_max_area),
        cmocka_unit_test(test_mon_for_rect_tie_prefers_lowest_index),
        cmocka_unit_test(test_mon_for_rect_negative_coords),
        cmocka_unit_test(test_mon_for_rect_gap_between_monitors),
        cmocka_unit_test(test_rect_center_in_semantics),
        /* B. geometry_fullscreen_rect */
        cmocka_unit_test(test_fullscreen_rect_right_monitor),
        cmocka_unit_test(test_fullscreen_rect_preserves_size),
        cmocka_unit_test(test_fullscreen_rect_null),
        cmocka_unit_test(test_fullscreen_rect_follows_ownership),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
