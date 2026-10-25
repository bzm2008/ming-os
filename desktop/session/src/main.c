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
#include "session-probe.h"
#include "session-ipc.h"

#include <errno.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/un.h>

#define MING_SESSION_LOG_DIR  "%s/.local/state/ming"
#define MING_SESSION_LOG_FILE "session.log"
#define MING_SESSION_STOP_GRACE_MS 5000  /* 契约 2.6：TERM 后 5s 再 KILL */

static FILE *g_log;
static ming_child g_children[COMP_COUNT];
static ming_child g_lock_child;   /* 锁屏独占槽位：绝不复用 shell 的槽位 */
static unsigned g_total_restarts;
static volatile sig_atomic_t g_shutdown_requested;
static bool g_locked;
static int g_ipc_listen_fd = -1;

/* ------------------------------------------------------------------ */
/* 结构化日志：~/.local/state/ming/session.log（0600，只记事件与错误）    */
/* ------------------------------------------------------------------ */

/* 递归建目录：$HOME/.local/state/ming 的两级父目录在干净 HOME 里通常不存在，
 * 单层 mkdir 会失败 → session.log 根本写不出来（取证时才发现）。 */
static int mkdir_p(const char *path, mode_t mode)
{
    char tmp[512];
    size_t len = strlen(path);
    if (len == 0 || len >= sizeof(tmp))
        return -1;
    memcpy(tmp, path, len + 1);
    for (char *p = tmp + 1; *p != '\0'; p++) {
        if (*p != '/')
            continue;
        *p = '\0';
        if (mkdir(tmp, mode) != 0 && errno != EEXIST)
            return -1;
        *p = '/';
    }
    if (mkdir(tmp, mode) != 0 && errno != EEXIST)
        return -1;
    return 0;
}

static void log_open(void)
{
    const char *home = getenv("HOME");
    char path[512];
    snprintf(path, sizeof(path), MING_SESSION_LOG_DIR, home ? home : "/root");
    (void)mkdir_p(path, 0700);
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
        /* P0 修复：这两个步骤目前**尚未实现**。以前这里只打一条
         * "handled inline" 的 spawn-internal 日志，看起来像成功，实际什么都
         * 没做（窗口没恢复、startup_apps 没启动）。现在必须明确 warn，
         * 不能让日志把"没实现"伪装成"已处理"。 */
        log_event("warn", s->name,
                  "NOT IMPLEMENTED: internal step is a no-op "
                  "(window restore / startup_apps not wired yet; M6)",
                  0, 0);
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

    if (ming_probe_kind_for(comp) == MING_PROBE_KIND_NONE)
        return 0;

    /* 就绪探测：超时 → 决策函数给动作（重试一次 / 降级 / 继续带警告）。
     * 探测本身在 ming_probe_ready_ex 里**真正等待**（轮询判据 + 每轮 reap），
     * 因此 exec 失败（127）会在判 ready 之前被发现，不会"以为万事大吉"。 */
    unsigned wait_ms = ming_probe_wait_ms(comp, s->ready_ms);
    unsigned attempt = 1;
    for (;;) {
        char diag[256] = "";
        bool ready = ming_probe_ready_ex(comp, c, wait_ms, diag, sizeof(diag));
        if (ready) {
            c->ready = true;
            log_event("ready", s->name, diag[0] ? diag : "probe ok", 0,
                      c->sup.restart_count);
            return 0;
        }
        if (!c->running) {
            /* 探测期间进程死了（含 exec 失败 127）：如实记录退出码。 */
            (void)ming_reap(c);
            char detail[224];
            snprintf(detail, sizeof(detail), "process exited during probe: %s",
                     diag[0] ? diag : "no diag");
            log_event("died-during-probe", s->name, detail,
                      c->has_exit ? c->last_exit : -1, c->sup.restart_count);
        } else {
            log_event("ready-timeout", s->name,
                      diag[0] ? diag : "deadline reached, criteria unmet", 0,
                      c->sup.restart_count);
        }
        ming_ready_action act = ming_probe_ready_action(comp, s->critical, attempt);
        switch (act) {
        case READY_ACTION_RETRY_ONCE:
            log_event("ready-retry", s->name, "retrying once", 0,
                      c->sup.restart_count);
            attempt++;
            if (c->running)
                ming_stop_child(c, MING_SESSION_STOP_GRACE_MS);
            (void)ming_reap(c); /* 兜底：确保上一次的进程被回收 */
            if (ming_spawn(s, NULL, c) < 0) {
                log_event("respawn-failed", s->name, strerror(errno), -1,
                          c->sup.restart_count);
                return s->critical ? -1 : 0;
            }
            g_total_restarts++;
            continue;
        case READY_ACTION_PROCEED_WARN:
            log_event("ready-timeout", s->name,
                      "proceed with defaults (warning: component not ready)", 0,
                      c->sup.restart_count);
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

/* 回收所有已退出的子进程（包括锁屏、以及不在组件表里的孤儿）。
 * 契约 §4.2：会话是 leader，任何子进程退出都必须被回收——否则 ps 里会
 * 留一堆 <defunct>。waitpid(-1, WNOHANG) 循环到没有可回收的为止。 */
static void reap_all_orphans(void)
{
    for (;;) {
        int status = 0;
        pid_t p = waitpid(-1, &status, WNOHANG);
        if (p <= 0)
            break;
        int rc = -1;
        if (WIFEXITED(status))
            rc = WEXITSTATUS(status);
        else if (WIFSIGNALED(status))
            rc = -WTERMSIG(status);
        /* 已在组件槽位里被记录的进程：同步槽位状态，避免重复判死。 */
        for (int i = 0; i < COMP_COUNT; i++) {
            if (g_children[i].pid == p) {
                g_children[i].running = false;
                g_children[i].ready = false;
                g_children[i].last_exit = rc;
                g_children[i].has_exit = true;
                break;
            }
        }
        if (g_lock_child.pid == p) {
            g_lock_child.running = false;
            g_lock_child.ready = false;
            g_lock_child.last_exit = rc;
            g_lock_child.has_exit = true;
        }
    }
}

/* 组件重启后重新判就绪：不能让"重启成功"等同于"服务就绪"。 */
static void recheck_ready_after_respawn(ming_component comp)
{
    const ming_component_spec *spec = ming_component_table(NULL);
    ming_child *c = &g_children[comp];
    if (!c->running)
        return;
    unsigned wait_ms = ming_probe_wait_ms(comp, spec[comp].ready_ms);
    char diag[256] = "";
    if (ming_probe_ready_ex(comp, c, wait_ms, diag, sizeof(diag))) {
        c->ready = true;
        log_event("ready", spec[comp].name, diag[0] ? diag : "probe ok", 0,
                  c->sup.restart_count);
    } else {
        c->ready = false;
        log_event(c->running ? "ready-timeout" : "died-during-probe",
                  spec[comp].name, diag[0] ? diag : "not ready after respawn", 0,
                  c->sup.restart_count);
    }
}

static void supervise_once(void)
{
    const ming_component_spec *spec = ming_component_table(NULL);

    /* 每轮先把所有已退出子进程收干净（含锁屏与孤儿），再判存活。 */
    reap_all_orphans();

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
        /* 重启后必须重新验证就绪：否则 components_up 又会变成假象。 */
        recheck_ready_after_respawn((ming_component)i);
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
    /* 锁屏用**独立槽位**：以前复用 g_children[COMP_SHELL]，一旦锁屏被 spawn
     * 覆盖，shell 的 pid 就丢了 → shell 永远不会被 reap（<defunct>），监督
     * 循环也不再管它。 */
    ming_child *c = &g_lock_child;
    if (c->running) {
        (void)ming_reap(c);
        if (c->running) {
            log_event("lock", "lock", "ming-lock already running", 0, 0);
            g_locked = true;
            return;
        }
    }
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

/* RestartComponent 的结果：契约 2.6 要求区分 NotFound 与 Failed——
 * "组件名不认识" 和 "拉起来了但没就绪" 是两回事，以前都报 NotFound。 */
typedef enum {
    RESTART_COMP_OK = 0,
    RESTART_COMP_NOT_FOUND,
    RESTART_COMP_FAILED,
} restart_comp_result;

static restart_comp_result do_restart_component(const char *name)
{
    /* 契约 2.6：TERM(5s)→KILL→重新拉起→等 Ready(10s)。
     * 特例：wm 必须 --replace；dock/topbar 是 shell 别名。 */
    if (name == NULL || name[0] == '\0') {
        log_event("restart-component", "?", "os.ming.Error.NotFound", -1, 0);
        return RESTART_COMP_NOT_FOUND;
    }
    const char *alias = name;
    if (strcmp(alias, "dock") == 0 || strcmp(alias, "topbar") == 0)
        alias = "shell";
    const ming_component_spec *s = ming_component_by_name(alias);
    if (s == NULL || strcmp(s->binary, "(internal)") == 0) {
        log_event("restart-component", name, "os.ming.Error.NotFound", -1, 0);
        return RESTART_COMP_NOT_FOUND;
    }
    ming_component comp = COMP_COUNT;
    const ming_component_spec *table = ming_component_table(NULL);
    for (int i = 0; i < COMP_COUNT; i++) {
        if (strcmp(table[i].name, alias) == 0) {
            comp = (ming_component)i;
            break;
        }
    }
    if (comp == COMP_COUNT) {
        log_event("restart-component", name, "os.ming.Error.NotFound", -1, 0);
        return RESTART_COMP_NOT_FOUND;
    }
    ming_child *c = &g_children[comp];
    log_event("restart-component", alias, "manual restart", 0, c->sup.restart_count);
    if (c->running)
        ming_stop_child(c, MING_SESSION_STOP_GRACE_MS);
    (void)ming_reap(c); /* 确保旧进程被回收，不留僵尸 */
    c->sup.given_up = false;
    c->sup.degraded = false;
    c->ready = false;
    if (ming_spawn(s, NULL, c) < 0) {
        log_event("restart-component-failed", alias, "spawn failed", -1,
                  c->sup.restart_count);
        return RESTART_COMP_FAILED;
    }
    g_total_restarts++;

    /* 契约 2.6：重启后必须等 Ready（最多 10s）。以前只要 spawn 成功就回 ok，
     * 于是 RestartComponent 也是假成功。 */
    unsigned wait_ms = ming_probe_wait_ms(comp, s->ready_ms);
    if (wait_ms < 10000u)
        wait_ms = 10000u; /* 契约给的等待上限是 10s */
    char diag[256] = "";
    if (ming_probe_ready_ex(comp, c, wait_ms, diag, sizeof(diag))) {
        c->ready = true;
        log_event("restart-component-ok", alias, diag[0] ? diag : "respawned+ready",
                  0, c->sup.restart_count);
        return RESTART_COMP_OK;
    }
    log_event("restart-component-failed", alias,
              diag[0] ? diag : "respawned but never became ready", -1,
              c->sup.restart_count);
    return RESTART_COMP_FAILED;
}

static char *build_status_json(void)
{
    const ming_component_spec *table = ming_component_table(NULL);
    unsigned up = 0, total = 0;
    bool degraded = false;
    /* 先收一次尸：GetStatus 不能把已死的子进程算成 up。 */
    reap_all_orphans();
    for (int i = 0; i < COMP_COUNT; i++) {
        if (strcmp(table[i].binary, "(internal)") == 0)
            continue;
        total++;
        (void)ming_reap(&g_children[i]);
        /* 只有"活着 **且** 通过就绪判据"才算 up（P0 修复：以前只看 running，
         * 于是 10/10 是假的）。 */
        if (g_children[i].running && g_children[i].ready)
            up++;
        if (g_children[i].sup.degraded)
            degraded = true;
    }
    ming_session_status st = {
        .phase = degraded ? "degraded" : "running",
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
            switch (do_restart_component(component)) {
            case RESTART_COMP_OK:
                resp = ming_ipc_format_ok(NULL);
                break;
            case RESTART_COMP_NOT_FOUND:
                resp = ming_ipc_format_error("NotFound", "unknown component");
                break;
            default:
                /* 契约 2.6：拉起来了但没就绪 → Failed（不能报成功）。 */
                resp = ming_ipc_format_error("Failed",
                                             "component did not become ready");
                break;
            }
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
            /* 每个 IPC tick 都回收一次：子进程随时可能死，不能等下一轮
             * 监督（10s）才收，否则 ps 里会堆 <defunct>。 */
            reap_all_orphans();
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
    if (g_lock_child.running) {
        log_event("stop", "lock", "SIGTERM", 0, 0);
        ming_stop_child(&g_lock_child, MING_SESSION_STOP_GRACE_MS);
    }
    /* 最后清一次孤儿：任何残留子进程都必须被回收（不许留 <defunct>）。 */
    reap_all_orphans();
    if (g_ipc_listen_fd >= 0)
        close(g_ipc_listen_fd);
    log_event("exit", "session", "clean", 0, 0);
    if (g_log != NULL)
        fclose(g_log);
    return 0;
}
