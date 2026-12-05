/* 职责：`ming-wm --minimal`（契约 §4.1 D1 的"内置最小 WM 模式"）的**纯逻辑**。
 *       回答两个问题，都不碰 xcb 连接（只用整数与枚举），可在无 X server 的
 *       机器上全量单测：
 *         1) minimal 模式该不该接管某个事件 / 该不该做某件事（ming_minimal_handles）
 *         2) ConfigureRequest 里哪些字段可以满足、哪些必须拒绝
 *            （ming_minimal_configure_plan）
 *
 * 契约：docs/design/ming-desktop-ipc-summary.md
 *       §4.1 D1 —— "重试一次 → 仍失败则用内置最小 WM 模式（仅 map/raise/close，
 *                    无装饰无合成）"
 *       §4.2 规则 1 —— "桌面永远可用"：任何单组件崩溃不得导致黑屏/无法启动应用
 *       §4.2 规则 5 —— 不连锁
 *
 * 状态：DE-MING-2650 P0（降级矩阵 D1–D4 的最后一个 P0）
 * 负责人：ming-wm
 *
 * --- 为什么是 ming-wm 的一个模式，而不是另写一个小 WM ---
 *
 * 另写一个小 WM 意味着两套事件处理、两套原子表、两套退出码；D1 的触发条件
 * 恰恰是"正常 WM 起不来"，此时**另一份代码**要顶上来 —— 那份代码平时不被
 * 执行，缺陷只会在灾难路径上暴露。改成同一进程的一个模式后：
 *   · 参数解析、X 连接、原子 intern、_NET_SUPPORTING_WM_CHECK 发布全部复用
 *     （上层（ming-session）判 WM 就绪读的正是这个属性，minimal 模式不写它
 *      就会被判成"没有 WM"→ 无限重试，见 wm.c 里的说明）；
 *   · 事件循环只有一份，minimal 与 normal 的差异集中在**几个纯逻辑判定**上，
 *     而判定可以在 cmocka 里穷举。
 *
 * 代价（必须显式承认）：wm.c 里每一个事件分支都要问一次"minimal 模式要不要
 * 处理"，漏问一处就是行为泄漏（例如 minimal 模式仍去建 frame）。防漏靠两条：
 *   1) 事件循环在 minimal 模式下走**独立的一段分支**（不是散落的 if），
 *      只把 minimal 认识的少数事件交给纯逻辑判定（见 wm.c: wm_run_minimal）；
 *   2) 纯逻辑用例 + 接线用例（读源码文本断言"minimal 分支里没有 decorate_and_map
 *      / composite_init"），后者能抓住"整段被注释掉"这类纯逻辑看不见的缺陷。
 */

#include <stddef.h>
#include <string.h>

#include "ming-wm.h"

/* ------------------------------------------------------------------ */
/* 接管判定                                                            */
/* ------------------------------------------------------------------ */

/* minimal 模式必须做的事 vs 必须**不**做的事，逐项列在这里而不是散在 wm.c：
 * 每一条都对应契约原文的一个字（"仅 map/raise/close，无装饰无合成"）。
 *
 * 关键取舍（写下来免得后人"顺手补齐"）：
 *   · MINIMAL_OP_CREATE_FRAME 恒 false —— 这是 D1 的**定义**。"无装饰"不是
 *     "装饰得差一点"，而是完全不 reparent、不建 frame、不画标题栏。
 *     建了 frame 就等于回到了正常 WM 的那条代码路径，而那条路径正是刚刚
 *     起不来的东西。
 *   · MINIMAL_OP_COMPOSITE 恒 false —— "无合成"。合成器要 GPU/软件栅格，
 *     正是最容易在降级机器上失败的一环；minimal 模式直接不初始化，
 *     窗口由 X server 自己画（有撕裂，但**能用**）。
 *   · MINIMAL_OP_MANAGE_FOCUS 恒 false —— 不做 input focus 管理。理由：
 *     焦点策略（点击聚焦 / 焦点跟随鼠标 / WM_TAKE_FOCUS 分派）是一整套
 *     状态机，minimal 模式下没有 frame 也就没有点击命中区，硬做只会做错。
 *     X 的 PointerRoot 默认焦点仍然可用（用户点哪个窗口哪个窗口拿到焦点，
 *     由服务器按 pointer 位置决定）—— 这是"能用"的下限，不是"好用"。
 *   · MINIMAL_OP_KEEP_CLIENT_LIST 恒 false —— 不维护 _NET_CLIENT_LIST。
 *     理由：属性是给面板/任务栏消费的，而 D1 场景下 shell 通常也不在
 *     （或马上要进 D3），维护一份没人读的属性只是多一个说谎的地方。
 *     上层若要枚举窗口，query_tree(root) 在 minimal 模式下是**准确的**
 *     （因为窗口都是 root 的直接子窗口，没有被 reparent 藏起来）。
 */
static const bool k_minimal_ops[MING_MINIMAL_OP_COUNT] = {
    [MING_MINIMAL_OP_SUBSTRUCTURE_REDIRECT] = true,
    [MING_MINIMAL_OP_SUPPORTING_WM_CHECK]   = true,
    [MING_MINIMAL_OP_MAP]                   = true,
    [MING_MINIMAL_OP_CONFIGURE_GEOMETRY]    = true,
    [MING_MINIMAL_OP_CLOSE]                 = true,
    [MING_MINIMAL_OP_CREATE_FRAME]          = false,
    [MING_MINIMAL_OP_COMPOSITE]             = false,
    [MING_MINIMAL_OP_MANAGE_FOCUS]          = false,
    [MING_MINIMAL_OP_KEEP_CLIENT_LIST]      = false,
};

bool ming_minimal_does(ming_minimal_op op)
{
    if ((size_t)op >= (size_t)MING_MINIMAL_OP_COUNT) {
        /* 越界一律 false：宁可少做一个动作，也不要因为越界读到垃圾值
         * 而在降级模式里"顺手"建了个 frame。 */
        return false;
    }
    return k_minimal_ops[op];
}

/* 事件接管判定。返回 true = minimal 模式要处理这个事件。
 *
 * 这份表就是"仅 map/raise/close"三个字的逐条落地：
 *   MAP_REQUEST        → map（直接 xcb_map_window，不建 frame）
 *   CONFIGURE_REQUEST  → 几何（尺寸/位置）；**叠放**改动由
 *                        ming_minimal_configure_plan 单独拒绝
 *   CLIENT_MESSAGE     → close（_NET_CLOSE_WINDOW）；raise 走
 *                        _NET_ACTIVE_WINDOW / _NET_RESTACK_WINDOW 两个原子
 *   DESTROY/UNMAP      → 不需要：minimal 模式没有需要清理的每窗口状态
 *   BUTTON_* / MOTION  → 不需要：没有 frame 就没有标题栏拖动，客户区事件
 *                        本来就该由客户端自己拿
 *   EXPOSE / ENTER / LEAVE → 不需要：我们不画任何东西
 *
 * 注意 MINIMAL_EV_* 的取值刻意与 XCB_* 事件号**解耦**（不写成
 * `case XCB_MAP_REQUEST:` 的别名）：纯逻辑模块不 include xcb，才能在
 * 没有 libxcb 的机器上编译；映射在 wm.c 里做，由接线用例兜住。
 */
bool ming_minimal_handles(ming_minimal_event ev)
{
    switch (ev) {
    case MING_MINIMAL_EV_MAP_REQUEST:
    case MING_MINIMAL_EV_CONFIGURE_REQUEST:
    case MING_MINIMAL_EV_CLIENT_MESSAGE:
        return true;
    case MING_MINIMAL_EV_DESTROY_NOTIFY:
    case MING_MINIMAL_EV_UNMAP_NOTIFY:
    case MING_MINIMAL_EV_BUTTON_PRESS:
    case MING_MINIMAL_EV_BUTTON_RELEASE:
    case MING_MINIMAL_EV_MOTION_NOTIFY:
    case MING_MINIMAL_EV_EXPOSE:
    case MING_MINIMAL_EV_ENTER_NOTIFY:
    case MING_MINIMAL_EV_LEAVE_NOTIFY:
    case MING_MINIMAL_EV_OTHER:
        return false;
    }
    return false;
}

/* ------------------------------------------------------------------ */
/* ConfigureRequest 分诊                                                */
/* ------------------------------------------------------------------ */

/* ICCCM 4.1.5 的 ConfigureRequest 可以同时带几何与叠放字段。契约说 minimal
 * 模式"仅 map/raise/close" —— raise 是**我们**决定谁在上层，不是客户端说了算；
 * 客户端带 STACK_MODE/SIBLING 来要求"把我放到某某之上"属于 stacking 改动，
 * 必须拒绝（否则任何一个客户端都能把别的窗口压到下面，而 minimal 模式没有
 * 维护层级的机制，接了也无法保持一致）。
 *
 * 同时**必须**满足的：x/y/width/height/border_width。窗口大小位置是应用自己
 * 的事（minimal 模式不做尺寸约束、不做最大化/全屏），拒绝它们等于把应用
 * 卡在一个错的尺寸上 —— 那正是"桌面不可用"。
 *
 * 一个细节：如果客户端**只**发了 stacking 字段、没有几何字段，则什么都不做
 * （不要发一个空 mask 的 configure —— 某些服务器会回 BadValue）。 */
void ming_minimal_configure_plan(uint16_t request_mask,
                                 ming_minimal_configure_plan_t *out)
{
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));

    /* 允许的字段：几何 + 边框（边框在 minimal 模式下没有意义，但满足它
     * 无害，且拒绝会让某些老工具误判 WM 不合作）。 */
    out->apply_mask = (uint16_t)(request_mask
        & (XCB_MINIMAL_CFG_X | XCB_MINIMAL_CFG_Y
           | XCB_MINIMAL_CFG_WIDTH | XCB_MINIMAL_CFG_HEIGHT
           | XCB_MINIMAL_CFG_BORDER_WIDTH));
    out->stacking_requested = (request_mask
        & (XCB_MINIMAL_CFG_SIBLING | XCB_MINIMAL_CFG_STACK_MODE)) != 0u;
    out->stacking_refused = out->stacking_requested;   /* minimal 模式一律拒绝 */
    out->send_configure = out->apply_mask != 0u;
}

/* ------------------------------------------------------------------ */
/* 自检 / 诊断                                                         */
/* ------------------------------------------------------------------ */

const char *ming_minimal_op_name(ming_minimal_op op)
{
    switch (op) {
    case MING_MINIMAL_OP_SUBSTRUCTURE_REDIRECT: return "substructure-redirect";
    case MING_MINIMAL_OP_SUPPORTING_WM_CHECK:   return "supporting-wm-check";
    case MING_MINIMAL_OP_MAP:                   return "map";
    case MING_MINIMAL_OP_CONFIGURE_GEOMETRY:    return "configure-geometry";
    case MING_MINIMAL_OP_CLOSE:                 return "close";
    case MING_MINIMAL_OP_CREATE_FRAME:          return "create-frame";
    case MING_MINIMAL_OP_COMPOSITE:             return "composite";
    case MING_MINIMAL_OP_MANAGE_FOCUS:          return "manage-focus";
    case MING_MINIMAL_OP_KEEP_CLIENT_LIST:      return "keep-client-list";
    case MING_MINIMAL_OP_COUNT:                 break;
    }
    return "?";
}

const char *ming_minimal_event_name(ming_minimal_event ev)
{
    switch (ev) {
    case MING_MINIMAL_EV_MAP_REQUEST:       return "map-request";
    case MING_MINIMAL_EV_CONFIGURE_REQUEST: return "configure-request";
    case MING_MINIMAL_EV_CLIENT_MESSAGE:    return "client-message";
    case MING_MINIMAL_EV_DESTROY_NOTIFY:    return "destroy-notify";
    case MING_MINIMAL_EV_UNMAP_NOTIFY:      return "unmap-notify";
    case MING_MINIMAL_EV_BUTTON_PRESS:      return "button-press";
    case MING_MINIMAL_EV_BUTTON_RELEASE:    return "button-release";
    case MING_MINIMAL_EV_MOTION_NOTIFY:     return "motion-notify";
    case MING_MINIMAL_EV_EXPOSE:            return "expose";
    case MING_MINIMAL_EV_ENTER_NOTIFY:      return "enter-notify";
    case MING_MINIMAL_EV_LEAVE_NOTIFY:      return "leave-notify";
    case MING_MINIMAL_EV_OTHER:             return "other";
    }
    return "?";
}
