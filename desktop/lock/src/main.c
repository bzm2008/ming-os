/* 职责：ming-lock —— 会话锁屏。由 os.ming.Session1.Lock() 拉起（M2 简化 IPC
 *       的 lock 请求），最小可用形态：全屏黑底 + 时钟 + 密码输入。
 *       安全硬要求：
 *         - override-redirect 全屏窗口（不经 WM 摆放，盖住一切，不进
 *           _NET_CLIENT_LIST）；
 *         - XGrabKeyboard + XGrabPointer 抓输入，其他窗口收不到键盘；
 *         - **grab 必须真的成功**：任一返回码不是 GrabSuccess 时不得进入锁定
 *           循环（否则键盘仍投递给桌面 = 假锁）。此时记
 *           event=lock-failed detail=grab-failed、尝试 loginctl lock-session
 *           兜底、撤掉全屏窗口并以非 0 退出码退出，让会话知道锁失败。
 *         - **密码绝不回显**：屏幕上只画 N 个 U+2022（N = 已输入字符数），
 *           用户能确认"敲了几个字"但看不到内容（防肩窥/截屏/录屏）。
 *         - **密码不留内存**：认证返回后立刻把整个输入缓冲区清零
 *           （secure_zero，volatile 写 + 编译器屏障，语义同 explicit_bzero，
 *           不会被 -O2 的死存储消除优化掉）；失败/成功/Esc/退格/退出 全部
 *           路径都清，防 core dump 泄露。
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
#include <errno.h>
#include <pwd.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "auth.h"

#define LOCK_FAIL_MSG "密码不正确"
#define MAX_PW 64

/* 退出码（会话侧靠它区分"用户解锁"和"锁失败"）：
 * 0 = 认证通过、正常解锁；2 = 未能真正锁住（grab 失败），会话必须把这次
 * Lock() 当作失败 —— desktop/session 的 sync_locked_state() 会把非 0 退出码
 * 记进 exit_code，且不会把 g_locked 留在 true（锁屏槽位不在自动重启的组件表里）。 */
#define LOCK_EXIT_OK 0
#define LOCK_EXIT_NOT_LOCKED 2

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

/* ---------------------------------------------------------------- */
/* 安全辅助：口令掩码显示 / 内存清零 / 失败日志                       */
/* ---------------------------------------------------------------- */

/* 掩码字符 U+2022（•）的 UTF-8 编码（3 字节）。屏幕上只画它，
 * 绝不再把 g_input 的内容交给 draw_text。 */
#define LOCK_MASK_CHAR "\xE2\x80\xA2"
#define LOCK_MASK_CHAR_LEN 3

/* 构造输入行显示串：前缀 + N 个掩码点（N = 已输入字符数）。
 * **本函数是唯一被允许生成输入行的入口**：它只读 g_input_len，不读 g_input，
 * 所以明文不可能经由这条路径上屏（肩窥/截屏/录屏都拿不到口令）。
 * 用户仍能确认"敲了几个字"，这是可用的最小信息量。
 * out_size 必须 >= strlen(prefix) + LOCK_MASK_CHAR_LEN * len + 1。 */
static void build_mask_text(char *out, size_t out_size, const char *prefix,
                            size_t len)
{
    size_t pos = 0;
    if (out == NULL || out_size == 0)
        return;
    for (const char *p = prefix; *p != '\0' && pos + 1 < out_size; p++)
        out[pos++] = *p;
    for (size_t i = 0; i < len && pos + LOCK_MASK_CHAR_LEN < out_size; i++) {
        memcpy(out + pos, LOCK_MASK_CHAR, LOCK_MASK_CHAR_LEN);
        pos += LOCK_MASK_CHAR_LEN;
    }
    out[pos] = '\0';
}

/* 安全清零：普通 memset 可能被"死存储消除"优化掉（缓冲区此后不再被读），
 * 那口令就留在内存里，core dump / 交换分区会把它带出去。
 * 用 volatile 写保证存储真的发生，再加编译器屏障防止跨语句重排。
 * 不直接用 explicit_bzero：它的可见性随 glibc 版本/_DEFAULT_SOURCE 变化，
 * 这里自带实现（语义同 C23 memset_explicit），零依赖且行为确定。 */
static void secure_zero(void *p, size_t n)
{
    volatile unsigned char *v = (volatile unsigned char *)p;
    while (n-- > 0)
        *v++ = 0;
#if defined(__GNUC__)
    __asm__ __volatile__("" : : "r"(p) : "memory");
#endif
}

/* 清零输入缓冲区并自检（不打印任何口令字节，日志可长期保留）。
 * 所有离开"正在输入"状态的路径都必须走这里：认证完成、Esc、退格、
 * 以及进程退出前。 */
static void clear_input(const char *why)
{
    secure_zero(g_input, sizeof g_input);
    g_input_len = 0;
    /* 自检：确认清零真的落到内存。只报布尔结果，绝不回显内容。 */
    unsigned char acc = 0;
    for (size_t i = 0; i < sizeof g_input; i++)
        acc = (unsigned char)(acc | (unsigned char)g_input[i]);
    fprintf(stderr,
            "ming-lock: event=input-cleared reason=%s verified=%d\n",
            why ? why : "-", acc == 0 ? 1 : 0);
#ifdef MING_LOCK_DEBUG_INPUT
    /* 仅测试构建：把前若干字节的 hex 打出来，供验收脚本核对清零。
     * 默认编译（无 -DMING_LOCK_DEBUG_INPUT）时本段不存在于二进制中。 */
    fprintf(stderr, "ming-lock: debug input hex:");
    for (size_t i = 0; i < 8 && i < sizeof g_input; i++)
        fprintf(stderr, " %02x", (unsigned char)g_input[i]);
    fprintf(stderr, "\n");
#endif
}

/* D13 兜底：grab 失败时请求 loginctl 锁会话。
 * 直接 fork/exec（不经 shell，避免口令/环境经由 shell 解释）。
 * 返回子进程退出码；无法启动返回 -1。 */
static int try_loginctl_lock(void)
{
    pid_t pid = fork();
    if (pid < 0) {
        fprintf(stderr, "ming-lock: fork failed: %s\n", strerror(errno));
        return -1;
    }
    if (pid == 0) {
        execlp("loginctl", "loginctl", "lock-session", (char *)NULL);
        _exit(127);
    }
    int status = 0;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR)
            return -1;
    }
    if (WIFEXITED(status))
        return WEXITSTATUS(status);
    return -1;
}

/* grab 失败处理：记日志 → loginctl 兜底 → 撤掉全屏窗口 → 非 0 退出。
 * **绝不留在"看似锁住"的状态**：窗口必须撤掉，否则用户看到黑屏以为锁上了，
 * 实际键盘仍投递给桌面。 */
static void fail_grab_and_exit(Display *dpy, Window win, int kb_code,
                               int ptr_code, bool kb_grabbed, bool ptr_grabbed)
{
    /* 事件名沿用会话侧的解析格式（event=... detail=... code=N）。 */
    fprintf(stderr,
            "ming-lock: event=lock-failed detail=grab-failed code=%d "
            "grab=keyboard keyboard_code=%d pointer_code=%d\n",
            kb_code != GrabSuccess ? kb_code : ptr_code, kb_code, ptr_code);

    int rc = try_loginctl_lock();
    fprintf(stderr,
            "ming-lock: event=lock-failed detail=loginctl-fallback code=%d\n",
            rc);

    /* 释放可能已成功的一半 grab，再撤窗口（顺序：先放抓取再撤窗口）。 */
    if (kb_grabbed)
        XUngrabKeyboard(dpy, CurrentTime);
    if (ptr_grabbed)
        XUngrabPointer(dpy, CurrentTime);
    XUnmapWindow(dpy, win);
    XDestroyWindow(dpy, win);
    XSync(dpy, False);
    XCloseDisplay(dpy);

    fprintf(stderr,
            "ming-lock: event=lock-failed detail=exit-not-locked "
            "note=session-must-treat-as-lock-failure\n");
    exit(LOCK_EXIT_NOT_LOCKED); /* 非 0：让 ming-session 知道锁失败 */
}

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

    /* 抓键盘与指针：其他窗口拿不到输入（锁必须真的挡住）。
     *
     * **返回值必须检查**：XGrabKeyboard 在别人已 grab（BadAccess）、窗口
     * 尚未 viewable（GrabNotViewable）等情况会失败，但进程不会收到任何信号。
     * 以前不检查 → 进程照常进 while(running) 画黑屏，键盘却仍投递给桌面，
     * 用户以为锁了、实际没锁（"假锁"）。所以任一失败 = 不得进入锁定循环。 */
    int kb_code = XGrabKeyboard(dpy, win, True, GrabModeAsync, GrabModeAsync,
                                CurrentTime);
    int ptr_code = XGrabPointer(dpy, win, True, ButtonPressMask, GrabModeAsync,
                                GrabModeAsync, None, None, CurrentTime);
    if (kb_code != GrabSuccess || ptr_code != GrabSuccess) {
        fail_grab_and_exit(dpy, win, kb_code, ptr_code,
                           kb_code == GrabSuccess, ptr_code == GrabSuccess);
        /* fail_grab_and_exit 内部 exit()，不会返回；这里只是让静态分析安心。 */
        return LOCK_EXIT_NOT_LOCKED;
    }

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
                /* 全屏黑底 + 时钟 + 提示（最小可用；M6 换 GTK 视觉）。
                 * 输入行只画掩码，绝不画 g_input 的内容。 */
                update_clock();
                build_mask_text(status, sizeof(status), "密码: ", g_input_len);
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
                    int verdict = password_ok(current_username(), g_input);
                    /* 口令已交给 PAM：立刻清零缓冲区，不等分支结束。
                     * 这样成功/失败两条路径上明文都不会继续驻留内存。 */
                    clear_input("auth-returned");
                    if (verdict == 1) {
                        lock_reset_failures();
                        running = false; /* 解锁：退出锁屏进程 */
                    } else {
                        /* 统一文案"密码不正确"：不区分用户不存在，防枚举。 */
                        failed_shown = true;
                        backoff = lock_note_failure();
                    }
                } else if (ks == XK_Escape) {
                    clear_input("escape");
                    failed_shown = false;
                } else if (ks == XK_BackSpace) {
                    if (g_input_len > 0) {
                        /* 退格同样要抹掉被删掉的那个字符，不能只减长度：
                         * 否则字节仍留在缓冲区里等着被 dump。 */
                        g_input[--g_input_len] = '\0';
                        secure_zero(g_input + g_input_len,
                                    sizeof g_input - g_input_len);
                    }
                } else if (n > 0 && g_input_len + 1 < MAX_PW) {
                    g_input[g_input_len++] = buf[0];
                    g_input[g_input_len] = '\0';
                    failed_shown = false;
                }
                /* 无论走哪个分支（回车/Esc/退格/普通键/忽略的键），
                 * 都清掉 XLookupString 写在栈上的按键副本 —— 那是口令明文
                 * 的第二个驻留点，不能只在"有字符输入"的分支里清。 */
                secure_zero(buf, sizeof buf);
                /* 重绘：输入行只用掩码。 */
                update_clock();
                build_mask_text(status, sizeof(status), "密码: ", g_input_len);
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
    /* 退出前最后一道：任何残留的口令字节都不许跟着进程映像留在内存里。 */
    clear_input("exit");
    fprintf(stderr, "ming-lock: unlocked, exiting\n");
    return LOCK_EXIT_OK;
}
