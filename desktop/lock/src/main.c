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
#include <X11/Xatom.h>
#include <X11/keysym.h>
#include <X11/XKBlib.h>
#include <xkbcommon/xkbcommon.h>
#include <X11/Xutil.h>

#include <cairo/cairo-xlib.h>
#include <pango/pangocairo.h>
#include <glib.h>

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <pwd.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <sys/stat.h>
#include <time.h>
#include <signal.h>
#include <unistd.h>

#include "auth.h"
#include "lock-visual.h"

#define MAX_PW 1025

/* 退出码（会话侧靠它区分"用户解锁"和"锁失败"）：
 * 0 = 认证通过、正常解锁；2 = 未能真正锁住（grab 失败），会话必须把这次
 * Lock() 当作失败 —— desktop/session 的 sync_locked_state() 会把非 0 退出码
 * 记进 exit_code，且不会把 g_locked 留在 true（锁屏槽位不在自动重启的组件表里）。 */
#define LOCK_EXIT_OK 0
#define LOCK_EXIT_NOT_LOCKED 2

/* 字体族：中文用 Noto Sans CJK SC（发行版包 fonts-noto-cjk）。
 * 缺失时不崩，退回 Pango 默认字体并警告 —— 见 ensure_font。 */
#define LOCK_FONT_FAMILY "Noto Sans CJK SC"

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
static bool g_privacy_shade;

/* A local, non-setuid status reader and the system PAM stack must agree.
 * First-run preferences, process environment and login hints are not proof.
 * Never turn a secure lock into a shade because account state changed. */
static bool privacy_shade_allowed(void)
{
    if (getuid() < 1000 || geteuid() != getuid() || getuid() >= 60000)
        return false;
    char *argv[] = { "/usr/libexec/ming-login-state", NULL };
    char *env[] = { "LC_ALL=C", "PATH=/usr/bin:/bin", NULL };
    struct stat st;
    if (lstat(argv[0], &st) != 0 || !S_ISREG(st.st_mode) ||
        st.st_uid != 0 || (st.st_mode & (S_ISUID | S_ISGID | S_IWGRP | S_IWOTH)))
        return false;
    int result = -1;
    char *out = NULL;
    gboolean started = g_spawn_sync("/", argv, env, G_SPAWN_STDERR_TO_DEV_NULL,
                                    NULL, NULL, &out, NULL, &result, NULL);
    bool empty = started && result == 0 && out && strcmp(out, "empty\n") == 0;
    bool deferred = started && result == 0 && out && strcmp(out, "deferred\n") == 0;
    g_free(out);
    /* No login capability follows from an explicitly deferred session.
     * The trusted state reader rechecks the marker and locked local account
     * on entry and before dismissal. Only this existing shade may resume. */
    if (deferred)
        return lock_deferred_account_valid(current_username()) == 1;
    return empty && lock_pam_allows_shade(current_username()) == 1;
}
static size_t g_input_len;
static size_t g_input_chars;
static bool g_too_long;
static struct tm g_display_time;
static cairo_surface_t *g_background;

/* The shell passes only an untrusted index, never a file path. The greeter
 * and all personal photos retain the system landscape before authentication. */
static const char *lock_background_path(Display *display)
{
    static const char *const art[] = {
        MING_LOCK_WALLPAPER,
        "/usr/share/backgrounds/ming/white-jade.png",
        "/usr/share/backgrounds/ming/jade-estuary.png",
        "/usr/share/backgrounds/ming/evening-silk.png",
    };
    Atom property = XInternAtom(display, "_MING_LOCK_ART", True);
    if (property == None)
        return art[0];
    Atom type = None;
    int format = 0;
    unsigned long count = 0, remaining = 0, index = 0;
    unsigned char *data = NULL;
    if (XGetWindowProperty(display, DefaultRootWindow(display), property,
                           0, 1, False, XA_CARDINAL, &type, &format, &count,
                           &remaining, &data) == Success && type == XA_CARDINAL
            && format == 32 && count == 1 && remaining == 0 && data != NULL)
        index = *(unsigned long *)data;
    if (data)
        XFree(data);
    return index < G_N_ELEMENTS(art) ? art[index] : art[0];
}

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
    g_input_chars = 0;
    g_too_long = false;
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
    localtime_r(&now, &g_display_time);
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

/* Run the root-owned, non-setuid PAM worker in a fresh process. Never
 * block the X11 keyboard grab on a scan. Any key cancels a pending scan
 * before its result is consumed. Probe results only affect the F8 hint. */
static pid_t fp_child;
static unsigned fp_attempts;
static bool fp_ready, fp_scanning, fp_failed;

static void fp_start(bool scan)
{
    if (fp_child > 0 || g_privacy_shade || fp_attempts >= 3)
        return;
    const char *path = "/usr/libexec/ming-fingerprint-auth";
    struct stat st;
    if (lstat(path, &st) || !S_ISREG(st.st_mode) || st.st_uid ||
        (st.st_mode & (S_ISUID | S_ISGID | S_IWGRP | S_IWOTH)))
        return;
    pid_t pid = fork();
    if (pid == 0) {
        char *const env[] = {"LC_ALL=C", "PATH=/usr/bin:/bin", NULL};
        execle(path, path, scan ? "verify" : "probe", (char *)NULL, env);
        _exit(1);
    }
    if (pid > 0) {
        fp_child = pid;
        fp_scanning = scan;
        fp_failed = false;
        if (scan)
            ++fp_attempts;
    }
}

static void fp_cancel(void)
{
    if (fp_child > 0) {
        kill(fp_child, SIGKILL);
        while (waitpid(fp_child, NULL, 0) < 0 && errno == EINTR) {}
        fp_child = 0;
    }
    fp_scanning = false;
    fp_failed = false;
}

static const char *fp_hint(void)
{
    if (fp_scanning)
        return "请触碰传感器　·　Esc 取消";
    if (fp_attempts >= 3)
        return "请改用本机密码解锁";
    if (fp_failed)
        return "未能验证指纹　·　输入密码或按 F8 重试";
    return fp_ready ? "输入密码解锁　·　F8 使用指纹" : NULL;
}

/* Only a count derived from the existing masked display string reaches
 * the renderer. The wallpaper is decoded once for this window. */
static void redraw(Display *dpy, Window win, int w, int h, const char *status,
                   bool failed_shown)
{
    if (!g_background)
        g_background = ming_lock_background(w, h, lock_background_path(dpy));
    cairo_surface_t *surface = cairo_xlib_surface_create(
        dpy, win, DefaultVisual(dpy, DefaultScreen(dpy)), w, h);
    cairo_t *cr = cairo_create(surface);
    size_t count = 0;
    for (const char *p = status; (p = strstr(p, LOCK_MASK_CHAR)) != NULL; p += LOCK_MASK_CHAR_LEN)
        ++count;
    ming_lock_paint_method(cr, g_background, w, h, g_font, &g_display_time, count,
                          failed_shown, g_privacy_shade, fp_hint());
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
    XSync(dpy, False);
    g_privacy_shade = privacy_shade_allowed();

    fp_start(false);
    while (running) {
        while (XPending(dpy) > 0) {
            XNextEvent(dpy, &ev);
            if ((ev.type == KeyPress || ev.type == ButtonPress) && ev.xany.send_event)
                continue;
            if (g_privacy_shade && (ev.type == KeyPress || ev.type == ButtonPress)) {
                bool resume = ev.type == ButtonPress ? ev.xbutton.button == Button1 :
                              XLookupKeysym(&ev.xkey, 0) == XK_space;
                if (!resume)
                    continue;
                if (privacy_shade_allowed()) {
                    running = false;
                    break;
                }
                /* Account acquired a password, was locked, or could not
                 * be checked. Do not replay the wake key into the prompt. */
                g_privacy_shade = false;
                clear_input("recheck");
                update_clock();
                redraw(dpy, win, w, h, "", false);
                continue;
            }
            if (ev.type == Expose && ev.xexpose.window == win) {
                /* 重绘壁纸、时钟和操作提示。
                 * 输入行只画掩码，绝不画 g_input 的内容。 */
                update_clock();
                build_mask_text(status, sizeof(status), "密码: ", g_input_chars);
                redraw(dpy, win, w, h, status, failed_shown);
            } else if (ev.type == KeyPress) {
                /* Map physical keys directly, without an external input method or clipboard.
                 * XLookupString can lose all but one byte on non-ASCII layouts. */
                KeySym ks = NoSymbol;
                unsigned int consumed = 0;
                if (!XkbLookupKeySym(dpy, ev.xkey.keycode, ev.xkey.state, &consumed, &ks))
                    continue;
                char buf[8] = {0};
                int n = xkb_keysym_to_utf8((xkb_keysym_t)ks, buf, sizeof(buf));
                n = n > 1 ? n-1 : 0;
                int backoff = 0;
                if (fp_scanning)
                    fp_cancel();
                if (ks == XK_F8 && !g_input_len && !g_too_long) {
                    failed_shown = false;
                    if (fp_ready)
                        fp_start(true);
                    else
                        fp_start(false);
                } else if (ks == XK_Return || ks == XK_KP_Enter) {
                    g_input[g_input_len] = '\0';
                    /* 1=通过；0=认证失败；-1=PAM 不可用 —— 后两者一律拒绝
                     * （fail-closed，PAM 坏了绝不能变成"免密解锁"）。 */
                    int verdict = g_too_long ? 0 : password_ok(current_username(), g_input);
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
                        do { --g_input_len; }
                        while (g_input_len && ((unsigned char)g_input[g_input_len] & 0xc0) == 0x80);
                        if (g_input_chars) --g_input_chars;
                        secure_zero(g_input + g_input_len,
                                    sizeof g_input - g_input_len);
                    }
                } else if (n > 0 && !(ev.xkey.state & (ControlMask | Mod4Mask))
                           && g_unichar_isprint(g_utf8_get_char(buf))) {
                    if (g_input_len + (size_t)n < MAX_PW && !g_too_long) {
                        memcpy(g_input + g_input_len, buf, (size_t)n);
                        g_input_len += (size_t)n;
                        ++g_input_chars;
                        g_input[g_input_len] = '\0';
                        failed_shown = false;
                    } else {
                        g_too_long = true;
                        failed_shown = true;
                    }
                }
                /* 无论走哪个分支（回车/Esc/退格/普通键/忽略的键），
                 * 都清掉按键转换写在栈上的副本 —— 那是口令明文
                 * 的第二个驻留点，不能只在"有字符输入"的分支里清。 */
                secure_zero(buf, sizeof buf);
                /* 重绘：输入行只用掩码。 */
                update_clock();
                build_mask_text(status, sizeof(status), "密码: ", g_input_chars);
                redraw(dpy, win, w, h, status, failed_shown);
                /* 失败退避：先把提示画出来再睡；期间键盘仍被本进程抓住。 */
                if (backoff > 0) {
                    fprintf(stderr, "ming-lock: auth failed, backing off %ds\n",
                            backoff);
                    sleep((unsigned)backoff);
                }
            }
        }
        if (running && fp_child > 0) {
            int result = -1;
            pid_t done = waitpid(fp_child, &result, WNOHANG);
            if (done == fp_child || (done < 0 && errno == ECHILD)) {
                bool ok = done == fp_child && WIFEXITED(result) && WEXITSTATUS(result) == 0;
                fp_child = 0;
                if (fp_scanning && ok) {
                    running = false;
                    break;
                }
                if (fp_scanning)
                    fp_failed = true;
                else
                    fp_ready = ok;
                fp_scanning = false;
                last_clock = 0;
            }
        }
        /* 分钟变化时主动刷新，静止画面不依赖 Expose。 */
        time_t now = time(NULL);
        if (now / 60 != last_clock / 60) {
            last_clock = now;
            update_clock();
            build_mask_text(status, sizeof(status), "密码: ", g_input_chars);
            redraw(dpy, win, w, h, status, failed_shown);
        }
        usleep(50 * 1000);
    }

    fp_cancel();
    XUngrabKeyboard(dpy, CurrentTime);
    XUngrabPointer(dpy, CurrentTime);
    XDestroyWindow(dpy, win);
    XCloseDisplay(dpy);
    if (g_background)
        cairo_surface_destroy(g_background);
    if (g_font != NULL)
        pango_font_description_free(g_font);
    /* 退出前最后一道：任何残留的口令字节都不许跟着进程映像留在内存里。 */
    clear_input("exit");
    if (g_privacy_shade)
        fprintf(stderr, "ming-lock: privacy shade dismissed\n");
    else
        fprintf(stderr, "ming-lock: unlocked, exiting\n");
    return LOCK_EXIT_OK;
}
