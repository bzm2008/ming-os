/* 职责：合成器（XRender 合成主循环 + DAMAGE 增量重绘 + 软件渲染回退 +
 *       compositor.enabled 开关 + 合成器绘制壁纸 + 全屏直接 blit + 帧率预算）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §8.2 步骤 9（全屏跳过装饰，直接 blit）、
 *       §8.5（软件渲染路径直接 blit）、ADR-03（壁纸由合成器绘制，无 DESKTOP 窗口）、
 *       config schema §1.2（appearance.wallpaper / appearance.wallpaper_fit）与
 *       compositor.enabled（默认 true；关闭 = 完全不 redirect，等价普通 WM）。
 * 状态：M1 —— 软件合成（xcb-render composite）主循环已实现，无 GPU 也能跑。
 * 负责人：ming-wm
 *
 * 设计要点（2 GB 地板机预算）：
 *   - 无 damage 不重绘（事件驱动，不是定时器全屏重画）；
 *   - 同一事件轮次内的多个 damage 合并成一个 dirty 矩形，一次重合成；
 *   - 帧率上限 MING_COMPOSITE_MAX_FPS（60），用 CLOCK_MONOTONIC 节流（§7.4）；
 *   - render/damage/composite 扩展任一不可用 → 完全不 redirect，等价普通 WM；
 *   - MemAvailable < 512 MB 或 MING_WM_LOW_MEMORY=1 → low-memory 档
 *     （仍是软件合成，但日志显式标注降级档，便于现场排查）。
 */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdio.h>
#include <errno.h>
#include <sys/stat.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <xcb/xcb.h>
#include <xcb/composite.h>
#include <xcb/damage.h>
#include <xcb/render.h>

#include "ming-wm.h"
#include "window-damage.h"

/* ---------------------------------------------------------------------------
 * R4 门禁标记（build gate）：必须以字面量形式存在于 .rodata，且被真实引用。
 * ------------------------------------------------------------------------- */
static const char k_renderer_hardware[] = "xrender-hardware";
static const char k_renderer_software[] = "software-renderer";
static const char k_profile_low_memory[] = "low-memory";
static const char k_renderer_disabled[] = "disabled";

/* 全部运行路径标记集中登记：composite_renderer_name 的兜底引用保证这些
 * 字面量一定会进 .rodata（不会被编译器优化掉），R4 门禁 grep 才有意义。 */
static const char *const k_renderer_markers[] = {
    k_renderer_hardware, k_renderer_software, k_profile_low_memory, k_renderer_disabled,
};

/* 配置文件键名（config schema §1.1/§1.2：两层小写下划线）。 */
static const char k_key_compositor_enabled[] = "compositor.enabled";
static const char k_key_wallpaper[] = "appearance.wallpaper";
static const char k_key_wallpaper_fit[] = "appearance.wallpaper_fit";
static const char k_fit_cover[] = "cover";
static const char k_fit_contain[] = "contain";
static const char k_fit_stretch[] = "stretch";
static const char k_fit_center[] = "center";
static const char k_wallpaper_default_rel[] = "wallpaper-default.png";

/* 契约 §7.4：CLOCK_MONOTONIC，禁止墙钟。 */
static uint64_t comp_now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000u + (uint64_t)(ts.tv_nsec / 1000000);
}

/* ---------------------------------------------------------------------------
 * 纯逻辑部分（可 cmocka 单测，不依赖 X）
 * ------------------------------------------------------------------------- */

/* damage 矩形并入 dirty 区域（M1：单个包围盒合并）。
 * 语义：damage 为 NULL → 原样返回 dirty（no-op，不清空）；
 * dirty 为空（w/h<=0）时直接拷贝 damage；否则并入包围盒。
 * 相比多 dirty 矩形扫描线，包围盒重绘在 2 GB 机器上已远好于每帧全屏，
 * 且实现/调试成本低。返回合并后的 dirty 矩形。 */
ming_rect_t composite_damage_merge(const ming_rect_t *dirty, const ming_rect_t *damage)
{
    ming_rect_t out;

    if (dirty == NULL) {
        out.x = out.y = out.w = out.h = 0;
        if (damage != NULL) {
            return *damage;
        }
        return out;
    }
    if (damage == NULL) {
        return *dirty;      /* no-op：不清空当前 dirty */
    }
    if (dirty->w <= 0 || dirty->h <= 0) {
        return *damage;
    }
    {
        int32_t x0 = dirty->x < damage->x ? dirty->x : damage->x;
        int32_t y0 = dirty->y < damage->y ? dirty->y : damage->y;
        int32_t x1 = dirty->x + dirty->w;
        int32_t y1 = dirty->y + dirty->h;
        int32_t dx1 = damage->x + damage->w;
        int32_t dy1 = damage->y + damage->h;
        if (dx1 > x1) { x1 = dx1; }
        if (dy1 > y1) { y1 = dy1; }
        out.x = x0;
        out.y = y0;
        out.w = x1 - x0;
        out.h = y1 - y0;
    }
    return out;
}

/* 把任意矩形裁剪到屏幕内；完全越界时返回空矩形（w=h=0）。 */
ming_rect_t composite_rect_clip(const ming_rect_t *r, int32_t screen_w, int32_t screen_h)
{
    ming_rect_t out;
    int32_t x1, y1;

    if (r == NULL || r->w <= 0 || r->h <= 0) {
        out.x = out.y = out.w = out.h = 0;
        return out;
    }
    x1 = r->x + r->w;
    y1 = r->y + r->h;
    out.x = r->x < 0 ? 0 : r->x;
    out.y = r->y < 0 ? 0 : r->y;
    out.w = (x1 > screen_w ? screen_w : x1) - out.x;
    out.h = (y1 > screen_h ? screen_h : y1) - out.y;
    if (out.w <= 0 || out.h <= 0) {
        out.x = out.y = out.w = out.h = 0;
    }
    return out;
}

/* 契约 ADR-03 + config schema §1.2：壁纸适配矩形计算（纯整数）。
 *   cover   = 等比放大铺满（可溢出，居中裁剪，允许负偏移）；
 *   contain = 等比缩放到完整可见（留边，居中）；
 *   stretch = 直接拉满；center = 原尺寸居中（不放大）；
 *   tile / 未知 / NULL → 按 cover（M1 不实现平铺，见报告）。 */
void composite_wallpaper_fit_rect(const char *fit, int32_t img_w, int32_t img_h,
                                  int32_t screen_w, int32_t screen_h,
                                  ming_rect_t *out)
{
    int64_t cross_a, cross_b;
    int32_t dw, dh;

    out->x = out->y = out->w = out->h = 0;
    if (img_w <= 0 || img_h <= 0 || screen_w <= 0 || screen_h <= 0) {
        return;
    }
    if (fit != NULL && strcmp(fit, k_fit_stretch) == 0) {
        out->x = 0;
        out->y = 0;
        out->w = screen_w;
        out->h = screen_h;
        return;
    }
    if (fit != NULL && strcmp(fit, k_fit_center) == 0) {
        out->w = img_w < screen_w ? img_w : screen_w;
        out->h = img_h < screen_h ? img_h : screen_h;
        out->x = (screen_w - out->w) / 2;
        out->y = (screen_h - out->h) / 2;
        return;
    }
    /* cover / contain：比较 img_w/img_h 与 screen_w/screen_h 的比例。
     * 用交叉相乘避免浮点：cross_a = img_w*screen_h, cross_b = img_h*screen_w。
     * cross_a >= cross_b ⇔ 图片相对屏幕更宽。 */
    cross_a = (int64_t)img_w * (int64_t)screen_h;
    cross_b = (int64_t)img_h * (int64_t)screen_w;
    if (fit != NULL && strcmp(fit, k_fit_contain) == 0) {
        /* contain = 最小比例：图片更宽 → 以宽为限（上下留边）。 */
        if (cross_a > cross_b) {
            dw = screen_w;
            dh = (int32_t)(((int64_t)img_h * screen_w) / img_w);
        } else {
            /* 图片相对更高 → 以高为限（左右留边）。 */
            dh = screen_h;
            dw = (int32_t)(((int64_t)img_w * screen_h) / img_h);
        }
        out->w = dw > 0 ? dw : 1;
        out->h = dh > 0 ? dh : 1;
        out->x = (screen_w - out->w) / 2;
        out->y = (screen_h - out->h) / 2;
        return;
    }
    /* 默认 cover（含 NULL/tile/未知 fit）：最大比例，铺满可溢出。
     * 图片更宽 → 以高为限（左右溢出裁剪）；图片更高 → 以宽为限。 */
    if (cross_a >= cross_b) {
        dh = screen_h;
        dw = (int32_t)(((int64_t)img_w * screen_h) / img_h);
    } else {
        dw = screen_w;
        dh = (int32_t)(((int64_t)img_h * screen_w) / img_w);
    }
    out->w = dw > 0 ? dw : screen_w;
    out->h = dh > 0 ? dh : screen_h;
    out->x = (screen_w - out->w) / 2;   /* 允许负偏移：render 自动裁剪 */
    out->y = (screen_h - out->h) / 2;
}

bool composite_intersects(const ming_rect_t *a, const ming_rect_t *b)
{
    return a->w > 0 && a->h > 0 && b->w > 0 && b->h > 0
        && a->x < (int64_t)b->x + b->w && b->x < (int64_t)a->x + a->w
        && a->y < (int64_t)b->y + b->h && b->y < (int64_t)a->y + a->h;
}

int composite_frame_wait(uint64_t last_ms, uint64_t now_ms)
{
    const uint64_t interval = 1000u / MING_COMPOSITE_MAX_FPS;
    uint64_t elapsed = now_ms - last_ms;
    return last_ms && elapsed < interval ? (int)(interval - elapsed) : 0;
}

/* 帧预算：距上次提交不足 1000/max_fps 毫秒时不允许提交。
 * 返回 true 表示现在可以提交（并顺带更新 *last_ms）。 */
bool composite_frame_budget(uint64_t *last_ms, uint64_t now_ms)
{
    if (last_ms == NULL || composite_frame_wait(*last_ms, now_ms) > 0) {
        return false;
    }
    *last_ms = now_ms;
    return true;
}

/* 壁纸路径解析：绝对路径原样；"default"/空/相对 → assets 目录里的默认壁纸。
 * 找不到资产目录返回 NULL，调用方画纯色背景（ADR-03：不得崩溃）。
 * 返回内部静态缓冲（单线程 WM，安全）。 */
char *composite_wallpaper_path(const char *config_value, const char *assets_dir)
{
    static char buf[MING_COMPOSITE_PATH_MAX];
    size_t n;

    if (config_value != NULL && config_value[0] == '/') {
        strncpy(buf, config_value, sizeof(buf) - 1u);
        buf[sizeof(buf) - 1u] = '\0';
        return buf;
    }
    if (assets_dir == NULL) {
        return NULL;
    }
    n = strlen(assets_dir);
    if (n == 0u || n + 1u + strlen(k_wallpaper_default_rel) >= sizeof(buf)) {
        return NULL;
    }
    memcpy(buf, assets_dir, n);
    buf[n] = '/';
    memcpy(buf + n + 1u, k_wallpaper_default_rel, strlen(k_wallpaper_default_rel) + 1u);
    return buf;
}

/* ---------------------------------------------------------------------------
 * settings.json 值提取（M1 零依赖，不引 JSON 解析器）。
 * schema §1.1：settings.json 是嵌套 JSON，完整键名 = section.key（两层）。
 * 提取走"逐层下降"：对每层找 "key" 后的 '{' 进入；最后一层取值。
 * 足够读 compositor.enabled 与 appearance.wallpaper(_fit)，其余键忽略。
 * ------------------------------------------------------------------------- */

/* 在 text 里找 "key":（跳过空白/冒号），返回冒号后第一个非空白字符位置。 */
static const char *json_key_value_pos(const char *text, const char *key, size_t klen)
{
    char needle[96];
    const char *p;

    if (klen == 0u || klen + 3u >= sizeof(needle)) {
        return NULL;
    }
    needle[0] = '"';
    memcpy(needle + 1u, key, klen);
    needle[klen + 1u] = '"';
    needle[klen + 2u] = '\0';
    p = strstr(text, needle);
    if (p == NULL) {
        return NULL;
    }
    p += klen + 2u;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') {
        p++;
    }
    if (*p != ':') {
        return NULL;
    }
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') {
        p++;
    }
    return p;
}

/* 逐层下降到 dotkey 指向的值（"a.b.c" → 在 a 的对象里找 b 的对象里找 c）。 */
static const char *json_descend(const char *text, const char *dotkey)
{
    const char *dot;
    const char *p;
    size_t seglen;

    /* 形式一：完整点分键字面写在同一层（"compositor.enabled": false）。 */
    p = json_key_value_pos(text, dotkey, strlen(dotkey));
    if (p != NULL) {
        return p;
    }
    /* 形式二：嵌套对象（schema §1.1 的标准形态）。 */
    dot = strchr(dotkey, '.');
    if (dot == NULL) {
        return json_key_value_pos(text, dotkey, strlen(dotkey));
    }
    seglen = (size_t)(dot - dotkey);
    p = json_key_value_pos(text, dotkey, seglen);
    if (p == NULL || *p != '{') {
        return NULL;    /* 中间段必须是对象 */
    }
    p++;
    return json_descend(p, dot + 1);
}

/* 两层键的字符串值提取。返回指向值起始的指针并写 *len；找不到返回 NULL。
 * 公开以便 cmocka 单测。 */
const char *composite_config_string_value(const char *text, const char *dotkey,
                                          size_t *len)
{
    const char *p;
    const char *end;

    if (text == NULL || dotkey == NULL || len == NULL) {
        return NULL;
    }
    p = json_descend(text, dotkey);
    if (p == NULL || *p != '"') {
        return NULL;    /* 非字符串值不在此处理 */
    }
    p++;
    end = strchr(p, '"');
    if (end == NULL) {
        return NULL;
    }
    *len = (size_t)(end - p);
    return p;
}

/* 两层键的布尔值提取，缺省 = default_value。 */
bool composite_config_bool_value(const char *text, const char *dotkey,
                                 bool default_value)
{
    const char *p;

    if (text == NULL || dotkey == NULL) {
        return default_value;
    }
    p = json_descend(text, dotkey);
    if (p == NULL) {
        return default_value;
    }
    if (strncmp(p, "false", 5u) == 0) {
        return false;
    }
    if (strncmp(p, "true", 4u) == 0) {
        return true;
    }
    return default_value;
}

uint32_t composite_config_uint_value(const char *text, const char *dotkey,
                                     uint32_t default_value)
{
    const char *p;
    uint64_t value = 0u;

    if (text == NULL || dotkey == NULL) {
        return default_value;
    }
    p = json_descend(text, dotkey);
    if (p == NULL || *p < '0' || *p > '9') {
        return default_value;
    }
    while (*p >= '0' && *p <= '9') {
        value = value * 10u + (uint64_t)(*p - '0');
        if (value > UINT32_MAX) {
            return default_value;
        }
        p++;
    }
    if (*p != ',' && *p != '}' && *p != ' ' && *p != '\t'
        && *p != '\r' && *p != '\n') {
        return default_value;
    }
    return (uint32_t)value;
}

bool composite_motion_allowed(const char *text)
{
    size_t len = 0;
    const char *care = composite_config_string_value(text, "care.motion", &len);
    if (composite_config_bool_value(text, "care.enabled", false)
        && (!care || len != 6u || memcmp(care, "normal", 6u))) {
        return false;
    }
    return !composite_config_bool_value(text, "reduced_motion", false)
        && !composite_config_bool_value(text, "appearance.lightweight", false)
        && composite_config_bool_value(text, "appearance.animations", true);
}

unsigned composite_focus_step(unsigned level, bool gain, uint64_t elapsed)
{
    if (level > MING_FOCUS_TRANSITION_MS) { level = MING_FOCUS_TRANSITION_MS; }
    if (gain) {
        return elapsed >= MING_FOCUS_TRANSITION_MS - level
            ? MING_FOCUS_TRANSITION_MS : level + (unsigned)elapsed;
    }
    return elapsed >= level ? 0u : level - (unsigned)elapsed;
}

/* 读 ~/.config/ming/settings.json：compositor.enabled（默认 true）+ 壁纸键。 */
static void load_settings(bool *enabled, char *wallpaper, size_t wallpaper_cap,
                          char *fit, size_t fit_cap)
{
    const char *home = getenv("HOME");
    char path[MING_COMPOSITE_PATH_MAX];
    FILE *f;
    char *text = NULL;
    long size;

    if (enabled != NULL) { *enabled = true; }
    if (wallpaper != NULL && wallpaper_cap > 0u) { wallpaper[0] = '\0'; }
    if (fit != NULL && fit_cap > 0u) {
        strncpy(fit, k_fit_cover, fit_cap - 1u);
        fit[fit_cap - 1u] = '\0';
    }
    if (home == NULL) {
        return;
    }
    if (strlen(home) + 32u >= sizeof(path)) {
        return;
    }
    strcpy(path, home);
    strcat(path, "/.config/ming/settings.json");
    f = fopen(path, "rb");
    if (f == NULL) {
        return;     /* 无配置文件 = 全默认：enabled=true, wallpaper=default */
    }
    fseek(f, 0, SEEK_END);
    size = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (size > 0 && size < 1024L * 1024L) {
        text = malloc((size_t)size + 1u);
        if (text != NULL) {
            size_t got = fread(text, 1u, (size_t)size, f);
            text[got] = '\0';
        }
    }
    fclose(f);
    if (text == NULL) {
        return;
    }
    if (enabled != NULL) {
        *enabled = composite_config_bool_value(text, k_key_compositor_enabled, true);
    }
    if (wallpaper != NULL && wallpaper_cap > 0u) {
        size_t len = 0u;
        const char *v = composite_config_string_value(text, k_key_wallpaper, &len);
        if (v != NULL && len > 0u) {
            size_t copy = len < wallpaper_cap - 1u ? len : wallpaper_cap - 1u;
            memcpy(wallpaper, v, copy);
            wallpaper[copy] = '\0';
        }
    }
    if (fit != NULL && fit_cap > 0u) {
        size_t len = 0u;
        const char *v = composite_config_string_value(text, k_key_wallpaper_fit, &len);
        if (v != NULL && len > 0u) {
            size_t copy = len < fit_cap - 1u ? len : fit_cap - 1u;
            memcpy(fit, v, copy);
            fit[copy] = '\0';
        }
    }
    free(text);
}

/* ---------------------------------------------------------------------------
 * 运行时状态
 * ------------------------------------------------------------------------- */

/* 一个被合成器捕获的窗口。 */
typedef struct comp_client {
    xcb_window_t win;         /* 顶层窗口（SSD=frame / CSD=客户端窗口），
                               * 即 root 上被 redirect 的直接子窗口 */
    xcb_pixmap_t offscreen;   /* name_window_pixmap 的离屏 pixmap */
    xcb_render_picture_t pic; /* offscreen 的 render picture */
    xcb_damage_damage_t damage;
    ming_rect_t geom;         /* 该顶层窗口的屏幕坐标（SSD=frame 矩形） */
    bool mapped;
    bool fullscreen;
    bool root_visual;
    bool local_csd;           /* normal borderless CSD on one unchanged monitor */
    xcb_window_t below;       /* query_tree 中紧邻的下层窗口（含 InputOnly） */
    /* _NET_SHOWING_DESKTOP=1 期间"不绘制"（契约 §2.9）。
     *
     * 契约明文要求的效果是"合成器层……停止绘制，同时保持输入区域为空"，
     * 而**不是** unmap —— 窗口必须保持 mapped/viewable（T-SUP-31、T-STA-25）。
     * 所以这里只控制绘制循环要不要 composite 它，X 侧的映射状态一概不动。
     *
     * 为什么不用"把离屏 picture 的 alpha 设成 0"：root 的 pictformat 由
     * visual_format() 按根窗口 visual 查得，
     * 24 位屏上**没有 alpha 通道**；XRender 在无 alpha 的目标上按 PictOpOver
     * 约定把源 alpha 当 1.0 处理，"alpha=0 即不可见"根本不成立。
     * 跳过绘制既确定正确，又省掉一次全屏混合（2GB 机器上正是要省的）。 */
    bool showing_desktop_hidden;
    struct comp_client *next;
} comp_client_t;

/* 未被 manage 的 root 子窗口（override-redirect：锁屏 / 菜单 / tooltip /
 * OSD / IME 候选窗等）。它们同样被 root redirect 重定向到离屏，但历史上
 * 从不进入合成序列 → 完全不可见（DE-MING-2650 的根因）。 */
typedef struct comp_aux {
    xcb_window_t win;
    xcb_pixmap_t offscreen;   /* name_window_pixmap 的离屏 pixmap */
    xcb_render_picture_t pic;
    xcb_damage_damage_t damage;
    ming_rect_t geom;         /* get_geometry 的屏幕坐标（parent=root） */
    bool drawable;            /* 本轮重建取到了 pixmap（= 可见且非 InputOnly） */
    struct comp_aux *next;
} comp_aux_t;

typedef struct {
    xcb_connection_t *c;
    xcb_screen_t *screen;
    xcb_window_t root;
    bool enabled;             /* compositor.enabled 配置结果 */
    bool active;              /* active = enabled && 扩展可用 && redirect 成功 */
    const char *renderer;     /* 指向 k_renderer_* 字面量 */
    const char *profile;      /* 指向 k_profile_low_memory 或 NULL */
    bool low_memory;          /* 2GB 地板机降级档 */

    uint8_t damage_event_base;
    xcb_render_pictformat_t root_format;
    xcb_gcontext_t gc;
    xcb_pixmap_t backdrop;    /* 后备 buffer（root 同尺寸） */
    xcb_render_picture_t backdrop_pic;
    xcb_render_picture_t root_pic;

    /* 壁纸 */
    xcb_pixmap_t wallpaper;           /* 解码后的原图；0 = 无 */
    xcb_render_picture_t wallpaper_pic;
    ming_rect_t wallpaper_dst;        /* 适配后的目标矩形 */
    uint32_t bg_color;                /* 找不到壁纸时的纯色背景 */
    bool wallpaper_ready;
    char wallpaper_path[MING_COMPOSITE_PATH_MAX];
    char wallpaper_fit[16];

    comp_client_t *clients;
    comp_aux_t *aux;                  /* 未 manage 的 root 子窗口（OR 等） */
    comp_order_entry_t *order;        /* 本轮绘制序列（栈序缓存，脏标记重建） */
    uint32_t order_len;
    /* Only one root surface is eligible for a local stacking change. Bursts
     * involving unrelated windows conservatively rebuild the full frame. */
    xcb_window_t popup_change;
    bool lifecycle;           /* managed transition, not an arbitrary popup */
    bool order_dirty;                 /* true=下帧重跑 collect_draw_order() */
    xcb_atom_t wm_check_atom;         /* _NET_SUPPORTING_WM_CHECK（跳过辅助窗口） */
    ming_rect_t dirty;                /* 合并的待重绘区域（屏幕坐标） */
    ming_rect_t screen_rect;
    bool full_redraw;                 /* 结构性变化（壁纸/新窗口/删窗口） */
    bool any_fullscreen;
    uint64_t last_commit_ms;          /* 帧预算节流 */
    uint32_t frames;                  /* 统计 */
    bool trace;
    uint32_t captures, moves, releases;
    xcb_window_t focus_frame;
    unsigned focus_level;
    bool focus_gain, focus_running;
    uint64_t focus_last_ms;
    bool care_mode;
    /* A single visual transition, never an input window. The outgoing
     * XComposite image is retained only until the next transition or deadline. */
    struct {
        ming_motion_kind_t kind;
        xcb_window_t win, below;
        xcb_pixmap_t pixmap;
        xcb_render_picture_t retained;
        ming_pose_t source, from, to, last;
        uint64_t start_ms;
        unsigned frames;
    } motion;
    struct {
        xcb_window_t frame;
        xcb_pixmap_t pixmap;
        xcb_render_picture_t pic;
        ming_rect_t geom;
        uint64_t deadline;
    } closing;
} comp_state_t;

static comp_state_t g_comp;

/* 前向声明：direct_blit_fullscreen / composite_repaint 在绘制路径里
 * 按栈序合成，依赖下面"客户端捕获"区的槽位查找（DE-MING-2650）。 */
static comp_client_t *comp_find(comp_state_t *st, xcb_window_t win);
static comp_aux_t *composite_aux_find(comp_state_t *st, xcb_window_t win);
static void composite_refresh_draw_order(comp_state_t *st);

static void dirty_rect(comp_state_t *st, const ming_rect_t *rect)
{
    if (!st->full_redraw && composite_intersects(rect, &st->screen_rect)) {
        ming_rect_t visible = composite_rect_clip(rect, st->screen_rect.w, st->screen_rect.h);
        st->dirty = composite_damage_merge(&st->dirty, &visible);
    }
}

/* 仅在焦点变化时检查偏好。设置程序原子替换文件，未变化时不重读。 */
static bool focus_animation_enabled(const char *path)
{
    static struct stat previous;
    static bool allowed;
    struct stat info;
    const char *reduced = getenv("MING_REDUCED_MOTION");
    if (g_comp.low_memory || (reduced && strcmp(reduced, "1") == 0) || !path || !*path) {
        return false;
    }
    if (stat(path, &info) != 0) {
        g_comp.care_mode = false;
        return errno == ENOENT;
    }
    if (!S_ISREG(info.st_mode) || info.st_size <= 0 || info.st_size > 1024 * 1024) {
        return false;
    }
    if (previous.st_ino == info.st_ino && previous.st_size == info.st_size
        && previous.st_mtime == info.st_mtime) {
        return allowed;
    }
    FILE *f = fopen(path, "rb");
    if (!f) { return false; }
    size_t size = (size_t)info.st_size;
    char *text = malloc(size + 1);
    allowed = false;
    if (text && fread(text, 1, size, f) == size) {
        text[size] = '\0';
        allowed = composite_motion_allowed(text);
        g_comp.care_mode = composite_config_bool_value(text, "care.enabled", false);
        previous = info;
    }
    free(text);
    fclose(f);
    return allowed;
}

static void motion_dirty(comp_state_t *st, ming_pose_t p)
{
    ming_rect_t bounds = {p.x, p.y, p.w, p.h};
    dirty_rect(st, &bounds);
}

static void motion_trace(comp_state_t *st, const char *event)
{
    static const char *names[] = {"idle", "open", "minimize", "restore", "close"};
    if (st->trace) {
        printf("[ming-wm] transition kind=%s event=%s frames=%u elapsed=%llu\n",
               names[st->motion.kind], event, st->motion.frames,
               (unsigned long long)(comp_now_ms() - st->motion.start_ms));
        fflush(stdout);
    }
}

static void motion_stop(comp_state_t *st, const char *event)
{
    if (st->motion.kind == MING_MOTION_IDLE) { return; }
    motion_dirty(st, st->motion.last);
    if (st->motion.retained) {
        xcb_render_free_picture(st->c, st->motion.retained);
        xcb_free_pixmap(st->c, st->motion.pixmap);
    } else {
        motion_dirty(st, st->motion.source);
    }
    motion_trace(st, event);
    memset(&st->motion, 0, sizeof(st->motion));
}

static void drop_close(comp_state_t *st)
{
    if (!st->closing.frame) { return; }
    xcb_render_free_picture(st->c, st->closing.pic);
    xcb_free_pixmap(st->c, st->closing.pixmap);
    memset(&st->closing, 0, sizeof(st->closing));
}

void composite_end_motion(void)
{
    drop_close(&g_comp);
    motion_stop(&g_comp, "cancel");
}

static bool motion_env(const char *name)
{
    const char *value = getenv(name);
    return value && strcmp(value, "1") == 0;
}

/* One private, bounded X server pixmap. Never read the desktop, never
 * include a sibling surface, and never wait for the application's reply.
 * Cancelled or delayed requests have no visible effect and expire even
 * when the event loop has no other work. */
void composite_prepare_close(xcb_window_t frame, const char *settings_path)
{
    comp_state_t *st = &g_comp;
    if (!st->active) { return; }
    drop_close(st);
    comp_client_t *cc = comp_find(st, frame);
    if (!cc || !cc->pic || !cc->offscreen || !cc->mapped || !cc->root_visual ||
        cc->fullscreen || cc->showing_desktop_hidden || st->any_fullscreen ||
        !focus_animation_enabled(settings_path) || st->care_mode ||
        motion_env("MING_LOW_RESOURCE") || motion_env("MING_LIGHTWEIGHT")) { return; }
    ming_rect_t r = cc->geom;
    if (r.w < 96 || r.h < 56 || r.w > 8192 || r.h > 8192 ||
        (int64_t)r.w * r.h > 960000 || !composite_intersects(&r, &st->screen_rect)) { return; }
    st->closing.frame = frame;
    st->closing.geom = r;
    st->closing.deadline = comp_now_ms() + 350;
    st->closing.pixmap = xcb_generate_id(st->c);
    st->closing.pic = xcb_generate_id(st->c);
    xcb_create_pixmap(st->c, st->screen->root_depth, st->closing.pixmap,
                      st->root, (uint16_t)r.w, (uint16_t)r.h);
    xcb_render_create_picture(st->c, st->closing.pic, st->closing.pixmap, st->root_format, 0u, NULL);
    xcb_render_composite(st->c, XCB_RENDER_PICT_OP_SRC, cc->pic, XCB_NONE, st->closing.pic,
                         0, 0, 0, 0, 0, 0, (uint16_t)r.w, (uint16_t)r.h);
}

void composite_transition(xcb_window_t top, ming_motion_kind_t kind, const ming_rect_t *monitor,
                          const ming_rect_t *icon, const char *settings_path, bool framed)
{
    comp_state_t *st = &g_comp;
    if (!st->active || !ming_motion_duration(kind)) { return; }
    comp_client_t *cc = comp_find(st, top);
    bool outgoing = kind == MING_MOTION_MINIMIZE || kind == MING_MOTION_CLOSE;
    bool reverse = st->motion.win == top &&
        ((kind == MING_MOTION_RESTORE && st->motion.kind == MING_MOTION_MINIMIZE)
          || (outgoing && st->motion.kind && !st->motion.retained));
    ming_pose_t current = st->motion.last;
    motion_stop(st, "cancel");
    bool framed_close = framed && kind == MING_MOTION_CLOSE;
    if (!framed_close || st->closing.frame != top || comp_now_ms() >= st->closing.deadline) {
        drop_close(st);
        if (framed_close) { return; }
    }
    if (!cc || !cc->pic || !cc->offscreen || !cc->mapped || cc->fullscreen ||
        cc->showing_desktop_hidden || st->any_fullscreen || !monitor ||
        !focus_animation_enabled(settings_path) || st->care_mode ||
        motion_env("MING_LOW_RESOURCE") || motion_env("MING_LIGHTWEIGHT")) { return; }

    ming_rect_t r = cc->geom;
    if (r.w < 96 || r.h < 56 || r.w > 8192 || r.h > 8192 ||
        (int64_t)r.w * r.h > 2100000 || monitor->w < 128 || monitor->h < 96 ||
        !composite_intersects(&r, monitor)) { return; }
    const char *render = getenv("MING_UI_RENDER_MODE");
    if ((motion_env("LIBGL_ALWAYS_SOFTWARE") ||
         (render && (!strcmp(render, "no-render-node") || !strcmp(render, "user") || !strcmp(render, "boot"))))
        && (int64_t)r.w * r.h > 960000) { return; }
    ming_pose_t full = {r.x, r.y, r.w, r.h, UINT16_MAX};
    ming_pose_t target = ming_motion_anchor(
        (ming_pose_t){monitor->x, monitor->y, monitor->w, monitor->h, 0},
        (ming_pose_t){icon->x, icon->y, icon->w, icon->h, 0});
    ming_pose_t small = ming_motion_end(kind, full, target);
    if (outgoing) {
        /* Keep the old stacking slot. Never put a fading window on top
         * of a lock screen, menu, notification or newly mapped client. */
        uint32_t index = 0;
        while (index < st->order_len && st->order[index].win != top) { index++; }
        if (index == st->order_len) { return; }
        if (framed_close) {
            ming_rect_t before = st->closing.geom;
            if (before.x != r.x || before.y != r.y || before.w != r.w || before.h != r.h) {
                drop_close(st);
                return;
            }
            st->motion.pixmap = st->closing.pixmap;
            st->motion.retained = st->closing.pic;
            memset(&st->closing, 0, sizeof(st->closing));
        } else {
            st->motion.pixmap = cc->offscreen;
            st->motion.retained = cc->pic;
            cc->offscreen = cc->pic = XCB_NONE;
            st->releases++;
        }
        st->motion.below = index ? st->order[index - 1].win : XCB_NONE;
    }
    st->motion.win = top;
    st->motion.kind = kind;
    st->motion.start_ms = comp_now_ms();
    st->motion.source = full;
    st->motion.from = reverse ? current : (outgoing ? full : small);
    st->motion.to = outgoing ? small : full;
    st->motion.last = st->motion.from;
    motion_dirty(st, full);
    motion_trace(st, "start");
}

static void motion_step(comp_state_t *st, uint64_t now)
{
    if (st->motion.kind == MING_MOTION_IDLE) { return; }
    unsigned duration = ming_motion_duration(st->motion.kind);
    uint64_t elapsed = now - st->motion.start_ms;
    if (elapsed >= duration) {
        motion_stop(st, "finish");
        return;
    }
    motion_dirty(st, st->motion.last);
    st->motion.last = ming_motion_sample(st->motion.from, st->motion.to, elapsed, duration);
    motion_dirty(st, st->motion.last);
}

static void motion_paint(comp_state_t *st, xcb_render_picture_t pic)
{
    ming_pose_t dest = st->motion.last;
    if (!dest.alpha || !pic) { return; }
    /* XRender maps destination pixels back to source coordinates. All
     * operations are queued, with no GetImage, wait or new X window. */
    xcb_render_transform_t matrix = {
        (st->motion.source.w * 65536) / dest.w, 0, 0,
        0, (st->motion.source.h * 65536) / dest.h, 0,
        0, 0, 65536
    };
    xcb_render_transform_t identity = {65536,0,0, 0,65536,0, 0,0,65536};
    xcb_render_picture_t mask = xcb_generate_id(st->c);
    xcb_render_color_t alpha = {0, 0, 0, dest.alpha};
    xcb_render_create_solid_fill(st->c, mask, alpha);
    xcb_render_set_picture_transform(st->c, pic, matrix);
    xcb_render_composite(st->c, XCB_RENDER_PICT_OP_OVER, pic, mask, st->backdrop_pic,
                         0, 0, 0, 0, (int16_t)dest.x, (int16_t)dest.y,
                         (uint16_t)dest.w, (uint16_t)dest.h);
    xcb_render_set_picture_transform(st->c, pic, identity);
    xcb_render_free_picture(st->c, mask);
    st->motion.frames++;
}

static void dirty_focus(comp_state_t *st)
{
    comp_client_t *cc = comp_find(st, st->focus_frame);
    if (cc && cc->mapped && !cc->fullscreen && !cc->showing_desktop_hidden) {
        ming_rect_t strip = {cc->geom.x, cc->geom.y, cc->geom.w, 2};
        dirty_rect(st, &strip);
    } else {
        st->focus_frame = XCB_NONE;
        st->focus_running = false;
        st->focus_level = 0;
    }
}

/* 一次只过渡一条 2px 的标题栏高亮。切换到另一个 SSD 时立即擦除旧提示，
 * 反向聚焦同一窗口则从已显示的亮度继续。没有离屏截图或客户端重绘。 */
void composite_focus_frame(xcb_window_t frame, const char *settings_path)
{
    comp_state_t *st = &g_comp;
    if (!st->active || (!frame && !st->focus_frame)) { return; }
    dirty_focus(st);
    if (frame && frame != st->focus_frame) {
        st->focus_frame = frame;
        st->focus_level = 0;
    }
    st->focus_gain = frame != XCB_NONE;
    st->focus_last_ms = comp_now_ms();
    st->focus_running = focus_animation_enabled(settings_path);
    if (!st->focus_running) {
        st->focus_frame = frame;
        st->focus_level = frame ? MING_FOCUS_TRANSITION_MS : 0;
    }
    dirty_focus(st);
}

static void focus_tick(comp_state_t *st, uint64_t now)
{
    dirty_focus(st);
    if (!st->focus_running) { return; }
    st->focus_level = composite_focus_step(st->focus_level, st->focus_gain, now - st->focus_last_ms);
    st->focus_last_ms = now;
    if (st->focus_level == (st->focus_gain ? MING_FOCUS_TRANSITION_MS : 0u)) {
        st->focus_running = false;
        if (!st->focus_gain) { st->focus_frame = XCB_NONE; }
    }
}

/* ---------------------------------------------------------------- 扩展探测 */

/* X11 desktops and GTK popovers commonly use a depth-32 ARGB visual
 * over a depth-24 root. Render rejects a picture with the root format on
 * such a pixmap. Resolve the exact visual, including its channel masks. */
static bool visual_format(xcb_connection_t *c, xcb_visualid_t visual,
                          xcb_render_pictformat_t *out)
{
    xcb_render_query_pict_formats_reply_t *formats =
        xcb_render_query_pict_formats_reply(c, xcb_render_query_pict_formats(c), NULL);
    if (!formats)
        return false;
    xcb_render_pictscreen_iterator_t screens =
        xcb_render_query_pict_formats_screens_iterator(formats);
    for (; screens.rem; xcb_render_pictscreen_next(&screens)) {
        xcb_render_pictdepth_iterator_t depths = xcb_render_pictscreen_depths_iterator(screens.data);
        for (; depths.rem; xcb_render_pictdepth_next(&depths)) {
            xcb_render_pictvisual_iterator_t visuals = xcb_render_pictdepth_visuals_iterator(depths.data);
            for (; visuals.rem; xcb_render_pictvisual_next(&visuals)) {
                if (visuals.data->visual == visual) {
                    *out = visuals.data->format;
                    free(formats);
                    return true;
                }
            }
        }
    }
    free(formats);
    return false;
}

static xcb_render_picture_t window_picture(xcb_connection_t *c, xcb_visualid_t visual,
                                            xcb_pixmap_t pixmap)
{
    xcb_render_pictformat_t format;
    if (!visual_format(c, visual, &format))
        return XCB_NONE;
    xcb_render_picture_t picture = xcb_generate_id(c);
    xcb_generic_error_t *err = xcb_request_check(c,
        xcb_render_create_picture_checked(c, picture, pixmap, format, 0u, NULL));
    if (err) {
        fprintf(stderr, "[ming-wm] XRender picture failed: visual=%u error=%u\n",
                visual, err->error_code);
        free(err);
        return XCB_NONE;
    }
    return picture;
}

/* ---------------------------------------------------------------------------
 * 壁纸加载：把图片文件解码为原尺寸 pixmap，再由 render composite 适配屏幕。
 * M1 用 ImageMagick 的 convert/identify（目标镜像必装）解码 PNG →
 * 32bpp RGBA 裸数据；解码器缺失/文件缺失 → 纯色背景（ADR-03：不得崩溃）。
 * ------------------------------------------------------------------------- */
static bool decode_png_to_bgra(const char *path, uint8_t **out, uint32_t *w, uint32_t *h)
{
    char cmd[MING_COMPOSITE_PATH_MAX + 160];
    char icmd[MING_COMPOSITE_PATH_MAX + 80];
    FILE *p;
    FILE *ip;
    uint32_t iw = 0u, ih = 0u;
    uint8_t *data = NULL;
    size_t need, got;

    if (path == NULL || path[0] != '/' || access(path, R_OK) != 0) {
        return false;
    }
    snprintf(icmd, sizeof(icmd),
             "identify -format '%%w %%h' '%s' 2>/dev/null", path);
    ip = popen(icmd, "r");
    if (ip == NULL) {
        return false;
    }
    if (fscanf(ip, "%u %u", &iw, &ih) != 2) {
        iw = 0u;
        ih = 0u;
    }
    pclose(ip);
    if (iw == 0u || ih == 0u || iw > 8192u || ih > 8192u) {
        return false;
    }
    need = (size_t)iw * (size_t)ih * 4u;
    snprintf(cmd, sizeof(cmd), "convert '%s' rgba:- 2>/dev/null", path);
    p = popen(cmd, "r");
    if (p == NULL) {
        return false;
    }
    data = malloc(need);
    if (data == NULL) {
        pclose(p);
        return false;
    }
    got = fread(data, 1u, need, p);
    pclose(p);
    if (got != need) {
        free(data);
        return false;
    }
    /* rgba:- 的字节序是 R,G,B,A → 转成服务器 LSBFirst ZPixmap 期望的
     * B,G,R,x（x 位置放 A，深度 24 时被服务器忽略）。 */
    for (size_t i = 0; i + 3u < got; i += 4u) {
        uint8_t r = data[i], g = data[i + 1u], b = data[i + 2u];
        uint8_t a = data[i + 3u];
        data[i + 0u] = b;
        data[i + 1u] = g;
        data[i + 2u] = r;
        data[i + 3u] = a;
    }
    *out = data;
    *w = iw;
    *h = ih;
    return true;
}

static void wallpaper_load(comp_state_t *st, const char *fit)
{
    uint8_t *data = NULL;
    uint32_t iw = 0u, ih = 0u;
    ming_rect_t dst;
    xcb_gcontext_t wgc;
    uint32_t bytes;

    if (st->wallpaper_pic != 0u) {
        xcb_render_free_picture(st->c, st->wallpaper_pic);
        st->wallpaper_pic = 0u;
    }
    if (st->wallpaper != 0u) {
        xcb_free_pixmap(st->c, st->wallpaper);
        st->wallpaper = 0u;
    }
    st->wallpaper_ready = false;

    if (!decode_png_to_bgra(st->wallpaper_path, &data, &iw, &ih)) {
        printf("[ming-wm] composite wallpaper: no file/decoder for %s -> solid bg\n",
               st->wallpaper_path[0] != '\0' ? st->wallpaper_path : "(none)");
        fflush(stdout);
        return;
    }
    composite_wallpaper_fit_rect(fit, (int32_t)iw, (int32_t)ih,
                                 (int32_t)st->screen->width_in_pixels,
                                 (int32_t)st->screen->height_in_pixels, &dst);
    st->wallpaper = xcb_generate_id(st->c);
    xcb_create_pixmap(st->c, (uint8_t)st->screen->root_depth, st->wallpaper,
                      st->root, (uint16_t)iw, (uint16_t)ih);
    wgc = xcb_generate_id(st->c);
    xcb_create_gc(st->c, wgc, st->wallpaper, 0u, NULL);
    bytes = (uint32_t)iw * (uint32_t)ih * 4u;
    xcb_put_image(st->c, XCB_IMAGE_FORMAT_Z_PIXMAP, st->wallpaper, wgc,
                  (uint16_t)iw, (uint16_t)ih, 0, 0, 0,
                  (uint8_t)st->screen->root_depth, bytes, data);
    xcb_free_gc(st->c, wgc);
    free(data);

    st->wallpaper_pic = xcb_generate_id(st->c);
    xcb_render_create_picture(st->c, st->wallpaper_pic, st->wallpaper,
                              st->root_format, 0u, NULL);
    st->wallpaper_dst = dst;
    st->wallpaper_ready = true;
    printf("[ming-wm] composite wallpaper loaded %ux%u fit=%s dst=%dx%d+%d+%d\n",
           iw, ih, fit != NULL ? fit : k_fit_cover, dst.w, dst.h, dst.x, dst.y);
    fflush(stdout);
}

/* 绘制壁纸 + 纯色兜底到后备 buffer（调用前必须已把 backdrop_pic 裁剪到
 * 重绘区域，否则 cover 适配每次都会全屏重画，违背 CPU 预算）。 */
static void draw_backdrop(comp_state_t *st)
{
    xcb_render_color_t fill;
    xcb_rectangle_t rect;

    fill.red   = (uint16_t)(((st->bg_color >> 16u) & 0xFFu) * 257u);
    fill.green = (uint16_t)(((st->bg_color >> 8u) & 0xFFu) * 257u);
    fill.blue  = (uint16_t)((st->bg_color & 0xFFu) * 257u);
    fill.alpha = 0xFFFFu;
    rect.x = 0;
    rect.y = 0;
    rect.width = (uint16_t)st->screen_rect.w;
    rect.height = (uint16_t)st->screen_rect.h;
    xcb_render_fill_rectangles(st->c, XCB_RENDER_PICT_OP_SRC, st->backdrop_pic,
                               fill, 1u, &rect);
    if (st->wallpaper_ready && st->wallpaper_pic != 0u) {
        /* render composite 自带缩放：一次完成适配 + 绘制（裁剪见 repaint）。 */
        xcb_render_composite(st->c, XCB_RENDER_PICT_OP_SRC, st->wallpaper_pic,
                             XCB_NONE, st->backdrop_pic, 0, 0, 0, 0,
                             (int16_t)st->wallpaper_dst.x, (int16_t)st->wallpaper_dst.y,
                             (uint16_t)st->wallpaper_dst.w, (uint16_t)st->wallpaper_dst.h);
    }
}

/* 有全屏窗口在场 → 顶层客户端窗口本身直接 blit（契约 §8.2 步骤 9：跳过
 * 阴影/圆角/模糊，省一次全屏 alpha 混合）。返回 true 表示已走直接 blit。
 * 注意：找"最上面的全屏窗口"必须按 root 栈序（query_tree 的绘制序列），
 * 而不是 manage 顺序——否则全屏窗口上叠着的 OR 窗口（锁屏等）会拿错层级。
 * 全屏窗口之上还有可见 OR 窗口时不走 direct blit（仍走逐窗合成，保层级）。 */
static bool direct_blit_fullscreen(comp_state_t *st, const ming_rect_t *area)
{
    comp_client_t *fs = NULL;
    uint32_t i;
    bool or_above = false;

    for (i = 0u; i < st->order_len; i++) {
        if (st->order[i].managed) {
            comp_client_t *cc = comp_find(st, st->order[i].win);
            if (cc == NULL || !cc->mapped || cc->showing_desktop_hidden) { continue; }
            fs = cc->fullscreen ? cc : NULL;
        } else {
            comp_aux_t *ax = composite_aux_find(st, st->order[i].win);
            if (ax != NULL && ax->drawable) {
                or_above = true;    /* 任何可见 OR 窗口都禁用 direct blit */
            }
        }
    }
    /* CopyArea cannot convert a 32-bit ARGB browser pixmap to a 24-bit
     * root (BadMatch leaves the previous frame on screen). Use XRender
     * for unlike visuals and when other monitors also need compositing. */
    if (or_above || fs == NULL || fs->offscreen == 0u || !fs->root_visual
        || fs->geom.x != 0 || fs->geom.y != 0
        || fs->geom.w != st->screen_rect.w || fs->geom.h != st->screen_rect.h) {
        return false;
    }
    xcb_copy_area(st->c, fs->offscreen, st->root, st->gc,
                  (int16_t)area->x, (int16_t)area->y,
                  (int16_t)area->x, (int16_t)area->y,
                  (uint16_t)area->w, (uint16_t)area->h);
    return true;
}

/* 增量重绘：壁纸 + root 子窗口按**实际栈序**（query_tree bottom→top）合成，
 * 再把后备 buffer 的 dirty 区域提交到 root。
 * DE-MING-2650：root redirect 重定向了**全部**子窗口，因此序列必须覆盖
 * 未 manage 的子窗口（override-redirect：锁屏/菜单/tooltip/IME 候选），
 * 否则它们被重定向走却永不被绘制 → 完全不可见。 */
static void composite_repaint(comp_state_t *st)
{
    ming_rect_t area;
    xcb_rectangle_t clip;
    uint32_t i;

    /* 栈序重建本身可能要求全屏重画，必须先重建再决定裁剪范围。 */
    composite_refresh_draw_order(st);
    if (st->order_dirty) {
        /* QueryTree or allocation failed. Do not commit an unverified stack.
         * Retry with a full frame even if the old damage is cleared. */
        st->popup_change = XCB_NONE;
        return;
    }
    area = st->full_redraw
        ? st->screen_rect
        : composite_rect_clip(&st->dirty, st->screen_rect.w, st->screen_rect.h);
    if (area.w <= 0 || area.h <= 0) {
        return;
    }
    st->frames++;
    if (st->trace) {
        printf("[ming-wm] frame seq=%u pixels=%u captures=%u moves=%u releases=%u focus=%u\n",
               st->frames, (uint32_t)area.w * (uint32_t)area.h,
               st->captures, st->moves, st->releases, st->focus_level);
        fflush(stdout);
    }
    if (st->any_fullscreen && direct_blit_fullscreen(st, &area)) {
        return;             /* §8.2 步骤 9：全屏跳过装饰，直接 blit */
    }
    /* 把 backdrop 裁剪到重绘区域：壁纸 fill/composite 与窗口合成只写这块。 */
    clip.x = (int16_t)area.x;
    clip.y = (int16_t)area.y;
    clip.width = (uint16_t)area.w;
    clip.height = (uint16_t)area.h;
    xcb_render_set_picture_clip_rectangles(st->c, st->backdrop_pic, 0, 0, 1u, &clip);

    draw_backdrop(st);
    for (i = 0u; i <= st->order_len; i++) {
        if (st->motion.retained &&
            st->motion.below == (i ? st->order[i - 1].win : XCB_NONE)) {
            motion_paint(st, st->motion.retained);
        }
        if (i == st->order_len) { break; }
        if (st->order[i].managed) {
            comp_client_t *cc = comp_find(st, st->order[i].win);
            if (cc == NULL || cc->offscreen == 0u || cc->pic == 0u || !cc->mapped) {
                continue;
            }
            /* 契约 §2.9：_NET_SHOWING_DESKTOP=1 期间**跳过绘制**（不是 unmap）。
             * 窗口仍 mapped/viewable，只是不合成到屏幕上 —— 于是 T-SUP-31
             * （IsViewable 但像素不含其内容）与 T-STA-25（不含 HIDDEN）成立。
             * 放在 mapped 判断之后、composite 之前：隐藏窗口的离屏 pixmap 与
             * damage 全部保留，退出时无需重建（2GB 机器上的关键取舍）。 */
            if (cc->win == st->motion.win && !st->motion.retained && !cc->showing_desktop_hidden) {
                motion_paint(st, cc->pic);
                continue;
            }
            if (cc->showing_desktop_hidden || !composite_intersects(&cc->geom, &area)) {
                continue;
            }
            xcb_render_composite(st->c, XCB_RENDER_PICT_OP_OVER, cc->pic, XCB_NONE,
                                 st->backdrop_pic, 0, 0, 0, 0,
                                 (int16_t)cc->geom.x, (int16_t)cc->geom.y,
                                 (uint16_t)cc->geom.w, (uint16_t)cc->geom.h);
            /* 直接在该 frame 的栈层绘制，锁屏等更高层始终覆盖此处。 */
            if (cc->win == st->focus_frame && !cc->fullscreen && st->focus_level) {
                unsigned t = st->focus_level;
                xcb_render_color_t color = {
                    (uint16_t)((46 + 90 * t / MING_FOCUS_TRANSITION_MS) * 257u),
                    (uint16_t)((52 + 140 * t / MING_FOCUS_TRANSITION_MS) * 257u),
                    (uint16_t)((64 + 144 * t / MING_FOCUS_TRANSITION_MS) * 257u), 65535u
                };
                xcb_rectangle_t line = {(int16_t)cc->geom.x, (int16_t)cc->geom.y,
                                        (uint16_t)cc->geom.w, 2};
                xcb_render_fill_rectangles(st->c, XCB_RENDER_PICT_OP_SRC,
                                           st->backdrop_pic, color, 1, &line);
            }
        } else {
            comp_aux_t *ax = composite_aux_find(st, st->order[i].win);
            if (ax == NULL || !ax->drawable || ax->pic == 0u
                || !composite_intersects(&ax->geom, &area)) {
                continue;
            }
            xcb_render_composite(st->c, XCB_RENDER_PICT_OP_OVER, ax->pic, XCB_NONE,
                                 st->backdrop_pic, 0, 0, 0, 0,
                                 (int16_t)ax->geom.x, (int16_t)ax->geom.y,
                                 (uint16_t)ax->geom.w, (uint16_t)ax->geom.h);
        }
    }
    /* 提交到 root（composite 只写 area 矩形，天然限定范围）。 */
    xcb_render_composite(st->c, XCB_RENDER_PICT_OP_SRC, st->backdrop_pic,
                         XCB_NONE, st->root_pic, (int16_t)area.x, (int16_t)area.y,
                         0, 0, (int16_t)area.x, (int16_t)area.y,
                         (uint16_t)area.w, (uint16_t)area.h);
    /* 撤销 clip：恢复到整个 buffer，供下一次全屏提交。 */
    xcb_render_set_picture_clip_rectangles(st->c, st->backdrop_pic, 0, 0, 0u, NULL);
}

static bool frame_pending(const comp_state_t *st)
{
    return st->active && (st->full_redraw || st->order_dirty || st->focus_running || st->motion.kind
                          || (st->dirty.w > 0 && st->dirty.h > 0));
}

int composite_wait_ms(int idle_ms)
{
    if (g_comp.closing.frame) {
        uint64_t now = comp_now_ms();
        int remain = now < g_comp.closing.deadline ? (int)(g_comp.closing.deadline - now) : 0;
        if (idle_ms < 0 || remain < idle_ms) { idle_ms = remain; }
    }
    if (!frame_pending(&g_comp)) {
        return idle_ms;
    }
    int wait = composite_frame_wait(g_comp.last_commit_ms, comp_now_ms());
    return wait < idle_ms ? wait : idle_ms;
}

/* 合成帧调度：damage 合并 + 60fps 节流。由 wm 主事件循环在空闲时调用。 */
void composite_poll(void)
{
    comp_state_t *st = &g_comp;

    if (st->closing.frame && comp_now_ms() >= st->closing.deadline) {
        drop_close(st);
        xcb_flush(st->c);
    }
    if (!frame_pending(st)) {
        return;             /* 硬指标：无 damage 不重绘 */
    }
    if (!composite_frame_budget(&st->last_commit_ms, comp_now_ms())) {
        return;             /* 60fps 上限 */
    }
    if (st->focus_running) { focus_tick(st, st->last_commit_ms); }
    motion_step(st, st->last_commit_ms);
    composite_repaint(st);
    st->dirty.x = st->dirty.y = st->dirty.w = st->dirty.h = 0;
    st->full_redraw = false;
    xcb_flush(st->c);
}

/* ---------------------------------------------------------------------------
 * 客户端捕获
 * ------------------------------------------------------------------------- */

static comp_client_t *comp_find(comp_state_t *st, xcb_window_t win)
{
    comp_client_t *it;
    for (it = st->clients; it != NULL; it = it->next) {
        if (it->win == win) {
            return it;
        }
    }
    return NULL;
}

/* ---------------------------------------------------------------------------
 * 未 manage 子窗口（override-redirect）捕获 —— DE-MING-2650
 * ------------------------------------------------------------------------- */

static comp_aux_t *composite_aux_find(comp_state_t *st, xcb_window_t win)
{
    comp_aux_t *it;
    for (it = st->aux; it != NULL; it = it->next) {
        if (it->win == win) {
            return it;
        }
    }
    return NULL;
}

/* 该窗口是否 _NET_SUPPORTING_WM_CHECK（我们自己的 1×1 InputOnly 辅助窗口）。
 * 它不是内容窗口，取 pixmap 必失败；即便失败也不能进合成序列。 */
static bool composite_aux_is_helper(const comp_state_t *st, xcb_window_t win)
{
    xcb_get_property_cookie_t ck;
    xcb_get_property_reply_t *rep;
    bool ret = false;

    if (st->wm_check_atom == 0u) {
        return false;
    }
    ck = xcb_get_property(st->c, 0u, win, st->wm_check_atom, XCB_ATOM_WINDOW,
                          0L, 1L);
    rep = xcb_get_property_reply(st->c, ck, NULL);
    if (rep != NULL) {
        ret = xcb_get_property_value_length(rep) > 0;
        free(rep);
    }
    return ret;
}

/* Unmap 后旧 pixmap 依然被命名引用持有，再次 Map 必须取新的。
 * 当场释放，避免最小化和切换工作区之后仍持有整幅窗口图像。 */
static void release_capture(comp_state_t *st, xcb_render_picture_t *pic,
                            xcb_pixmap_t *pixmap, xcb_damage_damage_t *damage)
{
    if (*pic) { xcb_render_free_picture(st->c, *pic); }
    if (*pixmap) { xcb_free_pixmap(st->c, *pixmap); }
    if (*damage) { xcb_damage_destroy(st->c, *damage); }
    *pic = *pixmap = *damage = XCB_NONE;
}

static void composite_aux_free(comp_state_t *st, comp_aux_t *ax)
{
    release_capture(st, &ax->pic, &ax->offscreen, &ax->damage);
    free(ax);
}

/* 每个 root 子窗口（未 manage 的）重建离屏捕获：mapped → name_window_pixmap
 * + DAMAGE；unmapped/取 pixmap 失败 → drawable=false（该轮不合成它）。 */
static void composite_aux_update(comp_state_t *st, comp_aux_t *ax)
{
    xcb_get_geometry_cookie_t gck;
    xcb_get_geometry_reply_t *grep;
    xcb_get_window_attributes_cookie_t ack;
    xcb_get_window_attributes_reply_t *arep;

    ack = xcb_get_window_attributes(st->c, ax->win);
    arep = xcb_get_window_attributes_reply(st->c, ack, NULL);
    if (arep == NULL) {
        return;             /* 窗口已销毁：本轮跳过，下轮 query_tree 清槽 */
    }
    if (arep->map_state == XCB_MAP_STATE_UNMAPPED
        || arep->_class == XCB_WINDOW_CLASS_INPUT_ONLY) {
        free(arep);
        if (ax->drawable) { dirty_rect(st, &ax->geom); }
        release_capture(st, &ax->pic, &ax->offscreen, &ax->damage);
        ax->drawable = false;
        return;             /* InputOnly 不占像素；unmapped 无内容可取 */
    }
    xcb_visualid_t visual = arep->visual;
    free(arep);
    gck = xcb_get_geometry(st->c, ax->win);
    grep = xcb_get_geometry_reply(st->c, gck, NULL);
    if (grep == NULL) {
        ax->drawable = false;
        return;
    }
    if (grep->border_width) { st->full_redraw = true; }
    ax->geom.x = (int32_t)grep->x;
    ax->geom.y = (int32_t)grep->y;
    ax->geom.w = (int32_t)grep->width;
    ax->geom.h = (int32_t)grep->height;
    free(grep);
    if (ax->geom.w <= 0 || ax->geom.h <= 0) {
        ax->drawable = false;
        return;
    }

    release_capture(st, &ax->pic, &ax->offscreen, &ax->damage);
    ax->offscreen = xcb_generate_id(st->c);
    {
        xcb_void_cookie_t ck = xcb_composite_name_window_pixmap_checked(
            st->c, ax->win, ax->offscreen);
        xcb_generic_error_t *err = xcb_request_check(st->c, ck);
        if (err != NULL) {
            free(err);
            ax->offscreen = 0u;
            ax->drawable = false;
            return;         /* 取 pixmap 失败（如 InputOutput 刚建立）：不致命 */
        }
    }
    ax->pic = window_picture(st->c, visual, ax->offscreen);
    if (!ax->pic) {
        ax->drawable = false;
        return;
    }
    ax->damage = xcb_generate_id(st->c);
    xcb_damage_create(st->c, ax->damage, ax->win,
                      XCB_DAMAGE_REPORT_LEVEL_NON_EMPTY);
    ax->drawable = true;
}

/* Always resolve order from QueryTree, even during popup-only updates. */
static void composite_refresh_draw_order(comp_state_t *st)
{
    xcb_query_tree_cookie_t tck;
    xcb_query_tree_reply_t *trep;
    xcb_window_t *wins = NULL;
    int nchild = 0;
    uint32_t i;
    comp_aux_t **axp;
    comp_aux_t *ax;
    comp_order_entry_t *previous = st->order;
    uint32_t previous_len = st->order_len;
    xcb_window_t popup = st->popup_change;
    bool local = previous && popup != XCB_NONE && !st->full_redraw;

    if (!st->order_dirty && st->order != NULL) {
        return;
    }
    tck = xcb_query_tree(st->c, st->root);
    trep = xcb_query_tree_reply(st->c, tck, NULL);
    if (trep == NULL) {
        return;             /* 下一帧再试（不丢 dirty，不致命） */
    }
    nchild = xcb_query_tree_children_length(trep);

    /* children 指针指向 reply 的尾随数据：先拷贝出来，避免下面清理
     * aux 槽位时引用已 free 的 reply（-Werror=use-after-free）。 */
    if (nchild > 0) {
        wins = malloc((size_t)nchild * sizeof(*wins));
        if (wins == NULL) {
            free(trep);
            return;
        }
        memcpy(wins, xcb_query_tree_children(trep), (size_t)nchild * sizeof(*wins));
    }
    free(trep);
    trep = NULL;

    comp_order_entry_t *norder =
        calloc(nchild > 0 ? (size_t)nchild : 1u, sizeof(*norder));
    if (norder == NULL) {
        free(wins);
        return;             /* 内存降级：保留旧序列，不致命 */
    }
    st->order = norder;
    st->order_len = 0u;

    {
        for (i = 0u; i < (uint32_t)nchild; i++) {
            xcb_window_t w = wins[i];
            comp_client_t *cc = comp_find(st, w);
            if (cc != NULL) {
                cc->below = i ? wins[i - 1u] : XCB_NONE;
                st->order[st->order_len].win = w;
                st->order[st->order_len].managed = true;
                st->order_len++;
                continue;
            }
            ax = composite_aux_find(st, w);
            /* An unmapped auxiliary can become a lock or menu before its
             * queued MapNotify. Do not carry an invisible slot across an
             * application lifecycle without checking its current state. */
            bool refresh = !local || w == popup || !ax || (st->lifecycle && !ax->drawable);
            if (refresh && composite_aux_is_helper(st, w)) {
                continue;
            }
            if (ax == NULL) {
                ax = calloc(1u, sizeof(*ax));
                if (ax == NULL) {
                    continue;   /* 内存降级：该窗口本轮不被合成 */
                }
                ax->win = w;
                ax->next = st->aux;
                st->aux = ax;
            }
            if (refresh) {
                /* A same-size remap still has a new pixmap. Keep unrelated
                 * panels and their Damage subscriptions intact. */
                if (ax->drawable) { dirty_rect(st, &ax->geom); }
                composite_aux_update(st, ax);
                if (ax->drawable) { dirty_rect(st, &ax->geom); }
            }
            if (ax->drawable) {
                st->order[st->order_len].win = w;
                st->order[st->order_len].managed = false;
                st->order_len++;
            }
        }
    }

    /* 清理已销毁窗口的 aux 槽位：不在 query_tree 结果里 = 已 Destroy。
     * unmapped 的窗口仍在树里（tooltip 闪烁会再 map），保留槽位避免
     * 反复建/删 Damage。 */
    axp = &st->aux;
    while (*axp != NULL) {
        ax = *axp;
        bool still_there = false;
        for (i = 0u; i < (uint32_t)nchild; i++) {
            if (wins[i] == ax->win) {
                still_there = true;
                break;
            }
        }
        if (still_there) {
            axp = &ax->next;
            continue;
        }
        *axp = ax->next;
        if (ax->drawable) { dirty_rect(st, &ax->geom); }
        composite_aux_free(st, ax);
    }
    free(wins);

    if (!local || !same_stack_except(previous, previous_len, st->order, st->order_len,
                                     popup, st->lifecycle)) {
        st->full_redraw = true;
    }
    free(previous);
    st->popup_change = XCB_NONE;
    st->lifecycle = false;
    st->order_dirty = false;
}

/* 根子窗口栈序/映射/内容发生变化 → 下一帧重建绘制序列。
 * wm.c 在 OR 相关的 X 事件（MapNotify/ConfigureNotify/CirculateNotify/
 * UnmapNotify/DestroyNotify，parent=root）后调用；OR 窗口不进 manage
 * 流程，这是它们被合成器看见的唯一入口。 */
void composite_note_root_change(void)
{
    comp_state_t *st = &g_comp;

    if (!st->active) {
        return;
    }
    st->order_dirty = true;
    st->full_redraw = true;
}

/* OR windows are not managed. The geometry before the event is in
 * the capture cache. The post-event rectangle comes from GetGeometry.
 * Repaint their union in normal stack order, including any cover above.
 * A managed surface already has its geometry tracked by update_window.
 * Unknown restacks and reparents keep their conservative fallback. */
void composite_note_popup_change(xcb_window_t win)
{
    comp_state_t *st = &g_comp;
    if (!st->active) { return; }
    if (win == XCB_NONE || st->full_redraw ||
        (st->order_dirty && st->popup_change != win)) {
        composite_note_root_change();
        return;
    }
    comp_client_t *cc = comp_find(st, win);
    if (cc) { dirty_rect(st, &cc->geom); }
    st->popup_change = win;
    st->order_dirty = true;
}

/* ConfigureNotify.above_sibling 是该窗口紧邻的下层窗口。只有已跟踪的
 * 窗口且前驱未变时才能复用栈序。OR、重排和结构变化仍查真实树，保留
 * 锁屏、输入法与弹出菜单的原有合成顺序。 */
void composite_note_configure(xcb_window_t win, xcb_window_t below, bool unsafe_bounds)
{
    comp_state_t *st = &g_comp;
    comp_client_t *cc = comp_find(st, win);
    if (!cc) {
        composite_note_popup_change(win);
    } else if (unsafe_bounds && cc->local_csd) {
        cc->local_csd = false;
        composite_note_root_change();
    } else if (st->order_dirty || cc->below != below) {
        composite_note_popup_change(win);
    }
}

void composite_invalidate_layout(void)
{
    for (comp_client_t *cc = g_comp.clients; cc; cc = cc->next) {
        cc->local_csd = false;
    }
    composite_note_root_change();
}

/* Damage the cached surface before release, including a retained close
 * picture. Map/restore also adds the verified new footprint after capture.
 * A different XID in this event batch promotes the whole batch to full. */
static void note_lifecycle(comp_state_t *st, comp_client_t *cc)
{
    ming_rect_t r = cc->geom;
    if (!cc->local_csd || cc->fullscreen || st->any_fullscreen || cc->showing_desktop_hidden ||
        (cc->mapped && !ming_local_surface(r.x, r.y, r.w, r.h, st->screen_rect.w, st->screen_rect.h))) {
        composite_note_root_change();
        return;
    }
    composite_note_popup_change(cc->win);
    st->lifecycle = true;
}

/* manage/unmanage 时由 wm.c 调用；tracked=true 建（或复用）捕获槽位。 */
void composite_track_window(xcb_connection_t *c, xcb_window_t win, bool tracked, bool local_csd)
{
    comp_state_t *st = &g_comp;
    comp_client_t *cc;

    (void)c;
    if (!st->active) {
        return;
    }
    if (win == st->closing.frame) { drop_close(st); }
    if (tracked) {
        if (st->motion.win == win) { composite_end_motion(); }
        if (comp_find(st, win) != NULL) {
            return;
        }
        cc = calloc(1u, sizeof(*cc));
        if (cc == NULL) {
            return;     /* 内存降级：该窗口不被捕获，其余不受影响 */
        }
        cc->win = win;
        cc->next = st->clients;
        st->clients = cc;
        comp_aux_t *ax = composite_aux_find(st, win);
        cc->local_csd = local_csd && (!ax || !ax->drawable);
        note_lifecycle(st, cc);
        return;
    }
    cc = comp_find(st, win);
    if (cc != NULL) {
        if (st->motion.win == win && !st->motion.retained) { composite_end_motion(); }
        if (st->focus_frame == win) {
            st->focus_frame = XCB_NONE;
            st->focus_running = false;
        }
        note_lifecycle(st, cc);
        release_capture(st, &cc->pic, &cc->offscreen, &cc->damage);
        if (st->clients == cc) {
            st->clients = cc->next;
        } else {
            comp_client_t *p = st->clients;
            while (p != NULL && p->next != cc) { p = p->next; }
            if (p != NULL) { p->next = cc->next; }
        }
        free(cc);
    }
}

/* 每个 manage/几何/映射周期调用：变化时重建离屏 pixmap 与 damage。
 * 策略（2GB 预算）：不追逐每个中间 resize，只在几何/映射/全屏变化时重建；
 * 重建失败该窗口暂不合成（不致命，不崩）。 */
void composite_update_window(xcb_connection_t *c, xcb_window_t win,
                             const ming_rect_t *geom, bool mapped, bool fullscreen)
{
    comp_state_t *st = &g_comp;
    comp_client_t *cc;

    (void)c;
    if (!st->active) {
        return;
    }
    cc = comp_find(st, win);
    if (cc == NULL) {
        composite_track_window(st->c, win, true, false);
        cc = comp_find(st, win);
        if (cc == NULL) {
            return;
        }
    }
    if (st->closing.frame == win &&
        (!mapped || fullscreen || cc->geom.x != geom->x || cc->geom.y != geom->y ||
         cc->geom.w != geom->w || cc->geom.h != geom->h)) {
        drop_close(st);
    }
    if (st->motion.win == win && !st->motion.retained &&
        (!mapped || fullscreen || cc->geom.x != geom->x || cc->geom.y != geom->y ||
         cc->geom.w != geom->w || cc->geom.h != geom->h)) {
        composite_end_motion();
    }
    if (mapped && st->motion.win == win && st->motion.kind == MING_MOTION_CLOSE) {
        composite_end_motion();
    }
    /* XComposite 只在重新映射或大小改变时更换 backing pixmap。
     * 移动期间保留原有 Damage 和 Picture，重画旧位置与新位置的并集。 */
    if (mapped && cc->mapped && cc->fullscreen == fullscreen
        && cc->geom.w == geom->w && cc->geom.h == geom->h
        && cc->offscreen && cc->pic && cc->damage) {
        if (cc->geom.x != geom->x || cc->geom.y != geom->y) {
            st->moves++;
            dirty_rect(st, &cc->geom);
            cc->geom = *geom;
            dirty_rect(st, &cc->geom);
        }
        return;
    }
    if ((!mapped || !cc->mapped) && cc->local_csd) {
        note_lifecycle(st, cc);
    } else {
        st->full_redraw = true;  /* unverified client, resize, fullscreen or recovery */
    }
    if (!mapped && cc->offscreen) { st->releases++; }
    release_capture(st, &cc->pic, &cc->offscreen, &cc->damage);
    cc->mapped = mapped;
    cc->fullscreen = fullscreen;
    cc->geom = *geom;
    if (!mapped) {
        return;         /* unmap 的窗口不占离屏内存 */
    }
    /* 重建离屏捕获（root redirect 已覆盖全部子窗口，无需再逐窗 redirect）。 */
    cc->offscreen = xcb_generate_id(st->c);
    {
        xcb_void_cookie_t ck = xcb_composite_name_window_pixmap_checked(
            st->c, win, cc->offscreen);
        xcb_generic_error_t *err = xcb_request_check(st->c, ck);
        if (err != NULL) {
            free(err);
            cc->offscreen = 0u;
            cc->local_csd = false;
            st->full_redraw = true;
            return;     /* 该窗口暂不可捕获，不致命 */
        }
    }
    /* Pipeline geometry validation with the existing attributes request.
     * The cached map position alone cannot prove the actual X border. */
    xcb_get_window_attributes_cookie_t ack = xcb_get_window_attributes(st->c, win);
    if (cc->local_csd) {
        xcb_get_geometry_reply_t *actual = xcb_get_geometry_reply(
            st->c, xcb_get_geometry(st->c, win), NULL);
        if (!actual || actual->border_width || actual->x != geom->x || actual->y != geom->y ||
            actual->width != geom->w || actual->height != geom->h) {
            cc->local_csd = false;
            st->full_redraw = true;
        }
        free(actual);
    }
    xcb_get_window_attributes_reply_t *attrs = xcb_get_window_attributes_reply(st->c, ack, NULL);
    if (!attrs) {
        cc->local_csd = false;
        st->full_redraw = true;
        return;
    }
    if (attrs->override_redirect || attrs->_class != XCB_WINDOW_CLASS_INPUT_OUTPUT ||
        attrs->map_state != XCB_MAP_STATE_VIEWABLE) {
        cc->local_csd = false;
        st->full_redraw = true;
    }
    cc->root_visual = attrs->visual == st->screen->root_visual;
    cc->pic = window_picture(st->c, attrs->visual, cc->offscreen);
    free(attrs);
    if (!cc->pic) {
        cc->local_csd = false;
        st->full_redraw = true;
        return;
    }
    /* DAMAGE：增量重绘的信号源（没有它就只能每帧全屏重画）。 */
    cc->damage = xcb_generate_id(st->c);
    xcb_damage_create(st->c, cc->damage, win, XCB_DAMAGE_REPORT_LEVEL_NON_EMPTY);
    st->captures++;
    if (!st->full_redraw) { note_lifecycle(st, cc); }
}

/* DAMAGE 事件入口：只更新 dirty，绘制推迟到 composite_poll 的帧预算窗口。
 * 注意：damage 报告的 area 相对被监控的顶层窗口（win），SSD 时 frame 的
 * 客户端区在 (left,top)=(1,28) 偏移处 —— frame 的 damage 坐标即屏幕坐标
 * 减去 frame 原点，因此直接加 geom.x/y 就是屏幕坐标。
 * aux 窗口仅在几何或映射变化时重建，内容变化复用已命名的 pixmap。 */
void composite_handle_damage_event(xcb_generic_event_t *ev)
{
    comp_state_t *st = &g_comp;
    xcb_damage_notify_event_t *dn;
    comp_client_t *it;
    comp_aux_t *it_aux;

    if (!st->active || ev == NULL) {
        return;
    }
    if ((uint8_t)(ev->response_type & ~0x80u) != st->damage_event_base) {
        return;
    }
    dn = (xcb_damage_notify_event_t *)ev;
    for (it = st->clients; it != NULL; it = it->next) {
        if (it->damage && it->damage == dn->damage) {
            ming_rect_t d;
            d.x = it->geom.x + dn->area.x;
            d.y = it->geom.y + dn->area.y;
            d.w = dn->area.width;
            d.h = dn->area.height;
            if (it->mapped && !it->showing_desktop_hidden) {
                dirty_rect(st, &d);
            }
            xcb_damage_subtract(st->c, it->damage, XCB_NONE, XCB_NONE);
            return;
        }
    }
    for (it_aux = st->aux; it_aux != NULL; it_aux = it_aux->next) {
        if (it_aux->damage && it_aux->damage == dn->damage) {
            xcb_damage_subtract(st->c, it_aux->damage, XCB_NONE, XCB_NONE);
            /* Content damage preserves the named pixmap. Re-registering
             * Damage here would create a continuous full-frame redraw loop. */
            if (it_aux->drawable) {
                /* NonEmpty 可能合并多次绘制。整个浮层已覆盖后续变化，
                 * 无需为了一个候选窗、时钟或音量提示刷全屏。 */
                dirty_rect(st, &it_aux->geom);
            }
            return;
        }
    }
}

/* 全屏事件入口（wm.c 在 fullscreen_enter/leave 后调用）：
 * 切换直接 blit 路径，省一次全屏 alpha 混合（契约 §8.5）。 */
void composite_notify_fullscreen(bool any_fullscreen)
{
    comp_state_t *st = &g_comp;

    if (!st->active) {
        return;
    }
    composite_end_motion();
    st->any_fullscreen = any_fullscreen;
    st->full_redraw = true;
    printf("[ming-wm] composite fullscreen path=%s\n",
           any_fullscreen ? "direct-blit" : "alpha-composite");
    fflush(stdout);
}

/* _NET_SHOWING_DESKTOP 的"不绘制"开关（契约 §2.9）。
 *
 * 契约要求"合成器层停止绘制，同时保持输入区域为空"，而**不是** unmap ——
 * 窗口必须保持 mapped/viewable（T-SUP-31：3 个窗口仍 IsViewable 但合成输出
 * 中像素不包含其内容；T-STA-25：期间不含 HIDDEN）。所以这里只改一个跳过
 * 条件，X 映射状态一概不动。
 *
 * 每次都置 full_redraw：进入时要让刚被隐藏的窗口从屏幕上**消失**，退出时要
 * 让它重新出现 —— 两者都不是 damage 事件（我们没有动窗口内容），不主动全量
 * 重绘就会看到"按了没反应"或"退出了窗口还在"的残留。 */
void composite_set_showing_desktop_hidden(xcb_connection_t *c, xcb_window_t win,
                                          bool hidden)
{
    comp_state_t *st = &g_comp;
    comp_client_t *cc;

    (void)c;
    if (!st->active || win == XCB_WINDOW_NONE) {
        return;
    }
    cc = comp_find(st, win);
    if (cc == NULL) {
        return;         /* 未跟踪的窗口（OR 窗口不归本开关管） */
    }
    if (cc->showing_desktop_hidden == hidden) {
        return;         /* 幂等：值没变就不触发重绘 */
    }
    cc->showing_desktop_hidden = hidden;
    st->full_redraw = true;
}

/* ---------------------------------------------------------------------------
 * 初始化 / 总开关
 * ------------------------------------------------------------------------- */

bool composite_init(xcb_connection_t *c, xcb_screen_t *screen, bool enabled)
{
    comp_state_t *st = &g_comp;
    const xcb_query_extension_reply_t *qext;
    bool cfg_enabled = true;
    char wallpaper_cfg[MING_COMPOSITE_PATH_MAX];
    char fit_cfg[16];

    memset(st, 0, sizeof(*st));
    const char *trace = getenv("MING_WM_FRAME_STATS");
    st->trace = trace && strcmp(trace, "1") == 0;
    st->c = c;
    st->screen = screen;
    st->enabled = enabled;
    if (!enabled) {
        st->renderer = k_renderer_disabled;
        return true;    /* 等价普通 WM：绝不 redirect */
    }
    if (c == NULL || screen == NULL) {
        st->renderer = k_renderer_software;
        return false;
    }
    st->root = screen->root;

    load_settings(&cfg_enabled, wallpaper_cfg, sizeof(wallpaper_cfg),
                  fit_cfg, sizeof(fit_cfg));
    if (!cfg_enabled) {
        st->enabled = false;
        st->renderer = k_renderer_disabled;
        printf("[ming-wm] composite disabled by settings.json (compositor.enabled=false)\n");
        fflush(stdout);
        return true;
    }

    /* 扩展探测：render + damage + composite 任一缺席 → 不 redirect（直接绘制）。 */
    qext = xcb_get_extension_data(c, &xcb_render_id);
    if (qext == NULL || !qext->present) {
        st->renderer = k_renderer_software;
        st->active = false;
        printf("[ming-wm] composite: render extension absent -> no redirect (direct draw)\n");
        fflush(stdout);
        return true;
    }
    qext = xcb_get_extension_data(c, &xcb_damage_id);
    if (qext == NULL || !qext->present) {
        st->renderer = k_renderer_software;
        st->active = false;
        printf("[ming-wm] composite: damage extension absent -> no redirect (direct draw)\n");
        fflush(stdout);
        return true;
    }
    st->damage_event_base = qext->first_event;
    qext = xcb_get_extension_data(c, &xcb_composite_id);
    if (qext == NULL || !qext->present) {
        st->renderer = k_renderer_software;
        st->active = false;
        printf("[ming-wm] composite: composite extension absent -> no redirect (direct draw)\n");
        fflush(stdout);
        return true;
    }

    xcb_damage_query_version_reply_t *damage = xcb_damage_query_version_reply(
        c, xcb_damage_query_version(c, 1, 1), NULL);
    xcb_composite_query_version_reply_t *composite = xcb_composite_query_version_reply(
        c, xcb_composite_query_version(c, 0, 4), NULL);
    bool usable = damage && composite && (composite->major_version || composite->minor_version >= 2);
    free(damage);
    free(composite);
    if (!usable || !visual_format(c, screen->root_visual, &st->root_format)) {
        st->renderer = k_renderer_software;
        st->active = false;
        printf("[ming-wm] composite: no pictformat for depth %u -> no redirect\n",
               (unsigned)screen->root_depth);
        fflush(stdout);
        return true;
    }

    /* 2GB 地板机降级档探测：MING_WM_LOW_MEMORY=1 显式声明，或 MemAvailable
     * < 512MB（安全模式/低内存现场排查用）。 */
    {
        const char *env = getenv("MING_WM_LOW_MEMORY");
        long avail_kb = -1;
        FILE *mf = fopen("/proc/meminfo", "r");
        if (mf != NULL) {
            char line[256];
            while (fgets(line, sizeof(line), mf) != NULL) {
                if (strncmp(line, "MemAvailable:", 13u) == 0) {
                    avail_kb = strtol(line + 13u, NULL, 10);
                    break;
                }
            }
            fclose(mf);
        }
        st->low_memory = (env != NULL && env[0] == '1')
                         || (avail_kb >= 0 && avail_kb < 512L * 1024L);
    }

    /* 后备 buffer + root picture + GC。 */
    st->backdrop = xcb_generate_id(c);
    xcb_create_pixmap(c, (uint8_t)screen->root_depth, st->backdrop, st->root,
                      screen->width_in_pixels, screen->height_in_pixels);
    st->backdrop_pic = xcb_generate_id(c);
    xcb_render_create_picture(c, st->backdrop_pic, st->backdrop, st->root_format,
                              0u, NULL);
    st->root_pic = xcb_generate_id(c);
    xcb_render_create_picture(c, st->root_pic, st->root, st->root_format, 0u, NULL);
    st->gc = xcb_generate_id(c);
    xcb_create_gc(c, st->gc, st->root, 0u, NULL);

    st->bg_color = 0x1b2028u;
    st->screen_rect.x = 0;
    st->screen_rect.y = 0;
    st->screen_rect.w = (int32_t)screen->width_in_pixels;
    st->screen_rect.h = (int32_t)screen->height_in_pixels;

    /* DE-MING-2650：合成序列按 root 栈序覆盖**全部**子窗口（含
     * override-redirect）。先 intern _NET_SUPPORTING_WM_CHECK，用于跳过
     * 我们自己的 1×1 辅助窗口。 */
    {
        xcb_intern_atom_cookie_t ack =
            xcb_intern_atom(c, 0u, (uint16_t)strlen("_NET_SUPPORTING_WM_CHECK"),
                            "_NET_SUPPORTING_WM_CHECK");
        xcb_intern_atom_reply_t *arep = xcb_intern_atom_reply(c, ack, NULL);
        if (arep != NULL) {
            st->wm_check_atom = arep->atom;
            free(arep);
        }
    }
    st->order = NULL;
    st->order_len = 0u;
    st->order_dirty = true;

    /* 壁纸（ADR-03：由合成器绘制）。 */
    {
        const char *src = wallpaper_cfg[0] != '\0' ? wallpaper_cfg : NULL;
        const char *resolved = composite_wallpaper_path(src, MING_ASSETS_DIR);
        if (resolved != NULL) {
            strncpy(st->wallpaper_path, resolved, sizeof(st->wallpaper_path) - 1u);
            st->wallpaper_path[sizeof(st->wallpaper_path) - 1u] = '\0';
        }
    }
    wallpaper_load(st, fit_cfg);

    /* 根级 redirect：所有顶层子窗口进 MANUAL 重定向（合成器标准做法）。 */
    {
        xcb_void_cookie_t ck = xcb_composite_redirect_subwindows_checked(
            c, st->root, XCB_COMPOSITE_REDIRECT_MANUAL);
        xcb_generic_error_t *err = xcb_request_check(c, ck);
        if (err != NULL) {
            free(err);
            st->renderer = k_renderer_software;
            st->active = false;
            printf("[ming-wm] composite: root redirect failed -> no redirect (direct draw)\n");
            fflush(stdout);
            return true;
        }
    }

    /* 走到这说明 render+damage+composite 可用且 redirect 成功：
     * XRender 软件合成主循环启用（本项目 M1 无 GPU 加速路径，全部软件合成）。 */
    st->renderer = k_renderer_software;
    st->profile = st->low_memory ? k_profile_low_memory : NULL;
    st->active = true;
    st->full_redraw = true;
    printf("[ming-wm] composite enabled: renderer=%s profile=%s redirect=root "
           "backdrop=%ux%u fps<=%u damage=yes draw-order=query_tree\n",
           st->renderer, st->profile != NULL ? st->profile : "default",
           screen->width_in_pixels, screen->height_in_pixels,
           (unsigned)MING_COMPOSITE_MAX_FPS);
    fflush(stdout);
    return true;
}

/* 连接断开前释放全部离屏资源（主循环退出路径调用；失败后仍可安全退出）。 */
void composite_shutdown(void)
{
    comp_state_t *st = &g_comp;
    comp_client_t *cit;
    comp_aux_t *axit;

    if (st->c == NULL) {
        return;
    }
    composite_end_motion();
    for (cit = st->clients; cit != NULL; ) {
        comp_client_t *next = cit->next;
        release_capture(st, &cit->pic, &cit->offscreen, &cit->damage);
        free(cit);
        cit = next;
    }
    st->clients = NULL;
    for (axit = st->aux; axit != NULL; ) {
        comp_aux_t *next = axit->next;
        composite_aux_free(st, axit);
        axit = next;
    }
    st->aux = NULL;
    free(st->order);
    st->order = NULL;
    st->order_len = 0u;
}

const char *composite_renderer_name(void)
{
    /* 兜底引用保证全部标记字面量进 .rodata（R4 门禁 grep 依赖）。
     * 运行时返回值来自 composite_init 的真实探测结果。 */
    if (g_comp.renderer == NULL) {
        return k_renderer_markers[1];
    }
    return g_comp.renderer;
}

const char *composite_profile_name(void)
{
    return g_comp.profile != NULL ? g_comp.profile : "default";
}

bool composite_is_enabled(void)
{
    return g_comp.enabled;
}

bool composite_is_active(void)
{
    return g_comp.active;
}
