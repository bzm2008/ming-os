/* 职责：ming-lock —— 会话锁屏。由 os.ming.Session1.Lock() 拉起（M2 简化 IPC
 *       的 lock 请求），最小可用形态：全屏黑底 + 时钟 + 密码输入。
 *       安全硬要求：
 *         - override-redirect 全屏窗口（不经 WM 摆放，盖住一切，不进
 *           _NET_CLIENT_LIST）；
 *         - XGrabKeyboard + XGrabPointer 抓输入，其他窗口收不到键盘；
 *         - 密码校验走 PAM（服务名 ming-lock，pam_authenticate +
 *           pam_acct_mgmt），通过后退出；Esc 取消输入。
 *         - 无任何内置口令；PAM 不可用一律拒绝（fail-closed）。
 *       渲染：文字走 cairo + Pango（cairo-xlib surface），UTF-8 直出中文。
 *       Xlib core font 是 8-bit 编码，画不了中文（乱码/方块），已彻底移除。
 *       字体缺失（如未装 fonts-noto-cjk）时不崩：退回 Pango 系统默认字体并
 *       在 stderr 打警告（见 ensure_font）。
 * 契约：docs/design/ming-desktop-dbus-api.md（§2.1 Lock）
 * 状态：DE-MING-2650（PAM 接入替换 M2 桩；M6 换 xcb + tokens.css 视觉统一）
 * 负责人：ming-shell（锁屏层）/ ming-session（编排）
 */
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE

#include <X11/Xlib.h>
#include <X11/keysym.h>
#include <X11/Xutil.h>

#include <cairo/cairo-xlib.h>
#include <pango/pangocairo.h>

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <pwd.h>
#include <time.h>
#include <unistd.h>

#include "auth.h"

#define LOCK_FAIL_MSG "密码不正确"
#define MAX_PW 64

/* 字体族：中文用 Noto Sans CJK SC（发行版包 fonts-noto-cjk）。
 * 缺失时不崩，退回 Pango 默认字体并警告 —— 见 ensure_font。 */
#define LOCK_FONT_FAMILY "Noto Sans CJK SC"

/* 字号（像素）：时钟 / 提示 / 输入 / 错误。原来是 core font 的固定 13px，
 * 中文在这个尺寸下几乎不可读，统一提到正文尺寸（位置不变）。 */
#define LOCK_FS_CLOCK 28.0
#define LOCK_FS_HINT 20.0
#define LOCK_FS_INPUT 24.0
#define LOCK_FS_ERROR 20.0

/* 失败计数与退避由 auth.c 管理（见 auth.h：lock_note_failure）。 */

/* 当前桌面用户：PAM 认证需要用户名；拿不到返回 NULL（password_ok 拒绝）。
 *
 * 只用 getpwuid(getuid())，**不用 getlogin_r**：实测在 su/sudo/无控制终端
 * 或 utmp 残留时 getlogin_r 会返回「上一次登录的用户」（例如 root），
 * 与当前会话属主不一致 —— 那会让锁屏去认证别人的口令，是安全缺陷。
 * getuid() 是进程真实属主，锁屏由 ming-session 以该用户身份拉起，
 * 因此它才是权威来源；解析不到用户名就返回 NULL（fail-closed）。 */
static const char *current_username(void)
{
    static char name[256];
    struct passwd *pw = getpwuid(getuid());
    if (pw == NULL || pw->pw_name == NULL || pw->pw_name[0] == '\0')
        return NULL;
    snprintf(name, sizeof(name), "%s", pw->pw_name);
    return name;
}

static char g_input[MAX_PW];
static size_t g_input_len;
static char g_clock_text[64];

static void update_clock(void)
{
    time_t now = time(NULL);
    struct tm tm;
    localtime_r(&now, &tm);
    strftime(g_clock_text, sizeof(g_clock_text), "%H:%M  %Y-%m-%d %a", &tm);
}

/* 全局字体描述（进程生命周期内复用）。ensure_font 在开窗后调用一次。 */
static PangoFontDescription *g_font;

/* 选定字体族。Noto Sans CJK SC 不存在时退回 Pango 默认字体并打警告：
 * 锁屏必须能用（画不出中文也不能崩），但不能静默降级。 */
static void ensure_font(void)
{
    g_font = pango_font_description_new();
    pango_font_description_set_family(g_font, LOCK_FONT_FAMILY);

    /* 族名比对用 pango_font_map_list_families：这是"该族是否装了"的权威答案，
     * 且不依赖任何 deprecated 接口。 */
    PangoFontMap *map = pango_cairo_font_map_get_default();
    PangoFontFamily **families = NULL;
    int n_families = 0;
    bool have_cjk = false;
    pango_font_map_list_families(map, &families, &n_families);
    for (int i = 0; i < n_families; i++) {
        const char *name = pango_font_family_get_name(families[i]);
        if (name != NULL &&
            g_ascii_strncasecmp(name, LOCK_FONT_FAMILY,
                                strlen(LOCK_FONT_FAMILY)) == 0) {
            have_cjk = true;
            break;
        }
    }
    g_free(families);

    if (!have_cjk)
        fprintf(stderr,
                "ming-lock: warning: font family \"%s\" not available "
                "(install fonts-noto-cjk); falling back to Pango default, "
                "Chinese text may render as tofu\n",
                LOCK_FONT_FAMILY);
}

/* 在 (cx, cy) 居中画一行 UTF-8 文字。整屏重绘一次只建一次 surface/cairo_t，
 * 由调用方持有；本函数只负责布局 + 着色 + 落笔。 */
static void draw_text(cairo_t *cr, PangoLayout *layout, const char *utf8,
                      int cx, int cy, double px, double r, double g, double b)
{
    PangoFontDescription *desc = pango_font_description_copy(g_font);
    pango_font_description_set_absolute_size(desc, px * PANGO_SCALE);
    pango_layout_set_font_description(layout, desc);
    pango_layout_set_text(layout, utf8, -1);

    /* 缺字检测：字体缺失/无该字形时 Pango 会记 unknown glyph，明确告警。 */
    int unknown = pango_layout_get_unknown_glyphs_count(layout);
    if (unknown > 0)
        fprintf(stderr,
                "ming-lock: warning: %d glyph(s) missing for \"%s\" "
                "(font \"%s\" incomplete?)\n",
                unknown, utf8, LOCK_FONT_FAMILY);

    int tw = 0, th = 0;
    pango_layout_get_pixel_size(layout, &tw, &th);
    cairo_set_source_rgb(cr, r, g, b);
    cairo_move_to(cr, cx - tw / 2.0, cy - th / 2.0);
    pango_cairo_show_layout(cr, layout);

    pango_font_description_free(desc);
}

/* 整屏重绘：黑底 + 时钟 + 提示 + 输入行 (+ 失败提示)。
 * 位置沿用 core font 时代的排布：时钟 h/2-40、提示 h/2、输入 h/2+40、
 * 失败提示 h/2+80，全部水平居中（原来是左边缘减去半行宽，等价）。 */
static void redraw(Display *dpy, Window win, int w, int h, const char *status,
                   bool failed_shown)
{
    cairo_surface_t *surface = cairo_xlib_surface_create(
        dpy, win, DefaultVisual(dpy, DefaultScreen(dpy)), w, h);
    cairo_t *cr = cairo_create(surface);
    PangoLayout *layout = pango_cairo_create_layout(cr);

    cairo_set_source_rgb(cr, 0, 0, 0);
    cairo_paint(cr);

    draw_text(cr, layout, g_clock_text, w / 2, h / 2 - 40, LOCK_FS_CLOCK,
              1, 1, 1);
    draw_text(cr, layout, "请输入密码解锁，回车确认，Esc 清空", w / 2, h / 2,
              LOCK_FS_HINT, 0.5333, 0.5333, 0.5333); /* #888888 */
    draw_text(cr, layout, status, w / 2, h / 2 + 40, LOCK_FS_INPUT, 1, 1, 1);
    if (failed_shown)
        draw_text(cr, layout, LOCK_FAIL_MSG, w / 2, h / 2 + 80, LOCK_FS_ERROR,
                  0.5333, 0.5333, 0.5333);

    g_object_unref(layout);
    cairo_destroy(cr);
    cairo_surface_flush(surface);
    cairo_surface_destroy(surface);
    XFlush(dpy);
}


int main(void)
{
    Display *dpy = XOpenDisplay(NULL);
    if (dpy == NULL) {
        fprintf(stderr, "ming-lock: cannot open display\n");
        return 1;
    }
    int scr = DefaultScreen(dpy);
    Window root = RootWindow(dpy, scr);
    int w = DisplayWidth(dpy, scr);
    int h = DisplayHeight(dpy, scr);

    /* override-redirect 全屏：不经 WM、盖住一切、不进 client list（契约 2.1）。 */
    XSetWindowAttributes attrs;
    attrs.override_redirect = True;
    attrs.background_pixel = BlackPixel(dpy, scr);
    attrs.event_mask = ExposureMask | KeyPressMask | KeyReleaseMask |
                       ButtonPressMask | StructureNotifyMask;
    Window win = XCreateWindow(dpy, root, 0, 0, (unsigned)w, (unsigned)h, 0,
                               CopyFromParent, InputOutput, CopyFromParent,
                               CWOverrideRedirect | CWBackPixel | CWEventMask,
                               &attrs);
    XMapWindow(dpy, win);

    /* 抓键盘与指针：其他窗口拿不到输入（锁必须真的挡住）。 */
    XGrabKeyboard(dpy, win, True, GrabModeAsync, GrabModeAsync, CurrentTime);
    XGrabPointer(dpy, win, True, ButtonPressMask, GrabModeAsync, GrabModeAsync,
                 None, None, CurrentTime);

    XSelectInput(dpy, root, SubstructureNotifyMask);

    ensure_font();

    char status[256];
    bool running = true;
    bool failed_shown = false;
    time_t last_clock = 0;
    XEvent ev;

    XSetInputFocus(dpy, win, RevertToParent, CurrentTime);

    while (running) {
        while (XPending(dpy) > 0) {
            XNextEvent(dpy, &ev);
            if (ev.type == Expose && ev.xexpose.window == win) {
                /* 全屏黑底 + 时钟 + 提示（最小可用；M6 换 GTK 视觉）。 */
                update_clock();
                snprintf(status, sizeof(status), "密码: %s", g_input);
                redraw(dpy, win, w, h, status, failed_shown);
            } else if (ev.type == KeyPress) {
                KeySym ks;
                char buf[8];
                int n = XLookupString(&ev.xkey, buf, sizeof(buf), &ks, NULL);
                int backoff = 0;
                if (ks == XK_Return || ks == XK_KP_Enter) {
                    g_input[g_input_len] = '\0';
                    /* 1=通过；0=认证失败；-1=PAM 不可用 —— 后两者一律拒绝
                     * （fail-closed，PAM 坏了绝不能变成"免密解锁"）。 */
                    if (password_ok(current_username(), g_input) == 1) {
                        lock_reset_failures();
                        running = false; /* 解锁：退出锁屏进程 */
                    } else {
                        /* 统一文案"密码不正确"：不区分用户不存在，防枚举。 */
                        failed_shown = true;
                        backoff = lock_note_failure();
                        g_input_len = 0;
                        g_input[0] = '\0';
                    }
                } else if (ks == XK_Escape) {
                    g_input_len = 0;
                    g_input[0] = '\0';
                    failed_shown = false;
                } else if (ks == XK_BackSpace) {
                    if (g_input_len > 0)
                        g_input[--g_input_len] = '\0';
                } else if (n > 0 && g_input_len + 1 < MAX_PW) {
                    g_input[g_input_len++] = buf[0];
                    g_input[g_input_len] = '\0';
                    failed_shown = false;
                }
                /* 重绘 */
                update_clock();
                snprintf(status, sizeof(status), "密码: %s", g_input);
                redraw(dpy, win, w, h, status, failed_shown);
                /* 失败退避：先把提示画出来再睡；期间键盘仍被本进程抓住。 */
                if (backoff > 0) {
                    fprintf(stderr, "ming-lock: auth failed, backing off %ds\n",
                            backoff);
                    sleep((unsigned)backoff);
                }
            }
        }
        /* 每分钟刷新时钟（Expose 驱动即可，无定时器需求）。 */
        time_t now = time(NULL);
        if (now / 60 != last_clock / 60) {
            last_clock = now;
        }
        usleep(50 * 1000);
    }

    XUngrabKeyboard(dpy, CurrentTime);
    XUngrabPointer(dpy, CurrentTime);
    XDestroyWindow(dpy, win);
    XCloseDisplay(dpy);
    if (g_font != NULL)
        pango_font_description_free(g_font);
    fprintf(stderr, "ming-lock: unlocked, exiting\n");
    return 0;
}
