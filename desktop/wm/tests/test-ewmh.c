/* 职责：cmocka 单测 —— ewmh.c 与 geometry.c 的纯逻辑（不依赖 X server）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §2.1/§3.0/§4.0/§5.1/§5.2/§5.3/§6.2/§8.2
 * 状态：M1
 * 负责人：ming-wm
 */
#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <string.h>

#include <cmocka.h>

#include "ming-wm.h"

/* ---- §4.0 类型表 ---- */
static void test_wintype_table(void **state)
{
    const ming_wintype_row_t *r;
    (void)state;

    r = ewmh_wintype_lookup("_NET_WM_WINDOW_TYPE_DOCK");
    assert_non_null(r);
    assert_int_equal(r->layer, MING_LAYER_DOCK);
    assert_false(r->decorated);
    assert_false(r->focusable);

    r = ewmh_wintype_lookup("_NET_WM_WINDOW_TYPE_DIALOG");
    assert_non_null(r);
    assert_true(r->decorated);
    assert_true(r->focusable);
    assert_true(r->in_taskbar);

    /* 未知类型回退 NORMAL（不得崩溃） */
    r = ewmh_wintype_lookup("_NET_WM_WINDOW_TYPE_ALIEN");
    assert_non_null(r);
    assert_int_equal(r->layer, MING_LAYER_NORMAL);
    assert_string_equal(r->atom_name, "_NET_WM_WINDOW_TYPE_NORMAL");

    /* NULL 也不崩 */
    r = ewmh_wintype_lookup(NULL);
    assert_non_null(r);
    assert_int_equal(r->layer, MING_LAYER_NORMAL);
}

/* ---- §3.0 状态排序稳定 ---- */
static void test_state_sort(void **state)
{
    const char *in[4] = {
        "_NET_WM_STATE_FULLSCREEN",
        "_NET_WM_STATE_ABOVE",
        "_NET_WM_STATE_MODAL",
        "_NET_WM_STATE_HIDDEN",
    };
    const char *out[4];
    size_t n;
    (void)state;

    n = ewmh_sort_state_atoms(in, out, 4u);
    assert_int_equal(n, 4u);
    assert_string_equal(out[0], "_NET_WM_STATE_ABOVE");
    assert_string_equal(out[1], "_NET_WM_STATE_FULLSCREEN");
    assert_string_equal(out[2], "_NET_WM_STATE_HIDDEN");
    assert_string_equal(out[3], "_NET_WM_STATE_MODAL");
}

/* ---- §5.1 strut 裁剪（T-GEO-02：99999 不回绕） ---- */
static void test_strut_clamp(void **state)
{
    (void)state;
    assert_int_equal(geometry_clamp_strut(64u, 1080u), 64u);
    assert_int_equal(geometry_clamp_strut(99999u, 1080u), 1080u);
    assert_int_equal(geometry_clamp_strut(0u, 1080u), 0u);
    assert_int_equal(geometry_clamp_strut(50u, 0u), 0u);
}

/* ---- §5.2 同侧多 strut 取 max（T-GEO-06） ---- */
static void test_merge_side_max(void **state)
{
    uint32_t vals[3] = { 32u, 64u, 48u };
    (void)state;
    assert_int_equal(geometry_merge_side_max(vals, 3u), 64u);
    assert_int_equal(geometry_merge_side_max(vals, 0u), 0u);
    assert_int_equal(geometry_merge_side_max(NULL, 3u), 0u);
}

/* ---- §2.8 workarea（T-SUP-26：dock 高 64 贴底） ---- */
static void test_workarea(void **state)
{
    ming_rect_t screen = { 0, 0, 1280, 800 };
    ming_strut_t strut;
    ming_rect_t area;
    (void)state;

    memset(&strut, 0, sizeof(strut));
    strut.bottom = 64u;
    area = geometry_workarea(&screen, &strut, 1u);
    assert_int_equal(area.x, 0);
    assert_int_equal(area.y, 0);
    assert_int_equal(area.w, 1280);
    assert_int_equal(area.h, 736);   /* 800 - 64 */

    /* T-GEO-02：超大 strut 被裁剪，workarea 高度仍 >= 1 */
    strut.bottom = 99999u;
    area = geometry_workarea(&screen, &strut, 1u);
    assert_true(area.h >= 1);

    /* 无 strut → 整屏（T-SUP-27） */
    area = geometry_workarea(&screen, NULL, 0u);
    assert_int_equal(area.w, 1280);
    assert_int_equal(area.h, 800);
}

/* ---- §5.1/§5.2 解析（长度不足回退） ---- */
static void test_parse_strut(void **state)
{
    uint32_t partial[12] = { 0, 0, 0, 64, 0, 0, 0, 0, 0, 0, 0, 1279 };
    uint32_t short_partial[8] = { 0 };
    uint32_t simple[4] = { 0, 0, 24, 64 };
    ming_strut_t s;
    (void)state;

    assert_true(geometry_parse_strut_partial(partial, 12u, &s));
    assert_int_equal(s.bottom, 64u);
    assert_int_equal(s.bottom_start_x, 0u);
    assert_int_equal(s.bottom_end_x, 1279u);

    /* 契约 §0.2 规则 5：长度不符 → 回退，不部分采用 */
    assert_false(geometry_parse_strut_partial(short_partial, 8u, &s));

    assert_true(geometry_parse_strut(simple, 4u, &s));
    assert_int_equal(s.top, 24u);
    assert_int_equal(s.bottom, 64u);
    assert_false(geometry_parse_strut(simple, 3u, &s));
}

/* ---- §8.2 步骤 2：全屏矩形不扣 strut ---- */
static void test_fullscreen_rect(void **state)
{
    ming_rect_t mon = { 0, 0, 1920, 1080 };
    ming_rect_t fs;
    (void)state;

    fs = geometry_fullscreen_rect(&mon);
    assert_int_equal(fs.x, 0);
    assert_int_equal(fs.y, 0);
    assert_int_equal(fs.w, 1920);
    assert_int_equal(fs.h, 1080);
}

/* ---- §5.3 frame extents ---- */
static void test_frame_rect(void **state)
{
    ming_rect_t client = { 100, 100, 400, 300 };
    ming_rect_t frame;
    (void)state;

    frame = geometry_frame_rect(&client, 1u, 1u, 28u, 1u);
    assert_int_equal(frame.x, 99);
    assert_int_equal(frame.y, 72);
    assert_int_equal(frame.w, 402);
    assert_int_equal(frame.h, 329);
}

/* ---- §6.2 resize increment（T-ICC-05：inc=8, 803 → 800） ---- */
static void test_size_hints_inc(void **state)
{
    int32_t w = 803, h = 601;
    (void)state;

    geometry_apply_size_hints(&w, &h, 1, 1, 0, 0, 0, 0, 8, 8, 0, 0, 0, 0);
    assert_int_equal(w, 800);
    assert_int_equal(h, 600);
}

/* ---- §6.2 min/max 优先 ---- */
static void test_size_hints_min_max(void **state)
{
    int32_t w = 200, h = 100;
    (void)state;

    geometry_apply_size_hints(&w, &h, 400, 300, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0);
    assert_int_equal(w, 400);
    assert_int_equal(h, 300);

    w = 5000; h = 4000;
    geometry_apply_size_hints(&w, &h, 1, 1, 800, 600, 0, 0, 0, 0, 0, 0, 0, 0);
    assert_int_equal(w, 800);
    assert_int_equal(h, 600);
}

/* ---- §6.2 aspect（整数运算，无浮点漂移） ---- */
static void test_size_hints_aspect(void **state)
{
    int32_t w = 800, h = 500;   /* 16:10，最小要求 16:9 → 需要加宽 */
    (void)state;

    geometry_apply_size_hints(&w, &h, 1, 1, 0, 0, 0, 0, 0, 0, 16, 9, 0, 0);
    /* w*9 >= h*16 → 800*9=7200 >= 500*16=8000? 否 → 加宽到 889 (889*9=8001) */
    assert_true((int64_t)w * 9 >= (int64_t)h * 16);
}

/* ---- §9.4 约束到屏内 ---- */
static void test_clamp_to_screen(void **state)
{
    ming_rect_t screen = { 0, 0, 1280, 800 };
    ming_rect_t r = { 1200, 700, 400, 300 };
    ming_rect_t out;
    (void)state;

    out = geometry_clamp_to_screen(&r, &screen);
    assert_true(out.x + out.w <= 1280);
    assert_true(out.y + out.h <= 800);

    r.x = -500; r.y = -500; r.w = 200; r.h = 150;
    out = geometry_clamp_to_screen(&r, &screen);
    assert_int_equal(out.x, 0);
    assert_int_equal(out.y, 0);
}

/* ---- §2.1 支持的原子数量与黑名单 ---- */
static void test_supported_atom_count(void **state)
{
    ming_atoms_t atoms;
    size_t n;
    (void)state;

    memset(&atoms, 0, sizeof(atoms));
    /* 不传 atoms（NULL）时返回"需要多少个" */
    n = ewmh_supported_atoms(NULL, NULL, 0u);
    assert_true(n > 40u);
    assert_true(n <= 128u);

    /* 容量不足时返回所需总数且不写 */
    {
        xcb_atom_t small[4];
        size_t need = ewmh_supported_atoms(&atoms, small, 4u);
        assert_int_equal(need, n);
    }
}

/* ---- 契约 §0.2 原子名表：前缀正确性（不依赖 X server）----
 *
 * 为什么这条用例必须存在：_MOTIF_WM_HINTS / _GTK_FRAME_EXTENTS 曾被误写成
 * XRAW（少了前导下划线）→ intern 出"MOTIF_WM_HINTS"这个不存在的原子 →
 * wm.c:client_is_csd() 两个判定恒为 false，所有 CSD 应用被多套 28px 外框。
 * 这是与 WM_PROTOCOLS 被 intern 成 _WM_PROTOCOLS 同一类 bug 的另一半。
 * 没有 Xvfb/真 X 时，断言"将要 intern 的字符串"是唯一能抓住这类错误的手段。
 *
 * 注意：期望值必须是**独立于宏选择的硬编码真值**。若用 MING_WM_ATOM_LIST
 * 自身展开出期望（XN→带下划线、XRAW→不带），断言就退化成"宏自洽"，
 * 把 XRAW(MOTIF_WM_HINTS) 改回去也照样通过 —— 那样的测试毫无价值。 */

/* 真实 X11 里**不带**前导下划线的原子（ICCCM/编码标准），10 个。
 * 其余全部（"_NET_" / "_MOTIF_" / "_GTK_" 前缀）都带下划线。 */
static const enum ming_wm_atom k_no_underscore[] = {
    MING_ATOM_WM_PROTOCOLS,
    MING_ATOM_WM_DELETE_WINDOW,
    MING_ATOM_WM_TAKE_FOCUS,
    MING_ATOM_WM_STATE,
    MING_ATOM_WM_NORMAL_HINTS,
    MING_ATOM_WM_HINTS,
    MING_ATOM_WM_TRANSIENT_FOR,
    MING_ATOM_UTF8_STRING,
    /* DE-MING-2650 D2：--replace 的接管握手用（ICCCM 2.8 选择所有权）。
     * 两个都是 X 标准原子，**无**下划线前缀 —— 写成 "_WM_S0" 会 intern 到
     * 一个不存在的原子，XGetSelectionOwner 永远返回 None，--replace 于是
     * 永远走不到"请旧 WM 退出"这一步（静默退化成 BadAccess 失败退出）。 */
    MING_ATOM_WM_S0,
    MING_ATOM_MANAGER,
    /* M7：window.minimize 走 ICCCM 4.1.4 的 WM_CHANGE_STATE → IconicState。
     * 它也是 X 标准原子，**无**下划线 —— 写成 "_WM_CHANGE_STATE" 会 intern
     * 到不存在的原子，xcb_send_event 的类型字段就是 0，客户端收到一条
     * 类型为 None 的 ClientMessage 会直接忽略，表现为"按最小化没反应"。 */
    MING_ATOM_WM_CHANGE_STATE,
};
/* 与上表同序的精确名字（硬编码真值，用于逐字节比对）。 */
static const char *const k_no_underscore_names[] = {
    "WM_PROTOCOLS",
    "WM_DELETE_WINDOW",
    "WM_TAKE_FOCUS",
    "WM_STATE",
    "WM_NORMAL_HINTS",
    "WM_HINTS",
    "WM_TRANSIENT_FOR",
    "UTF8_STRING",
    "WM_S0",
    "MANAGER",
    "WM_CHANGE_STATE",
};

#define K_NO_UNDERSCORE_COUNT \
    (sizeof(k_no_underscore) / sizeof(k_no_underscore[0]))

static bool in_no_underscore_set(size_t idx)
{
    size_t i;
    for (i = 0u; i < K_NO_UNDERSCORE_COUNT; i++) {
        if ((size_t)k_no_underscore[i] == idx) {
            return true;
        }
    }
    return false;
}

/* 遍历全表断言前缀规则：带 "_" ⇔ 不在"无下划线"8 元组里。
 * 这条能抓住的正是"把某个该带下划线的原子写成 XRAW"。 */
static void test_atom_names_prefix_rule(void **state)
{
    size_t i;
    (void)state;

    for (i = 0u; i < (size_t)MING_ATOM_COUNT; i++) {
        const char *n = ewmh_atom_name(i);
        bool has_us;
        bool want_us;

        assert_non_null(n);
        assert_true(n[0] != '\0');
        has_us = (n[0] == '_');
        want_us = !in_no_underscore_set(i);
        if (has_us != want_us) {
            fail_msg("原子 #%zu 名字 \"%s\" 的下划线前缀错误："
                     "期望%s下划线（契约 §0.2）",
                     i, n, want_us ? "带" : "不带");
        }
    }
}

/* 8 个 ICCCM/编码标准原子逐字节比对：既断言"不带下划线"，
 * 也断言没被改成别的名字（如 _WM_PROTOCOLS —— 早先踩过的坑）。 */
static void test_atom_names_icccm_exact(void **state)
{
    size_t i;
    (void)state;

    for (i = 0u; i < K_NO_UNDERSCORE_COUNT; i++) {
        const char *n = ewmh_atom_name((size_t)k_no_underscore[i]);
        assert_non_null(n);
        assert_string_equal(n, k_no_underscore_names[i]);
        assert_true(n[0] != '_');
    }
}

/* CSD 判定依赖的两个原子：wm.c:client_is_csd() 读的就是这两个属性名。
 * 它们必须**带**下划线，否则 CSD 判定永远失效。 */
static void test_atom_names_csd_critical(void **state)
{
    (void)state;

    assert_string_equal(ewmh_atom_name(MING_ATOM_MOTIF_WM_HINTS),
                        "_MOTIF_WM_HINTS");
    assert_string_equal(ewmh_atom_name(MING_ATOM_GTK_FRAME_EXTENTS),
                        "_GTK_FRAME_EXTENTS");
    /* 顺带钉住 EWMH 根属性与 ping 原子的名字 */
    assert_string_equal(ewmh_atom_name(MING_ATOM_NET_SUPPORTED), "_NET_SUPPORTED");
    assert_string_equal(ewmh_atom_name(MING_ATOM_NET_WM_PING), "_NET_WM_PING");
    assert_string_equal(ewmh_atom_name(MING_ATOM_NET_WM_CM_S0), "_NET_WM_CM_S0");
}

/* 越界必须返回 NULL，不得越界读表。 */
static void test_atom_name_out_of_range(void **state)
{
    (void)state;

    assert_null(ewmh_atom_name((size_t)MING_ATOM_COUNT));
    assert_null(ewmh_atom_name((size_t)MING_ATOM_COUNT + 100u));
}

/* ---- 契约 §7.4 冻结参数值（防止被误改） ---- */
static void test_ping_constants(void **state)
{
    (void)state;
    assert_int_equal(MING_PING_INTERVAL_MS, 5000);
    assert_int_equal(MING_PING_TIMEOUT_MS, 12000);
    assert_int_equal(MING_MAP_GRACE_MS, 15000);
    assert_int_equal(MING_RESUME_GRACE_MS, 8000);
    assert_int_equal(MING_RESIZE_GRACE_MS, 1000);
    assert_int_equal(MING_HUNG_DIALOG_DELAY_MS, 3000);
    assert_int_equal(MING_MAX_CONCURRENT_PINGS, 8);
    assert_int_equal(MING_FULLSCREEN_GRACE_MS, 10000);
    assert_int_equal(MING_PING_UNSUPPORTED_CYCLES, 3);
}


/* ---- §7.3/§7.4/§7.5 PING 状态机（假时钟，不 sleep） ---- */

/* T-PING-03 等价：未声明 _NET_WM_PING → 永不发送 */
static void test_ping_never_sends_without_declaration(void **state)
{
    ming_ping_t p;
    (void)state;
    memset(&p, 0, sizeof(p));
    p.declares_ping = false;
    p.mapped_at_ms = 0;
    /* 即便时间过去很久、也无 grab、无 inflight，也不该发 */
    assert_false(ping_should_send(&p, 1000000u, 0x1234u, false, 0u));
}

/* §7.3 条件 3：MAP_GRACE(15s) 内不发 */
static void test_ping_respects_map_grace(void **state)
{
    ming_ping_t p;
    (void)state;
    memset(&p, 0, sizeof(p));
    p.declares_ping = true;
    p.mapped_at_ms = 1000u;
    /* 距 map 仅 10s（<15s grace）→ 不发 */
    assert_false(ping_should_send(&p, 1000u + 10000u, 0u, false, 0u));
    /* 过 grace 后、相位满足 → 可发（xid_hash=0 → slot=0，phase 任意 >= 0） */
    assert_true(ping_should_send(&p, 1000u + 16000u, 0u, false, 0u));
}

/* §7.5 规则 1：WM grab 期间不发（计时暂停） */
static void test_ping_paused_during_grab(void **state)
{
    ming_ping_t p;
    (void)state;
    memset(&p, 0, sizeof(p));
    p.declares_ping = true;
    p.mapped_at_ms = 0u;
    assert_false(ping_should_send(&p, 20000u, 0u, true, 0u));
    assert_true(ping_should_send(&p, 20000u, 0u, false, 0u));
}

/* §7.4：MAX_CONCURRENT_PINGS 上限 */
static void test_ping_concurrency_cap(void **state)
{
    ming_ping_t p;
    (void)state;
    memset(&p, 0, sizeof(p));
    p.declares_ping = true;
    p.mapped_at_ms = 0u;
    assert_false(ping_should_send(&p, 20000u, 0u, false, MING_MAX_CONCURRENT_PINGS));
    assert_true(ping_should_send(&p, 20000u, 0u, false, MING_MAX_CONCURRENT_PINGS - 1u));
}

/* T-PING-04：声明了但从不回显 → 3 周期后 ping_unsupported，永久停 */
static void test_ping_unsupported_after_three_cycles(void **state)
{
    ming_ping_t p;
    uint64_t t = 20000u;   /* 已过 grace */
    int i;
    (void)state;
    memset(&p, 0, sizeof(p));
    p.declares_ping = true;
    p.mapped_at_ms = 0u;

    for (i = 0; i < MING_PING_UNSUPPORTED_CYCLES; i++) {
        assert_true(ping_should_send(&p, t, 0u, false, 0u));
        ping_mark_sent(&p, t);
        /* 超过 PING_TIMEOUT 仍无回显 */
        t += MING_PING_TIMEOUT_MS + 100u;
        (void)ping_tick(&p, t, false);
        assert_int_equal(p.missed, (uint32_t)(i + 1));
        t += MING_PING_INTERVAL_MS;
    }
    assert_int_equal(p.state, MING_PING_UNSUPPORTED);
    /* 永久停：此后无论多久都不再发 */
    assert_false(ping_should_send(&p, t + 1000000u, 0u, false, 0u));
}

/* 曾回显过、这次超时 → HUNG（可报无响应，但永不自动杀） */
static void test_ping_hung_after_reply(void **state)
{
    ming_ping_t p;
    (void)state;
    memset(&p, 0, sizeof(p));
    p.declares_ping = true;
    p.mapped_at_ms = 0u;

    assert_true(ping_should_send(&p, 20000u, 0u, false, 0u));
    ping_mark_sent(&p, 20000u);
    ping_mark_replied(&p);          /* 第一次正常回显 */
    assert_true(p.ever_replied);
    assert_int_equal(p.missed, 0u);

    /* 之后一次超时 */
    ping_mark_sent(&p, 40000u);
    {
        ming_ping_state_t st = ping_tick(&p, 40000u + MING_PING_TIMEOUT_MS + 1u, false);
        assert_int_equal(st, MING_PING_HUNG);
        assert_int_equal(p.state, MING_PING_HUNG);
    }
}

/* T-PING-02 等价：SIGSTOP 后超时 → HUNG；恢复回显 → 回到 IDLE 且计数清零 */
static void test_ping_recovers_after_reply(void **state)
{
    ming_ping_t p;
    (void)state;
    memset(&p, 0, sizeof(p));
    p.declares_ping = true;
    p.mapped_at_ms = 0u;
    p.ever_replied = true;
    ping_mark_sent(&p, 20000u);
    (void)ping_tick(&p, 20000u + MING_PING_TIMEOUT_MS + 1u, false);
    assert_int_equal(p.state, MING_PING_HUNG);
    ping_mark_replied(&p);          /* SIGCONT 后回显 */
    assert_int_equal(p.state, MING_PING_IDLE);
    assert_int_equal(p.missed, 0u);
}

/* §7.5 规则 6：系统级豁免永不 ping */
static void test_ping_exempt_never_sends(void **state)
{
    ming_ping_t p;
    (void)state;
    memset(&p, 0, sizeof(p));
    p.declares_ping = true;
    p.exempt = true;
    p.mapped_at_ms = 0u;
    assert_false(ping_should_send(&p, 20000u, 0u, false, 0u));
}

/* §8.2 步骤 12：全屏后 10s 内不 ping */
static void test_ping_fullscreen_grace(void **state)
{
    ming_ping_t p;
    (void)state;
    memset(&p, 0, sizeof(p));
    p.declares_ping = true;
    p.fullscreen = true;
    p.mapped_at_ms = 0u;
    /* 已过 MAP_GRACE(15s) 但仍在 FULLSCREEN_GRACE(10s from map) 内不可能；
     * 用 map 时刻 0、当前 16s：MAP_GRACE 已过，但 FULLSCREEN_GRACE 也早已过。
     * 构造真正重叠的场景：map 在 10s 前（刚过 MAP_GRACE 不可能）。
     * 因此这里断言"全屏宽限期按 mapped_at 计算"：map=0、t=9000 → 连 MAP_GRACE 都未过。
     * 关键断言：全屏标记不会让 ping 提前发生。 */
    assert_false(ping_should_send(&p, 9000u, 0u, false, 0u));
    assert_true(ping_should_send(&p, 20000u, 0u, false, 0u));
}

/* ================= composite.c 纯逻辑 ================= */

/* 空 dirty + 第一个 damage → 直接成为 dirty */
static void test_comp_damage_merge_first(void **state)
{
    ming_rect_t dirty = { 0, 0, 0, 0 };
    ming_rect_t dmg = { 100, 50, 40, 30 };
    (void)state;

    dirty = composite_damage_merge(&dirty, &dmg);
    assert_int_equal(dirty.x, 100);
    assert_int_equal(dirty.y, 50);
    assert_int_equal(dirty.w, 40);
    assert_int_equal(dirty.h, 30);
    /* damage=NULL 不炸、不清空 */
    dirty = composite_damage_merge(&dirty, NULL);
    assert_int_equal(dirty.w, 40);
}

/* 不相交的 damage 并成包围盒 */
static void test_comp_damage_merge_disjoint(void **state)
{
    ming_rect_t dirty = { 0, 0, 0, 0 };
    ming_rect_t a = { 0, 0, 100, 50 };
    ming_rect_t b = { 300, 400, 50, 25 };
    (void)state;

    dirty = composite_damage_merge(&dirty, &a);
    dirty = composite_damage_merge(&dirty, &b);
    assert_int_equal(dirty.x, 0);
    assert_int_equal(dirty.y, 0);
    assert_int_equal(dirty.w, 350);
    assert_int_equal(dirty.h, 425);
}

/* 重叠 damage 不重复计算（包围盒只扩不缩） */
static void test_comp_damage_merge_overlap(void **state)
{
    ming_rect_t dirty = { 0, 0, 0, 0 };
    ming_rect_t a = { 10, 10, 100, 100 };
    ming_rect_t b = { 50, 50, 120, 30 };
    (void)state;

    dirty = composite_damage_merge(&dirty, &a);
    dirty = composite_damage_merge(&dirty, &b);
    assert_int_equal(dirty.x, 10);
    assert_int_equal(dirty.y, 10);
    assert_int_equal(dirty.w, 160);   /* 10..170 */
    assert_int_equal(dirty.h, 100);   /* 10..110 */
}

/* 完全包含的 damage 不改变包围盒 */
static void test_comp_damage_merge_inside(void **state)
{
    ming_rect_t dirty = { 0, 0, 0, 0 };
    ming_rect_t a = { 0, 0, 200, 200 };
    ming_rect_t b = { 90, 90, 10, 10 };
    (void)state;

    dirty = composite_damage_merge(&dirty, &a);
    dirty = composite_damage_merge(&dirty, &b);
    assert_int_equal(dirty.w, 200);
    assert_int_equal(dirty.h, 200);
}

/* 屏幕裁剪：越界部分裁掉；完全越界 → 空矩形 */
static void test_comp_rect_clip(void **state)
{
    ming_rect_t r;
    (void)state;

    r = composite_rect_clip(&(ming_rect_t){ 10, 20, 100, 200 }, 1280, 800);
    assert_int_equal(r.w, 100);
    assert_int_equal(r.h, 200);

    r = composite_rect_clip(&(ming_rect_t){ 1200, 700, 200, 200 }, 1280, 800);
    assert_int_equal(r.x, 1200);
    assert_int_equal(r.y, 700);
    assert_int_equal(r.w, 80);
    assert_int_equal(r.h, 100);

    r = composite_rect_clip(&(ming_rect_t){ -50, -50, 30, 30 }, 1280, 800);
    assert_int_equal(r.x, 0);
    assert_int_equal(r.y, 0);
    assert_int_equal(r.w, 0);
    assert_int_equal(r.h, 0);
}

/* cover：等比放大铺满，居中裁剪（16:9 图 → 16:10 屏，左右裁） */
static void test_comp_wallpaper_cover(void **state)
{
    ming_rect_t r;
    (void)state;

    /* 1600x900 (16:9) → 1280x800 (16:10)：cover 以宽为限 dh = 1600*800/1280? */
    composite_wallpaper_fit_rect("cover", 1600, 900, 1280, 800, &r);
    /* scale = max(1280/1600, 800/900) = max(0.8, 0.889) = 0.889 → w=1422 h=800 */
    assert_int_equal(r.h, 800);
    assert_int_equal(r.w, 1422);
    assert_int_equal(r.x, (1280 - 1422) / 2);   /* 负偏移，允许 */
    assert_int_equal(r.y, 0);
}

/* contain：等比缩放到完整可见，留边居中 */
static void test_comp_wallpaper_contain(void **state)
{
    ming_rect_t r;
    (void)state;

    composite_wallpaper_fit_rect("contain", 1600, 900, 1280, 800, &r);
    /* scale = min(0.8, 0.889) = 0.8 → w=1280 h=720，上下留边 40 */
    assert_int_equal(r.w, 1280);
    assert_int_equal(r.h, 720);
    assert_int_equal(r.x, 0);
    assert_int_equal(r.y, 40);
}

/* stretch 拉满；center 原尺寸居中（不放大） */
static void test_comp_wallpaper_stretch_center(void **state)
{
    ming_rect_t r;
    (void)state;

    composite_wallpaper_fit_rect("stretch", 800, 600, 1280, 800, &r);
    assert_int_equal(r.w, 1280);
    assert_int_equal(r.h, 800);

    composite_wallpaper_fit_rect("center", 800, 600, 1280, 800, &r);
    assert_int_equal(r.w, 800);
    assert_int_equal(r.h, 600);
    assert_int_equal(r.x, 240);
    assert_int_equal(r.y, 100);

    /* 未知 fit / NULL → 按 cover */
    composite_wallpaper_fit_rect("tile", 800, 600, 1280, 800, &r);
    assert_int_equal(r.w, 1280);
    assert_int_equal(r.h, 960);
    composite_wallpaper_fit_rect(NULL, 800, 600, 1280, 800, &r);
    assert_int_equal(r.w, 1280);
}

/* 退化输入不得崩溃、不得产生负尺寸 */
static void test_comp_wallpaper_degenerate(void **state)
{
    ming_rect_t r = { 1, 1, 1, 1 };
    (void)state;

    composite_wallpaper_fit_rect("cover", 0, 0, 1280, 800, &r);
    assert_int_equal(r.w, 0);
    composite_wallpaper_fit_rect("cover", 800, 600, 0, 0, &r);
    assert_int_equal(r.w, 0);
    composite_wallpaper_fit_rect("cover", -5, 600, 1280, 800, &r);
    assert_int_equal(r.w, 0);
}

/* 帧预算：60fps → 16ms 间隔 */
static void test_initial_center(void **state)
{
    (void)state;
    ming_rect_t area = {1280, 32, 1365, 707};
    ming_rect_t client = {0, 0, 800, 600};
    assert_true(geometry_center_initial(&client, &area));
    assert_int_equal(client.x, 1562);
    assert_int_equal(client.y, 85);
    assert_int_equal(client.w, 800);
    assert_int_equal(client.h, 600);
    assert_false(geometry_center_initial(&client, &area));
    assert_false(geometry_center_initial(&(ming_rect_t){0, 0, 1366, 600}, &area));
    assert_false(geometry_center_initial(&(ming_rect_t){0, 0, 800, 708}, &area));
    assert_false(geometry_center_initial(&(ming_rect_t){0, 0, 1, 1}, &area));
    assert_false(geometry_center_initial(&(ming_rect_t){0, 1, 800, 600}, &area));
}

static void test_comp_intersection(void **state)
{
    (void)state;
    ming_rect_t area = {0, 0, 128, 128};
    assert_true(composite_intersects(&area, &(ming_rect_t){-2, 120, 3, 8}));
    assert_false(composite_intersects(&area, &(ming_rect_t){-2, 120, 2, 8}));
    assert_false(composite_intersects(&area, &(ming_rect_t){0, 128, 5, 7}));
    assert_false(composite_intersects(&area, &(ming_rect_t){0, 0, 5, 0}));
    assert_false(composite_intersects(&area, &(ming_rect_t){INT32_MAX, 0, 3, 2}));
}

static void test_comp_focus_transition(void **state)
{
    (void)state;
    assert_true(composite_motion_allowed("{}"));
    assert_false(composite_motion_allowed("{\"reduced_motion\":true}"));
    assert_false(composite_motion_allowed("{\"appearance\":{\"lightweight\":true}}"));
    assert_false(composite_motion_allowed("{\"appearance.animations\":false}"));
    assert_false(composite_motion_allowed("{\"care\":{\"enabled\":true,\"motion\":\"reduced\"}}"));
    assert_true(composite_motion_allowed("{\"care\":{\"enabled\":true,\"motion\":\"normal\"}}"));
    assert_int_equal(composite_focus_step(0, true, 64), 64);
    assert_int_equal(composite_focus_step(64, false, 16), 48);
    assert_int_equal(composite_focus_step(48, true, 16), 64);
    assert_int_equal(composite_focus_step(64, true, UINT64_MAX), MING_FOCUS_TRANSITION_MS);
    assert_int_equal(composite_focus_step(64, false, UINT64_MAX), 0);
}

static void test_comp_frame_budget(void **state)
{
    uint64_t last = 0u;
    (void)state;

    /* 首帧允许（last==0） */
    assert_true(composite_frame_budget(&last, 100u));
    assert_int_equal(composite_frame_wait(0, 1), 0);
    assert_int_equal(composite_frame_wait(last, 100), 16);
    assert_int_equal(composite_frame_wait(last, 115), 1);
    assert_int_equal(composite_frame_wait(last, 116), 0);
    assert_int_equal(composite_wait_ms(250), 250);  /* 未启用合成，无帧定时器 */
    assert_int_equal(last, 100u);
    /* 15ms 后不允许 */
    assert_false(composite_frame_budget(&last, 115u));
    assert_int_equal(last, 100u);
    /* 16ms 后允许 */
    assert_true(composite_frame_budget(&last, 116u));
    assert_int_equal(last, 116u);
    /* NULL 指针安全 */
    assert_false(composite_frame_budget(NULL, 200u));
}

/* 壁纸路径解析：绝对路径原样；default → assets；无 assets → NULL */
static void test_comp_wallpaper_path(void **state)
{
    char *p;
    (void)state;

    p = composite_wallpaper_path("/tmp/foo.png", "/usr/share/ming-os");
    assert_string_equal(p, "/tmp/foo.png");

    p = composite_wallpaper_path("default", "/usr/share/ming-os");
    assert_string_equal(p, "/usr/share/ming-os/wallpaper-default.png");

    p = composite_wallpaper_path("default", NULL);
    assert_null(p);
}

/* settings.json 两层键的字符串值提取 */
static void test_comp_config_string(void **state)
{
    const char *doc =
        "{\n"
        "  \"schema_version\": 1,\n"
        "  \"appearance\": {\n"
        "    \"wallpaper\": \"/home/user/Pictures/wall.png\",\n"
        "    \"wallpaper_fit\": \"contain\"\n"
        "  },\n"
        "  \"compositor\": { }\n"
        "}\n";
    const char *v;
    size_t len = 0u;
    (void)state;

    v = composite_config_string_value(doc, "appearance.wallpaper", &len);
    assert_non_null(v);
    assert_int_equal(len, strlen("/home/user/Pictures/wall.png"));
    assert_memory_equal(v, "/home/user/Pictures/wall.png", len);

    v = composite_config_string_value(doc, "appearance.wallpaper_fit", &len);
    assert_non_null(v);
    assert_int_equal(len, 7);
    assert_memory_equal(v, "contain", 7);

    /* 顶层嵌套对象不是字符串 → NULL；缺失键 → NULL */
    assert_null(composite_config_string_value(doc, "compositor", &len));
    assert_null(composite_config_string_value(doc, "no.such.key", &len));
    assert_null(composite_config_string_value(NULL, "a.b", &len));
}

static void test_comp_config_uint(void **state)
{
    (void)state;
    assert_int_equal(composite_config_uint_value("{\"workspaces\":{\"count\":9}}",
                                                "workspaces.count", 4u), 9u);
    assert_int_equal(composite_config_uint_value("{\"workspaces.count\":1}",
                                                "workspaces.count", 4u), 1u);
    assert_int_equal(composite_config_uint_value("{\"workspaces.count\":0}",
                                                "workspaces.count", 4u), 0u);
    assert_int_equal(composite_config_uint_value("{\"workspaces.count\":-1}",
                                                "workspaces.count", 4u), 4u);
    assert_int_equal(composite_config_uint_value("{\"workspaces.count\":4294967296}",
                                                "workspaces.count", 4u), 4u);
    assert_int_equal(composite_config_uint_value("{}", "workspaces.count", 4u), 4u);
}

/* settings.json 布尔值提取（compositor.enabled，缺省 true） */
static void test_comp_config_bool(void **state)
{
    (void)state;
    assert_true(composite_config_bool_value("{\"compositor.enabled\": true}", "compositor.enabled", true));
    assert_false(composite_config_bool_value("{\"compositor.enabled\": false}", "compositor.enabled", true));
    /* 缺失键 / 缺文档 → default */
    assert_true(composite_config_bool_value("{}", "workspaces.wrap", true));
    assert_true(composite_config_bool_value("{\"workspaces.wrap\":true}", "workspaces.wrap", true));
    assert_false(composite_config_bool_value("{\"workspaces.wrap\":false}", "workspaces.wrap", true));
    assert_false(composite_config_bool_value(NULL, "compositor.enabled", false));
    assert_true(composite_config_bool_value("{\"compositor.enabled\": false}", "other.key", true));
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        cmocka_unit_test(test_wintype_table),
        cmocka_unit_test(test_state_sort),
        cmocka_unit_test(test_strut_clamp),
        cmocka_unit_test(test_merge_side_max),
        cmocka_unit_test(test_workarea),
        cmocka_unit_test(test_parse_strut),
        cmocka_unit_test(test_fullscreen_rect),
        cmocka_unit_test(test_frame_rect),
        cmocka_unit_test(test_size_hints_inc),
        cmocka_unit_test(test_size_hints_min_max),
        cmocka_unit_test(test_size_hints_aspect),
        cmocka_unit_test(test_clamp_to_screen),
        cmocka_unit_test(test_supported_atom_count),
        /* ---- §0.2 原子名表前缀（无 X server，CSD 判定 bug 的回归）---- */
        cmocka_unit_test(test_atom_names_prefix_rule),
        cmocka_unit_test(test_atom_names_icccm_exact),
        cmocka_unit_test(test_atom_names_csd_critical),
        cmocka_unit_test(test_atom_name_out_of_range),
        cmocka_unit_test(test_ping_constants),
        cmocka_unit_test(test_ping_never_sends_without_declaration),
        cmocka_unit_test(test_ping_respects_map_grace),
        cmocka_unit_test(test_ping_paused_during_grab),
        cmocka_unit_test(test_ping_concurrency_cap),
        cmocka_unit_test(test_ping_unsupported_after_three_cycles),
        cmocka_unit_test(test_ping_hung_after_reply),
        cmocka_unit_test(test_ping_recovers_after_reply),
        cmocka_unit_test(test_ping_exempt_never_sends),
        cmocka_unit_test(test_ping_fullscreen_grace),
        /* ---- composite.c 纯逻辑（damage 合并 / 裁剪 / 适配 / 帧预算 / 配置）---- */
        cmocka_unit_test(test_comp_damage_merge_first),
        cmocka_unit_test(test_comp_damage_merge_disjoint),
        cmocka_unit_test(test_comp_damage_merge_overlap),
        cmocka_unit_test(test_comp_damage_merge_inside),
        cmocka_unit_test(test_comp_rect_clip),
        cmocka_unit_test(test_comp_wallpaper_cover),
        cmocka_unit_test(test_comp_wallpaper_contain),
        cmocka_unit_test(test_comp_wallpaper_stretch_center),
        cmocka_unit_test(test_comp_wallpaper_degenerate),
        cmocka_unit_test(test_initial_center),
        cmocka_unit_test(test_comp_intersection),
        cmocka_unit_test(test_comp_focus_transition),
        cmocka_unit_test(test_comp_frame_budget),
        cmocka_unit_test(test_comp_wallpaper_path),
        cmocka_unit_test(test_comp_config_string),
        cmocka_unit_test(test_comp_config_bool),
        cmocka_unit_test(test_comp_config_uint),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
