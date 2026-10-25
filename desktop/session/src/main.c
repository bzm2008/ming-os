/* 职责：ming-session 进程入口 —— 会话 leader。启动顺序（硬约束，不可交换）：
 *         settings 后端 → wm → shell → store/updated → 通知守护 → 输入法/音频/电源
 *         → OOBE 检查 → 窗口恢复 → startup_apps → 进入 10s 监督循环。
 *       同时负责崩溃重启、降级决策（D1..D4）、锁屏与休眠编排。
 * 契约：docs/design/ming-desktop-ipc-summary.md（§3 启动顺序、§4 失败与降级）
 *       docs/design/ming-desktop-dbus-api.md（§2 os.ming.Session1）
 *       docs/design/ming-desktop-config-schema.md（§4 session.json）
 * 状态：M2 实现
 * 负责人：ming-session（会话总管）
 */
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE

#include "session-launch.h"
#include "session-proc.h"
#include "session-ipc.h"

#include <errno.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/un.h>

#define MING_SESSION_LOG_DIR  "%s/.local/state/ming"
#define MING_SESSION_LOG_FILE "session.log"
#define MING_SESSION_STOP_GRACE_MS 5000  /* 契约 2.6：TERM 后 5s 再 KILL */

static FILE *g_log;
static ming_child g_children[COMP_COUNT];
static unsigned g_total_restarts;
static volatile sig_atomic_t g_shutdown_requested;
static bool g_locked;
static int g_ipc_listen_fd = -1;

/* ------------------------------------------------------------------ */
/* 结构化日志：~/.local/state/ming/session.log（0600，只记事件与错误）    */
/* ------------------------------------------------------------------ */

static void log_open(void)
{
    const char *home = getenv("HOME");
    char path[512];
    snprintf(path, sizeof(path), MING_SESSION_LOG_DIR, home ? home : "/root");
    mkdir(path, 0700); /* 忽略 EEXIST */
    strncat(path, "/" MING_SESSION_LOG_FILE, sizeof(path) - strlen(path) - 1);
    g_log = fopen(path, "a");
    if (g_log != NULL) {
        int fd = fileno(g_log);
        if (fd >= 0)
            fchmod(fd, 0600);
    }
}

static void log_event(const char *event, const char *component, const char *detail,
                      int exit_code, unsigned restarts)
{
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    struct tm tm;
    localtime_r(&ts.tv_sec, &tm);
    char stamp[32];
    strftime(stamp, sizeof(stamp), "%Y-%m-%dT%H:%M:%S", &tm);
    /* 结构化一行：ts | event | component | detail | exit_code | restarts */
    fprintf(stderr, "%s.%03ld ming-session: event=%s component=%s detail=%s exit_code=%d restarts=%u\n",
            stamp, ts.tv_nsec / 1000000, event, component ? component : "-",
            detail ? detail : "-", exit_code, restarts);
    if (g_log != NULL) {
        fprintf(g_log, "%s.%03ld event=%s component=%s detail=%s exit_code=%d restarts=%u\n",
                stamp, ts.tv_nsec / 1000000, event, component ? component : "-",
                detail ? detail : "-", exit_code, restarts);
        fflush(g_log);
    }
}

/* ------------------------------------------------------------------ */
/* 启动一个组件并按契约做就绪探测 / 重试 / 降级                          */
/* ------------------------------------------------------------------ */

static void mark_degraded(ming_component comp, ming_degrade d)
{
    ming_child *c = &g_children[comp];
    c->sup.degraded = true;
    const ming_component_spec *spec = ming_component_table(NULL);
    switch (d) {
    case DEGRADE_WM_BUILTIN:
    case DEGRADE_WM_BUILTIN_AFTER3:
        /* D1：内置最小 WM 模式 + 通知（M2 阶段以日志 + 状态字段承载） */
        log_event("degrade", spec[comp].name, "D1 builtin-minimal-wm", 0,
                  c->sup.restart_count);
        break;
    case DEGRADE_SHELL_NOBAR:
        /* D3：无 dock/顶栏运行 + 右上角常驻"应用"按钮 */
        log_event("degrade", spec[comp].name, "D3 no-dock-topbar", 0,
                  c->sup.restart_count);
        break;
    default:
        log_event("degrade", spec[comp].name, "generic", 0, c->sup.restart_count);
        break;
    }
}

/* 返回 0 = 就绪/降级后继续；-1 = 关键组件彻底失败（按契约不应发生）。 */
static int launch_component(ming_component comp)
{
    const ming_component_spec *spec = ming_component_table(NULL);
    const ming_component_spec *s = &spec[comp];
    ming_child *c = &g_children[comp];

    /* 内部步骤（restore / startup-apps）没有独立进程，由 main 直接处理。 */
    if (strcmp(s->binary, "(internal)") == 0) {
        log_event("spawn-internal", s->name, "handled inline", 0, 0);
        return 0;
    }

    if (ming_spawn(s, NULL, c) < 0) {
        log_event("spawn-failed", s->name, strerror(errno), -1, c->sup.restart_count);
        if (!s->critical)
            return 0; /* 可选组件 spawn 失败：跳过，不阻塞会话（§4.2 规则 1） */
        return -1;
    }
    log_event("spawn", s->name, "started", 0, c->sup.restart_count);
    g_total_restarts++;

    if (s->probe == READY_PROBE_NONE)
        return 0;

    /* 就绪探测：超时 → 决策函数给动作（重试一次 / 降级 / 继续带警告）。 */
    unsigned attempt = 1;
    for (;;) {
        int64_t deadline = (int64_t)s->ready_ms;
        bool ready = false;
        for (int64_t waited = 0; waited <= deadline; waited += 100) {
            if (ming_probe_ready(comp, c, 100)) {
                ready = true;
                break;
            }
            usleep(100 * 1000);
            ming_reap(c); /* 探测期间崩溃也要发现 */
            if (!c->running)
                break;
        }
        if (ready && c->running) {
            log_event("ready", s->name, "probe ok", 0, c->sup.restart_count);
            return 0;
        }
        if (!c->running) {
            log_event("died-during-probe", s->name, "process exited", 0,
                      c->sup.restart_count);
        }
        ming_ready_action act = ming_ready_decision(comp, attempt);
        switch (act) {
        case READY_ACTION_RETRY_ONCE:
            log_event("ready-timeout", s->name, "retry once", 0,
                      c->sup.restart_count);
            attempt++;
            if (c->running)
                ming_stop_child(c, MING_SESSION_STOP_GRACE_MS);
            if (ming_spawn(s, NULL, c) < 0) {
                log_event("respawn-failed", s->name, strerror(errno), -1,
                          c->sup.restart_count);
                return s->critical ? -1 : 0;
            }
            g_total_restarts++;
            continue;
        case READY_ACTION_PROCEED_WARN:
            log_event("ready-timeout", s->name,
                      "proceed with defaults (warning)", 0, c->sup.restart_count);
            return 0;
        case READY_ACTION_DEGRADE:
            mark_degraded(comp, comp == COMP_WM ? DEGRADE_WM_BUILTIN
                                                : DEGRADE_SHELL_NOBAR);
            return 0;
        default:
            log_event("fatal", s->name, "no degrade path", -1, c->sup.restart_count);
            return -1;
        }
    }
}

/* ------------------------------------------------------------------ */
/* 10s 监督循环：仅检查存活 + 重启决策，不做业务                          */
/* ------------------------------------------------------------------ */

static void supervise_once(void)
{
    const ming_component_spec *spec = ming_component_table(NULL);
    for (int i = 0; i < COMP_COUNT; i++) {
        ming_child *c = &g_children[i];
        if (strcmp(spec[i].binary, "(internal)") == 0)
            continue;
        if (c->pid <= 0)
            continue;
        int rc = ming_reap(c);
        bool dead = !c->running;
        ming_supervise_action act = ming_supervise_decision((ming_component)i,
                                                            &c->sup, dead);
        if (act == SUPERVISE_OK) {
            if (c->sup.crash_streak > 0)
                c->sup.crash_streak = 0; /* 撑过一个周期：给恢复机会 */
            continue;
        }
        if (act == SUPERVISE_GIVE_UP) {
            continue; /* 已放弃，仅等 RestartComponent 手动拉起 */
        }

        int exit_code = rc;
        if (dead) {
            c->sup.crash_streak++;
            c->sup.restart_count++;
            log_event("crash", spec[i].name,
                      (exit_code < 0) ? "killed by signal" : "exited",
                      exit_code, c->sup.restart_count);
        }

        switch (act) {
        case SUPERVISE_DEGRADE_WM:
            mark_degraded(COMP_WM, DEGRADE_WM_BUILTIN_AFTER3);
            c->sup.given_up = true;
            continue;
        case SUPERVISE_SKIP_OOBE:
            log_event("degrade", spec[i].name, "D14 oobe skipped", exit_code,
                      c->sup.restart_count);
            c->sup.given_up = true;
            continue;
        default:
            break;
        }

        /* 退避重启：1s→2s→4s→8s→16s 封顶（D4 要求 shell ≤1s 恢复，首档即 1s）。 */
        int64_t backoff = ming_backoff_ms(c->sup.crash_streak);
        log_event("supervise-restart", spec[i].name, "backoff scheduled",
                  exit_code, c->sup.restart_count);
        /* M2：退避等待放在重启前（阻塞等待期间不监督其他组件——组件数少，
         * 周期 10s 足够；M6 换 event-driven 定时器）。 */
        while (backoff > 0) {
            int64_t chunk = backoff > 200 ? 200 : backoff;
            usleep((useconds_t)chunk * 1000);
            backoff -= chunk;
            if (g_shutdown_requested)
                return;
        }
        ming_spawn(&spec[i], NULL, c);
        g_total_restarts++;
        c->sup.last_restart_ms = (int64_t)time(NULL) * 1000;
        log_event("respawn", spec[i].name, "after crash", 0, c->sup.restart_count);
    }
}

/* ------------------------------------------------------------------ */
/* os.ming.Session1 方法面（M2：简化 IPC；M6 换真 D-Bus）                 */
/* ------------------------------------------------------------------ */

static void do_logout(void)
{
    /* 契约 2.2：写 session.json（saved_reason=logout）→ 停止 user target。
     * M2 简化：写日志 + 请求自身退出（greetd/外层回收）。 */
    log_event("logout", "session", ming_save_reason_str(SAVE_REASON_LOGOUT), 0, 0);
    g_shutdown_requested = 1;
}

static void do_lock(void)
{
    /* 契约 2.1：拉起 ming-lock 全屏锁屏层（override-redirect）。
     * M2：锁屏是独立可执行 ming-lock（见 desktop/lock/），由会话直接 spawn；
     * 幂等（I-0）：已锁定时无操作。 */
    if (g_locked) {
        log_event("lock", "session", "already locked (I-0 no-op)", 0, 0);
        return;
    }
    ming_child *c = &g_children[COMP_SHELL]; /* 复用槽位记录锁屏进程 */
    const ming_component_spec lock_spec = { "lock", "ming-lock", PHASE_SHELL,
                                            false, false, 0, READY_PROBE_NONE };
    if (ming_spawn(&lock_spec, NULL, c) < 0) {
        /* D13：200ms 无首帧 → 回退 loginctl lock-session；M2 记日志。 */
        log_event("lock-failed", "lock", "D13 fallback loginctl lock-session",
                  -1, 0);
        return;
    }
    g_locked = true;
    log_event("lock", "lock", "ming-lock spawned", 0, 0);
}

static void do_hibernate(void)
{
    /* 契约 2.5：先 Lock()（session.lock_on_suspend 默认 true）→ login1 Suspend。
     * 容器无 login1：写 session.json(saved_reason=suspend) + 记日志。 */
    log_event("hibernate", "session", ming_save_reason_str(SAVE_REASON_SUSPEND), 0, 0);
    do_lock();
}

static void do_restart(void)
{
    /* 契约 2.3：login1 Reboot → 回退 reboot(8)。容器无 login1/systemd。 */
    log_event("restart", "session", ming_save_reason_str(SAVE_REASON_REBOOT), 0, 0);
    log_event("restart-degraded", "session",
              "no login1 in container; reboot request logged only (M2)", 0, 0);
    g_shutdown_requested = 1;
}

static bool do_restart_component(const char *name)
{
    /* 契约 2.6：TERM(5s)→KILL→重新拉起→等 Ready(10s)。
     * 特例：wm 必须 --replace；dock/topbar 是 shell 别名。
     * 返回 false = os.ming.Error.NotFound。 */
    if (name == NULL || name[0] == '\0') {
        log_event("restart-component", "?", "os.ming.Error.NotFound", -1, 0);
        return false;
    }
    const char *alias = name;
    if (strcmp(alias, "dock") == 0 || strcmp(alias, "topbar") == 0)
        alias = "shell";
    const ming_component_spec *s = ming_component_by_name(alias);
    if (s == NULL || strcmp(s->binary, "(internal)") == 0) {
        log_event("restart-component", name, "os.ming.Error.NotFound", -1, 0);
        return false;
    }
    ming_component comp = COMP_COUNT;
    const ming_component_spec *table = ming_component_table(NULL);
    for (int i = 0; i < COMP_COUNT; i++) {
        if (strcmp(table[i].name, alias) == 0) {
            comp = (ming_component)i;
            break;
        }
    }
    ming_child *c = &g_children[comp];
    log_event("restart-component", alias, "manual restart", 0, c->sup.restart_count);
    if (c->running)
        ming_stop_child(c, MING_SESSION_STOP_GRACE_MS);
    c->sup.given_up = false;
    c->sup.degraded = false;
    if (ming_spawn(s, NULL, c) == 0) {
        g_total_restarts++;
        log_event("restart-component-ok", alias, "respawned", 0, c->sup.restart_count);
        return true;
    }
    log_event("restart-component-failed", alias, "spawn failed", -1,
              c->sup.restart_count);
    return false;
}

static char *build_status_json(void)
{
    const ming_component_spec *table = ming_component_table(NULL);
    unsigned up = 0, total = 0;
    for (int i = 0; i < COMP_COUNT; i++) {
        if (strcmp(table[i].binary, "(internal)") == 0)
            continue;
        total++;
        if (g_children[i].running)
            up++;
    }
    ming_session_status st = {
        .phase = "running",
        .components_up = up,
        .components_total = total,
        .locked = g_locked,
        .restart_count_total = g_total_restarts,
    };
    return ming_ipc_format_ok(&st);
}

/* ------------------------------------------------------------------ */
/* 简化 IPC 服务：$XDG_RUNTIME_DIR/ming/session.sock（M6 换真 D-Bus）     */
/* ------------------------------------------------------------------ */

static void ipc_serve_once(void)
{
    if (g_ipc_listen_fd < 0)
        return;
    int fd = accept(g_ipc_listen_fd, NULL, NULL);
    if (fd < 0)
        return;
    char *req = ming_ipc_recv_frame(fd);
    if (req != NULL) {
        char component[64];
        ming_ipc_method m = ming_ipc_parse_request(req, component, sizeof(component));
        char *resp = NULL;
        switch (m) {
        case MING_METHOD_LOGOUT:      do_logout(); resp = ming_ipc_format_ok(NULL); break;
        case MING_METHOD_LOCK:        do_lock(); resp = ming_ipc_format_ok(NULL); break;
        case MING_METHOD_HIBERNATE:   do_hibernate(); resp = ming_ipc_format_ok(NULL); break;
        case MING_METHOD_RESTART:     do_restart(); resp = ming_ipc_format_ok(NULL); break;
        case MING_METHOD_RESTART_COMPONENT:
            if (do_restart_component(component))
                resp = ming_ipc_format_ok(NULL);
            else
                resp = ming_ipc_format_error("NotFound", "unknown component");
            break;
        case MING_METHOD_GET_STATUS:  resp = build_status_json(); break;
        case MING_METHOD_PING:        resp = ming_ipc_format_ok(NULL); break;
        default:
            resp = ming_ipc_format_error("InvalidArgument", "unknown request");
            break;
        }
        ming_ipc_send_frame(fd, resp);
        free(resp);
    }
    free(req);
    close(fd);
}

static int ipc_listen(void)
{
    const char *runtime = getenv("XDG_RUNTIME_DIR");
    if (runtime == NULL || runtime[0] == '\0')
        runtime = "/tmp";
    char dir[512];
    snprintf(dir, sizeof(dir), "%s/ming", runtime);
    mkdir(dir, 0700);
    char path[600];
    snprintf(path, sizeof(path), "%s/" MING_SESSION_IPC_NAME, dir);
    unlink(path);

    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0)
        return -1;
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(path) >= sizeof(addr.sun_path)) {
        log_event("ipc", "session", "socket path too long", -1, 0);
        close(fd);
        return -1;
    }
    memcpy(addr.sun_path, path, strlen(path) + 1);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(fd);
        return -1;
    }
    if (listen(fd, 8) < 0) {
        close(fd);
        return -1;
    }
    log_event("ipc", "session", path, 0, 0);
    return fd;
}

/* ------------------------------------------------------------------ */
/* main                                                                 */
/* ------------------------------------------------------------------ */

static void on_term(int sig)
{
    (void)sig;
    g_shutdown_requested = 1;
}

int main(void)
{
    log_open();
    log_event("startup", "session", "ming-session starting (M2)", 0, 0);

    /* 1. 建 session bus（§3 第 1 步）。容器/CI 无 dbus-daemon 时不致命：
     *    简化 IPC 承担方法面；真机由 systemd --user 提供 bus（M6 接 D-Bus）。 */
    if (getenv("DBUS_SESSION_BUS_ADDRESS") == NULL)
        log_event("warn", "session",
                  "no DBUS_SESSION_BUS_ADDRESS; simplified-IPC mode", 0, 0);

    /* 2. 建目录、读 session.json（§3 第 2 步；M2 只建目录 + 记日志）。 */
    const char *home = getenv("HOME");
    char path[512];
    snprintf(path, sizeof(path), MING_SESSION_LOG_DIR, home ? home : "/root");
    mkdir(path, 0700);

    signal(SIGTERM, on_term);
    signal(SIGINT, on_term);
    signal(SIGCHLD, SIG_DFL); /* 用同步 waitpid(WNOHANG)，不用异步处理 */

    /* 3..14 按 §3 的冻结顺序逐组件拉起。 */
    for (int i = 0; i < COMP_COUNT; i++) {
        if (g_shutdown_requested)
            break;
        if (launch_component((ming_component)i) < 0) {
            log_event("fatal", ming_component_table(NULL)[i].name,
                      "critical component failed; session aborts", -1, 0);
            return 1;
        }
    }

    g_ipc_listen_fd = ipc_listen();
    log_event("supervise", "session", "entering 10s supervision loop", 0, 0);

    /* 15. 10s 监督循环 + IPC 服务（同一循环内非阻塞轮询）。 */
    while (!g_shutdown_requested) {
        supervise_once();
        for (int i = 0; i < 100 && !g_shutdown_requested; i++) {
            ipc_serve_once();
            usleep(100 * 1000);
        }
    }

    /* 退出路径：写 session.json(saved_reason=logout/shutdown)（M2 记日志）。 */
    log_event("shutdown", "session", "stopping children", 0, 0);
    const ming_component_spec *table = ming_component_table(NULL);
    for (int i = COMP_COUNT - 1; i >= 0; i--) {
        if (g_children[i].running) {
            log_event("stop", table[i].name, "SIGTERM", 0, 0);
            ming_stop_child(&g_children[i], MING_SESSION_STOP_GRACE_MS);
        }
    }
    if (g_ipc_listen_fd >= 0)
        close(g_ipc_listen_fd);
    log_event("exit", "session", "clean", 0, 0);
    if (g_log != NULL)
        fclose(g_log);
    return 0;
}
