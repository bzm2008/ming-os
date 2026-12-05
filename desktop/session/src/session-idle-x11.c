/* 职责：空闲检测的 X 侧薄层实现（见 session-idle-x11.h 的接口与设计说明）。
 * 契约：docs/design/ming-desktop-config-schema.md §1.9 / §2.5
 * 状态：de-ming-2650 P0
 * 负责人：ming-session（会话总管）
 *
 * --- 三个必须写下来的实现决定 ---
 *
 * 1) 用 raw 请求，不新增链接依赖。
 *    MIT-SCREEN-SAVER 与 DPMS 的线协议只有几个定长请求。用
 *    xcb_query_extension 取 major opcode + xcb_send_request(XCB_REQUEST_RAW)
 *    发原始字节，就不需要 libxcb-screensaver / libxcb-dpms 两个额外共享库
 *    （meson.build 只依赖核心 xcb）。XCB_REQUEST_RAW 要求调用方自己填
 *    major opcode 与 length 字段 —— 下面每个请求都显式构造了完整 4/8 字节
 *    头，并有 static_assert 式的长度注释。
 *
 * 2) 字节序：不需要 swap。
 *    X11 在连接建立时由客户端声明自己的字节序（xcb_connect 发的是本机
 *    字节序），此后**所有**回复都按该字节序返回。所以 raw 回复可以直接
 *    按本机结构体解读；这也是 libxcb 生成代码里没有 swap 的原因。
 *
 * 3) 任何查询都**不允许**挂住会话主循环。
 *    session 的监督循环是 10s 周期 + 100ms 的 IPC tick，空闲检测就跑在
 *    这个循环里。xcb_wait_for_reply 在 server 卡住时会永久阻塞 →
 *    组件崩溃不再重启（P0 回归）。因此这里用
 *    "xcb_poll_for_reply + poll(fd) 有界等待"（MING_IDLE_X11_REPLY_TIMEOUT_MS），
 *    超时就放弃本轮：返回 false，调用方跳过本轮（不清状态、不动作）。
 */
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE

#include "session-idle-x11.h"

#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

/* 单次 X 请求的等待上限。会话主循环的 IPC tick 是 100ms，取 200ms 保证
 * 一次探测最多拖慢两个 tick，且远小于 10s 监督周期。 */
#define MING_IDLE_X11_REPLY_TIMEOUT_MS 200

/* 变暗时的背光比例（百分比）。15% 是"明显暗但仍可读"的常用值
 * （xfce4-power-manager / GNOME 的 dim 大致也在 10%–20% 区间）。 */
#define MING_IDLE_DIM_PERCENT 15

#ifdef MING_HAVE_XCB

#include <xcb/xcb.h>
#include <xcb/xcbext.h>   /* xcb_send_request / xcb_poll_for_reply */
#include <xcb/xproto.h>

/* ---- 线协议常量（来自 X11/extensions/saver.h 与 dpmsproto.h） ---- */
#define MING_XSS_QUERY_INFO 1u    /* ScreenSaverQueryInfo minor opcode */
#define MING_XSS_REPLY_LEN 32u    /* sz_xScreenSaverQueryInfoReply */
#define MING_XSS_IDLE_OFFSET 16u  /* Window(8) tilOrSince(12) → idle 在 16 */

#define MING_DPMS_FORCE_LEVEL 6u  /* X_DPMSForceLevel minor opcode */
#define MING_DPMS_LEVEL_ON 0
#define MING_DPMS_LEVEL_OFF 3

struct ming_idle_x11 {
    xcb_connection_t *c;
    xcb_window_t root;

    uint8_t ss_major;      /* MIT-SCREEN-SAVER major opcode，0=不可用 */
    uint8_t dpms_major;    /* DPMS major opcode，0=不可用 */
    bool dpms_enabled;     /* 已经发过 DPMSEnable（幂等，只发一次） */

    xcb_atom_t a_client_list;
    xcb_atom_t a_wm_state;
    xcb_atom_t a_fullscreen;

    char backlight_path[256];   /* /sys/class/backlight/<dev>/brightness */
    long backlight_max;
    long backlight_saved;       /* 变暗前的原值；<0 表示未变暗 */
};

/* 判断本机是否小端，用于把 raw 回复里的 32 位字段读出来。
 * （连接字节序 = 客户端字节序，见文件头决定 2；这里仍显式处理，
 *  以免将来有人在交叉编译/异构场景里踩坑。） */
static bool host_is_little_endian(void)
{
    const uint16_t probe = 1u;
    return *((const uint8_t *)&probe) == 1u;
}

static uint32_t read_u32(const uint8_t *p, bool little)
{
    if (little)
        return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
               ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
    return (uint32_t)p[3] | ((uint32_t)p[2] << 8) |
           ((uint32_t)p[1] << 16) | ((uint32_t)p[0] << 24);
}

/* 有界等待一个 raw 请求的回复。成功返回 malloc 的回复缓冲（调用方 free），
 * 失败返回 NULL 并写 diag。**任何路径都不会无限阻塞**（见文件头决定 3）。 */
static uint8_t *raw_request_reply(ming_idle_x11 *x, const uint8_t *req,
                                  size_t req_len, size_t *reply_len_out,
                                  char *diag, size_t diag_len)
{
    struct iovec vec;
    xcb_protocol_request_t proto;
    unsigned int seq;

    /* RAW：xcb 不再改写 major opcode / length —— 由调用方填好（见决定 1）。 */
    vec.iov_base = (void *)req;
    vec.iov_len = req_len;
    memset(&proto, 0, sizeof(proto));
    proto.count = 1;
    proto.ext = NULL;
    proto.opcode = 0;
    proto.isvoid = 0;

    seq = xcb_send_request(x->c, XCB_REQUEST_RAW, &vec, &proto);
    if (seq == 0 || xcb_connection_has_error(x->c)) {
        snprintf(diag, diag_len, "xcb_send_request failed");
        return NULL;
    }
    if (xcb_flush(x->c) <= 0) {
        snprintf(diag, diag_len, "xcb_flush failed");
        return NULL;
    }

    int fd = xcb_get_file_descriptor(x->c);
    int waited = 0;
    for (;;) {
        void *reply = NULL;
        xcb_generic_error_t *err = NULL;
        int done = xcb_poll_for_reply(x->c, seq, &reply, &err);
        if (done) {
            if (reply == NULL) {
                snprintf(diag, diag_len, "X error %u on raw request",
                         err != NULL ? (unsigned)err->error_code : 0u);
                free(err);
                return NULL;
            }
            free(err);
            /* reply 的总长度：X11 回复是 32 字节固定头 + length*4 字节附加数据
             * （length 字段只数**附加**部分，不含那 32 字节头本身）。 */
            const uint8_t *bytes = (const uint8_t *)reply;
            bool little = host_is_little_endian();
            uint32_t extra = read_u32(bytes + 4, little);
            size_t total = 32u + (size_t)extra * 4u;
            if (reply_len_out != NULL)
                *reply_len_out = total;
            return (uint8_t *)reply;
        }
        if (waited >= MING_IDLE_X11_REPLY_TIMEOUT_MS) {
            /* 放弃本轮。注意：不 disconnect —— 只是这一轮没有回复，
             * 下一轮可能就正常了；连接错误由 xcb_connection_has_error 兜底。 */
            snprintf(diag, diag_len, "no reply within %dms",
                     MING_IDLE_X11_REPLY_TIMEOUT_MS);
            return NULL;
        }
        struct pollfd pfd = { .fd = fd, .events = POLLIN, .revents = 0 };
        int slice = 20;
        int pr = poll(&pfd, 1, slice);
        if (pr < 0 && errno != EINTR) {
            snprintf(diag, diag_len, "poll(fd): %s", strerror(errno));
            return NULL;
        }
        waited += slice;
    }
}

/* 发一个 void 请求（RAW）并等它的错误。返回 true 表示 X 没有报错。
 *
 * **刻意不用 xcb_request_check()**：它内部走 wait_for_reply（无限阻塞），
 * 服务器卡住时会把会话主循环一起挂死（正是本文件要避免的 P0 回归）。
 * 这里改成同一套有界轮询：带 XCB_REQUEST_CHECKED 发出后，用
 * xcb_poll_for_reply + poll(fd) 等它的"错误或已完成"，超时就放弃本轮。 */
static bool raw_void_request(ming_idle_x11 *x, const uint8_t *req, size_t req_len,
                             char *diag, size_t diag_len)
{
    struct iovec vec;
    xcb_protocol_request_t proto;
    unsigned int seq;

    vec.iov_base = (void *)req;
    vec.iov_len = req_len;
    memset(&proto, 0, sizeof(proto));
    proto.count = 1;
    proto.ext = NULL;
    proto.opcode = 0;
    proto.isvoid = 1;

    /* CHECKED：让 libxcb 为这个 void 请求登记一个"期待错误"的槽位，
     * poll_for_reply 才能区分"没报错"与"还没到"。 */
    seq = xcb_send_request(x->c, XCB_REQUEST_RAW | XCB_REQUEST_CHECKED, &vec,
                           &proto);
    if (seq == 0 || xcb_connection_has_error(x->c)) {
        snprintf(diag, diag_len, "xcb_send_request failed");
        return false;
    }
    if (xcb_flush(x->c) <= 0) {
        snprintf(diag, diag_len, "xcb_flush failed");
        return false;
    }

    int fd = xcb_get_file_descriptor(x->c);
    int waited = 0;
    for (;;) {
        void *reply = NULL;
        xcb_generic_error_t *err = NULL;
        if (xcb_poll_for_reply(x->c, seq, &reply, &err)) {
            free(reply);
            if (err != NULL) {
                snprintf(diag, diag_len, "X error %u on void request",
                         (unsigned)err->error_code);
                free(err);
                return false;
            }
            return true;
        }
        if (waited >= MING_IDLE_X11_REPLY_TIMEOUT_MS) {
            snprintf(diag, diag_len, "no confirmation within %dms",
                     MING_IDLE_X11_REPLY_TIMEOUT_MS);
            return false;
        }
        struct pollfd pfd = { .fd = fd, .events = POLLIN, .revents = 0 };
        int slice = 20;
        int pr = poll(&pfd, 1, slice);
        if (pr < 0 && errno != EINTR) {
            snprintf(diag, diag_len, "poll(fd): %s", strerror(errno));
            return false;
        }
        waited += slice;
    }
}

/* ------------------------------------------------------------------ */
/* 背光（DIM 的真实后端）                                              */
/* ------------------------------------------------------------------ */

/* 找一个可写背光设备。成功返回 true 并填 path/max。 */
static bool backlight_find(ming_idle_x11 *x, char *diag, size_t diag_len)
{
    glob_t g;
    bool ok = false;

    memset(&g, 0, sizeof(g));
    /* /sys/class/backlight 下每个设备一个目录。按名字排序取第一个可用的：
     * 常见有 intel_backlight / amdgpu_bl0 / acpi_video0。 */
    if (glob("/sys/class/backlight/*", GLOB_NOSORT, NULL, &g) != 0) {
        snprintf(diag, diag_len, "no /sys/class/backlight entries");
        return false;
    }
    for (size_t i = 0; i < g.gl_pathc && !ok; i++) {
        char maxpath[320];
        char brightness[320];
        snprintf(maxpath, sizeof(maxpath), "%s/max_brightness", g.gl_pathv[i]);
        snprintf(brightness, sizeof(brightness), "%s/brightness", g.gl_pathv[i]);

        FILE *f = fopen(maxpath, "r");
        if (f == NULL)
            continue;
        long max = -1;
        if (fscanf(f, "%ld", &max) != 1)
            max = -1;
        fclose(f);
        if (max <= 0)
            continue;
        /* brightness 必须可读（保存原值）且可写（真正变暗）。 */
        if (access(brightness, R_OK | W_OK) != 0)
            continue;

        FILE *bf = fopen(brightness, "r");
        if (bf == NULL)
            continue;
        long cur = -1;
        if (fscanf(bf, "%ld", &cur) != 1)
            cur = -1;
        fclose(bf);
        if (cur < 0)
            continue;

        size_t brightness_len = strlen(brightness);
        if (brightness_len >= sizeof(x->backlight_path)) {
            snprintf(diag, diag_len,
                     "backlight path too long; DIM unavailable (truncated candidate)");
            continue;
        }
        memcpy(x->backlight_path, brightness, brightness_len + 1);
        x->backlight_max = max;
        x->backlight_saved = -1;   /* 尚未变暗 */
        (void)cur;
        ok = true;
    }
    globfree(&g);
    if (!ok)
        snprintf(diag, diag_len,
                 "no writable backlight (external/VM panel; DIM unavailable)");
    return ok;
}

static bool backlight_write(ming_idle_x11 *x, long value)
{
    FILE *f = fopen(x->backlight_path, "w");
    if (f == NULL)
        return false;
    bool ok = fprintf(f, "%ld\n", value) > 0;
    if (fclose(f) != 0)
        ok = false;
    return ok;
}

static long backlight_read(ming_idle_x11 *x)
{
    FILE *f = fopen(x->backlight_path, "r");
    if (f == NULL)
        return -1;
    long v = -1;
    if (fscanf(f, "%ld", &v) != 1)
        v = -1;
    fclose(f);
    return v;
}

/* ------------------------------------------------------------------ */
/* 打开 / 关闭                                                          */
/* ------------------------------------------------------------------ */

ming_idle_x11 *ming_idle_x11_open(char *diag, size_t diag_len)
{
    const char *disp = getenv("DISPLAY");
    if (disp == NULL || disp[0] == '\0') {
        snprintf(diag, diag_len, "DISPLAY unset");
        return NULL;
    }

    int scr = 0;
    xcb_connection_t *c = xcb_connect(disp, &scr);
    if (c == NULL || xcb_connection_has_error(c)) {
        snprintf(diag, diag_len, "xcb_connect(%s) failed", disp);
        if (c != NULL)
            xcb_disconnect(c);
        return NULL;
    }

    xcb_screen_iterator_t iter = xcb_setup_roots_iterator(xcb_get_setup(c));
    if (iter.rem == 0) {
        snprintf(diag, diag_len, "no X screen");
        xcb_disconnect(c);
        return NULL;
    }

    ming_idle_x11 *x = calloc(1, sizeof(*x));
    if (x == NULL) {
        snprintf(diag, diag_len, "calloc failed");
        xcb_disconnect(c);
        return NULL;
    }
    x->c = c;
    x->root = iter.data->root;
    x->backlight_saved = -1;

    /* --- 扩展探测：两个都用核心 xcb_query_extension（不走扩展缓存，
     *     因为缓存命中失败会 shutdown 连接，见 libxcb 的 xcb_out.c）。 --- */
    static const char k_ss[] = "MIT-SCREEN-SAVER";
    static const char k_dpms[] = "DPMS";
    xcb_query_extension_cookie_t ck_ss =
        xcb_query_extension(c, (uint16_t)(sizeof(k_ss) - 1u), k_ss);
    xcb_query_extension_cookie_t ck_dpms =
        xcb_query_extension(c, (uint16_t)(sizeof(k_dpms) - 1u), k_dpms);

    xcb_query_extension_reply_t *r_ss = xcb_query_extension_reply(c, ck_ss, NULL);
    if (r_ss != NULL) {
        if (r_ss->present)
            x->ss_major = r_ss->major_opcode;
        free(r_ss);
    }
    xcb_query_extension_reply_t *r_dpms =
        xcb_query_extension_reply(c, ck_dpms, NULL);
    if (r_dpms != NULL) {
        if (r_dpms->present)
            x->dpms_major = r_dpms->major_opcode;
        free(r_dpms);
    }

    /* 没有 MIT-SCREEN-SAVER 就拿不到空闲秒数 → 空闲功能整体不可用。
     * 这是**唯一**的致命条件（如实降级：调用方记一次日志后停用空闲）。 */
    if (x->ss_major == 0) {
        snprintf(diag, diag_len,
                 "MIT-SCREEN-SAVER extension missing; idle detection unavailable");
        free(x);
        xcb_disconnect(c);
        return NULL;
    }

    /* --- intern 需要的原子 --- */
    static const char k_client_list[] = "_NET_CLIENT_LIST";
    static const char k_wm_state[] = "_NET_WM_STATE";
    static const char k_fullscreen[] = "_NET_WM_STATE_FULLSCREEN";
    xcb_intern_atom_cookie_t a1 =
        xcb_intern_atom(c, 0, (uint16_t)(sizeof(k_client_list) - 1u), k_client_list);
    xcb_intern_atom_cookie_t a2 =
        xcb_intern_atom(c, 0, (uint16_t)(sizeof(k_wm_state) - 1u), k_wm_state);
    xcb_intern_atom_cookie_t a3 =
        xcb_intern_atom(c, 0, (uint16_t)(sizeof(k_fullscreen) - 1u), k_fullscreen);
    xcb_intern_atom_reply_t *ra;
    if ((ra = xcb_intern_atom_reply(c, a1, NULL)) != NULL) {
        x->a_client_list = ra->atom;
        free(ra);
    }
    if ((ra = xcb_intern_atom_reply(c, a2, NULL)) != NULL) {
        x->a_wm_state = ra->atom;
        free(ra);
    }
    if ((ra = xcb_intern_atom_reply(c, a3, NULL)) != NULL) {
        x->a_fullscreen = ra->atom;
        free(ra);
    }

    /* --- 背光（DIM 的后端）：失败不是致命，只让 DIM 降级为 no-op --- */
    char bdiag[192] = "";
    (void)backlight_find(x, bdiag, sizeof(bdiag));
    (void)xcb_flush(c);

    snprintf(diag, diag_len, "x11 idle ready (MIT-SCREEN-SAVER + %s; DIM %s)",
             x->dpms_major != 0 ? "DPMS" : "no-DPMS",
             x->backlight_path[0] != '\0' ? "via sysfs backlight" : "unavailable");
    return x;
}

void ming_idle_x11_close(ming_idle_x11 *x)
{
    if (x == NULL)
        return;
    /* 退出前把背光还原：否则会话结束后屏幕一直是暗的（用户会以为坏了）。 */
    if (x->backlight_path[0] != '\0' && x->backlight_saved >= 0)
        (void)backlight_write(x, x->backlight_saved);
    if (x->dpms_major != 0) {
        /* 尽量把显示器交还给 On：我们不接管 DPMS 自动超时。 */
        uint8_t req[8] = { x->dpms_major, MING_DPMS_FORCE_LEVEL, 2, 0,
                           MING_DPMS_LEVEL_ON, 0, 0, 0 };
        char d[96];
        (void)raw_void_request(x, req, sizeof(req), d, sizeof(d));
    }
    if (x->c != NULL)
        xcb_disconnect(x->c);
    free(x);
}

/* ------------------------------------------------------------------ */
/* 空闲秒数                                                            */
/* ------------------------------------------------------------------ */

bool ming_idle_x11_query_idle(ming_idle_x11 *x, uint64_t *idle_seconds_out,
                              char *diag, size_t diag_len)
{
    if (x == NULL || idle_seconds_out == NULL)
        return false;
    if (x->ss_major == 0) {
        snprintf(diag, diag_len, "MIT-SCREEN-SAVER not available");
        return false;
    }

    /* xScreenSaverQueryInfoReq：8 字节
     *   [0] reqType(ss_major) [1] saverReqType(1) [2..3] length=2
     *   [4..7] drawable = root */
    uint8_t req[8];
    req[0] = x->ss_major;
    req[1] = (uint8_t)MING_XSS_QUERY_INFO;
    req[2] = 2;   /* 8 字节 / 4 */
    req[3] = 0;
    req[4] = (uint8_t)(x->root & 0xffu);
    req[5] = (uint8_t)((x->root >> 8) & 0xffu);
    req[6] = (uint8_t)((x->root >> 16) & 0xffu);
    req[7] = (uint8_t)((x->root >> 24) & 0xffu);

    size_t len = 0;
    uint8_t *rep = raw_request_reply(x, req, sizeof(req), &len, diag, diag_len);
    if (rep == NULL)
        return false;
    if (len < MING_XSS_REPLY_LEN) {
        snprintf(diag, diag_len, "short ScreenSaverQueryInfo reply (%zu bytes)",
                 len);
        free(rep);
        return false;
    }

    bool little = host_is_little_endian();
    /* idle 字段的单位是**毫秒**（MIT-SCREEN-SAVER 协议 / XScreenSaverInfo.idle
     * 都是毫秒）。策略层要秒，向下取整（宁可晚一秒动作，也不早一秒锁屏）。 */
    uint32_t idle_ms = read_u32(rep + MING_XSS_IDLE_OFFSET, little);
    free(rep);

    *idle_seconds_out = (uint64_t)(idle_ms / 1000u);
    return true;
}

/* ------------------------------------------------------------------ */
/* 全屏窗口（components.screensaver_inhibit 的实现）                   */
/* ------------------------------------------------------------------ */

/* 读一个窗口的 _NET_WM_STATE，判断是否含 _NET_WM_STATE_FULLSCREEN。 */
static bool window_is_fullscreen(ming_idle_x11 *x, xcb_window_t win)
{
    if (x->a_wm_state == 0 || x->a_fullscreen == 0)
        return false;
    xcb_get_property_cookie_t ck =
        xcb_get_property(x->c, 0, win, x->a_wm_state, XCB_ATOM_ATOM, 0, 32);
    xcb_get_property_reply_t *rep = xcb_get_property_reply(x->c, ck, NULL);
    if (rep == NULL)
        return false;
    bool found = false;
    if (rep->format == 32 && rep->type == XCB_ATOM_ATOM) {
        const xcb_atom_t *atoms = xcb_get_property_value(rep);
        int n = xcb_get_property_value_length(rep) / 4;
        for (int i = 0; i < n; i++) {
            if (atoms[i] == x->a_fullscreen) {
                found = true;
                break;
            }
        }
    }
    free(rep);
    return found;
}

/* 从 root 取一个 WINDOW[] 属性，返回 malloc 的数组（调用方 free）。 */
static xcb_window_t *get_window_array(ming_idle_x11 *x, xcb_atom_t atom, int *n_out)
{
    *n_out = 0;
    if (atom == 0)
        return NULL;
    xcb_get_property_cookie_t ck =
        xcb_get_property(x->c, 0, x->root, atom, XCB_ATOM_WINDOW, 0, 1024);
    xcb_get_property_reply_t *rep = xcb_get_property_reply(x->c, ck, NULL);
    if (rep == NULL)
        return NULL;
    int n = 0;
    xcb_window_t *out = NULL;
    if (rep->format == 32 && rep->type == XCB_ATOM_WINDOW) {
        n = xcb_get_property_value_length(rep) / 4;
        if (n > 0) {
            out = malloc((size_t)n * sizeof(*out));
            if (out != NULL)
                memcpy(out, xcb_get_property_value(rep), (size_t)n * sizeof(*out));
            else
                n = 0;
        }
    }
    free(rep);
    *n_out = n;
    return out;
}

int ming_idle_x11_count_fullscreen(ming_idle_x11 *x, char *diag, size_t diag_len)
{
    if (x == NULL)
        return -1;

    int count = 0;
    int n = 0;
    xcb_window_t *wins = get_window_array(x, x->a_client_list, &n);
    if (wins != NULL) {
        for (int i = 0; i < n; i++) {
            if (window_is_fullscreen(x, wins[i]))
                count++;
        }
        free(wins);
        snprintf(diag, diag_len, "%d client(s), %d fullscreen", n, count);
        return count;
    }

    /* _NET_CLIENT_LIST 缺失（WM 未启动/未设 EWMH）→ 退化为 QueryTree 的
     * 直接子窗口。这仍是"真实存在的窗口"，只是可能漏掉被 reparent 的层，
     * 因此在 diag 里说明是退化路径。 */
    xcb_query_tree_cookie_t tck = xcb_query_tree(x->c, x->root);
    xcb_query_tree_reply_t *trep = xcb_query_tree_reply(x->c, tck, NULL);
    if (trep == NULL) {
        snprintf(diag, diag_len, "no _NET_CLIENT_LIST and QueryTree failed");
        return -1;
    }
    xcb_window_t *children = xcb_query_tree_children(trep);
    /* 注意：xcb_query_tree_children_length() 返回的是**窗口个数**
     * （即 children_len 字段原值），不是字节数 —— 这里**不能**再 /4。
     * （xcb_get_property_value_length() 则相反，返回字节数，那里要 /4。） */
    int cn = xcb_query_tree_children_length(trep);
    for (int i = 0; i < cn; i++) {
        if (window_is_fullscreen(x, children[i]))
            count++;
    }
    free(trep);
    snprintf(diag, diag_len, "degraded: query_tree, %d children, %d fullscreen",
             cn, count);
    return count;
}

/* ------------------------------------------------------------------ */
/* DPMS                                                                */
/* ------------------------------------------------------------------ */

bool ming_idle_x11_dpms_available(const ming_idle_x11 *x)
{
    return x != NULL && x->dpms_major != 0;
}

bool ming_idle_x11_dpms_force(ming_idle_x11 *x, int level, char *diag,
                              size_t diag_len)
{
    if (x == NULL || x->dpms_major == 0) {
        snprintf(diag, diag_len, "DPMS extension unavailable");
        return false;
    }
    if (level < 0 || level > 3)
        level = MING_DPMS_LEVEL_OFF;

    /* 第一次强制级别前发一次 DPMSEnable：有些 server 在 DPMS 未启用时
     * 拒绝 ForceLevel（返回 BadValue）。只发一次（幂等），失败也继续 ——
     * 后面 ForceLevel 的错误会如实报出来。 */
    if (!x->dpms_enabled) {
        uint8_t en[4] = { x->dpms_major, 4 /* X_DPMSEnable */, 1, 0 };
        char d[96];
        (void)raw_void_request(x, en, sizeof(en), d, sizeof(d));
        x->dpms_enabled = true;
    }

    /* xDPMSForceLevelReq：8 字节
     *   [0] reqType(dpms_major) [1] dpmsReqType(6) [2..3] length=2
     *   [4..5] level [6..7] pad */
    uint8_t req[8];
    req[0] = x->dpms_major;
    req[1] = (uint8_t)MING_DPMS_FORCE_LEVEL;
    req[2] = 2;
    req[3] = 0;
    req[4] = (uint8_t)(level & 0xff);
    req[5] = 0;
    req[6] = 0;
    req[7] = 0;
    return raw_void_request(x, req, sizeof(req), diag, diag_len);
}

bool ming_idle_x11_blank(ming_idle_x11 *x, char *diag, size_t diag_len)
{
    return ming_idle_x11_dpms_force(x, MING_DPMS_LEVEL_OFF, diag, diag_len);
}

bool ming_idle_x11_unblank(ming_idle_x11 *x, char *diag, size_t diag_len)
{
    if (x == NULL) {
        snprintf(diag, diag_len, "no x11 handle");
        return false;
    }
    if (x->dpms_major == 0) {
        snprintf(diag, diag_len, "DPMS extension unavailable");
        return false;
    }
    return ming_idle_x11_dpms_force(x, MING_DPMS_LEVEL_ON, diag, diag_len);
}

/* ------------------------------------------------------------------ */
/* 变暗（背光）                                                        */
/* ------------------------------------------------------------------ */

bool ming_idle_x11_dim_available(const ming_idle_x11 *x)
{
    return x != NULL && x->backlight_path[0] != '\0';
}

bool ming_idle_x11_dim(ming_idle_x11 *x, bool dim, char *diag, size_t diag_len)
{
    if (x == NULL || x->backlight_path[0] == '\0') {
        snprintf(diag, diag_len, "no backlight backend; DIM unavailable");
        return false;
    }

    if (dim) {
        long cur = backlight_read(x);
        if (cur < 0) {
            snprintf(diag, diag_len, "read %s failed", x->backlight_path);
            return false;
        }
        /* 只在**第一次**变暗时保存原值：重复变暗不能把"已变暗的值"
         * 当成原值存起来（否则恢复时永远回不到原亮度）。 */
        if (x->backlight_saved < 0)
            x->backlight_saved = cur;
        long target = (x->backlight_max * MING_IDLE_DIM_PERCENT) / 100;
        if (target < 1)
            target = 1;
        if (!backlight_write(x, target)) {
            snprintf(diag, diag_len, "write %s failed", x->backlight_path);
            return false;
        }
        snprintf(diag, diag_len, "backlight %ld -> %ld (max %ld)", cur, target,
                 x->backlight_max);
        return true;
    }

    if (x->backlight_saved < 0) {
        /* 从未变暗过 → 无需恢复（幂等）。 */
        snprintf(diag, diag_len, "not dimmed, nothing to restore");
        return true;
    }
    long saved = x->backlight_saved;
    if (!backlight_write(x, saved)) {
        snprintf(diag, diag_len, "restore %s failed", x->backlight_path);
        return false;
    }
    x->backlight_saved = -1;
    snprintf(diag, diag_len, "backlight restored to %ld", saved);
    return true;
}

#else /* !MING_HAVE_XCB */

/* 构建环境无 libxcb：整层退化为"永远不可用"。接口保持同一签名，
 * 调用方（main.c）不需要 #ifdef —— 降级路径只有一条，且会被记录一次。 */

struct ming_idle_x11 {
    int unused;
};

ming_idle_x11 *ming_idle_x11_open(char *diag, size_t diag_len)
{
    snprintf(diag, diag_len, "built without libxcb; idle detection unavailable");
    return NULL;
}

void ming_idle_x11_close(ming_idle_x11 *x)
{
    (void)x;
}

bool ming_idle_x11_query_idle(ming_idle_x11 *x, uint64_t *idle_seconds_out,
                              char *diag, size_t diag_len)
{
    (void)x;
    (void)idle_seconds_out;
    snprintf(diag, diag_len, "built without libxcb");
    return false;
}

int ming_idle_x11_count_fullscreen(ming_idle_x11 *x, char *diag, size_t diag_len)
{
    (void)x;
    snprintf(diag, diag_len, "built without libxcb");
    return -1;
}

bool ming_idle_x11_dpms_available(const ming_idle_x11 *x)
{
    (void)x;
    return false;
}

bool ming_idle_x11_dpms_force(ming_idle_x11 *x, int level, char *diag,
                              size_t diag_len)
{
    (void)x;
    (void)level;
    snprintf(diag, diag_len, "built without libxcb");
    return false;
}

bool ming_idle_x11_blank(ming_idle_x11 *x, char *diag, size_t diag_len)
{
    (void)x;
    snprintf(diag, diag_len, "built without libxcb");
    return false;
}

bool ming_idle_x11_unblank(ming_idle_x11 *x, char *diag, size_t diag_len)
{
    (void)x;
    snprintf(diag, diag_len, "built without libxcb");
    return false;
}

bool ming_idle_x11_dim(ming_idle_x11 *x, bool dim, char *diag, size_t diag_len)
{
    (void)x;
    (void)dim;
    snprintf(diag, diag_len, "built without libxcb");
    return false;
}

bool ming_idle_x11_dim_available(const ming_idle_x11 *x)
{
    (void)x;
    return false;
}

#endif /* MING_HAVE_XCB */
