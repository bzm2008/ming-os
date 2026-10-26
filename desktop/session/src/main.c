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
#define _GNU_SOURCE   /* struct ucred / SO_PEERCRED（P1-1 授权校验） */
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE

#include "session-launch.h"
#include "session-proc.h"
#include "session-probe.h"
#include "session-ipc.h"
#include "session-autostart.h"
#include "session-autostart-run.h"
#include "session-lifecycle.h"
#include "session-peers.h"   /* 契约 §0.5：allowed-peers PID 集合（uid+pid 双条件） */

#include <errno.h>
#include <fcntl.h>        /* O_NONBLOCK：IPC listen fd 必须非阻塞 */
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/reboot.h>   /* 关机/重启的最后一层兜底：sync(2) + reboot(2) */
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/un.h>

#define MING_SESSION_LOG_DIR  "%s/.local/state/ming"
#define MING_SESSION_LOG_FILE "session.log"
#define MING_SESSION_STOP_GRACE_MS 5000  /* 契约 2.6：TERM 后 5s 再 KILL */
/* 关机/重启前的组件停止窗口比常规重启短：动作在 IPC 服务里同步执行，
 * 不能让一次 Shutdown 请求把方法面阻塞几十秒。超时的组件由
 * ming_stop_child 升级为 SIGKILL。 */
#define MING_SESSION_POWER_STOP_GRACE_MS 2000

/* P1-2：IPC socket 与所在目录的权限。会话 IPC 只服务本用户（以及 root 的
 * 运维/取证），因此目录 0700、socket 0600 —— 绝不允许世界可读写。 */
#define MING_SESSION_IPC_DIR_MODE  0700
#define MING_SESSION_IPC_SOCK_MODE 0600

static FILE *g_log;
static ming_child g_children[COMP_COUNT];
static ming_child g_lock_child;   /* 锁屏独占槽位：绝不复用 shell 的槽位 */
static unsigned g_total_restarts;
static volatile sig_atomic_t g_shutdown_requested;
static bool g_locked;
static int g_ipc_listen_fd = -1;

/* 契约 §0.5：会话内允许的 PID 集合（uid+pid 双条件的第一层之外的**第二层**）。
 * 内存集合是唯一真相；文件 $XDG_RUNTIME_DIR/ming/allowed-peers 是它的镜像
 * （供其它被调服务/运维查看）。见下方 peers_* 一节。 */
static ming_peer_set g_allowed_peers;
/* allowed-peers 文件的路径；为空串表示"会话启动时没建起来"（见 peers_persist）。 */
static char g_allowed_peers_path[600];
/* fail-closed 开关：allowed-peers **写失败**后置位，此后非 root 一律拒绝。
 * 理由见 peers_persist() 的注释（选 fail-closed，不选 fail-open）。 */
static bool g_peers_unavailable;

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

/* P1-1：IPC 事件的日志变体。**在既有字段之后追加** peer_uid / peer_gid /
 * peer_pid（新字段），既有字段的名字与顺序一字不改 —— 已有的日志解析器
 * 按键名取值，不受影响。peer 为 NULL 时等同于 log_event。 */
static void log_event_peer(const char *event, const char *component,
                           const char *detail, int exit_code, unsigned restarts,
                           bool have_peer, uid_t peer_uid, gid_t peer_gid,
                           pid_t peer_pid)
{
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    struct tm tm;
    localtime_r(&ts.tv_sec, &tm);
    char stamp[32];
    strftime(stamp, sizeof(stamp), "%Y-%m-%dT%H:%M:%S", &tm);
    char peer[96] = "";
    if (have_peer) {
        snprintf(peer, sizeof(peer), " peer_uid=%ld peer_gid=%ld peer_pid=%ld",
                 (long)peer_uid, (long)peer_gid, (long)peer_pid);
    }
    fprintf(stderr, "%s.%03ld ming-session: event=%s component=%s detail=%s "
                    "exit_code=%d restarts=%u%s\n",
            stamp, ts.tv_nsec / 1000000, event, component ? component : "-",
            detail ? detail : "-", exit_code, restarts, peer);
    if (g_log != NULL) {
        fprintf(g_log, "%s.%03ld event=%s component=%s detail=%s exit_code=%d "
                       "restarts=%u%s\n",
                stamp, ts.tv_nsec / 1000000, event, component ? component : "-",
                detail ? detail : "-", exit_code, restarts, peer);
        fflush(g_log);
    }
}

/* ------------------------------------------------------------------ */
/* 契约 §0.5：allowed-peers（会话内允许的 PID 集合）                     */
/* ------------------------------------------------------------------ */

/* 为什么这层必须先做（而不是等 M6 的 token）：同 uid 的**任意进程**现在都能
 * 调 logout/reboot/shutdown —— 那正是契约点名排除的"谁在总线上"式弱校验。
 * PID 集合把调用方限定为"会话自己拉起的组件"，今天就有实际意义。
 *
 * 文件位置：契约写死 /run/user/<uid>/ming/allowed-peers；本实现用
 * $XDG_RUNTIME_DIR/ming/allowed-peers（正常登录会话里两者是同一条路径：
 * systemd-logind 把 XDG_RUNTIME_DIR 设为 /run/user/<uid>）。不硬编码
 * /run/user 是为了容器/CI 里也能跑，同时与 session.sock 同目录、同权限模型。
 *
 * 写失败怎么办 —— **选 fail-closed**：
 *   磁盘满 / 权限错 / 目录被换成符号链接时，allowed-peers 写不出来。
 *   若选 fail-open（写失败就退回 uid-only），攻击者只需让这次写失败
 *   （例如把 $XDG_RUNTIME_DIR/ming 塞满或改成只读）就能把整套 PID 校验
 *   关掉，退回契约明确排除的弱校验 —— 授权机制的失效路径必须是"拒绝"，
 *   不能是"降级"。代价是：写失败后同 uid 的组件调 logout 会被拒（用户会
 *   看到"退出没反应"），但这只影响**非 root**，且日志里有明确事件可查；
 *   反过来（fail-open）代价是静默失去授权边界。会话自身与 root 不受影响
 *   （见 ming_peer_authorize：self_pid 与 root 单独放行），所以用户不会
 *   被完全锁死。 */
/* 前向声明：IPC 目录的建目录 + 属主/权限校验（定义在 IPC 一节）。
 * allowed-peers 与 session.sock 同目录，复用同一套校验（防符号链接目录、
 * 防别人拥有的目录）—— 绝不能为了写授权文件就放宽目录检查。 */
static int ipc_prepare_dir(const char *dir);

static void peers_path_init(void)
{
    const char *runtime = getenv("XDG_RUNTIME_DIR");
    if (runtime == NULL || runtime[0] == '\0') {
        g_allowed_peers_path[0] = '\0';
        return;
    }
    snprintf(g_allowed_peers_path, sizeof(g_allowed_peers_path),
             "%s/ming/allowed-peers", runtime);
    /* 目录必须先建好并校验：$XDG_RUNTIME_DIR/ming 由 ipc_prepare_dir() 负责，
     * 但它在 ipc_listen() 里、**晚于**第一次 peers_persist()。若不在这里
     * 先建，第一次写必然 ENOENT → 误触发 fail-closed，把本该合法的组件调用
     * 全拒掉（"退出没反应"）。这里复用同一个校验函数，权限/属主/符号链接
     * 的判据与 IPC 完全一致；失败就让随后的写失败走 fail-closed（此时
     * IPC 也必然 listen 失败 → 会话拒绝启动，不会带着半套授权跑起来）。 */
    char dir[600];
    int n = snprintf(dir, sizeof(dir), "%s/ming", runtime);
    if (n > 0 && (size_t)n < sizeof(dir))
        (void)ipc_prepare_dir(dir);
}

/* 把内存集合刷到文件。失败 → 置 g_peers_unavailable（fail-closed）并记一条
 * 事件；成功 → 清掉该标志（写恢复后自动回到正常授权）。 */
static void peers_persist(const char *why)
{
    if (g_allowed_peers_path[0] == '\0')
        return;   /* 没有 XDG_RUNTIME_DIR：IPC 本身也拒绝启动了，无需再判 */
    if (ming_peer_set_write_atomic(g_allowed_peers_path, &g_allowed_peers) != 0) {
        bool was_ok = !g_peers_unavailable;
        g_peers_unavailable = true;
        if (was_ok) {
            /* 只在"第一次失败"时记，避免每个 IPC tick 刷屏。 */
            log_event("peers-write-failed", "session",
                      "allowed-peers not writable; failing CLOSED for "
                      "non-root callers (see peers_persist)",
                      -1, 0);
        }
        return;
    }
    if (g_peers_unavailable) {
        g_peers_unavailable = false;
        log_event("peers-write-recovered", "session",
                  "allowed-peers writable again; pid gate re-enabled", 0, 0);
    }
    char detail[192];
    snprintf(detail, sizeof(detail), "%s: %zu pid(s)",
             why != NULL ? why : "rewrite", ming_peer_set_count(&g_allowed_peers));
    log_event("peers", "session", detail, 0, 0);
}

/* 组件成功拉起后：把子进程 pid 加入集合并重写文件。
 * 只在 ming_spawn 成功后调用 —— spawn 失败时 pid 无效，绝不能进集合。 */
static void peers_add_pid(pid_t pid, const char *name)
{
    int rc = ming_peer_set_add(&g_allowed_peers, pid);
    if (rc < 0) {
        /* 加不进去（越界/内存不足）：**不**写文件，也**不**放行这个 pid。
         * 该组件随后的 IPC 调用会被拒（fail-closed），日志里有据可查。 */
        char detail[160];
        snprintf(detail, sizeof(detail), "cannot add pid %ld (%s); not allowed",
                 (long)pid, name != NULL ? name : "?");
        log_event("peers-add-failed", "session", detail, -1, 0);
        return;
    }
    char why[128];
    snprintf(why, sizeof(why), "add %s pid=%ld", name != NULL ? name : "?",
             (long)pid);
    peers_persist(why);
}

/* 组件退出/被 reap 后：从集合移除并重写文件。
 * 必须在**每一个** pid 失效点调用（ming_reap 收尸、reap_all_orphans 兜底），
 * 否则集合里会留着已死的 pid —— 而 Linux 会复用 pid，那等于把授权发给
 * 一个不相干的新进程（本任务最危险的失效模式）。 */
static void peers_remove_pid(pid_t pid, const char *name)
{
    if (pid <= 0)
        return;
    int rc = ming_peer_set_remove(&g_allowed_peers, pid);
    if (rc != 0)
        return;   /* 本来就不在（例如从未成功 spawn 的槽位）：不用重写文件 */
    char why[128];
    snprintf(why, sizeof(why), "remove %s pid=%ld", name != NULL ? name : "?",
             (long)pid);
    peers_persist(why);
}

/* 会话退出：删掉 allowed-peers（契约：会话内集合，会话结束即失效）。
 * 内存集合里还留着 pid 也不影响 —— 进程马上就退出了。 */
static void peers_shutdown(void)
{
    if (g_allowed_peers_path[0] == '\0')
        return;
    if (ming_peer_set_unlink(g_allowed_peers_path) == 0)
        log_event("peers", "session", "allowed-peers removed on exit", 0, 0);
    else
        log_event("peers", "session", "cannot remove allowed-peers on exit",
                  -1, 0);
    ming_peer_set_free(&g_allowed_peers);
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

/* ------------------------------------------------------------------ */
/* startup_apps：XDG Autostart（换栈后输入法/音频/启动代理的自启路径）     */
/* ------------------------------------------------------------------ */

/* autostart 事件的日志行。契约要求字段名是 entry=（不是 component=）：
 *   event=autostart entry=<文件名> detail=spawned|skipped:<原因>
 * 这里单独写一行，保持既有 log_event 的字段名与顺序不变。 */
static void log_autostart(const char *event, const char *entry, const char *detail,
                          void *user)
{
    (void)user;
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    struct tm tm;
    localtime_r(&ts.tv_sec, &tm);
    char stamp[32];
    strftime(stamp, sizeof(stamp), "%Y-%m-%dT%H:%M:%S", &tm);
    fprintf(stderr, "%s.%03ld ming-session: event=%s entry=%s detail=%s\n",
            stamp, ts.tv_nsec / 1000000, event ? event : "-",
            entry ? entry : "-", detail ? detail : "-");
    if (g_log != NULL) {
        fprintf(g_log, "%s.%03ld event=%s entry=%s detail=%s\n",
                stamp, ts.tv_nsec / 1000000, event ? event : "-",
                entry ? entry : "-", detail ? detail : "-");
        fflush(g_log);
    }
}

/* autostart 条目成功拉起后：把 pid 加进 allowed-peers 集合。
 * 契约 §0.5 的"会话自己拉起的组件"包含 autostart 条目 —— 它们是用户登录后
 * 由会话 fork 的进程（输入法、音频会话…），调 Session1/Shell1 必须能过闸门。 */
static void on_autostart_spawn(pid_t pid, const char *entry, void *user)
{
    (void)user;
    peers_add_pid(pid, entry);
}

/* 返回 0（autostart 永不阻塞会话：任何单条目失败只记 warn）。 */
static int run_startup_apps(void)
{
    unsigned spawned = 0, skipped = 0, failed = 0;
    ming_autostart_opts opts;
    memset(&opts, 0, sizeof(opts));
    opts.dirs = NULL;      /* 默认：/etc/xdg/autostart + $XDG_CONFIG_HOME/autostart */
    opts.ndirs = 0;
    opts.desktop = MING_AUTOSTART_DESKTOP;   /* "Ming" */
    opts.session = MING_AUTOSTART_SESSION;   /* "ming" */
    opts.log = log_autostart;
    opts.on_spawn = on_autostart_spawn;      /* 契约 §0.5：pid 进 allowed-peers */
    opts.user = NULL;
    opts.spawned_out = &spawned;
    opts.skipped_out = &skipped;
    opts.failed_out = &failed;

    int rc = ming_autostart_run(&opts);
    if (rc < 0) {
        log_event("warn", "startup-apps", "autostart scan failed", -1, 0);
        return 0;
    }
    char detail[128];
    snprintf(detail, sizeof(detail), "autostart done: spawned=%u skipped=%u failed=%u",
             spawned, skipped, failed);
    log_event("startup-apps", "startup-apps", detail, 0, 0);
    return 0;
}

/* 返回 0 = 就绪/降级后继续；-1 = 关键组件彻底失败（按契约不应发生）。 */
static int launch_component(ming_component comp)
{
    const ming_component_spec *spec = ming_component_table(NULL);
    const ming_component_spec *s = &spec[comp];
    ming_child *c = &g_children[comp];

    /* startup_apps 不是独立进程，但**有真实现**：XDG Autostart 规范。
     * 换栈前 ~/.config/autostart/ 下的 .desktop 由 xfce4-session 消费（输入法、
     * 音频会话、启动代理都在里面）；xfce 退役后必须由会话自己承担，
     * 否则换栈那一刻输入法不自启。 */
    if (comp == COMP_STARTUP_APPS) {
        log_event("spawn-internal", s->name, "xdg-autostart", 0, 0);
        return run_startup_apps();
    }

    /* 其余内部步骤（窗口恢复）目前**尚未实现**。以前这里只打一条
     * "handled inline" 的 spawn-internal 日志，看起来像成功，实际什么都
     * 没做（窗口没恢复）。现在必须明确 warn，不能让日志把"没实现"伪装成
     * "已处理"。 */
    if (strcmp(s->binary, "(internal)") == 0) {
        log_event("warn", s->name,
                  "NOT IMPLEMENTED: internal step is a no-op "
                  "(window restore not wired yet; M6)",
                  0, 0);
        return 0;
    }

    if (ming_spawn(s, NULL, c) < 0) {
        log_event("spawn-failed", s->name, strerror(errno), -1, c->sup.restart_count);
        if (!s->critical)
            return 0; /* 可选组件 spawn 失败：跳过，不阻塞会话（§4.2 规则 1） */
        return -1;
    }
    /* 契约 §0.5 第 1 步：**成功拉起之后**才把子进程 pid 加入允许集合。
     * spawn 失败时 c->pid 无效，绝不能进集合。 */
    peers_add_pid(c->pid, s->name);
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
            pid_t dead_pid = c->pid;
            (void)ming_reap(c);
            /* 契约 §0.5：进程已经不在 → 立刻从 allowed-peers 移除，
             * 不等下一次 waitpid(-1) 兜底（pid 会被内核复用）。 */
            peers_remove_pid(dead_pid, s->name);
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
            peers_add_pid(c->pid, s->name);   /* 重试的新 pid 同样入集合 */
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

/* 锁屏状态位校正：g_locked 只在两处置 true，必须有人负责置回 false。
 * 唯一真相是"锁屏进程还在不在跑"——进程一旦退出/被停/被杀，g_locked 立刻
 * 复位，否则第二次 Lock() 会命中幂等判重（I-0 no-op），会话再也锁不上。
 * TODO(unlock): 契约里没有定义 Unlock 方法（已知缺口），所以"解锁"目前的
 * 实现路径就是锁屏进程自己退出（用户通过验证后 ming-lock 自行 exit），会话
 * 靠回收它的尸体来复位状态。将来契约补上显式 Unlock() 再走 IPC 复位。 */
static void sync_locked_state(const char *why)
{
    if (!g_locked)
        return;
    if (g_lock_child.running)
        return;
    g_locked = false;
    log_event("unlock", "lock", why,
              g_lock_child.has_exit ? g_lock_child.last_exit : 0, 0);
}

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
                /* 契约 §0.5：进程没了就立刻从 allowed-peers 移除。
                 * 这里（而不是只在 ming_reap 里）必须做：本函数是
                 * waitpid(-1) 的**唯一**兜底回收点，会把 ming_reap 之后
                 * 才退出的进程也收掉。留着已死 pid 等于把授权发给未来
                 * 复用了同一个 pid 的不相干进程。 */
                peers_remove_pid(p, ming_component_table(NULL)[i].name);
                break;
            }
        }
        if (g_lock_child.pid == p) {
            g_lock_child.running = false;
            g_lock_child.ready = false;
            g_lock_child.last_exit = rc;
            g_lock_child.has_exit = true;
            /* 契约 §0.5：锁屏进程同样要从 allowed-peers 移除。 */
            peers_remove_pid(p, "lock");
            /* 缺陷修复：锁屏进程退出的**唯一**收尸点，状态位必须在这里
             * 一起复位。以前只清了 running/ready/last_exit/has_exit，
             * g_locked 永远是 true → 第二次 Lock() 被 I-0 判重吞掉，
             * 会话只能锁一次。 */
            sync_locked_state("lock process exited, locked state cleared");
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
        /* 契约 §0.5：监督循环判死 → 从 allowed-peers 移除（幂等；上面的
         * reap_all_orphans 通常已经移除过，这里兜住"ming_reap 才收到"的
         * 边界：pid 一旦可被复用，留在集合里就是授权泄漏）。 */
        if (dead)
            peers_remove_pid(c->pid, spec[i].name);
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
        if (ming_spawn(&spec[i], NULL, c) == 0)
            peers_add_pid(c->pid, spec[i].name);  /* 崩溃重启：新 pid 入集合 */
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

/* 登出用的两个真实动作。顺序由 session-lifecycle.c 的 ming_logout_run()
 * 决定（纯逻辑、可单测）：**先** stop_all_children，**再** 置退出标志。
 * 以前这里只置 g_shutdown_requested = 1，子进程（WM/shell/lock/greeter…）
 * 全变孤儿继续跑 → 下次登录撞 EXIT_ALREADY_WM。 */
static void stop_all_children(const char *why);   /* 定义在电源一节 */
static int logind_call(const char *method, int *exit_code_out);
static void do_lock(void);                        /* 定义在下一节 */

static void logout_stop_children(void *ud)
{
    (void)ud;
    stop_all_children("SIGTERM before logout");
}

static void logout_request_exit(void *ud)
{
    (void)ud;
    g_shutdown_requested = 1;
}

static void do_logout(void)
{
    /* 契约 2.2：写 session.json（saved_reason=logout）→ 停止子进程 →
     * 请求自身退出（greetd/外层回收）。 */
    log_event("logout", "session", ming_save_reason_str(SAVE_REASON_LOGOUT), 0, 0);
    const ming_logout_ops ops = {
        .stop_children = logout_stop_children,
        .request_exit  = logout_request_exit,
    };
    if (!ming_logout_run(&ops, NULL))
        log_event("warn", "session", "logout orchestration incomplete", -1, 0);
}

/* 休眠的后端探测与调用（真实 IO；顺序决策在 session-lifecycle.c）。 */

/* /sys/power/state 里是否有 "disk"（= 休眠到磁盘可用）。
 * 返回 1 有 / 0 没有 / -1 读不到（无此文件、权限不足、内核不支持）。 */
static int sysfs_hibernate_available(void)
{
    FILE *f = fopen("/sys/power/state", "r");
    if (f == NULL)
        return -1;
    char buf[256];
    size_t n = fread(buf, 1, sizeof(buf) - 1, f);
    fclose(f);
    buf[n] = '\0';
    /* 该文件是空格分隔的状态列表，例如 "freeze mem disk"。按 token 精确匹配，
     * 不能用 strstr —— 否则 "nondisk" 之类会被误判成支持 disk。 */
    const char *p = buf;
    while (*p != '\0') {
        while (*p == ' ' || *p == '\t' || *p == '\n')
            p++;
        const char *start = p;
        while (*p != '\0' && *p != ' ' && *p != '\t' && *p != '\n')
            p++;
        size_t len = (size_t)(p - start);
        if (len == 4 && memcmp(start, "disk", 4) == 0)
            return 1;
    }
    return 0;
}

/* 写 "disk" 到 /sys/power/state。成功 0；失败 -1 并把原因写进 diag。
 * 需要 root 或 polkit 授权：普通用户写会 EACCES/EPERM —— 这正是
 * "后端不可用"，必须如实上报，不能当成功。 */
static int sysfs_hibernate_request(char *diag, size_t diag_len)
{
    int fd = open("/sys/power/state", O_WRONLY | O_CLOEXEC);
    if (fd < 0) {
        snprintf(diag, diag_len, "open(/sys/power/state): %s", strerror(errno));
        return -1;
    }
    /* 安全阀（与 power_backend_fallback 同一开关）：取证/CI 环境里绝不能
     * 因为一条 IPC 就把宿主机的内存镜像写到磁盘上。
     * 注意本分支只有在**真的**要写内核时才需要判断。 */
    const char *kill_switch = getenv("MING_SESSION_DISABLE_POWER_SYSCALL");
    if (kill_switch != NULL && kill_switch[0] != '\0' &&
        strcmp(kill_switch, "0") != 0) {
        close(fd);
        snprintf(diag, diag_len,
                 "sysfs hibernate skipped: MING_SESSION_DISABLE_POWER_SYSCALL set");
        return -1;
    }
    /* sync(2)：进休眠前把脏页落盘，否则镜像里可能缺最后一段写入。 */
    sync();
    ssize_t w = write(fd, "disk", 4);
    int err = errno;
    close(fd);
    if (w != 4) {
        snprintf(diag, diag_len, "write(disk): %s",
                 w < 0 ? strerror(err) : "short write");
        return -1;
    }
    return 0;
}

/* 契约 §2.5 Hibernate()：先 Lock()（安全默认：休眠镜像里不该有解锁的桌面）
 * → logind Hibernate → /sys/power/state(disk) → 全失败则 Failed。
 *
 * 与 P0-3 的 Shutdown/Suspend/Reboot 同类：以前这里只记日志 + 锁屏就回 ok，
 * 是**假成功**（机器根本没休眠）。现在复用同一套 logind_call() /
 * 安全阀 / power_action_result 语义。 */
static power_action_result do_hibernate(void)
{
    log_event("hibernate", "session", ming_save_reason_str(SAVE_REASON_SUSPEND), 0, 0);
    /* 顺序不可交换：先锁屏再休眠。 */
    do_lock();

    /* 探测后端可用性（纯 IO 探测，决策交给纯逻辑层）。 */
    ming_power_availability avail = { .logind = true, .sysfs_disk = false };
    int sysfs_state = sysfs_hibernate_available();
    avail.sysfs_disk = (sysfs_state == 1);
    if (sysfs_state < 0)
        log_event("hibernate", "session", "/sys/power/state unreadable", -1, 0);
    else if (sysfs_state == 0)
        log_event("hibernate", "session",
                  "/sys/power/state has no 'disk' entry", -1, 0);

    ming_power_plan plan = ming_hibernate_plan(&avail);
    if (plan.count == 0) {
        /* 连"试哪个后端"都排不出来：如实报 Failed（绝不再假成功）。 */
        log_event("hibernate-backend", "session",
                  "no hibernation backend available (logind/sysfs-disk)", -1, 0);
        log_event("hibernate-failed", "session", "os.ming.Error.Failed", -1, 0);
        return POWER_ACTION_FAILED;
    }

    bool attempt_ok[2] = { false, false };
    for (size_t i = 0; i < plan.count; i++) {
        ming_power_backend b = plan.order[i];
        const char *bname = ming_power_backend_name(b);
        int rc = -1;
        if (b == MING_POWER_BACKEND_LOGIND) {
            if (logind_call("Hibernate", &rc) == 0) {
                attempt_ok[i] = true;
                log_event("hibernate-backend", "session",
                          "logind Hibernate accepted", rc, 0);
                break;
            }
            /* dbus-send 不在 PATH（127）或 logind 拒绝：都算后端不可用，
             * 继续试下一个后端。 */
            char detail[128];
            snprintf(detail, sizeof(detail),
                     "%s Hibernate unavailable; trying next backend", bname);
            log_event("hibernate-backend", "session", detail, rc, 0);
            continue;
        }
        if (b == MING_POWER_BACKEND_SYSFS_DISK) {
            char diag[192] = "";
            if (sysfs_hibernate_request(diag, sizeof(diag)) == 0) {
                attempt_ok[i] = true;
                log_event("hibernate-backend", "session",
                          "sysfs /sys/power/state=disk accepted", 0, 0);
                break;
            }
            /* 普通用户写 /sys/power/state 会 EACCES —— 需要 root 或 polkit。
             * 这是"后端不可用"的如实记录，不是成功。 */
            log_event("hibernate-backend", "session",
                      diag[0] ? diag : "sysfs write failed", -1, 0);
            continue;
        }
        /* 计划里出现未知后端：如实记一条（不静默跳过）。 */
        char detail[128];
        snprintf(detail, sizeof(detail), "unknown backend '%s' skipped", bname);
        log_event("hibernate-backend", "session", detail, -1, 0);
    }

    if (ming_power_reduce(&plan, attempt_ok) == POWER_ACTION_OK)
        return POWER_ACTION_OK;
    log_event("hibernate-failed", "session",
              "no hibernation backend succeeded (logind/sysfs-disk); "
              "os.ming.Error.Failed", -1, 0);
    return POWER_ACTION_FAILED;
}

static void do_lock(void)
{
    /* 契约 2.1：拉起 ming-lock 全屏锁屏层（override-redirect）。
     * M2：锁屏是独立可执行 ming-lock（见 desktop/lock/），由会话直接 spawn；
     * 幂等（I-0）：已锁定时无操作。
     * 解锁：契约未定义 Unlock 方法（已知缺口）→ 靠锁屏进程自身退出（用户
     * 验证通过后 ming-lock 自行 exit），会话在收尸时复位 g_locked，见
     * sync_locked_state()。 */
    if (g_locked) {
        log_event("lock", "session", "already locked (I-0 no-op)", 0, 0);
        return;
    }
    /* 锁屏用**独立槽位**：以前复用 g_children[COMP_SHELL]，一旦锁屏被 spawn
     * 覆盖，shell 的 pid 就丢了 → shell 永远不会被 reap（<defunct>），监督
     * 循环也不再管它。 */
    ming_child *c = &g_lock_child;
    if (c->running) {
        pid_t old_pid = c->pid;
        (void)ming_reap(c);
        if (c->running) {
            log_event("lock", "lock", "ming-lock already running", 0, 0);
            g_locked = true;
            return;
        }
        /* 契约 §0.5：旧锁屏进程已死 → 从 allowed-peers 移除后再拉新的。 */
        peers_remove_pid(old_pid, "lock");
    }
    /* 走到这里说明锁屏进程确实不在跑（刚 reap 掉/从未启动）：任何残留的
     * 状态位都必须先清掉，否则下面的 spawn 会白干（spawn 成功但调用方以为
     * 早就锁着，或者反过来 I-0 判重吞掉这次请求）。 */
    sync_locked_state("stale locked state cleared before spawn");
    const ming_component_spec lock_spec = { "lock", "ming-lock", PHASE_SHELL,
                                            false, false, 0, READY_PROBE_NONE };
    if (ming_spawn(&lock_spec, NULL, c) < 0) {
        /* D13：200ms 无首帧 → 回退 loginctl lock-session；M2 记日志。
         * spawn 失败：没有进程就绝不能留 locked=true，否则会话永久锁死。 */
        sync_locked_state("spawn failed, locked state cleared");
        log_event("lock-failed", "lock", "D13 fallback loginctl lock-session",
                  -1, 0);
        return;
    }
    g_locked = true;
    /* 锁屏进程也是会话拉起的组件：同样进 allowed-peers（否则 ming-lock
     * 自己调 Session1（例如"锁屏里点关机"）会被拒）。 */
    peers_add_pid(c->pid, "lock");
    log_event("lock", "lock", "ming-lock spawned", 0, 0);
}

/* ------------------------------------------------------------------ */
/* 关机 / 重启 / 挂起 / 休眠（契约 §2.3 / §2.4 / §2.5）                   */
/* ------------------------------------------------------------------ */

/* 后端调用的结果（power_action_result）与"休眠后端顺序"的纯逻辑都在
 * session-lifecycle.h：那里可单测，这里只做真实 IO。 */

/* 契约 §2.3/§2.4/§2.5 都写明底层调用带 interactive=false —— 动作已经由
 * shell 的确认对话框拍过板，logind 这里不需要（也不该）再弹 polkit 交互。 */
#define LOGIND_INTERACTIVE_ARG "boolean:false"

/* 关机/重启的最后一层兜底超时：poweroff(8) 在 systemd 下可能一直等
 * （等 inhibitor / 等 unit 收尾），不能让 IPC 线程无限挂住。 */
#define POWER_HELPER_WAIT_MS 5000

/* 调 logind 的 org.freedesktop.login1.Manager.<method>(interactive)。
 * 不引 libsystemd：fork 一个 dbus-send 子进程即可（容器里没有 dbus-send
 * 也没有 logind 时，exec 失败 → 127，调用方据此判定"后端不可用"）。
 *
 * ⚠ dbus-send 的接口与方法必须写成**一个点分 token**
 * （`org.freedesktop.login1.Manager.PowerOff`）。分成两个参数时
 * dbus-send 会把方法名当数据项解析，直接报
 * `Data item "PowerOff" is badly formed` 并退出 1 —— 那会让真机上
 * 每一次关机都"失败"并掉进回退路径（实测踩到）。 */
static int logind_call(const char *method, int *exit_code_out)
{
    if (exit_code_out != NULL)
        *exit_code_out = -1;
    char dest_method[160];
    int n = snprintf(dest_method, sizeof(dest_method),
                     "org.freedesktop.login1.Manager.%s", method);
    if (n < 0 || (size_t)n >= sizeof(dest_method)) {
        log_event("logind-bad-method", "session", method ? method : "(null)", -1, 0);
        return -1;
    }
    pid_t p = fork();
    if (p < 0) {
        log_event("logind-fork-failed", "session", strerror(errno), -1, 0);
        return -1;
    }
    if (p == 0) {
        execlp("dbus-send", "dbus-send", "--system", "--print-reply",
               "--dest=org.freedesktop.login1",
               "/org/freedesktop/login1",
               dest_method,
               LOGIND_INTERACTIVE_ARG, (char *)NULL);
        _exit(127); /* dbus-send 不在 PATH / 无法 exec：127 = 后端不可用 */
    }
    int st = 0;
    if (waitpid(p, &st, 0) < 0) {
        log_event("logind-wait-failed", "session", strerror(errno), -1, 0);
        return -1;
    }
    int rc = -1;
    if (WIFEXITED(st))
        rc = WEXITSTATUS(st);
    else if (WIFSIGNALED(st))
        rc = -WTERMSIG(st);
    if (exit_code_out != NULL)
        *exit_code_out = rc;
    return (WIFEXITED(st) && rc == 0) ? 0 : -1;
}

/* 跑一个外部程序（poweroff(8) / reboot(8)），最多等 wait_ms。
 * 返回 0 = 拉起并退出码 0；-1 = 拉起失败 / 非 0 退出 / 超时仍在跑。
 * 超时不算失败到要杀它：helper 可能正在做合法的收尾工作，只是我们不
 * 再等它（日志里如实写 still-running）。 */
static int run_power_helper(const char *path, char *const argv[], int *exit_code_out)
{
    if (exit_code_out != NULL)
        *exit_code_out = -1;
    pid_t p = fork();
    if (p < 0) {
        log_event("power-helper-fork-failed", "session", strerror(errno), -1, 0);
        return -1;
    }
    if (p == 0) {
        execv(path, argv);
        _exit(127); /* 路径不存在 / 不可执行 */
    }
    int waited = 0;
    for (;;) {
        int st = 0;
        pid_t r = waitpid(p, &st, WNOHANG);
        if (r == p) {
            int rc = -1;
            if (WIFEXITED(st))
                rc = WEXITSTATUS(st);
            else if (WIFSIGNALED(st))
                rc = -WTERMSIG(st);
            if (exit_code_out != NULL)
                *exit_code_out = rc;
            return (WIFEXITED(st) && rc == 0) ? 0 : -1;
        }
        if (r < 0 && errno != EINTR)
            return -1;
        if (waited >= POWER_HELPER_WAIT_MS) {
            if (exit_code_out != NULL)
                *exit_code_out = -2; /* -2 = 仍在运行（不是退出码） */
            return -1;
        }
        usleep(50 * 1000);
        waited += 50;
    }
}

/* P1-3 的顺序：关机/重启前**先**给已拉起的组件发 SIGTERM（TERM → 5s →
 * KILL），让它们有机会自己保存状态，而不是被 logind/poweroff 一刀切。
 * 逆启动顺序停止（先停依赖方，后停被依赖方）。 */
static void stop_all_children(const char *why)
{
    const ming_component_spec *table = ming_component_table(NULL);
    for (int i = COMP_COUNT - 1; i >= 0; i--) {
        if (!g_children[i].running)
            continue;
        log_event("stop", table[i].name, why, 0, g_children[i].sup.restart_count);
        ming_stop_child(&g_children[i], MING_SESSION_POWER_STOP_GRACE_MS);
    }
    if (g_lock_child.running) {
        log_event("stop", "lock", why, 0, 0);
        ming_stop_child(&g_lock_child, MING_SESSION_POWER_STOP_GRACE_MS);
    }
    reap_all_orphans();
    /* 关机/重启把锁屏也停了：状态位跟着复位（本进程随后就退，但 GetStatus
     * 在 poweroff 落地前的窗口里仍可能被问到，不能报 locked:true）。 */
    sync_locked_state("lock stopped by stop_all_children");
}

/* 关机/重启共用的兜底：poweroff(8) / reboot(8) 程序 → 再不行就
 * sync(2) + reboot(2)。两条都失败时返回 -1（真机上要提示用户手动关机）。 */
static int power_backend_fallback(const char *verb, int rb_flag, int *detail_rc)
{
    char path[64];
    char *argv[2];
    /* poweroff(8)/reboot(8) 在 systemd 发行版里位于 /sbin，老发行版在
     * /usr/sbin 或 /bin；逐一试（不依赖 PATH，避免被 PATH 前置劫持）。 */
    static const char *const dirs[] = { "/sbin", "/usr/sbin", "/bin", "/usr/bin" };
    for (size_t i = 0; i < sizeof(dirs) / sizeof(dirs[0]); i++) {
        snprintf(path, sizeof(path), "%s/%s", dirs[i], verb);
        if (access(path, X_OK) != 0)
            continue;
        argv[0] = (char *)verb;
        argv[1] = NULL;
        int rc = -1;
        if (run_power_helper(path, argv, &rc) == 0) {
            if (detail_rc != NULL)
                *detail_rc = rc;
            char detail[160];
            snprintf(detail, sizeof(detail), "%s(8) succeeded", verb);
            log_event("power-backend", "session", detail, rc, 0);
            return 0;
        }
        char detail[192];
        if (rc == -2)
            snprintf(detail, sizeof(detail), "%s(8) still running after wait", verb);
        else
            snprintf(detail, sizeof(detail), "%s(8) failed exit_code=%d", verb, rc);
        log_event("power-backend", "session", detail, rc, 0);
        if (detail_rc != NULL)
            *detail_rc = rc;
        break; /* 找到了程序但失败：不再试别的目录，直接进 reboot(2) 兜底 */
    }
    /* 最后一层：sync(2) 后直接 reboot(2)。需要 CAP_SYS_BOOT；容器里没有
     * 这个能力 → EPERM，正是"后端不可用"的如实记录。
     * 安全阀：MING_SESSION_DISABLE_POWER_SYSCALL 非空时跳过 reboot(2) ——
     * CI/取证环境里绝不能因为一条 IPC 就把宿主机下电。 */
    const char *kill_switch = getenv("MING_SESSION_DISABLE_POWER_SYSCALL");
    if (kill_switch != NULL && kill_switch[0] != '\0' &&
        strcmp(kill_switch, "0") != 0) {
        if (detail_rc != NULL)
            *detail_rc = -1;
        log_event("power-backend", "session",
                  "reboot(2) skipped: MING_SESSION_DISABLE_POWER_SYSCALL set",
                  -1, 0);
        return -1;
    }
    sync();
    if (reboot(rb_flag) == 0) {
        if (detail_rc != NULL)
            *detail_rc = 0;
        log_event("power-backend", "session", "reboot(2) accepted", 0, 0);
        return 0;
    }
    int err = errno;
    if (detail_rc != NULL)
        *detail_rc = -1;
    char detail[160];
    snprintf(detail, sizeof(detail), "reboot(2) failed: %s", strerror(err));
    log_event("power-backend", "session", detail, -1, 0);
    return -1;
}

/* 契约 §2.4 Shutdown()：logind PowerOff → poweroff(8) → sync+reboot(2)。 */
static power_action_result do_shutdown(void)
{
    log_event("shutdown", "session", ming_save_reason_str(SAVE_REASON_SHUTDOWN), 0, 0);
    /* P1-3：先让组件自己退，再让机器下电。 */
    stop_all_children("SIGTERM before shutdown");

    int rc = -1;
    if (logind_call("PowerOff", &rc) == 0) {
        log_event("shutdown-backend", "session", "logind PowerOff accepted", 0, 0);
        g_shutdown_requested = 1;
        return POWER_ACTION_OK;
    }
    /* 容器里没有 systemd/logind：必须走回退，并且把"为什么回退"写清楚。 */
    log_event("shutdown", "session",
              "logind-unavailable falling back to poweroff(8)", rc, 0);
    log_event("shutdown-backend", "session",
              "logind-unavailable falling back to poweroff(8)", rc, 0);
    int back_rc = -1;
    if (power_backend_fallback("poweroff", RB_POWER_OFF, &back_rc) == 0) {
        g_shutdown_requested = 1;
        return POWER_ACTION_OK;
    }
    log_event("shutdown-failed", "session",
              "no shutdown backend available (logind/poweroff(8)/reboot(2))",
              back_rc, 0);
    /* 已经按 P1-3 把组件停掉了，但机器没下电：如实说明会话仍在跑，
     * 未降级/未放弃的组件由 10s 监督循环重新拉起（不让"关机失败"
     * 变成"桌面没了"）。 */
    log_event("shutdown-failed", "session",
              "session stays up; supervision respawns non-degraded components",
              back_rc, 0);
    return POWER_ACTION_FAILED;
}

/* 契约 §2.3 Reboot()：logind Reboot → reboot(8) → sync+reboot(2)。
 * IPC 方法名是 "reboot"；"restart" 作为同一方法的别名保留。 */
static power_action_result do_reboot(void)
{
    log_event("reboot", "session", ming_save_reason_str(SAVE_REASON_REBOOT), 0, 0);
    stop_all_children("SIGTERM before reboot");

    int rc = -1;
    if (logind_call("Reboot", &rc) == 0) {
        log_event("reboot-backend", "session", "logind Reboot accepted", 0, 0);
        g_shutdown_requested = 1;
        return POWER_ACTION_OK;
    }
    log_event("reboot", "session",
              "logind-unavailable falling back to reboot(8)", rc, 0);
    log_event("reboot-backend", "session",
              "logind-unavailable falling back to reboot(8)", rc, 0);
    int back_rc = -1;
    if (power_backend_fallback("reboot", RB_AUTOBOOT, &back_rc) == 0) {
        g_shutdown_requested = 1;
        return POWER_ACTION_OK;
    }
    log_event("reboot-failed", "session",
              "no reboot backend available (logind/reboot(8)/reboot(2))",
              back_rc, 0);
    return POWER_ACTION_FAILED;
}

/* 契约 §2.5 Suspend()：先 Lock()（安全默认）→ logind Suspend。
 * 挂起**没有**可用的降级后端（容器里 systemctl 也走同一个 logind），
 * 所以失败就如实返回 os.ming.Error.Failed，不做假成功。 */
static power_action_result do_suspend(void)
{
    log_event("suspend", "session", ming_save_reason_str(SAVE_REASON_SUSPEND), 0, 0);
    do_lock(); /* 安全默认：suspend 前先锁屏 */

    int rc = -1;
    if (logind_call("Suspend", &rc) == 0) {
        log_event("suspend-backend", "session", "logind Suspend accepted", 0, 0);
        return POWER_ACTION_OK;
    }
    log_event("suspend-backend", "session",
              "logind-unavailable (no fallback backend; systemctl also needs logind)",
              rc, 0);
    log_event("suspend-failed", "session", "os.ming.Error.Failed", rc, 0);
    return POWER_ACTION_FAILED;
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
    pid_t old_pid = c->pid;
    if (c->running)
        ming_stop_child(c, MING_SESSION_STOP_GRACE_MS);
    (void)ming_reap(c); /* 确保旧进程被回收，不留僵尸 */
    /* 契约 §0.5：旧 pid 必须先从集合移除 —— 否则它会被内核复用给不相干的
     * 新进程，那个新进程就白得了一份授权。 */
    peers_remove_pid(old_pid, alias);
    c->sup.given_up = false;
    c->sup.degraded = false;
    c->ready = false;
    if (ming_spawn(s, NULL, c) < 0) {
        log_event("restart-component-failed", alias, "spawn failed", -1,
                  c->sup.restart_count);
        return RESTART_COMP_FAILED;
    }
    peers_add_pid(c->pid, alias);   /* 手动重启：新 pid 入集合 */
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
        pid_t status_pid = g_children[i].pid;
        bool was_running = g_children[i].running;
        (void)ming_reap(&g_children[i]);
        /* 契约 §0.5：GetStatus 也会收尸，收掉的那个 pid 必须同步出集合。 */
        if (was_running && !g_children[i].running)
            peers_remove_pid(status_pid, table[i].name);
        /* 只有"活着 **且** 通过就绪判据"才算 up（P0 修复：以前只看 running，
         * 于是 10/10 是假的）。 */
        if (g_children[i].running && g_children[i].ready)
            up++;
        if (g_children[i].sup.degraded)
            degraded = true;
    }
    /* 防御性上报：locked 不能只信状态位，必须"状态位 **且** 锁屏进程真的在跑"。
     * 两者不一致时如实报 false —— 状态位再正确也不如进程实际存在可信。 */
    bool locked = g_locked && g_lock_child.running;
    ming_session_status st = {
        .phase = degraded ? "degraded" : "running",
        .components_up = up,
        .components_total = total,
        .locked = locked,
        .restart_count_total = g_total_restarts,
    };
    return ming_ipc_format_ok(&st);
}

/* ------------------------------------------------------------------ */
/* 简化 IPC 服务：$XDG_RUNTIME_DIR/ming/session.sock（M6 换真 D-Bus）     */
/* ------------------------------------------------------------------ */

/* P1-1 / 契约 §0.5：授权模型。IPC 会改会话/系统状态（logout/restart/lock…），
 * 因此调用方必须同时满足**两个**条件（判定本身在 session-peers.c，
 * 纯逻辑、可单测）：
 *   1. cred.uid == 会话所有者（getuid()）或 root（运维/取证）；
 *   2. cred.pid 在会话允许的 PID 集合里（会话自己拉起的组件）。
 *
 * 为什么不能只看 uid：同 uid 的**任意进程**（用户随手跑的脚本、浏览器插件
 * 的 helper、任何本地程序）都能调 logout/shutdown —— 那正是契约点名排除的
 * "谁在总线上"式弱校验。PID 集合把它收窄到"会话拉起的组件"。
 *
 * 三处例外（都是有理由的，不是漏网）：
 *   - root：不受 PID 集合约束（root 本来就能改 allowed-peers 文件）；
 *   - 本进程 pid：会话自身的自检路径，它从不进集合（不是自己的子进程）；
 *   - allowed-peers **写失败**时（g_peers_unavailable）：非 root 一律拒绝
 *     （fail-closed，理由见 peers_persist 的注释）。
 *
 * 返回 MING_PEER_AUTH_*（日志里按 ming_peer_auth_str 记原因）。 */
static ming_peer_auth ipc_peer_authorize(const struct ucred *cred)
{
    if (cred == NULL)
        return MING_PEER_AUTH_BAD_CRED;
    /* fail-closed：集合的持久化坏了，就不能再信任内存集合与文件一致 ——
     * 直接拒绝非 root（root 仍然放行，保证运维能救场）。 */
    if (g_peers_unavailable && cred->uid != 0)
        return MING_PEER_AUTH_BAD_CRED;
    return ming_peer_authorize(cred->uid, cred->pid, getuid(), getpid(),
                               &g_allowed_peers);
}

static const char *ipc_method_name(ming_ipc_method m)
{
    switch (m) {
    case MING_METHOD_LOGOUT:            return "logout";
    case MING_METHOD_LOCK:              return "lock";
    case MING_METHOD_HIBERNATE:         return "hibernate";
    case MING_METHOD_SUSPEND:           return "suspend";
    case MING_METHOD_REBOOT:            return "reboot"; /* "restart" 是同一方法 */
    case MING_METHOD_SHUTDOWN:          return "shutdown";
    case MING_METHOD_RESTART_COMPONENT: return "restart_component";
    case MING_METHOD_GET_STATUS:        return "get_status";
    case MING_METHOD_PING:              return "ping";
    case MING_METHOD_NONE:              break;
    }
    return "unknown";
}

/* 危险方法：会改变会话或系统状态。uid 校验不过时**不得执行**，只能回
 * os.ming.Error.NotAuthorized（契约错误名）。get_status / ping 是只读的，
 * 但仍然过 accept 阶段的 uid 闸门（见 ipc_serve_once）。
 * shutdown / suspend / reboot 是最高危的三个（会让整台机器下电/挂起），
 * 必须在这张表里 —— 否则一次越权调用就能关掉别人的机器。 */
static bool ipc_method_privileged(ming_ipc_method m)
{
    switch (m) {
    case MING_METHOD_LOGOUT:
    case MING_METHOD_LOCK:
    case MING_METHOD_HIBERNATE:
    case MING_METHOD_SUSPEND:
    case MING_METHOD_REBOOT:            /* 含别名 "restart" */
    case MING_METHOD_SHUTDOWN:
    case MING_METHOD_RESTART_COMPONENT:
        return true;
    default:
        return false;
    }
}

static void ipc_serve_once(void)
{
    if (g_ipc_listen_fd < 0)
        return;
    /* listen fd 是 O_NONBLOCK（见 ipc_listen）→ 没有待处理连接时 accept
     * 返回 EAGAIN。**这不是错误**：主循环必须照常往下走，
     * 否则 supervise_once() 就再也不会执行（组件崩溃不再重启）。
     * 以前这里 accept 是阻塞的，主循环注释自称"非阻塞轮询"其实不成立。 */
    int fd = accept(g_ipc_listen_fd, NULL, NULL);
    if (fd < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)
            return; /* 正常：没有连接排队 */
        /* 其余错误（EMFILE/ECONNABORTED…）：记一条，本轮放弃，
         * 绝不让一次 accept 失败终止会话。 */
        log_event("ipc-accept-failed", "session", strerror(errno), -1, 0);
        return;
    }

    /* P1-1 第一步：accept 之后、**读帧之前**取对端凭据。
     * SO_PEERCRED 由内核在 connect(2) 时记录，对端无法伪造。 */
    struct ucred cred;
    socklen_t cred_len = sizeof(cred);
    memset(&cred, 0, sizeof(cred));
    if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &cred, &cred_len) < 0 ||
        cred_len != sizeof(cred)) {
        /* 拿不到凭据 → 无法授权 → 失败即关闭（fail closed），不回响应。 */
        log_event_peer("ipc-peercred-failed", "session", strerror(errno), -1, 0,
                       false, 0, 0, 0);
        close(fd);
        return;
    }
    /* 契约 §0.5：uid + pid **双条件**（实现在 session-peers.c）。
     * 注意这里不再有"uid 对就放行"的短路 —— 那正是契约排除的弱校验。 */
    ming_peer_auth auth = ipc_peer_authorize(&cred);
    bool authorized = (auth == MING_PEER_AUTH_OK);

    /* P1-1 第二步：不授权 → 直接关闭连接，**不发任何响应**
     * （连"你被拒绝了"都不告诉对方，避免成为探测面）。
     * 拒绝原因（not-session-user / not-in-allowed-peers / bad-credentials）
     * 写进日志的 detail，便于取证时区分"uid 不对"与"uid 对但 pid 不在集合里"。 */
    if (!authorized) {
        char why[96];
        snprintf(why, sizeof(why), "peer denied: %s", ming_peer_auth_str(auth));
        log_event_peer("ipc-denied", "session", why, -1, 0,
                       true, cred.uid, cred.gid, cred.pid);
        close(fd);
        return;
    }

    /* 读帧带超时（poll + MING_SESSION_IPC_READ_TIMEOUT_MS）：一个连上却不
     * 发帧的同 uid 客户端以前能让这里永久阻塞，把整个监督循环挂死。
     * 超时 → 记 event=ipc-read-timeout 并关掉这一个连接，会话继续跑。 */
    ming_ipc_recv_status rstatus = MING_IPC_RECV_ERROR;
    char *req = ming_ipc_recv_frame_ex(fd, MING_SESSION_IPC_READ_TIMEOUT_MS,
                                       &rstatus);
    if (req == NULL) {
        const char *why = NULL;
        switch (rstatus) {
        case MING_IPC_RECV_TIMEOUT:
            why = "ipc-read-timeout";
            break;
        case MING_IPC_RECV_PEER_CLOSED:
            why = "ipc-peer-closed";   /* 连上就断：不算会话故障 */
            break;
        case MING_IPC_RECV_BAD_FRAME:
            why = "ipc-bad-frame";
            break;
        case MING_IPC_RECV_NOMEM:
            why = "ipc-read-nomem";
            break;
        case MING_IPC_RECV_ERROR:
        default:
            why = "ipc-read-failed";
            break;
        }
        log_event_peer(why, "session",
                       rstatus == MING_IPC_RECV_TIMEOUT
                           ? "client connected but sent no frame within timeout"
                           : "frame read aborted",
                       -1, 0, true, cred.uid, cred.gid, cred.pid);
    }
    if (req != NULL) {
        char component[64];
        ming_ipc_method m = ming_ipc_parse_request(req, component, sizeof(component));
        /* 每个请求都记录调用方 uid/gid/pid（新字段，追加在既有字段之后）。 */
        log_event_peer("ipc-request", "session", ipc_method_name(m), 0, 0,
                       true, cred.uid, cred.gid, cred.pid);
        char *resp = NULL;
        /* P1-1 第三步（纵深防御）：危险方法再判一次权限。accept 阶段已经拦掉
         * 未授权 uid，这里保证即使将来有人放宽了那道闸门，危险方法仍然不会
         * 被越权执行。 */
        if (ipc_method_privileged(m) && !authorized) {
            log_event_peer("ipc-not-authorized", "session", ipc_method_name(m), -1, 0,
                           true, cred.uid, cred.gid, cred.pid);
            resp = ming_ipc_format_error("NotAuthorized",
                                         "caller uid is not the session owner");
        } else {
            switch (m) {
            case MING_METHOD_LOGOUT:      do_logout(); resp = ming_ipc_format_ok(NULL); break;
            case MING_METHOD_LOCK:        do_lock(); resp = ming_ipc_format_ok(NULL); break;
            /* 契约 §2.5：hibernate 与 suspend 同源 —— 后端（logind →
             * /sys/power/state=disk）全失败时必须如实报 Failed。
             * 以前这里无条件回 ok，是假成功（机器根本没休眠）。 */
            case MING_METHOD_HIBERNATE:
                resp = (do_hibernate() == POWER_ACTION_OK)
                           ? ming_ipc_format_ok(NULL)
                           : ming_ipc_format_error("Failed",
                                                   "hibernate backend unavailable");
                break;
            /* 契约 §2.3/§2.4/§2.5：后端（logind → poweroff/reboot(8) →
             * reboot(2)）全都失败时必须如实报 Failed，不能假成功。 */
            case MING_METHOD_SUSPEND:
                resp = (do_suspend() == POWER_ACTION_OK)
                           ? ming_ipc_format_ok(NULL)
                           : ming_ipc_format_error("Failed",
                                                   "suspend backend unavailable");
                break;
            case MING_METHOD_REBOOT:
                resp = (do_reboot() == POWER_ACTION_OK)
                           ? ming_ipc_format_ok(NULL)
                           : ming_ipc_format_error("Failed",
                                                   "reboot backend unavailable");
                break;
            case MING_METHOD_SHUTDOWN:
                resp = (do_shutdown() == POWER_ACTION_OK)
                           ? ming_ipc_format_ok(NULL)
                           : ming_ipc_format_error("Failed",
                                                   "shutdown backend unavailable");
                break;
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
        }
        /* SIGPIPE 防线第 2/3 层：写失败只影响这一个连接。
         * 进程级已忽略 SIGPIPE（见 main()），所以对端已断开时这里拿到的是
         * EPIPE / ECONNRESET 而不是被信号打死。此时只记录一条事件、关掉本
         * 连接，绝不 touch 会话状态：客户端超时是客户端的事。 */
        if (ming_ipc_send_frame(fd, resp) < 0) {
            int werr = errno;
            const char *wd = (werr == EPIPE)        ? "EPIPE"
                             : (werr == ECONNRESET) ? "ECONNRESET"
                                                    : strerror(werr);
            /* 对端已走 → 算"客户端侧失败"，exit_code 记 -1 表示非会话故障。 */
            log_event_peer("ipc-write-failed", "session", wd, -1, 0,
                           true, cred.uid, cred.gid, cred.pid);
        }
        free(resp);
    }
    free(req);
    close(fd);
}

/* 建目录并**校验**权限/属主：目录必须是本用户的普通目录且 0700。
 * 返回 0 成功；-1 拒绝（调用方必须放弃启动 IPC，不得降级到别的路径）。 */
static int ipc_prepare_dir(const char *dir)
{
    if (mkdir(dir, MING_SESSION_IPC_DIR_MODE) != 0 && errno != EEXIST) {
        log_event("ipc", "session", "cannot create runtime dir", -1, 0);
        return -1;
    }
    struct stat st;
    if (lstat(dir, &st) != 0) {
        log_event("ipc", "session", "cannot stat runtime dir", -1, 0);
        return -1;
    }
    /* 防 symlink 攻击：目录本身不许是符号链接，必须是真目录。 */
    if (!S_ISDIR(st.st_mode)) {
        log_event("ipc", "session", "runtime dir is not a directory", -1, 0);
        return -1;
    }
    if (st.st_uid != getuid()) {
        log_event("ipc", "session", "runtime dir not owned by session user", -1, 0);
        return -1;
    }
    /* 已存在的目录可能权限过宽（历史遗留）：强制收回 0700。 */
    if ((st.st_mode & 07777) != MING_SESSION_IPC_DIR_MODE) {
        if (chmod(dir, MING_SESSION_IPC_DIR_MODE) != 0) {
            log_event("ipc", "session", "cannot chmod runtime dir 0700", -1, 0);
            return -1;
        }
    }
    return 0;
}

static int ipc_listen(void)
{
    /* P1-2：禁止 /tmp 回退。XDG_RUNTIME_DIR 为空时**拒绝启动**，而不是退到
     * 可预测路径（/tmp/ming/session.sock 是经典的 symlink/pre-creation 攻击面）。 */
    const char *runtime = getenv("XDG_RUNTIME_DIR");
    if (runtime == NULL || runtime[0] == '\0') {
        log_event("ipc-refused", "session",
                  "XDG_RUNTIME_DIR unset or empty; refusing to listen "
                  "(no /tmp fallback)", -1, 0);
        return -1;
    }
    char dir[512];
    snprintf(dir, sizeof(dir), "%s/ming", runtime);
    if (ipc_prepare_dir(dir) != 0)
        return -1;

    char path[600];
    snprintf(path, sizeof(path), "%s/" MING_SESSION_IPC_NAME, dir);

    /* P1-2：bind 前先看路径现状。只允许"不存在"或"普通 socket"两种情形；
     * 符号链接一律拒绝（否则 unlink 会跟随/覆盖攻击者指定的目标），其他
     * 类型（普通文件、目录、fifo）同样拒绝 —— 不是我们的东西，不能删。 */
    struct stat st;
    if (lstat(path, &st) == 0) {
        if (S_ISLNK(st.st_mode)) {
            log_event("ipc-refused", "session",
                      "existing socket path is a symlink; refusing", -1, 0);
            return -1;
        }
        if (!S_ISSOCK(st.st_mode)) {
            log_event("ipc-refused", "session",
                      "existing socket path is not a socket; refusing", -1, 0);
            return -1;
        }
        if (st.st_uid != getuid()) {
            log_event("ipc-refused", "session",
                      "stale socket owned by another user; refusing", -1, 0);
            return -1;
        }
        /* 确认是普通 socket 且属于自己，才清掉旧节点（防 TOCTOU：上面的
         * lstat 与这里的 unlink 之间即使被替换，攻击者也只能换掉自己的
         * socket —— bind 会因为路径仍存在而失败，不会写到别处）。 */
        if (unlink(path) != 0) {
            log_event("ipc", "session", "cannot remove stale socket", -1, 0);
            return -1;
        }
    } else if (errno != ENOENT) {
        log_event("ipc", "session", "cannot lstat socket path", -1, 0);
        return -1;
    }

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

    /* bind 的瞬间就收紧权限：umask 0177 让内核建节点时直接是 0600，避免
     * "bind 后 chmod 前" 的窗口里出现世界可执行（srwxr-xr-x）的 socket。 */
    mode_t old_mask = umask(0177);
    int bind_rc = bind(fd, (struct sockaddr *)&addr, sizeof(addr));
    umask(old_mask);
    if (bind_rc < 0) {
        log_event("ipc", "session", "bind failed", -1, 0);
        close(fd);
        return -1;
    }
    /* 再显式 chmod 一次并**验证最终权限**：不假设 umask 一定生效。 */
    if (chmod(path, MING_SESSION_IPC_SOCK_MODE) != 0) {
        log_event("ipc", "session", "cannot chmod socket 0600", -1, 0);
        close(fd);
        (void)unlink(path);
        return -1;
    }
    struct stat sst;
    if (lstat(path, &sst) != 0 || !S_ISSOCK(sst.st_mode) ||
        (sst.st_mode & 07777) != MING_SESSION_IPC_SOCK_MODE ||
        sst.st_uid != getuid()) {
        log_event("ipc", "session", "socket permission verification failed", -1, 0);
        close(fd);
        (void)unlink(path);
        return -1;
    }
    if (listen(fd, 8) < 0) {
        close(fd);
        (void)unlink(path);
        return -1;
    }
    /* listen fd 必须**非阻塞**：主循环在同一线程里既跑监督又轮询 IPC
     * （见 main 的注释"同一循环内非阻塞轮询"）。阻塞 accept 会让
     * supervise_once() 永久不执行 —— 任何连上但不发帧的客户端都能让
     * 所有组件的崩溃重启停摆。O_NONBLOCK 失败是致命配置问题：与其带着
     * 阻塞 fd 跑起来（表面正常、实际会停摆），不如拒绝启动。 */
    int fl = fcntl(fd, F_GETFL, 0);
    if (fl < 0 || fcntl(fd, F_SETFL, fl | O_NONBLOCK) < 0) {
        log_event("ipc-refused", "session",
                  "cannot set O_NONBLOCK on listen fd; refusing to listen",
                  -1, 0);
        close(fd);
        (void)unlink(path);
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
    /* SIGPIPE 防线第 1 层（最先做，早于任何 socket 操作）：
     * 客户端超时/崩溃后断开，我们往已断开的 socket 写响应会收到 SIGPIPE，
     * 而它的**默认动作是终止进程** —— 任何一个客户端（shell、设置、dock）
     * 在负载高时超时断开，就能连带打死整个 ming-session（实测 exit=141），
     * 连 exit 日志都来不及写。这里进程级忽略，让 write/send 返回 EPIPE，
     * 由 IPC 层只关掉那一个连接。SIG_IGN 会被 exec 继承清除、也不会自动
     * 重置，正合"整进程有效"的要求；不用 SA_RESTART 也不会打断我们的
     * 阻塞读——被信号打断的 read/write 仍走 EINTR 重试分支。 */
    signal(SIGPIPE, SIG_IGN);

    log_open();
    log_event("startup", "session", "ming-session starting (M2)", 0, 0);

    /* 会话身份：换栈后不再有 xfce4-session 声明桌面名。这里统一声明，
     * 让所有子进程（含 startup_apps 拉起的条目）都看到一致的身份，
     * OnlyShowIn/NotShowIn 的判断也以它为准。 */
    setenv("XDG_CURRENT_DESKTOP", MING_AUTOSTART_DESKTOP, 1);
    setenv("DESKTOP_SESSION", MING_AUTOSTART_SESSION, 1);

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

    /* 契约 §0.5：allowed-peers 的位置与初始内容。必须在**拉起第一个组件之前**
     * 建好：否则先起来的组件调 Session1 会因为"文件不存在"被拒。
     * 初始内容为空集合（此时确实还没有任何组件被拉起）—— 空集合意味着
     * "除 root 与会话自身外谁都不允许"，正是启动瞬间应有的状态。 */
    peers_path_init();
    ming_peer_set_init(&g_allowed_peers);
    peers_persist("init (empty)");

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

    /* P1-2：IPC 监听失败是**致命**的（尤其 XDG_RUNTIME_DIR 为空时）：以前
     * 失败只让 fd 保持 -1，进程照样跑起来，看起来"会话正常"其实没有方法面，
     * 而且已经退到过 /tmp。现在直接拒绝启动，把原因写进日志。 */
    g_ipc_listen_fd = ipc_listen();
    if (g_ipc_listen_fd < 0) {
        log_event("fatal", "session",
                  "IPC listen failed; refusing to start session "
                  "(check XDG_RUNTIME_DIR and $XDG_RUNTIME_DIR/ming permissions)",
                  -1, 0);
        /* 已经把组件拉起来了：退出前必须收干净，不留孤儿/僵尸。 */
        const ming_component_spec *table0 = ming_component_table(NULL);
        for (int i = COMP_COUNT - 1; i >= 0; i--) {
            if (g_children[i].running) {
                log_event("stop", table0[i].name, "SIGTERM", 0, 0);
                ming_stop_child(&g_children[i], MING_SESSION_STOP_GRACE_MS);
            }
        }
        if (g_lock_child.running)
            ming_stop_child(&g_lock_child, MING_SESSION_STOP_GRACE_MS);
        reap_all_orphans();
        sync_locked_state("lock stopped by IPC-listen abort");
        /* 契约 §0.5：会话没起来 → allowed-peers 也不能留下（否则下次登录前
         * 它会一直存在，且里面可能留着已死的 pid）。 */
        peers_shutdown();
        if (g_log != NULL)
            fclose(g_log);
        return 1;
    }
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
    sync_locked_state("lock stopped by session shutdown");
    if (g_ipc_listen_fd >= 0)
        close(g_ipc_listen_fd);
    /* 契约 §0.5：会话退出必须删掉 allowed-peers —— 它描述的是"本会话内"
     * 允许的 PID，会话结束即失效（下次登录的 pid 空间完全是另一批进程）。 */
    peers_shutdown();
    log_event("exit", "session", "clean", 0, 0);
    if (g_log != NULL)
        fclose(g_log);
    return 0;
}
