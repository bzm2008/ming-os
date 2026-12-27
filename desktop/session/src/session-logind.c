/* 职责：logind 的 D-Bus 适配层实现（全项目唯一 include <systemd/sd-bus.h> 的文件）。
 *
 *       设计要点：
 *         · 只搬信号，不做决策（决策在 session-power-events.c）
 *         · 非阻塞：sd_bus_process() 在一个 fd 上读，主循环每 100ms 调一次
 *         · 连不上 → 返回 NULL + 原因，调用方记日志后继续跑（不退出会话）
 *         · 缺 libsystemd 头 → 整个文件退化成桩，签名不变，main.c 无 #ifdef
 *
 * 契约：docs/design/ming-desktop-dbus-api.md §7.2 / §7.3
 * 状态：de-ming-2650 B22（合盖不锁屏）
 * 负责人：ming-session（会话总管）
 */
#include "session-logind.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* 会话对象路径的兜底值。logind 保证
 * /org/freedesktop/login1/session/self 指向**调用方**的会话；
 * 正常情况下我们会先用 Manager.GetSession("auto") 拿到真实路径。 */
#define MING_LOGIND_SESSION_SELF "/org/freedesktop/login1/session/self"

#define MING_LOGIND_SERVICE   "org.freedesktop.login1"
#define MING_LOGIND_MGR_PATH  "/org/freedesktop/login1"
#define MING_LOGIND_MGR_IFACE "org.freedesktop.login1.Manager"
#define MING_LOGIND_SESS_IFACE "org.freedesktop.login1.Session"

/* Session.Lock() 的超时。这是 D13 兜底路径，宁可快速失败也不要把
 * 主循环卡住：1 秒足够 bus daemon 往返，超时说明总线有问题。 */
#define MING_LOGIND_CALL_TIMEOUT_USEC (1000ULL * 1000ULL)

#ifdef MING_HAVE_SDBUS

#include <systemd/sd-bus.h>

struct ming_logind {
    sd_bus *bus;
    sd_bus_slot *slot_lock;
    sd_bus_slot *slot_sleep;
    sd_bus_slot *slot_shutdown;
    ming_logind_cb cb;
    void *userdata;
    char session_path[160];
    bool available;
};

/* ---------------- 信号回调：只转发，不决策 ---------------- */

static int on_session_lock(sd_bus_message *m, void *userdata,
                           sd_bus_error *ret_error)
{
    (void)m;
    (void)ret_error;
    ming_logind *h = userdata;
    if (h != NULL && h->cb != NULL)
        h->cb(MING_POWER_SIGNAL_LOCK, h->userdata);
    /* 返回 0 = 已处理（返回负数会让 sd-bus 把错误回给发送方，
     * 而 logind 是广播信号，没有发送方在等）。 */
    return 0;
}

static int on_prepare_for_sleep(sd_bus_message *m, void *userdata,
                                sd_bus_error *ret_error)
{
    (void)ret_error;
    ming_logind *h = userdata;
    int going_to_sleep = 0;
    if (h == NULL)
        return 0;
    /* 读不到参数就**丢弃**这个信号（不猜 true/false）：
     * 猜成 true 会在唤醒时把用户锁在外面，猜成 false 会漏锁。 */
    if (sd_bus_message_read(m, "b", &going_to_sleep) < 0)
        return 0;
    if (h->cb != NULL) {
        h->cb(going_to_sleep ? MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER
                             : MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_LEAVE,
              h->userdata);
    }
    return 0;
}

static int on_prepare_for_shutdown(sd_bus_message *m, void *userdata,
                                   sd_bus_error *ret_error)
{
    (void)m;
    (void)ret_error;
    ming_logind *h = userdata;
    if (h != NULL && h->cb != NULL)
        h->cb(MING_POWER_SIGNAL_PREPARE_FOR_SHUTDOWN, h->userdata);
    return 0;
}

/* ---------------- 会话对象路径 ---------------- */

/* Manager.GetSession("auto") → 调用方自己的会话路径。
 * 失败就退回 /session/self（logind 保证它指向调用方）。 */
static void resolve_session_path(ming_logind *h)
{
    sd_bus_error err = SD_BUS_ERROR_NULL;
    sd_bus_message *reply = NULL;
    const char *path = NULL;

    snprintf(h->session_path, sizeof(h->session_path), "%s",
             MING_LOGIND_SESSION_SELF);
    if (sd_bus_call_method(h->bus, MING_LOGIND_SERVICE, MING_LOGIND_MGR_PATH,
                           MING_LOGIND_MGR_IFACE, "GetSession", &err, &reply,
                           "s", "auto") < 0) {
        sd_bus_error_free(&err);
        return; /* 用兜底路径，调用方日志里会看到 self */
    }
    if (sd_bus_message_read(reply, "o", &path) >= 0 && path != NULL &&
        path[0] == '/' && strlen(path) < sizeof(h->session_path)) {
        snprintf(h->session_path, sizeof(h->session_path), "%s", path);
    }
    sd_bus_message_unref(reply);
}

/* ---------------- 生命周期 ---------------- */

ming_logind *ming_logind_start(ming_logind_cb cb, void *userdata,
                               char *diag, size_t diag_len)
{
    ming_logind *h = NULL;
    int r;

    if (diag != NULL && diag_len > 0u)
        diag[0] = '\0';

    h = calloc(1, sizeof(*h));
    if (h == NULL) {
        if (diag != NULL && diag_len > 0u)
            snprintf(diag, diag_len, "out of memory");
        return NULL;
    }
    h->cb = cb;
    h->userdata = userdata;

    /* 1. 连 **system** bus（不是 session bus）。容器里通常没有
     *    /run/dbus/system_bus_socket → 这里就是"优雅降级"的落地点。 */
    r = sd_bus_open_system(&h->bus);
    if (r < 0) {
        if (diag != NULL && diag_len > 0u) {
            snprintf(diag, diag_len, "sd_bus_open_system: %s",
                     strerror(-r));
        }
        free(h);
        return NULL;
    }
    /* 兜底调用的超时必须设，否则 sd_bus_call_method 可能无限等。 */
    (void)sd_bus_set_method_call_timeout(h->bus, MING_LOGIND_CALL_TIMEOUT_USEC);

    resolve_session_path(h);

    /* 2. 订阅三个信号。任何一个失败都整体放弃（半订阅的适配层比
     *    完全没有更危险：用户以为合盖会锁，其实只有一个方向有效）。 */
    r = sd_bus_match_signal(h->bus, &h->slot_lock, MING_LOGIND_SERVICE,
                            h->session_path, MING_LOGIND_SESS_IFACE, "Lock",
                            on_session_lock, h);
    if (r < 0) {
        if (diag != NULL && diag_len > 0u)
            snprintf(diag, diag_len, "match Session.Lock: %s", strerror(-r));
        ming_logind_stop(h);
        return NULL;
    }
    r = sd_bus_match_signal(h->bus, &h->slot_sleep, MING_LOGIND_SERVICE,
                            MING_LOGIND_MGR_PATH, MING_LOGIND_MGR_IFACE,
                            "PrepareForSleep", on_prepare_for_sleep, h);
    if (r < 0) {
        if (diag != NULL && diag_len > 0u)
            snprintf(diag, diag_len, "match PrepareForSleep: %s", strerror(-r));
        ming_logind_stop(h);
        return NULL;
    }
    r = sd_bus_match_signal(h->bus, &h->slot_shutdown, MING_LOGIND_SERVICE,
                            MING_LOGIND_MGR_PATH, MING_LOGIND_MGR_IFACE,
                            "PrepareForShutdown", on_prepare_for_shutdown, h);
    if (r < 0) {
        if (diag != NULL && diag_len > 0u)
            snprintf(diag, diag_len, "match PrepareForShutdown: %s",
                     strerror(-r));
        ming_logind_stop(h);
        return NULL;
    }

    /* 3. 把 AddMatch 请求真正发出去（sd_bus_match_signal 只排队）。
     *    不 flush 的话要等下一次 tick 才发，可能错过紧接着的合盖信号。 */
    r = sd_bus_flush(h->bus);
    if (r < 0) {
        if (diag != NULL && diag_len > 0u)
            snprintf(diag, diag_len, "sd_bus_flush: %s", strerror(-r));
        ming_logind_stop(h);
        return NULL;
    }

    h->available = true;
    return h;
}

void ming_logind_stop(ming_logind *h)
{
    if (h == NULL)
        return;
    h->available = false;
    if (h->slot_shutdown != NULL)
        sd_bus_slot_unref(h->slot_shutdown);
    if (h->slot_sleep != NULL)
        sd_bus_slot_unref(h->slot_sleep);
    if (h->slot_lock != NULL)
        sd_bus_slot_unref(h->slot_lock);
    if (h->bus != NULL)
        sd_bus_flush_close_unref(h->bus);
    free(h);
}

bool ming_logind_available(const ming_logind *h)
{
    return h != NULL && h->available && h->bus != NULL;
}

const char *ming_logind_session_path(const ming_logind *h)
{
    if (h == NULL)
        return "";
    return h->session_path;
}

/* ---------------- 非阻塞轮询 ---------------- */

int ming_logind_tick(ming_logind *h)
{
    int processed = 0;
    int r;

    if (!ming_logind_available(h))
        return 0;

    /* sd_bus_process() 自己会在这个 fd 上做**非阻塞**读：有完整消息就
     * 派发（回调）并返回 >0，没有就返回 0。循环到 0 为止 = 把积压的
     * 消息一次清空。绝不调 sd_bus_wait()（那会阻塞主循环）。 */
    while ((r = sd_bus_process(h->bus, NULL)) > 0)
        processed++;
    if (r < 0) {
        /* 总线断了（dbus-daemon 重启 / systemd 退出）：停用本功能。
         * 返回 -1 让调用方记一条日志；会话继续跑。 */
        h->available = false;
        return -1;
    }
    return processed;
}

/* ---------------- Session.Lock()（D13 兜底第一档） ---------------- */

int ming_logind_lock_session(ming_logind *h)
{
    sd_bus_error err = SD_BUS_ERROR_NULL;
    int r;

    if (!ming_logind_available(h))
        return -1;
    /* 契约 §2.1：Session.Lock() 无参数、无返回。 */
    r = sd_bus_call_method(h->bus, MING_LOGIND_SERVICE, h->session_path,
                           MING_LOGIND_SESS_IFACE, "Lock", &err, NULL, "");
    sd_bus_error_free(&err);
    if (r < 0)
        return -1;
    /* 顺手把已排队的 Lock 请求刷出去：紧接着就要读锁屏状态了。 */
    (void)sd_bus_flush(h->bus);
    return 0;
}

int ming_logind_locked_hint(ming_logind *h, bool locked)
{
    sd_bus_message *msg = NULL;
    int r;
    if (!ming_logind_available(h))
        return -1;
    r = sd_bus_message_new_method_call(h->bus, &msg, MING_LOGIND_SERVICE,
                                      h->session_path, MING_LOGIND_SESS_IFACE,
                                      "SetLockedHint");
    if (r >= 0)
        r = sd_bus_message_append(msg, "b", locked ? 1 : 0);
    if (r >= 0)
        r = sd_bus_message_set_expect_reply(msg, 0);
    if (r >= 0)
        r = sd_bus_send(h->bus, msg, NULL);
    sd_bus_message_unref(msg);
    return r < 0 ? -1 : 0;
}

#else /* !MING_HAVE_SDBUS —— 无 libsystemd 头时的桩 */

/* 没有 libsystemd 头（或构建时显式关掉）时的实现：
 * 与真实实现**签名一字不差**，但永远返回"不可用 + 原因"。
 * main.c 因此不需要任何 #ifdef —— 降级路径只有一条。 */

struct ming_logind {
    int unused;
};

ming_logind *ming_logind_start(ming_logind_cb cb, void *userdata,
                               char *diag, size_t diag_len)
{
    (void)cb;
    (void)userdata;
    if (diag != NULL && diag_len > 0u) {
        snprintf(diag, diag_len,
                 "built without libsystemd (sd-bus); "
                 "lid/power signals disabled, IPC Session1.Lock() still works");
    }
    return NULL;
}

void ming_logind_stop(ming_logind *h)
{
    (void)h;
}

bool ming_logind_available(const ming_logind *h)
{
    (void)h;
    return false;
}

const char *ming_logind_session_path(const ming_logind *h)
{
    (void)h;
    return "";
}

int ming_logind_tick(ming_logind *h)
{
    (void)h;
    return 0;
}

int ming_logind_lock_session(ming_logind *h)
{
    (void)h;
    return -1;
}

int ming_logind_locked_hint(ming_logind *h, bool locked)
{
    (void)h;
    (void)locked;
    return -1;
}

#endif /* MING_HAVE_SDBUS */
