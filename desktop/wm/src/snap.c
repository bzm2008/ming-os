/* 职责：窗口吸附/平铺的**纯逻辑** —— 指针位置 → 吸附区域判定、
 *       吸附区域 → 目标几何。全部不碰 xcb 连接（只用整数坐标），
 *       可在无 X server 的机器上单测。
 * 契约：docs/design/ming-desktop-config-schema.md §? 快捷键表
 *         `window.snap_left  <Super>Left  吸附左半屏  是`
 *         `window.snap_right <Super>Right 吸附右半屏  是`
 *       docs/design/ming-desktop-ewmh-matrix.md §2.8（_NET_WORKAREA）、
 *         §2.6（_NET_WM_STATE_MAXIMIZED_VERT/HORZ）
 * 状态：M7 —— 契约标为「是」级的功能，实现前全仓 0 处吸附代码
 * 负责人：ming-wm
 *
 * ── 为什么把这个抽成纯逻辑模块 ────────────────────────────────────────
 * 与 interact.c / strut.c / showing-desktop.c 同一套理由：
 *
 * 1. **吸附的核心是两段数学**：「指针落在哪条边上」与「目标矩形是多少」。
 *    这两段可以在任何机器上用 cmocka 全量覆盖，不需要 X server。
 *    真正必须真 X 的只有「按键真的送到了」「窗口真的被 configure 了」这两层。
 *
 * 2. 缺陷形态我们已经见过太多次（strut 收集、ShowDesktop 状态机、B19 迁移）：
 *    **纯逻辑对了但没接上**。所以 test-snap.c 里除了 A/B 组的行为用例，
 *    还有 C 组「接线不变量」——直接读 wm.c 源码文本，断言
 *    ming_snap_geometry() 与 apply_snap() 真的被调用。没有这一组，
 *    把 wm.c 里那一行注释掉，A/B 组照样全绿。
 *
 * ── 三个关键设计决定（都有理由，不是随手定的）───────────────────────
 *
 * ① **workarea，不是屏幕**。
 *    吸附必须扣掉顶栏（32px）与 dock 的 strut，否则「左半屏」会把窗口塞到
 *    顶栏底下 —— 和 apply_maximized() 用 ming_strut_workarea() 是同一条理由。
 *    屏幕矩形由调用方传入（wm.c 用 wm_screen_rect + ming_strut_workarea）。
 *
 * ② **角落优先于单边**。
 *    左上角 8×8 的区域同时满足「贴左边」与「贴顶边」。若先判单边，
 *    角落永远命中不了 —— 用户想在左上角吸附成四分之一屏时会得到「左半屏」。
 *    所以判定顺序是：四角 → 四边 → NONE。
 *
 * ③ **奇数的对半分，两边加起来必须恰好等于全长**。
 *    workarea.w = 1281 时，若两边都取 1281/2 = 640，合起来 1280，
 *    **中间会留下 1px 缝**。左边取 floor，右边取「全长 - 左边」，
 *    保证 left.w + right.w == workarea.w 恒成立。
 *    纵向同理。这在 1366×768、1920×1080 上都不出现，但 1281/1001 这类
 *    缩放后的 workarea 很常见（HiDPI 分数缩放）。
 */
#include "ming-wm.h"

/* 触发边距的默认值（像素）。
 *
 * 为什么是 8：契约没规定。取 8 的理由是「比拖动抖动大、比误触小」——
 * 指针到屏幕边缘 8px 内是用户**明确想**吸附的动作，而 2px 会被手抖误触。
 * 调用方可以覆盖（wm.c 从 settings 读，将来接 window.snap_edge）。 */
#define MING_SNAP_DEFAULT_EDGE 8

/* 四分之一屏的退化下限：workarea 太小的时候不再切四分之一，
 * 否则会算出比标题栏还窄的窗口（用户抓不到、也看不见内容）。
 * 320×240 是个低于任何真实显示器的值，只用来兜住畸形 workarea。 */
#define MING_SNAP_MIN_QUARTER 320

static int32_t snap_max(int32_t a, int32_t b)
{
    return a > b ? a : b;
}

/* 判定某一维是否「贴边」。
 *
 * 语义：指针到 workarea 该边的距离 < edge_px 即视为贴边。
 * 用 < 而不是 <= 的理由：edge_px=8 时，"恰好 8px"属于「还没到边」，
 * 与「0px 就是边」的直觉一致（距离 0 才是真的贴着）。
 *
 * workarea 退化（w/h <= 0）时一律返回 false —— 没有边的矩形谈不上贴边，
 * 否则会把 (0,0,0,0) 判成「四角全中」。 */
static bool snap_near_left(int32_t px, ming_rect_t wa, int32_t edge_px)
{
    if (wa.w <= 0 || px < wa.x) {
        return false;
    }
    return (px - wa.x) < edge_px;
}

static bool snap_near_right(int32_t px, ming_rect_t wa, int32_t edge_px)
{
    int32_t right;

    if (wa.w <= 0) {
        return false;
    }
    right = wa.x + wa.w;    /* 右边界是**开区间**：x == right 已在矩形外 */
    if (px >= right) {
        return false;
    }
    return (right - px) <= edge_px;
}

static bool snap_near_top(int32_t py, ming_rect_t wa, int32_t edge_px)
{
    if (wa.h <= 0 || py < wa.y) {
        return false;
    }
    return (py - wa.y) < edge_px;
}

static bool snap_near_bottom(int32_t py, ming_rect_t wa, int32_t edge_px)
{
    int32_t bottom;

    if (wa.h <= 0) {
        return false;
    }
    bottom = wa.y + wa.h;
    if (py >= bottom) {
        return false;
    }
    return (bottom - py) <= edge_px;
}

/* 指针位置 → 吸附区域。
 *
 * 判定顺序（见文件头决定 ②）：
 *   四角 → 上下左右四边 → NONE
 *
 * edge_px <= 0 时退化成「只有正好压在边界上才算」：
 * 此时 near_left 变成 (px - wa.x) < 0 → 恒 false；near_right 变成
 * (right - px) <= 0 → 只有 px == right-1 才 true。这个退化行为是**故意的**：
 * settings 里把 snap_edge 设成 0 表示"不要边缘吸附"，只保留快捷键。 */
ming_snap_zone_t ming_snap_zone_at(int32_t px, int32_t py, ming_rect_t workarea,
                                   int32_t edge_px)
{
    bool left, right, top, bottom;

    if (edge_px < 0) {
        edge_px = 0;
    }
    if (workarea.w <= 0 || workarea.h <= 0) {
        return MING_SNAP_NONE;
    }

    left = snap_near_left(px, workarea, edge_px);
    right = snap_near_right(px, workarea, edge_px);
    top = snap_near_top(py, workarea, edge_px);
    bottom = snap_near_bottom(py, workarea, edge_px);

    /* 角落优先 —— 含"同一个角既是左也是右"的退化情况（workarea 极窄），
     * 此时按 left<right 的书写顺序取第一个命中的，不返回两个。 */
    if (top && left)    { return MING_SNAP_TOP_LEFT; }
    if (top && right)   { return MING_SNAP_TOP_RIGHT; }
    if (bottom && left) { return MING_SNAP_BOTTOM_LEFT; }
    if (bottom && right){ return MING_SNAP_BOTTOM_RIGHT; }

    if (left)   { return MING_SNAP_LEFT; }
    if (right)  { return MING_SNAP_RIGHT; }
    if (top)    { return MING_SNAP_TOP; }
    if (bottom) { return MING_SNAP_BOTTOM; }

    return MING_SNAP_NONE;
}

/* 在 workarea 内切一块 {fx, fy, fw, fh}（都是"占全长的分数"，用 0/1/4 表示）。
 *
 * 端点用**派生**而不是独立计算：
 *   x0 = wa.x + wa.w * num / den
 *   x1 = wa.x + wa.w * next_num / den
 *   w  = x1 - x0
 * 这样 w 永远等于"两端之差"，奇数尺寸下左右两块的宽度之和自动等于全长
 * （见文件头决定 ③）。如果改成各自算 floor(w/2)，就会漏 1px。 */
static ming_rect_t snap_cell(ming_rect_t wa, int x_num, int x_den,
                             int y_num, int y_den)
{
    ming_rect_t r;

    r.x = wa.x + (int32_t)((int64_t)wa.w * x_num / x_den);
    r.y = wa.y + (int32_t)((int64_t)wa.h * y_num / y_den);
    r.w = (int32_t)((int64_t)wa.w * (x_num + 1) / x_den) - (r.x - wa.x);
    r.h = (int32_t)((int64_t)wa.h * (y_num + 1) / y_den) - (r.y - wa.y);
    return r;
}

/* 吸附区域 → 目标几何（frame 矩形，含装饰）。
 *
 * base_w / base_h 的用途：只有 MING_SNAP_BOTTOM（= 还原）需要它 ——
 * 其余区域的尺寸完全由 workarea 决定，与窗口原尺寸无关。
 * 传 0 或负数会被钳到 1（调用方本来也该钳，这里兜一层防负宽高进 xcb）。
 *
 * MING_SNAP_NONE 返回**居中还原**：这不是"什么都不做"，而是"从吸附状态
 * 退出时的落点"。调用方若只是想知道"该不该吸附"，应该先判 zone != NONE。 */
ming_rect_t ming_snap_geometry(ming_snap_zone_t zone, ming_rect_t workarea,
                               int32_t base_w, int32_t base_h)
{
    ming_rect_t r;

    if (base_w < 1) {
        base_w = 1;
    }
    if (base_h < 1) {
        base_h = 1;
    }

    /* workarea 退化：返回原尺寸的居中矩形（不去算 /0 或负宽），
     * 让调用方还能把窗口放回一个合理位置，而不是得到 (0,0,-1,-1)。 */
    if (workarea.w <= 0 || workarea.h <= 0) {
        r.x = workarea.x;
        r.y = workarea.y;
        r.w = base_w;
        r.h = base_h;
        return r;
    }

    switch (zone) {
    case MING_SNAP_LEFT:
        return snap_cell(workarea, 0, 2, 0, 1);
    case MING_SNAP_RIGHT:
        return snap_cell(workarea, 1, 2, 0, 1);
    case MING_SNAP_TOP:
        /* 契约 `<Super>Up` 常见语义是最大化 → 整个 workarea。
         * 不切一半：上半屏在 1080p 上是 540px，对小白来说"变大了但没铺满"
         * 比"铺满"更难理解。 */
        return snap_cell(workarea, 0, 1, 0, 1);
    case MING_SNAP_BOTTOM:
        /* 拖动下沿 = 还原。见文件头：base_* 就是为这一项存在的。 */
        r.w = base_w;
        r.h = base_h;
        r.x = workarea.x + (workarea.w - r.w) / 2;
        r.y = workarea.y + (workarea.h - r.h) / 2;
        return r;
    case MING_SNAP_TOP_LEFT:
        return snap_cell(workarea, 0, 2, 0, 2);
    case MING_SNAP_TOP_RIGHT:
        return snap_cell(workarea, 1, 2, 0, 2);
    case MING_SNAP_BOTTOM_LEFT:
        return snap_cell(workarea, 0, 2, 1, 2);
    case MING_SNAP_BOTTOM_RIGHT:
        return snap_cell(workarea, 1, 2, 1, 2);
    case MING_SNAP_NONE:
    default:
        r.w = base_w;
        r.h = base_h;
        r.x = workarea.x + (workarea.w - r.w) / 2;
        r.y = workarea.y + (workarea.h - r.h) / 2;
        return r;
    }
}

/* MING_SNAP_BOTTOM（还原）是否该被当成「退出吸附」而不是「吸附到下半屏」。
 *
 * 单独抽出来是因为它是个**语义**判断，不是几何计算：调用方（wm.c）需要
 * 在松开拖动时决定"是吸附还是还原"，而那个决定不该埋在一串 if 里。
 *
 * 为什么 BOTTOM 是还原：契约只规定了 Left/Right。仿 Windows/GNOME 的惯例，
 * 「把窗口往下拖到屏底」= 取消最大化/吸附。这样小白有**一条不需要记快捷键
 * 的退路** —— 而"没有退路"正是"对小白不友好"的典型症状。 */
bool ming_snap_is_restore(ming_snap_zone_t zone)
{
    return zone == MING_SNAP_BOTTOM;
}

/* 该区域是否需要发 _NET_WM_STATE_MAXIMIZED_VERT / HORZ。
 *
 * 契约 §2.6：吸附到半屏的窗口必须让应用知道自己**在水平方向被最大化**，
 * 否则应用按"普通窗口"排版（GTK 的 CSD 阴影、LibreOffice 的滚动条宽度、
 * 浏览器的响应式布局都会错）。
 *
 * 规则：
 *   左/右半屏 → 只有 HORZ（水平铺满一半 + 垂直铺满全部：两个方向都算"填满"？）
 *
 * 这里选**半屏只发 HORZ**，理由是 90% 的应用把 MAXIMIZED_VERT 当作
 * "标题栏要变"的信号；左半屏的窗口标题栏仍是普通标题栏，发 VERT 会让
 * GNOME 系应用画成最大化样式（与实际不符）。
 * 而 MING_SNAP_TOP（= 最大化）两个都发。
 *
 * out_v / out_h 都允许为 NULL（调用方只关心其中一个）。 */
void ming_snap_wm_state(ming_snap_zone_t zone, bool *out_v, bool *out_h)
{
    bool v = false;
    bool h = false;

    switch (zone) {
    case MING_SNAP_LEFT:
    case MING_SNAP_RIGHT:
        h = true;
        break;
    case MING_SNAP_TOP:
        v = true;
        h = true;
        break;
    case MING_SNAP_TOP_LEFT:
    case MING_SNAP_TOP_RIGHT:
    case MING_SNAP_BOTTOM_LEFT:
    case MING_SNAP_BOTTOM_RIGHT:
        /* 四分之一屏：只有水平方向"贴满一半"，垂直方向既不是满也不是半 ——
         * 按 EWMH 的语义两个都**不**发，应用按普通窗口排版才是对的。 */
        break;
    case MING_SNAP_BOTTOM:
    case MING_SNAP_NONE:
    default:
        break;
    }
    if (out_v != NULL) {
        *out_v = v;
    }
    if (out_h != NULL) {
        *out_h = h;
    }
}

/* 从吸附状态拖走时，位移超过多少像素才认为「用户想取消吸附」。
 *
 * 为什么需要：吸附后再点住标题栏拖动，第一次 MotionNotify 只移动 1-2px
 * （手抖/触控板抖动）。若立刻解除吸附，用户会觉得"一碰就散"。
 * 24px 是个经验值：小于它的位移几乎一定是抖动，大于它的几乎一定是拖动。 */
#define MING_SNAP_BREAK_AWAY 24

bool ming_snap_should_break(ming_snap_zone_t current, int32_t moved_x,
                            int32_t moved_y)
{
    int32_t ax = moved_x < 0 ? -moved_x : moved_x;
    int32_t ay = moved_y < 0 ? -moved_y : moved_y;

    if (current == MING_SNAP_NONE) {
        return false;       /* 本来就没吸附，无所谓"解除" */
    }
    return snap_max(ax, ay) >= MING_SNAP_BREAK_AWAY;
}

/* 把 workarea 的边距钳进一个合理区间（供调用方从 settings 读 snap_edge 时用）。
 * 上限 64：再大就不是"贴边"而是"屏幕中间一大片"，会让正常拖动频繁误吸附。 */
int32_t ming_snap_clamp_edge(int32_t edge_px)
{
    if (edge_px < 0) {
        return 0;
    }
    if (edge_px > 64) {
        return 64;
    }
    return edge_px;
}

/* 四分之一屏是否还有意义（workarea 小于阈值时退化，见 MING_SNAP_MIN_QUARTER）。 */
bool ming_snap_quarter_viable(ming_rect_t workarea)
{
    int32_t half_w = workarea.w / 2;
    int32_t half_h = workarea.h / 2;

    return half_w >= MING_SNAP_MIN_QUARTER && half_h >= MING_SNAP_MIN_QUARTER;
}

/* 默认触发边距（供 wm.c 在没有 settings 时使用）。 */
int32_t ming_snap_default_edge(void)
{
    return MING_SNAP_DEFAULT_EDGE;
}
