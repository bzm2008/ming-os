/* 职责：ming-lock —— 会话锁屏。由 os.ming.Session1.Lock() 拉起（M2 简化 IPC
 *       的 lock 请求），最小可用形态：全屏黑底 + 时钟 + 密码输入。
 *       安全硬要求：
 *         - override-redirect 全屏窗口（不经 WM 摆放，盖住一切，不进
 *           _NET_CLIENT_LIST）；
 *         - XGrabKeyboard + XGrabPointer 抓输入，其他窗口收不到键盘；
 *         - 密码校验走 PAM（服务名 ming-lock，pam_authenticate +
 *           pam_acct_mgmt），通过后退出；Esc 取消输入。
 *         - 无任何内置口令；PAM 不可用一律拒绝（fail-closed）。
 * 契约：docs/design/ming-desktop-dbus-api.md（§2.1 Lock）
 * 状态：DE-MING-2650（PAM 接入替换 M2 桩；M6 换 xcb + tokens.css 视觉统一）
 * 负责人：ming-shell（锁屏层）/ ming-session（编排）
 */
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE

#include <X11/Xlib.h>
#include <X11/keysym.h>
#include <X11/Xutil.h>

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

    Font font = XLoadFont(dpy, "fixed");
    (void)font; /* M6：GTK 视觉统一时改用 tokens 字体 */
    XColor white, dummy;
    XAllocNamedColor(dpy, DefaultColormap(dpy, scr), "#ffffff", &white, &dummy);
    XColor dim;
    XAllocNamedColor(dpy, DefaultColormap(dpy, scr), "#888888", &dim, &dummy);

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
                XSetForeground(dpy, DefaultGC(dpy, scr), white.pixel);
                XDrawString(dpy, win, DefaultGC(dpy, scr), w / 2 - 100, h / 2 - 40,
                            g_clock_text, (int)strlen(g_clock_text));
                const char *hint = "请输入密码解锁，回车确认，Esc 清空";
                XSetForeground(dpy, DefaultGC(dpy, scr), dim.pixel);
                XDrawString(dpy, win, DefaultGC(dpy, scr), w / 2 - 110, h / 2,
                            hint, (int)strlen(hint));
                snprintf(status, sizeof(status), "密码: %s", g_input);
                XSetForeground(dpy, DefaultGC(dpy, scr), white.pixel);
                XDrawString(dpy, win, DefaultGC(dpy, scr), w / 2 - 110, h / 2 + 40,
                            status, (int)strlen(status));
                if (failed_shown) {
                    const char *err = LOCK_FAIL_MSG;
                    XSetForeground(dpy, DefaultGC(dpy, scr), dim.pixel);
                    XDrawString(dpy, win, DefaultGC(dpy, scr), w / 2 - 60,
                                h / 2 + 80, err, (int)strlen(err));
                }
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
                XClearWindow(dpy, win);
                update_clock();
                XSetForeground(dpy, DefaultGC(dpy, scr), white.pixel);
                XDrawString(dpy, win, DefaultGC(dpy, scr), w / 2 - 100, h / 2 - 40,
                            g_clock_text, (int)strlen(g_clock_text));
                const char *hint2 = "请输入密码解锁，回车确认，Esc 清空";
                XSetForeground(dpy, DefaultGC(dpy, scr), dim.pixel);
                XDrawString(dpy, win, DefaultGC(dpy, scr), w / 2 - 110, h / 2,
                            hint2, (int)strlen(hint2));
                snprintf(status, sizeof(status), "密码: %s", g_input);
                XSetForeground(dpy, DefaultGC(dpy, scr), white.pixel);
                XDrawString(dpy, win, DefaultGC(dpy, scr), w / 2 - 110, h / 2 + 40,
                            status, (int)strlen(status));
                if (failed_shown) {
                    const char *err2 = LOCK_FAIL_MSG;
                    XSetForeground(dpy, DefaultGC(dpy, scr), dim.pixel);
                    XDrawString(dpy, win, DefaultGC(dpy, scr), w / 2 - 60,
                                h / 2 + 80, err2, (int)strlen(err2));
                }
                XFlush(dpy);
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
    fprintf(stderr, "ming-lock: unlocked, exiting\n");
    return 0;
}
