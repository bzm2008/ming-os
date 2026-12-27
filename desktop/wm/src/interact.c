/* 职责：窗口交互的**纯逻辑** —— 拖动几何、点击命中判定、点击意图决策、
 *       焦点转移决策、_NET_CLIENT_LIST_STACKING 的叠放序映射。
 *       全部不碰 xcb 连接（只用 XID 整数），可在无 X server 的机器上单测。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §2.3（_NET_CLIENT_LIST_STACKING
 *       必须反映真实 X 叠放序）、§2.4（_NET_ACTIVE_WINDOW）、§5.3（frame extents）、
 *       ICCCM 4.1.7（WM_TAKE_FOCUS）、ICCCM 4.2.8（WM_DELETE_WINDOW）
 * 状态：DE-MING-2650 P0 修复（窗口不能拖动 / 不能点选切换 / 不能 raise）
 * 负责人：ming-wm
 *
 * 为什么把这些抽出来：gpuhome 构建机不可用时**没有 X server**，拖动、raise、
 * 焦点这三件事一条都无法行为验证。把它们抽成纯函数后，至少"指针位置 → 新窗口
 * 位置"、"点在哪 → 该做什么"、"query_tree 的 children → STACKING 序"这几条
 * 数学/状态判定可以在 Mac 上用 cmocka 全量覆盖；只有"X 事件真的送到了"这一层
 * 必须等真 X（见交付说明的待补跑清单）。
 */
#include <string.h>

#include "ming-wm.h"
#include "jade.h"

int ming_frame_height = MING_FRAME_TOP;

/* Left edge needs the controls plus a real drag handle. On the right
 * edge only the left side of the titlebar is visible, so 48px suffices. */
#define MING_DRAG_MIN_VISIBLE 48

/* --------------------------------------------------------------- 拖动可行性 */

/* 最大化 / 全屏的窗口**拒绝拖动**（而不是"先取消最大化再拖"）。
 *
 * 选择理由：本 WM 的最大化是"frame 恰好等于显示器矩形"的强状态（见
 * apply_maximized 的注释：client 必须同时内缩原点与尺寸），拖动会立刻
 * 破坏这个不变量；若在这里顺手取消最大化，用户会看到窗口尺寸突然跳变
 * 再跟着指针走 —— 两个动作叠加的手感比"拖不动"更糟，且需要额外回滚
 * maximized_saved_geom。因此拖动在最大化/全屏期间是**硬性禁止**的：
 * 标题栏按下仍然 raise + 聚焦（不失去这些能力），只是不进入拖动状态。
 * 用户想移动就先双击/菜单取消最大化，行为可预期。 */
bool ming_drag_allowed(bool maximized_v, bool maximized_h, bool fullscreen)
{
    return !(maximized_v || maximized_h || fullscreen);
}

/* 拖动起点偏移 = 指针根坐标 - frame 根坐标。
 * 之后每一步都用**指针绝对位置减这个固定偏移**求新位置，绝不做增量累加：
 * X 会合并/丢弃 MotionNotify（尤其慢速拖动 + 主循环 20ms 轮询时），
 * 增量累加会把丢掉的位移永久丢失，窗口越拖越"落后于指针"。 */
bool ming_drag_begin(const ming_rect_t *frame, int32_t pointer_root_x,
                     int32_t pointer_root_y, int32_t *out_dx, int32_t *out_dy)
{
    if (frame == NULL || out_dx == NULL || out_dy == NULL) {
        return false;
    }
    *out_dx = pointer_root_x - frame->x;
    *out_dy = pointer_root_y - frame->y;
    return true;
}

static int32_t clamp_range(int32_t v, int32_t lo, int32_t hi)
{
    if (hi < lo) {
        return lo;          /* 屏幕比最小可见量还小：退化成贴左/上边 */
    }
    if (v < lo) {
        return lo;
    }
    if (v > hi) {
        return hi;
    }
    return v;
}

/* 由指针绝对位置求新的 frame 矩形。
 *
 * 水平：允许窗口部分出屏，但至少 MING_DRAG_MIN_VISIBLE 宽留在屏内
 *       （两侧都算，防止把窗口拖到屏幕左右外侧无法抓回）。
 * 垂直：**标题栏必须完整留在屏内**（y 不小于屏顶、不小于"屏底 - 标题栏高"），
 *       否则用户可以把标题栏拖到屏幕上方之外，窗口就再也点不到了 ——
 *       这是"不可恢复状态"，比几何不精确严重得多。
 * screen == NULL 时不裁剪（纯计算，供单测断言未裁剪的原始值）。 */
void ming_drag_target(int32_t frame_w, int32_t frame_h, int32_t dx, int32_t dy,
                      int32_t pointer_root_x, int32_t pointer_root_y,
                      const ming_rect_t *screen, ming_rect_t *out)
{
    int32_t x, y;

    if (out == NULL) {
        return;
    }
    if (frame_w < 1) {
        frame_w = 1;
    }
    if (frame_h < 1) {
        frame_h = 1;
    }
    /* 只用指针当前绝对位置与固定偏移，与历史位置无关（无漂移）。 */
    x = pointer_root_x - dx;
    y = pointer_root_y - dy;

    if (screen != NULL) {
        int slot = ming_frame_height < JADE_MAX_SIZE ? ming_frame_height : JADE_MAX_SIZE;
        int visible = 4 + 3 * slot + 24;
        if (visible > frame_w) { visible = frame_w; }
        x = clamp_range(x, screen->x - frame_w + visible,
                        screen->x + screen->w - MING_DRAG_MIN_VISIBLE);
        y = clamp_range(y, screen->y,
                        screen->y + screen->h - (int32_t)ming_frame_height);
    }
    out->x = x;
    out->y = y;
    out->w = frame_w;
    out->h = frame_h;
}

/* ------------------------------------------------------------- 点击命中判定 */

/* x/y 是 **frame 内坐标**（xcb ButtonPress 的 event_x/event_y 就是这个），
 * close_rect 同样是 frame 内坐标（titlebar_close_rect 的产出）。
 *
 * 顺序硬约束：**先判关闭控件，再判标题栏**。关闭控件完全落在标题栏带内
 * （y = (28-20)/2 = 4，高 20 < 28），顺序反了它就永远点不到。 */
ming_hit_t ming_hit_test(int32_t frame_w, int32_t frame_h,
                         const ming_rect_t *close_rect, int32_t x, int32_t y)
{
    if (frame_w < 1 || frame_h < 1) {
        return MING_HIT_NONE;
    }
    if (x < 0 || x >= frame_w || y < 0 || y >= frame_h) {
        return MING_HIT_NONE;
    }
    if (close_rect != NULL
        && x >= close_rect->x && x < close_rect->x + close_rect->w
        && y >= close_rect->y && y < close_rect->y + close_rect->h) {
        return MING_HIT_CLOSE;
    }
    if (y < (int32_t)ming_frame_height) {
        return MING_HIT_TITLEBAR;
    }
    return MING_HIT_CLIENT;
}

/* 命中位置 → 该做什么（单一决策点，wm.c 只负责执行）。
 *
 * 三条规则：
 *   ① 任何命中都要 raise + 聚焦（含客户区）——这是"点哪都能把窗口提到前面"；
 *   ② 客户区命中必须 forward（allow_events REPLAY_POINTER），否则被动 grab
 *      吞掉的那次按下客户端永远收不到（应用表现为"点不动/点一次没反应"）；
 *   ③ 只有标题栏（且未最大化/全屏）才 begin_drag。
 * 关闭控件不 begin_drag：按住关闭按钮拖动不是用户预期行为（且松手就关窗）。 */
void ming_press_plan(ming_hit_t hit, bool can_drag, ming_press_plan_t *out)
{
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    switch (hit) {
    case MING_HIT_CLOSE:
        out->raise = true;
        out->focus = true;
        out->close_click = true;
        break;
    case MING_HIT_TITLEBAR:
        out->raise = true;
        out->focus = true;
        out->begin_drag = can_drag;
        break;
    case MING_HIT_CLIENT:
        out->raise = true;
        out->focus = true;
        out->forward = true;
        break;
    case MING_HIT_NONE:
    default:
        break;
    }
}

/* 客户区事件（event == cl->win）的命中判定。
 *
 * 为什么不能直接复用 ming_hit_test：它的坐标是 **frame 内**坐标，而客户区
 * 事件带的是 **客户端窗口内**坐标。两者只在 SSD 窗口上相差一个
 * (MING_FRAME_LEFT, ming_frame_height) 的偏移；**CSD 窗口根本没有 frame**，
 * 它的 (0,0) 就是自己的左上角 —— 若照搬 SSD 的偏移逻辑，CSD 应用自绘的
 * 标题栏（前 28px）会被判成我们的标题栏 → 不转发点击 → 应用顶部一片死区。
 * 所以：没有 frame 的窗口，客户区事件**一律**算客户区。 */
ming_hit_t ming_hit_test_client_event(bool has_frame, const ming_rect_t *close_rect,
                                      int32_t frame_w, int32_t frame_h,
                                      int32_t client_x, int32_t client_y)
{
    if (!has_frame) {
        /* CSD：没有我们画的装饰，任何位置的点击都属于客户端。 */
        return MING_HIT_CLIENT;
    }
    return ming_hit_test(frame_w, frame_h, close_rect,
                         client_x + (int32_t)MING_FRAME_LEFT,
                         client_y + (int32_t)ming_frame_height);
}

/* --------------------------------------------------------------- 焦点转移 */

/* ICCCM 4.1.7：客户端在 WM_PROTOCOLS 里声明了 WM_TAKE_FOCUS 时，WM **不得**
 * 直接 xcb_set_input_focus，而应发 WM_TAKE_FOCUS ClientMessage 让客户端自己决定
 * （GTK 用它把焦点交给真正要接收键盘的子控件）。未声明才强设 input focus。
 *
 * changed 决定要不要重画所有标题栏：焦点/非焦点标题栏文字颜色不同，
 * 只重画新焦点窗口会留下旧窗口"看起来还是焦点"的假象。 */
void ming_focus_transition(uint32_t current_active, uint32_t clicked_win,
                           bool declares_take_focus, ming_focus_transition_t *out)
{
    if (out == NULL) {
        return;
    }
    out->active = clicked_win;
    out->changed = (clicked_win != XCB_WINDOW_NONE && clicked_win != current_active);
    out->mode = declares_take_focus ? MING_FOCUS_SEND_TAKE_FOCUS : MING_FOCUS_SET_INPUT;
}

/* ------------------------------------------------------- 叠放序（STACKING） */

/* 把 xcb_query_tree(root) 的 children 序（**底 → 顶**）映射回客户端窗口列表。
 *
 * 为什么要这样：合成器（composite.c 的 composite_refresh_draw_order）已经用
 * query_tree 拿到真实叠放序并按它绘制；如果 _NET_CLIENT_LIST_STACKING 用另一套
 * （manage 顺序），两套"真相"就会打架 —— 第三方 pager / 截图工具 / 面板按属性
 * 排的层级和屏幕上看到的完全不一致。改为同源后两处一致。
 *
 * 判定：child 等于某个 client 的 frame（SSD）或等于 client 自身（CSD / 未加框）。
 * 去重用"在 out 里找一遍"（O(n²)，客户端数量是几十的量级，且避免 malloc 失败
 * 路径）；树里没有的客户端（尚未 reparent、或已 unmap 不在树上）追加到末尾，
 * 保证 set(STACKING) == set(CLIENT_LIST)（契约 §2.3 / T-SUP-10 的集合相等要求）。
 *
 * 返回值：需要的条目数。cap 不足或 out==NULL 时**不写** out，只返回需要数
 * （与 ewmh_supported_atoms 的约定一致）。 */
size_t ming_stack_order(const uint32_t *children, size_t nchild,
                        const ming_stack_client_t *clients, size_t nclients,
                        uint32_t *out, size_t cap)
{
    size_t i, k, n = 0u;

    if (clients == NULL || nclients == 0u) {
        return 0u;
    }
    if (out == NULL || cap < nclients) {
        return nclients;
    }
    for (i = 0u; i < nchild; i++) {
        uint32_t child = children[i];
        if (child == XCB_WINDOW_NONE) {
            continue;
        }
        for (k = 0u; k < nclients; k++) {
            bool match = (clients[k].win == child)
                         || (clients[k].frame != XCB_WINDOW_NONE
                             && clients[k].frame == child);
            size_t m;
            bool dup = false;

            if (!match) {
                continue;
            }
            for (m = 0u; m < n; m++) {
                if (out[m] == clients[k].win) {
                    dup = true;
                    break;
                }
            }
            if (!dup) {
                out[n++] = clients[k].win;
            }
            break;
        }
    }
    for (k = 0u; k < nclients; k++) {
        size_t m;
        bool dup = false;

        for (m = 0u; m < n; m++) {
            if (out[m] == clients[k].win) {
                dup = true;
                break;
            }
        }
        if (!dup) {
            out[n++] = clients[k].win;
        }
    }
    return n;
}
