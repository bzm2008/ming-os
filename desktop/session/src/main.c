/* 职责：ming-session 进程入口 —— 会话 leader。启动顺序（硬约束，不可交换）：
 *         settings 后端 → wm → shell → store/updated → 通知守护 → 输入法/音频/电源
 *         → OOBE 检查 → 窗口恢复 → startup_apps → 进入 10s 监督循环。
 *       同时负责崩溃重启、降级决策（D1..D4）、锁屏与休眠编排。
 * 契约：docs/design/ming-desktop-ipc-summary.md（§3 启动顺序、§4 失败与降级）
 *       docs/design/ming-desktop-dbus-api.md（§2 os.ming.Session1）
 *       docs/design/ming-desktop-config-schema.md（§4 session.json）
 * 状态：M2 实现
 *       B22（de-ming-2650）：合盖/电源键/睡眠 —— 订阅 logind 的 Session.Lock
 *       信号 → 纯逻辑决策 → do_lock()；失败走 D13 loginctl 兜底。
 *       策略在 session-power-events.c（可离线单测），总线在 session-logind.c。
 * 负责人：ming-session（会话总管）
 */
#define _GNU_SOURCE   /* struct ucred / SO_PEERCRED（P1-1 授权校验）；
                       * RB_POWER_OFF（sys/reboot.h 的 reboot(2) 常量） */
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
#include "session-degrade.h" /* 降级状态机：degraded_until / 60s 自动恢复 / degraded.json */
#include "session-idle.h"    /* 空闲策略纯逻辑（契约 §1.9 / §1.10 / §2.5） */
#include "session-idle-x11.h"/* 空闲的 X 薄层：空闲秒数 / DPMS / 全屏窗口 / 背光 */
#include "session-power-events.h" /* 合盖/电源键/睡眠策略纯逻辑（B22；零 D-Bus 依赖） */
#include "session-read-aloud.h"  /* 读屏启停决策（契约 :271 care.read_aloud） */
#include "session-ime.h"        /* 输入法框架 → 会话环境变量（契约 §1.2） */
#include "session-settings.h" /* session-owned settings.json projection */
#include "session-input.h"    /* XInput acceleration profile best-effort apply */
#include "session-logind.h"
#include "session-restore.h"      /* B20：session.json 的结构/崩溃判定/恢复计划（纯逻辑） */
#include "session-probe-live.h"   /* B20/B23：X11 快照采集 + "桌面上是否已有 WM" */

#include <errno.h>
#include <fcntl.h>        /* O_NONBLOCK：IPC listen fd 必须非阻塞 */
#include <sys/file.h>     /* 电源键事件文件：stat/open/read/unlink（de-ming-2650） */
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

/* ------------------------------------------------------------------ */
/* B22：合盖 / 电源键 / 睡眠                                            */
/* ------------------------------------------------------------------ */
/* 为什么状态（g_power）与决策（session-power-events.c）分开：
 * 决策是纯函数，能在 macOS 上用 cmocka 穷举；本文件只负责"把信号搬进来、
 * 把动作执行掉"。缺陷 B22 的成因正是**两边都没有** —— logind 发了 Lock
 * 信号，会话没有总线监听（grep dbus = 7，全是注释），于是合盖只关屏不锁。 */
#define MING_POWER_QUEUE_CAP 8   /* 信号队列容量：一次 tick 内最多积压 8 条 */

typedef struct {
    ming_power_state state;              /* 纯逻辑层的状态机 */
    ming_logind *logind;                 /* D-Bus 适配层（NULL = 不可用） */
    bool init_tried;                     /* 只尝试连一次总线（失败不反复重连刷日志） */
    bool lock_on_suspend;                /* 契约 §7.3 步骤 3，默认 true */
    char key_setting[16];                /* 契约 §1.9 power.power_key 的原文 */
    ming_power_key_action key_action;    /* 归一化 + 降级之后的电源键计划 */
    ming_power_signal queue[MING_POWER_QUEUE_CAP];
    unsigned queue_len;
    unsigned queue_dropped;              /* 队列满而丢弃的条数（要记日志，不静默） */
    unsigned events;                     /* 已处理的信号数（诊断用） */
} ming_power_runtime;

static ming_power_runtime g_power;
static ming_session_settings g_session_settings;

/* 契约 §0.5：会话内允许的 PID 集合（uid+pid 双条件的第一层之外的**第二层**）。
 * 内存集合是唯一真相；文件 $XDG_RUNTIME_DIR/ming/allowed-peers 是它的镜像
 * （供其它被调服务/运维查看）。见下方 peers_* 一节。 */
static ming_peer_set g_allowed_peers;
/* allowed-peers 文件的路径；为空串表示"会话启动时没建起来"（见 peers_persist）。 */
static char g_allowed_peers_path[600];
/* fail-closed 开关：allowed-peers **写失败**后置位，此后非 root 一律拒绝。
 * 理由见 peers_persist() 的注释（选 fail-closed，不选 fail-open）。 */
static bool g_peers_unavailable;

/* 契约 §4.1 D1–D4 + §4.2 规则 3/4：每个可降级组件一份降级状态。
 *
 * 为什么状态放在这里、逻辑放在 session-degrade.c：本文件是"执行层"（fork、
 * kill、读时钟、写文件），决策层必须能在 cmocka 里穷举 60 秒的边界 ——
 * 那些边界在真机上要等 60s × N 轮才可能观察到，手工测试几乎不可能稳定
 * 复现（修复前的缺陷"降级后永不重试"正是这样活下来的）。
 *
 * 下标用 ming_degrade_component（wm/shell/settings），不是 ming_component：
 * 只有这三个有"降级态"概念，其余组件崩溃就是重启（契约 D5–D8）。 */
static ming_degrade_state g_degrade[DEGRADE_COMP_COUNT];
/* degraded.json 的路径；空串 = 没有 XDG_RUNTIME_DIR（IPC 也起不来）。 */
static char g_degraded_path[600];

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

/* 当前单调毫秒（契约 §7.4 精神：计时一律 CLOCK_MONOTONIC，禁止墙钟）。
 * 降级状态的"到期"与崩溃窗口期都用它，跨 NTP 跳变也不会误判。 */
static int64_t now_ms_monotonic(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + (int64_t)(ts.tv_nsec / 1000000);
}

/* 墙钟秒（degraded.json 的 since 字段用）。
 * 为什么这里**必须**用墙钟而不是单调钟：这个字段是写给 UI/人看的
 * "从什么时候开始降级"，单调钟的零点在重启后无意义（会显示 1970 年）。
 * 两者分工明确：**判定**用单调钟，**展示**用墙钟。 */
static int64_t now_sec_wallclock(void)
{
    return (int64_t)time(NULL);
}

static int degrade_index(ming_component comp)
{
    switch (comp) {
    case COMP_WM:       return DEGRADE_COMP_WM;
    case COMP_SHELL:    return DEGRADE_COMP_SHELL;
    case COMP_SETTINGS: return DEGRADE_COMP_SETTINGS;
    default:            return -1;   /* 其余组件没有"降级态"概念（D5–D8 只重启） */
    }
}

/* 契约 §4.2 规则 3"降级必须可见"：把当前降级集合**原子写**进
 * $XDG_RUNTIME_DIR/ming/degraded.json。
 *
 * 为什么是"写文件"而不是"弹通知"：通知守护与顶栏都住在 ming-shell 里，
 * 而 D3/D4 恰恰是 shell 起不来/崩了 —— 在 shell 里做提示，最需要提示的
 * 那一刻恰恰没有提示器（自举悖论）。所以本轮的分工是：
 *   · session 只负责**如实记录状态**（它永远在，是会话 leader）；
 *   · 显示责任交给 M3/M5 的 shell / settings（启动时读一次这个文件）。
 * 这是 M3 之前唯一不依赖"被降级组件自身"的方案。
 *
 * 全恢复（没有任何组件降级）→ **删除**文件，而不是留下 {"components":{}}：
 * 空对象会让 UI 以为"有降级信息可读"，于是每次启动都去解析一个空文件。 */
static void degrade_persist(const char *why)
{
    char body[2048];
    int n;

    if (g_degraded_path[0] == '\0')
        return;   /* 没有 XDG_RUNTIME_DIR：IPC 本身也起不来，无从记录 */

    n = ming_degrade_json_serialize(g_degrade, DEGRADE_COMP_COUNT,
                                    body, sizeof(body));
    if (n < 0) {
        /* 序列化失败（缓冲区不足/调用方 bug）→ **保留旧文件**。
         * 写半截 JSON 会让 UI 解析失败 → 降级提示消失；
         * 而"误当成全恢复去删文件"更糟（规则 3 直接失效）。 */
        log_event("degrade-file", "session", "serialize failed; keeping old file",
                  -1, 0);
        return;
    }
    if (n == 0) {
        /* 全恢复：删文件（幂等）。只在"确实曾经写过"时才记事件，
         * 否则每轮监督都会刷一行日志。 */
        if (ming_degrade_remove_file(g_degraded_path) == 0) {
            if (why != NULL && strcmp(why, "periodic") != 0) {
                log_event("degrade-file", "session",
                          "degraded.json removed (all components recovered)", 0, 0);
            }
        } else {
            log_event("degrade-file", "session", "cannot remove degraded.json",
                      -1, 0);
        }
        return;
    }
    if (ming_degrade_write_file(g_degraded_path, body, (size_t)n) == 0) {
        if (why != NULL && strcmp(why, "periodic") != 0) {
            log_event("degrade-file", "session", "degraded.json written", 0, 0);
        }
    } else {
        log_event("degrade-file", "session", "cannot write degraded.json", -1, 0);
    }
}

static void degrade_path_init(void)
{
    const char *runtime = getenv("XDG_RUNTIME_DIR");
    if (runtime == NULL || runtime[0] == '\0') {
        g_degraded_path[0] = '\0';
        return;
    }
    snprintf(g_degraded_path, sizeof(g_degraded_path), "%s/ming/degraded.json",
             runtime);
}

/* 组件进入降级态（D1 / D3）。旧的 mark_degraded 只打一行日志、置一个 bool，
 * 于是"降级"在系统里没有任何可观测的后果：既没有状态文件（规则 3 的
 * "可见"无从谈起），也没有到期时间（规则 4 的"可恢复"无从谈起）。
 * 现在它做三件事：
 *   1) 更新纯逻辑状态机（level / since / reason / retry_at = now + 60s）
 *   2) 置 child->sup.degraded（既有字段，GetStatus 的 phase 靠它）
 *   3) 原子写 degraded.json（规则 3） */
static void mark_degraded(ming_component comp, ming_degrade d)
{
    ming_child *c = &g_children[comp];
    const ming_component_spec *spec = ming_component_table(NULL);
    int idx = degrade_index(comp);

    c->sup.degraded = true;

    if (idx >= 0) {
        ming_degrade_level level = DEGRADE_LEVEL_RESTART_ONLY;
        const char *reason = "generic";

        switch (d) {
        case DEGRADE_WM_BUILTIN:
            level = DEGRADE_LEVEL_MINIMAL;
            reason = "D1 builtin-minimal-wm: ming-wm did not become ready";
            break;
        case DEGRADE_WM_BUILTIN_AFTER3:
            level = DEGRADE_LEVEL_MINIMAL;
            reason = "D1 builtin-minimal-wm after 3 consecutive crashes (D2)";
            break;
        case DEGRADE_SHELL_NOBAR:
            level = DEGRADE_LEVEL_NOBAR;
            reason = "D3 no-dock-topbar: ming-shell did not become ready";
            break;
        default:
            break;
        }
        /* 契约 §4.1 "用户可见"列的文案由纯逻辑层按 level 冻结（
         * ming_degrade_default_message），这里只传 level 与诊断原因 ——
         * UI 拿 degraded.json 的 message 字段原样显示即可。 */
        ming_degrade_enter(&g_degrade[idx], level,
                           now_ms_monotonic(),      /* 到期判定：单调钟 */
                           now_sec_wallclock(),     /* since 展示：墙钟 */
                           reason);
        log_event("degrade", spec[comp].name, reason, 0, c->sup.restart_count);
    } else {
        /* 可选组件（store/updated/…）：崩溃即重启，不构成降级态。
         * 仍然记一行日志，但不进 degraded.json（否则 UI 会弹一个用户
         * 无法理解的提示，把真正的降级信息淹掉）。 */
        log_event("degrade", spec[comp].name, "generic (no degrade state)", 0,
                  c->sup.restart_count);
    }
    degrade_persist("enter");
}

/* 组件恢复正常：清除降级态并重写 degraded.json（全恢复时会删文件）。
 * 返回 true = 之前**确实**在降级（调用方据此记一条恢复事件，
 * 避免每轮监督都刷"已恢复"日志）。 */
static bool clear_degraded(ming_component comp, const char *why)
{
    ming_child *c = &g_children[comp];
    int idx = degrade_index(comp);
    bool was = false;

    if (idx >= 0) {
        was = ming_degrade_is_degraded(&g_degrade[idx]);
        if (was)
            ming_degrade_clear(&g_degrade[idx]);
    }
    if (c->sup.degraded) {
        c->sup.degraded = false;
        was = true;
    }
    if (was) {
        const ming_component_spec *spec = ming_component_table(NULL);
        log_event("recovered", spec[comp].name,
                  why != NULL ? why : "component healthy", 0, c->sup.restart_count);
        degrade_persist("clear");
    }
    return was;
}

/* ------------------------------------------------------------------ */
/* B20：会话恢复（session.json 的写 / 读 / 崩溃判定 / 恢复动作）          */
/* ------------------------------------------------------------------ */
/* 缺陷 B20 的原形（修复前）：
 *   · `grep -n fopen desktop/session/src/main.c` 只有 g_log —— 会话**从未
 *     写过** session.json，契约 §4.1 冻结的最小字段集一个都没落盘；
 *   · COMP_RESTORE 是 `(internal)` 步骤，launch_component() 只打一条
 *     "NOT IMPLEMENTED" 的 warn 就 return 0 —— 恢复从未实现；
 *   · 于是"崩溃后下次登录恢复会话"整条链路是空的：连 saved_reason 都没有，
 *     下次启动更无从判断上次是不是异常结束。
 *
 * 分工（与既有模块同样的三分法）：
 *   纯逻辑  session-restore.c     结构 / 序列化 / 崩溃判定 / 恢复计划（可单测）
 *   X 采集  session-probe-live.c  workspaces / displays / windows 快照
 *   接线    本节                 何时写、写到哪、读出来之后做什么
 *
 * 写入时机**逐字**照契约 §4.3：
 *   Session1.Logout/Reboot/Shutdown 的步骤 5、PrepareForSleep(true)、
 *   收到 SIGTERM、每 5 分钟自动快照（仅在窗口集合变化时）。
 * 前四处都在"之后进程就没了"的路径上，所以必须在停子进程/下电**之前**写
 * （restore_save() 一律放在 do_logout/do_shutdown/do_reboot/do_suspend 的
 * 第一行；变异测试 m2 专门钉住这个顺序）。 */

/* 路径：与 session.log 同目录（$HOME/.local/state/ming，契约 §4 的 0600）。 */
static ming_session_state   g_restore;          /* 启动时读到的上次会话状态 */
static ming_restore_verdict g_restore_verdict;  /* 恢复计划（纯逻辑算出来的） */
static ming_restore_facts   g_restore_facts;    /* 崩溃判定的输入事实 */
static char g_session_json_path[600];
static char g_session_marker_path[600];
static char g_session_id[MING_RESTORE_ID_MAX];
static bool g_restore_saved;                    /* 本次会话是否已写过 session.json */
static ming_save_reason g_restore_saved_reason;
static int64_t g_snapshot_last_ms;              /* 上一次快照尝试（单调毫秒） */
static unsigned g_snapshot_last_fp;             /* 上一次快照的窗口集合指纹 */
static bool g_snapshot_has_last;

/* idle 模块的零依赖 JSON 取值器（定义在空闲一节）——settings.json 只有一个
 * 真相来源，会话恢复不该自己再写一份解析。 */
static char *idle_read_file(const char *path, size_t max_bytes);

/* 生成会话 UUID（契约 §4.1：session_id 与 loginctl 的会话 ID **不同**，
 * 后者每次登录都变）。用 /dev/urandom；拿不到就退化为 时间+pid 拼出来的
 * 伪 UUID —— 它只用于"这份快照是不是本次会话写的"，不参与任何授权判断。 */
static void session_id_generate(char *out, size_t cap)
{
    if (out == NULL || cap == 0)
        return;
    unsigned char raw[16];
    bool ok = false;
    int fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        size_t got = 0;
        while (got < sizeof(raw)) {
            ssize_t n = read(fd, raw + got, sizeof(raw) - got);
            if (n <= 0) {
                if (n < 0 && errno == EINTR)
                    continue;
                break;
            }
            got += (size_t)n;
        }
        close(fd);
        ok = (got == sizeof(raw));
    }
    if (!ok) {
        int64_t now = now_sec_wallclock();
        unsigned pid = (unsigned)getpid();
        for (size_t i = 0; i < sizeof(raw); i++) {
            raw[i] = (unsigned char)((now >> ((i % 8) * 8)) ^ (pid << (i % 5)) ^
                                     (unsigned)(i * 31u));
        }
    }
    size_t o = 0;
    for (size_t i = 0; i < sizeof(raw) && o + 3u < cap; i++) {
        int n = snprintf(out + o, cap - o, "%02x", raw[i]);
        if (n < 0)
            break;
        o += (size_t)n;
    }
    out[o < cap ? o : cap - 1u] = '\0';
}

static void restore_paths_init(void)
{
    const char *home = getenv("HOME");
    const char *base = (home != NULL && home[0] != '\0') ? home : "/root";
    char dir[512];
    snprintf(dir, sizeof(dir), MING_SESSION_LOG_DIR, base);
    (void)mkdir_p(dir, 0700);
    snprintf(g_session_json_path, sizeof(g_session_json_path), "%s/session.json", dir);
    snprintf(g_session_marker_path, sizeof(g_session_marker_path),
             "%s/session.alive", dir);
}

/* 契约 §1.10 / §4.2 的 session.restore_apps（默认 true）：
 * false → 完全不读 windows[]，只恢复工作区数与当前工作区。 */
static bool restore_apps_setting(void)
{
    bool v = true;
    const char *home = getenv("HOME");
    if (home == NULL || home[0] == '\0')
        return v;
    char path[512];
    snprintf(path, sizeof(path), "%s/.config/ming/settings.json", home);
    /* 与空闲一节同一个上限（settings.json 不是大数据文件）。 */
    char *text = idle_read_file(path, 256 * 1024);
    if (text != NULL) {
        bool got = ming_idle_json_bool(text, "session.restore_apps", &v);
        free(text);
        if (!got)
            v = true;   /* 读不到/没这个键 → 契约默认 true */
    }
    return v;
}

/* 窗口集合的指纹（契约 §4.3：快照"仅在窗口集合变化时"写）。
 * 只用来判断"要不要写"，不参与恢复决策，所以 FNV-1a 足够。 */
static unsigned snapshot_fingerprint(const ming_session_state *st)
{
    unsigned h = 2166136261u;
    for (unsigned i = 0; i < st->n_windows; i++) {
        const unsigned char *p = (const unsigned char *)st->windows[i].app_id;
        while (*p != '\0') {
            h = (h ^ *p) * 16777619u;
            p++;
        }
        h = (h ^ (unsigned)st->windows[i].workspace) * 16777619u;
        h = (h ^ (unsigned)st->windows[i].x) * 16777619u;
        h = (h ^ (unsigned)st->windows[i].y) * 16777619u;
    }
    return (h ^ st->n_windows) * 16777619u;
}

/* 采集一份当前状态（工作区 / 显示器 / 窗口）。X 连不上也返回（工作区记默认值、
 * 窗口表为空）：契约 §4.3 要求的是"写"，不是"写全"。 */
static void restore_collect(ming_session_state *st, ming_save_reason reason,
                            char *diag, size_t diag_len)
{
    ming_restore_state_init(st);
    st->saved_at = now_sec_wallclock();
    st->reason = reason;
    st->reason_valid = true;
    snprintf(st->session_id, sizeof(st->session_id), "%s", g_session_id);
    (void)ming_live_collect_snapshot(st, diag, diag_len);
}

/* 写 session.json。**必须**在任何"进程就没了"的动作之前调用。 */
static void restore_save(ming_save_reason reason, const char *why)
{
    if (g_session_json_path[0] == '\0')
        return;   /* 没有 HOME：日志也写不了，IPC 也不会起来，无需处理 */

    ming_session_state st;
    char diag[256] = "";
    restore_collect(&st, reason, diag, sizeof(diag));

    size_t bytes = 0;
    int rc = ming_restore_save(g_session_json_path, &st, &bytes);
    char detail[384];
    snprintf(detail, sizeof(detail),
             "%s: reason=%s windows=%u ws=%u/%u displays=%u bytes=%zu (%s)",
             rc == 0 ? "written" : "write-failed",
             ming_save_reason_str(reason), st.n_windows,
             st.workspaces.current, st.workspaces.count, st.n_displays,
             bytes, diag[0] != '\0' ? diag : "x11-unavailable");
    log_event(rc == 0 ? "session-json" : "session-json-failed", "session",
              detail, rc == 0 ? 0 : -1, 0);
    if (rc == 0) {
        g_restore_saved = true;
        g_restore_saved_reason = reason;
    }
    (void)why;   /* 调用点的语义已在 event/detail 里（reason 即 why） */
}

/* 契约 §4.3：每 5 分钟自动快照（**仅在窗口集合变化时**）。
 * 快照写的是 saved_reason=crash（见 ming_restore_reason_for 的说明）：
 * 运行期写的文件若一路留到下次登录，就说明上次没走到终止路径 ——
 * 这正是"文件陈旧 → 判 crash"的判据之一。 */
static void restore_snapshot_tick(void)
{
    if (g_session_json_path[0] == '\0')
        return;
    int64_t now = now_ms_monotonic();
    if (g_snapshot_last_ms != 0 &&
        now - g_snapshot_last_ms < (int64_t)MING_RESTORE_SNAPSHOT_PERIOD_MS)
        return;
    g_snapshot_last_ms = now;

    ming_session_state st;
    char diag[256] = "";
    restore_collect(&st, ming_restore_reason_for(MING_RESTORE_TRIGGER_SNAPSHOT),
                    diag, sizeof(diag));
    unsigned fp = snapshot_fingerprint(&st);
    if (g_snapshot_has_last && fp == g_snapshot_last_fp) {
        /* 窗口集合没变 → 不写（契约原文）。这一步很重要：无谓的写会让
         * 终止快照的时间戳一直刷新，"文件陈旧"这条判据就永远不成立。 */
        log_event("session-snapshot", "session", "unchanged; skipped", 0, 0);
        return;
    }
    size_t bytes = 0;
    int rc = ming_restore_save(g_session_json_path, &st, &bytes);
    if (rc == 0) {
        g_snapshot_has_last = true;
        g_snapshot_last_fp = fp;
    }
    char detail[320];
    snprintf(detail, sizeof(detail), "%s: windows=%u ws=%u/%u bytes=%zu (%s)",
             rc == 0 ? "snapshot" : "snapshot-failed", st.n_windows,
             st.workspaces.current, st.workspaces.count, bytes,
             diag[0] != '\0' ? diag : "x11-unavailable");
    log_event(rc == 0 ? "session-snapshot" : "session-snapshot-failed", "session",
              detail, rc == 0 ? 0 : -1, 0);
}

/* §3 第 2 步：建目录、读 session.json（若 restore_apps）+ 崩溃判定。
 * 必须在拉起第一个组件之前完成 —— COMP_RESTORE 要用它，而且"上次异常结束"
 * 的判定越早越可靠（越晚越可能被别的东西改掉文件）。 */
static void restore_load_at_startup(void)
{
    restore_paths_init();
    session_id_generate(g_session_id, sizeof(g_session_id));

    char *body = malloc(MING_RESTORE_FILE_MAX + 1u);
    bool parsed = false;
    if (body != NULL) {
        int n = ming_restore_read_file(g_session_json_path, body,
                                       MING_RESTORE_FILE_MAX + 1u);
        if (n > 0)
            parsed = ming_restore_json_parse(body, &g_restore);
        free(body);
    }

    bool marker_present = false;
    bool marker_clean = ming_restore_marker_is_clean(g_session_marker_path,
                                                    &marker_present);
    g_restore_facts.loaded = parsed && g_restore.loaded;
    g_restore_facts.clean_exit_mark = marker_clean;
    g_restore_facts.now_s = now_sec_wallclock();

    bool restore_apps = restore_apps_setting();
    g_restore_verdict = ming_restore_plan(&g_restore, &g_restore_facts, restore_apps);

    char detail[384];
    snprintf(detail, sizeof(detail),
             "cause=%s restore=%s crash=%s geometry=%s apps=%s windows=%u "
             "ws=%u/%u saved_at=%lld marker=%s",
             ming_restore_cause_name(g_restore_verdict.cause),
             g_restore_verdict.restore ? "yes" : "no",
             g_restore_verdict.is_crash ? "yes" : "no",
             g_restore_verdict.restore_geometry ? "yes" : "no",
             restore_apps ? "yes" : "no",
             g_restore_verdict.window_candidates,
             g_restore.workspaces.current, g_restore.workspaces.count,
             (long long)g_restore.saved_at,
             marker_present ? (marker_clean ? "clean" : "running") : "absent");
    log_event("session-restore-load", "session", detail,
              g_restore_verdict.is_crash ? -1 : 0, 0);

    /* 本次会话开始：写 running 标记。正常终止路径会把它改写成 clean
     * （见 session-restore.h 的 marker 一节）—— 崩溃时来不及改，
     * 下次启动就能据此判定"上次没走正常收尾路径"。 */
    if (ming_restore_marker_write(g_session_marker_path, false, g_session_id,
                                  now_sec_wallclock()) != 0)
        log_event("warn", "session",
                  "cannot write session.alive; crash detection degraded to "
                  "saved_reason only", -1, 0);
}

/* 按 app_id 找 .desktop 并拉起应用（契约 §4.2：应用找不到 → 跳过，不报错）。
 * 返回 >0 = 子进程 pid；0 = 跳过（找不到/不该启动）；<0 = 拉起失败。
 *
 * 为什么复用 ming_autostart_parse/decide/build_argv：.desktop 的解析规则
 * （Type/Hidden/OnlyShowIn/NotShowIn/TryExec/Exec 字段码/引号分词）在
 * autostart 一节已经实现并单测过，恢复窗口时再造一份必然漂移。 */
static int restore_launch_app(const char *app_id, const char *title)
{
    char fname[128];
    if (ming_restore_desktop_name(app_id, fname, sizeof(fname)) < 0)
        return 0;

    /* XDG_DATA_DIRS 的查找顺序：$XDG_DATA_HOME（默认 ~/.local/share）优先，
     * 然后 $XDG_DATA_DIRS（默认 /usr/local/share:/usr/share）。 */
    const char *home = getenv("HOME");
    const char *data_dirs = getenv("XDG_DATA_DIRS");
    char candidates[6][600];
    size_t ncand = 0;
    const char *xdg_data_home = getenv("XDG_DATA_HOME");
    if (xdg_data_home != NULL && xdg_data_home[0] != '\0' && ncand < 6)
        snprintf(candidates[ncand++], 600, "%s/applications/%s", xdg_data_home, fname);
    else if (home != NULL && home[0] != '\0' && ncand < 6)
        snprintf(candidates[ncand++], 600, "%s/.local/share/applications/%s", home, fname);
    if (data_dirs == NULL || data_dirs[0] == '\0')
        data_dirs = "/usr/local/share:/usr/share";
    {
        char dirs[8][256];
        size_t nd = 0;
        const char *p = data_dirs;
        while (*p != '\0' && nd < 8) {
            const char *colon = strchr(p, ':');
            size_t len = (colon != NULL) ? (size_t)(colon - p) : strlen(p);
            if (len > 0 && len < sizeof(dirs[0])) {
                memcpy(dirs[nd], p, len);
                dirs[nd][len] = '\0';
                nd++;
            }
            if (colon == NULL)
                break;
            p = colon + 1;
        }
        for (size_t i = 0; i < nd && ncand < 6; i++)
            snprintf(candidates[ncand++], 600, "%.255s/applications/%s", dirs[i], fname);
    }

    for (size_t i = 0; i < ncand; i++) {
        char *text = idle_read_file(candidates[i], 64 * 1024);
        if (text == NULL)
            continue;
        ming_autostart_entry e;
        ming_autostart_entry_init(&e);
        if (!ming_autostart_parse(text, &e)) {
            free(text);
            continue;
        }
        free(text);

        const ming_autostart_ctx ctx = {
            .desktop = MING_AUTOSTART_DESKTOP,
            .tryexec = NULL,   /* NULL = 视为存在（与 autostart 一节同一语义） */
            .user = NULL,
        };
        const char *skip_reason = NULL;
        if (ming_autostart_decide(&e, &ctx, &skip_reason) != MING_AUTOSTART_ACTION_SPAWN) {
            char detail[160];
            snprintf(detail, sizeof(detail), "skipped: %s",
                     skip_reason != NULL ? skip_reason : "decision");
            log_event("restore-window", app_id, detail, 0, 0);
            return 0;
        }

        char buf[MING_AUTOSTART_EXEC_MAX];
        char *argv[MING_AUTOSTART_MAX_ARGS];
        char adiag[64] = "";
        int argc = ming_autostart_build_argv(e.exec, buf, sizeof(buf), argv,
                                             MING_AUTOSTART_MAX_ARGS, adiag,
                                             sizeof(adiag));
        if (argc < 1) {
            log_event("restore-window-failed", app_id, "Exec unusable", -1, 0);
            return -1;
        }

        /* 用 ming_spawn 拉起（而不是裸 fork/exec）：它顺带给了 setpgid 与
         * PR_SET_PDEATHSIG（B23），这样恢复出来的应用也不会在会话崩溃后
         * 变成孤儿、下次登录又被拉一遍。 */
        ming_component_spec spec;
        memset(&spec, 0, sizeof(spec));
        spec.name = "restore";
        spec.binary = argv[0];
        const char *const *extra = (const char *const *)&argv[1];
        ming_child child;
        memset(&child, 0, sizeof(child));
        if (ming_spawn(&spec, NULL, extra, &child) < 0) {
            log_event("restore-window-failed", app_id, strerror(errno), -1, 0);
            return -1;
        }
        peers_add_pid(child.pid, "restore");
        char detail[224];
        snprintf(detail, sizeof(detail),
                 "relaunched pid=%ld title=\"%s\" (geometry NOT applied)",
                 (long)child.pid, title != NULL ? title : "");
        log_event("restore-window", app_id, detail, 0, 0);
        return (int)child.pid;
    }
    return 0;   /* 所有候选都没有 → 应用已卸载：跳过，不报错（§4.2） */
}

/* COMP_RESTORE 的真实现（以前只打一条 NOT IMPLEMENTED）。
 * 契约 §4.2 的恢复规则在这里逐条落地；**没有**落地的部分见交付报告的
 * "哪些字段还没被消费"一节（几何/叠放/全屏/显示器拓扑需要 WM 侧接口）。 */
static int run_session_restore(void)
{
    if (!g_restore_verdict.restore) {
        log_event("restore-skipped", "restore", g_restore_verdict.why, 0, 0);
        return 0;
    }

    log_event("session-restore", "restore", g_restore_verdict.why, 0, 0);

    /* §4.2：「saved_reason = crash → 恢复，并在恢复后显示一次提示"上次会话
     * 异常结束"」。M6 之前没有 Shell1 的 D-Bus 通道（会话侧只有简化 IPC），
     * 所以这条提示目前只能落进会话日志 —— 交付报告里如实标注为"未消费"。 */
    if (g_restore_verdict.announce_crash)
        log_event("restore-crash-notice", "restore",
                  "previous session ended abnormally; notice for shell queued "
                  "(no Shell1 channel until M6)", 0, 0);

    char detail[320];
    snprintf(detail, sizeof(detail),
             "workspaces: restore count=%u current=%u names=%u "
             "(WM owns _NET_*; session cannot apply it)",
             g_restore.workspaces.count, g_restore.workspaces.current,
             g_restore.workspaces.n_names);
    log_event("restore-workspaces", "restore", detail, 0, 0);

    if (!g_restore_verdict.restore_windows) {
        log_event("restore-windows-skipped", "restore",
                  "session.restore_apps=false (contract §4.2)", 0, 0);
        return 0;
    }
    if (!g_restore_verdict.restore_geometry)
        log_event("restore-geometry-skipped", "restore",
                  "saved_at older than 7 days or clock skew (contract §4.2)", 0, 0);

    unsigned launched = 0, skipped = 0, failed = 0;
    for (unsigned i = 0; i < g_restore.n_windows; i++) {
        const ming_restore_window *w = &g_restore.windows[i];
        switch (ming_restore_window_action_for(w, &g_restore_verdict)) {
        case MING_RESTORE_WINDOW_SKIP_DISABLED:
            skipped++;
            break;
        case MING_RESTORE_WINDOW_SKIP_NO_APP_ID:
            skipped++;
            log_event("restore-window", w->wm_class_class[0] != '\0'
                                            ? w->wm_class_class : "?",
                      "skipped: no usable app_id (contract §4.2)", 0, 0);
            break;
        case MING_RESTORE_WINDOW_RELAUNCH: {
            int rc = restore_launch_app(w->app_id, w->title);
            if (rc > 0)
                launched++;
            else if (rc == 0)
                skipped++;
            else
                failed++;
            break;
        }
        }
    }

    snprintf(detail, sizeof(detail), "launched=%u skipped=%u failed=%u",
             launched, skipped, failed);
    log_event("session-restored", "restore", detail, 0, 0);

    /* §4.2：「超过 3 个失败 → 通知"部分应用未能恢复"」（同样受 M6 之前没有
     * Shell1 通道的限制：目前落日志）。 */
    if (ming_restore_should_notify_partial(failed))
        log_event("restore-partial", "restore",
                  "部分应用未能恢复（通知待 M6 的 Shell1 通道）", -1, 0);
    return 0;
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

/* ------------------------------------------------------------------ */
/* 读屏（care.read_aloud，契约 :271）的 I/O 两半                        */
/*                                                                     */
/* 决策本身在 session-read-aloud.c（纯逻辑、Mac 可单测）。这里只负责把  */
/* 两个输入取出来：(1) settings.json 里的布尔值；(2) orca 在不在 PATH。 */
/*                                                                     */
/* 为什么 orca 存在性自己扫 PATH 而不用 execvp 试：                     */
/*   execvp 试一次要 fork（贵、脏、可能在 child 里留下 trace），而       */
/*   access(X_OK) 是纯查询。orca 是「可选运行时」不是构建依赖，         */
/*   所以**不能**硬编码 /usr/bin/orca —— 用户可能装在 ~/.local/bin。    */
/* ------------------------------------------------------------------ */

/* settings.json 里 care.read_aloud。读不到 → false（契约默认值）。
 *
 * **不做"缺键 vs 显式 false"的区分**：契约 :271 的默认值就是 false，
 * 缺键等价于 false。猜错方向的代价是"用户没开却被读出开着" →
 * 桌面开始朗读屏幕，这是最不该发生的误判。 */
static bool read_aloud_setting(void)
{
    const char *home = getenv("HOME");
    bool out = false;

    if (home == NULL || home[0] == '\0')
        return false;

    char path[512];
    snprintf(path, sizeof(path), "%s/.config/ming/settings.json", home);
    char *text = idle_read_file(path, 256 * 1024);
    if (text == NULL)
        return false;
    (void)ming_idle_json_bool(text, "care.read_aloud", &out);
    free(text);
    return out;
}

/* orca 是否在 PATH 里可执行。
 *
 * PATH 未设置时按 POSIX 默认值 /usr/bin:/bin。 */
static bool read_aloud_orca_present(void)
{
    const char *path = getenv("PATH");
    static const char k_fallback_path[] = "/usr/local/bin:/usr/bin:/bin";
    const size_t bin_len = sizeof(MING_READ_ALOUD_BINARY); /* 含 NUL */

    if (path == NULL || path[0] == '\0')
        path = k_fallback_path;

    const char *p = path;
    while (*p != '\0') {
        const char *end = strchr(p, ':');
        size_t n = (end != NULL) ? (size_t)(end - p) : strlen(p);
        char cand[512];

        /* 空段（"a::b" 或结尾的 ':'）按 POSIX 语义表示"当前目录"。
         * 对 orca 这种**会被 exec 的东西**，从当前目录找是危险的
         * （PATH 注入），所以空段直接跳过 —— 宁可不启动读屏，
         * 也不要执行一个来路不明的 orca。 */
        if (n > 0u && n + 1u + bin_len <= sizeof(cand)) {
            memcpy(cand, p, n);
            cand[n] = '/';
            memcpy(cand + n + 1u, MING_READ_ALOUD_BINARY, bin_len);
            if (access(cand, X_OK) == 0)
                return true;
        }
        if (end == NULL)
            break;
        p = end + 1;
    }
    return false;
}

/* 返回 0 = 就绪/降级后继续；-1 = 关键组件彻底失败（按契约不应发生）。 */
static int launch_component(ming_component comp)
{
    const ming_component_spec *spec = ming_component_table(NULL);
    const ming_component_spec *s = &spec[comp];
    ming_child *c = &g_children[comp];

    /* 读屏（契约 :271 `care.read_aloud`）：**条件式启动**。
     *
     * 「设置关」和「orca 没装」都不 spawn，但**日志级别不同**：
     *   · 设置关   → event=read-aloud-disabled（正常，info 级）
     *   · orca 没装 → event=read-aloud-missing（warn 级，用户该去装）
     * 混在一起记会让"天天一条假 warn"，真告警就没人看了。
     *
     * **绝不因为这里失败而让会话起不来**：读屏是可选能力，
     * 它出问题最多是"没有读屏"，不该是"没有桌面"。 */
    if (comp == COMP_READ_ALOUD) {
        bool want = read_aloud_setting();
        bool present = want ? read_aloud_orca_present() : false;
        ming_read_aloud_action act = ming_read_aloud_decide(want, present);
        const char *lvl = ming_read_aloud_is_warn(act) ? "warn" : "spawn-skip";

        if (!ming_read_aloud_should_spawn(act)) {
            char detail[192];
            log_event(lvl, s->name, ming_read_aloud_event(act), 0, 0);
            snprintf(detail, sizeof(detail),
                     "care.read_aloud=%s orca=%s -> not spawned",
                     want ? "true" : "false", present ? "present" : "absent");
            log_event(lvl, s->name, detail, 0, 0);
            return 0;
        }
        log_event("read-aloud", s->name, ming_read_aloud_event(act), 0, 0);
        /* 落到下面的通用 spawn 路径 —— 享受现有的崩溃重启/退避/监督循环，
         * 不在本模块里另造一套。 */
    }

    /* startup_apps 不是独立进程，但**有真实现**：XDG Autostart 规范。
     * 换栈前 ~/.config/autostart/ 下的 .desktop 由 xfce4-session 消费（输入法、
     * 音频会话、启动代理都在里面）；xfce 退役后必须由会话自己承担，
     * 否则换栈那一刻输入法不自启。 */
    if (comp == COMP_STARTUP_APPS) {
        log_event("spawn-internal", s->name, "xdg-autostart", 0, 0);
        return run_startup_apps();
    }

    /* B20：会话恢复（契约 §3 第 13 步「按 session.json 渐进恢复窗口，不抢
     * 焦点」）。以前这里是 NOT IMPLEMENTED 的 no-op —— 恢复从未实现。
     * 现在读出来的状态 + 纯逻辑算出的恢复计划在 run_session_restore() 里
     * 逐条落地（工作区 / 应用重启 / crash 提示 / 失败计数）。 */
    if (comp == COMP_RESTORE) {
        log_event("spawn-internal", s->name, "session-restore", 0, 0);
        return run_session_restore();
    }

    /* 其余内部步骤仍未实现：必须明确 warn，不能让日志把"没实现"伪装成
     * "已处理"（这是 B20 留下的教训：no-op 打 success 日志比不实现更糟）。 */
    if (strcmp(s->binary, "(internal)") == 0) {
        log_event("warn", s->name,
                  "NOT IMPLEMENTED: internal step is a no-op", 0, 0);
        return 0;
    }

    /* B23：wm 的启动参数（契约 §3 第 5 步「启动 ming-wm（--replace 若已有）」）。
     * 会话启动时桌面**可能**已经有一个 WM（上个会话崩溃后留下的孤儿）——
     * 不带 --replace 的话新 WM 会以 EXIT_ALREADY_WM 退出 → D1 → minimal 也
     * 起不来 → 有窗口、无装饰、无合成的裸 X。 */
    const char *const *extra = NULL;
    bool wm_used_replace = false;
    if (comp == COMP_WM) {
        char wdiag[128] = "";
        bool occupied = ming_live_probe_wm_occupied(wdiag, sizeof(wdiag));
        int didx = degrade_index(COMP_WM);
        bool minimal = (didx >= 0 &&
                        g_degrade[didx].level == DEGRADE_LEVEL_MINIMAL);
        ming_wm_args wa = ming_wm_start_args(occupied, minimal);
        extra = ming_wm_args_argv(wa);
        wm_used_replace = (wa == MING_WM_ARGS_REPLACE ||
                           wa == MING_WM_ARGS_MINIMAL_REPLACE);
        char wdetail[192];
        snprintf(wdetail, sizeof(wdetail), "args=%s (%s)",
                 ming_wm_args_name(wa), wdiag);
        log_event("spawn-args", s->name, wdetail, 0, 0);
    }

    if (ming_spawn(s, NULL, extra, c) < 0) {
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
            char detail[512];
            snprintf(detail, sizeof(detail), "process exited during probe: %s",
                     diag[0] ? diag : "no diag");
            log_event("died-during-probe", s->name, detail,
                      c->has_exit ? c->last_exit : -1, c->sup.restart_count);

            /* B23 的第二半：新会话撞上**孤儿 WM** 时应当"接管"而不是失败。
             * ming-wm 以 MING_WM_EXIT_ALREADY_WM(5) 退出说明服务器侧的
             * WM_S0 / SubstructureRedirect 已被占用 —— 此时用 --replace 走
             * ICCCM 2.8 握手（takeover.c）把旧 WM 请下去，保留 X 连接与
             * 客户端窗口。不接管的话只能进 D1，而 D1 的 minimal 同样抢不到
             * 那些独占资源 → 用户看到裸 X。只重试一次（防无限循环）。 */
            if (comp == COMP_WM) {
                ming_wm_exit_action wa = ming_wm_exit_action_for(
                    c->has_exit ? c->last_exit : 0, wm_used_replace);
                if (wa == MING_WM_EXIT_ACTION_RETRY_REPLACE) {
                    log_event("wm-takeover", s->name,
                              "EXIT_ALREADY_WM → retrying with --replace (B23)",
                              c->last_exit, c->sup.restart_count);
                    int didx = degrade_index(COMP_WM);
                    bool minimal = (didx >= 0 &&
                                    g_degrade[didx].level == DEGRADE_LEVEL_MINIMAL);
                    extra = ming_wm_args_argv(ming_wm_start_args(true, minimal));
                    wm_used_replace = true;
                    if (ming_spawn(s, NULL, extra, c) == 0) {
                        peers_add_pid(c->pid, s->name);
                        g_total_restarts++;
                        continue;   /* 重新做就绪探测（新一轮） */
                    }
                    log_event("wm-takeover-failed", s->name, strerror(errno),
                              -1, c->sup.restart_count);
                } else if (wa == MING_WM_EXIT_ACTION_DEGRADE_D1) {
                    /* 接管也失败：如实进 D1（--minimal），绝不无限重试。 */
                    log_event("wm-takeover-failed", s->name,
                              "already tried --replace; degrading to D1", -1,
                              c->sup.restart_count);
                    mark_degraded(COMP_WM, DEGRADE_WM_BUILTIN);
                    return 0;
                }
            }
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
            /* 重试必须**保留** extra（wm 的 --replace/--minimal）：丢掉它
             * 会让重试退化成裸 binary，D1/D2 的参数就白传了。 */
            if (ming_spawn(s, NULL, extra, c) < 0) {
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
    /* B22：锁屏进程真的没了（用户解锁 / 锁屏崩溃）→ 复位信号层的幂等
     * 标记，否则下一次合盖会被当成"重复信号"吞掉，等于**只锁一次**。
     * 这是幂等标记唯一的复位入口（不是唤醒）：唤醒后屏幕仍然锁着
     * （契约 §7.3 步骤 7），在那里清标记会让开盖后立刻再锁一次。 */
    ming_power_notify_unlocked(&g_power.state);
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

/* 契约 §4.1 D2 / D4：重启一个组件时该带什么参数。
 *
 * D2：「ming-wm 运行中崩溃 → 立即 ming-wm --replace（**保留 X 连接**）」
 *     —— 不带 --replace 的话，新进程会看到 SubstructureRedirect 已被占
 *     （其实是**自己**崩溃前占的，X server 还没清理完），于是以
 *     MING_WM_EXIT_ALREADY_WM 退出 → 无限重启 → 用户桌面永久没有 WM。
 *     这是 D2 的核心，不是可选优化。
 * D4：「shell 运行中崩溃 → 立即重启（≤1s）」—— shell 不需要额外参数。
 * D1：降级态下的 wm 重启用 --minimal（见 degraded_respawn_args）。 */
static const char *const *respawn_args_for(ming_component comp)
{
    static const char *const wm_replace[] = { "--replace", NULL };
    static const char *const wm_minimal[] = { "--minimal", NULL };
    static const char *const none[] = { NULL };

    if (comp == COMP_WM) {
        int idx = degrade_index(COMP_WM);
        /* 已进 D1（minimal）→ 重启用 --minimal；否则走 D2 的 --replace。 */
        if (idx >= 0 && g_degrade[idx].level == DEGRADE_LEVEL_MINIMAL)
            return wm_minimal;
        return wm_replace;
    }
    return none;
}

/* 契约 §4.2 规则 4：「ming-session **每 60s** 尝试一次自动恢复」。
 *
 * 修复的缺陷：旧实现（session-launch.c:154）是
 *   `return st->degraded ? SUPERVISE_GIVE_UP : SUPERVISE_RESTART;`
 * —— 组件一旦降级就**永久放弃**，只等人工 RestartComponent。于是 wm 崩过
 * 3 次之后桌面永久没有装饰，除非用户自己发现并手动重启组件。
 *
 * 现在的语义：降级 ≠ 放弃。降级态里记一个 degraded_until（= now + 60s），
 * 主循环每轮检查，到期就**重试一次**拉起：
 *   · 成功（就绪探测通过）→ 清除降级态 + 删/改写 degraded.json
 *   · 失败 → 计数 +1，retry_at 推后 60s（契约写的是"每 60s 一次"，
 *            不是指数退避）；连续失败 MING_DEGRADE_RETRY_MAX_FAILURES 次
 *            后停止自动重试，但**保留降级态**（degraded.json 继续如实记录），
 *            且 RestartComponent 仍可强制再来（见 do_restart_component）。 */
static void degrade_auto_recover(ming_component comp, int64_t now)
{
    const ming_component_spec *spec = ming_component_table(NULL);
    ming_child *c = &g_children[comp];
    int idx = degrade_index(comp);
    char detail[192];

    if (idx < 0)
        return;                                   /* 无降级态的组件 */
    if (!ming_degrade_is_degraded(&g_degrade[idx]))
        return;
    if (!ming_degrade_should_auto_retry(&g_degrade[idx]))
        return;                                   /* 自动重试用尽 */
    if (!ming_degrade_retry_due(&g_degrade[idx], now))
        return;                                   /* 还没到 60s */

    snprintf(detail, sizeof(detail), "auto-recover attempt %u (D%s)",
             g_degrade[idx].retry_failures + 1u,
             g_degrade[idx].level == DEGRADE_LEVEL_MINIMAL ? "1" : "3");
    log_event("degrade-retry", spec[comp].name, detail, 0, c->sup.restart_count);

    /* 先把旧进程收干净（可能还活着但从未就绪 —— D1/D3 的典型形态）。 */
    if (c->running) {
        ming_stop_child(c, MING_SESSION_STOP_GRACE_MS);
        peers_remove_pid(c->pid, spec[comp].name);
    }
    (void)ming_reap(c);
    c->ready = false;

    /* 关键：**不清降级态**再拉起。若拉起失败，降级态必须继续如实存在
     * （规则 3），否则 UI 会先看到"恢复了"再看到"又降级了"—— 两次提示。 */
    if (ming_spawn(&spec[comp], NULL, respawn_args_for(comp), c) < 0) {
        log_event("degrade-retry-failed", spec[comp].name, "spawn failed",
                  -1, c->sup.restart_count);
        ming_degrade_note_retry(&g_degrade[idx], now, false);
        degrade_persist("retry-failed");
        return;
    }
    peers_add_pid(c->pid, spec[comp].name);
    g_total_restarts++;
    c->sup.restart_count++;

    {
        unsigned wait_ms = ming_probe_wait_ms(comp, spec[comp].ready_ms);
        char diag[256] = "";
        bool ok = ming_probe_ready_ex(comp, c, wait_ms, diag, sizeof(diag));
        if (ok) {
            c->ready = true;
            ming_degrade_note_retry(&g_degrade[idx], now, true);
            (void)clear_degraded(comp, "auto-recovered after degraded period");
            log_event("degrade-recovered", spec[comp].name,
                      diag[0] ? diag : "ready after auto-recover",
                      0, c->sup.restart_count);
        } else {
            c->ready = false;
            ming_degrade_note_retry(&g_degrade[idx], now, false);
            log_event("degrade-retry-failed", spec[comp].name,
                      diag[0] ? diag : "still not ready", -1, c->sup.restart_count);
            degrade_persist("retry-failed");
        }
    }
}

static void supervise_once(void)
{
    const ming_component_spec *spec = ming_component_table(NULL);
    int64_t now = now_ms_monotonic();

    /* 每轮先把所有已退出子进程收干净（含锁屏与孤儿），再判存活。 */
    reap_all_orphans();

    for (int i = 0; i < COMP_COUNT; i++) {
        ming_child *c = &g_children[i];
        int didx = degrade_index((ming_component)i);

        if (strcmp(spec[i].binary, "(internal)") == 0)
            continue;

        /* 契约 §4.2 规则 4：**先**处理降级态到期的自动恢复，再处理存活判定。
         * 顺序有讲究：降级态的组件可能"活着但从未就绪"（c->pid > 0、
         * running 为真），只看存活判定会一路 SUPERVISE_OK 永不重试。
         * 这正是修复前"降级后永不恢复"的形态之一。 */
        if (didx >= 0 && ming_degrade_is_degraded(&g_degrade[didx])) {
            degrade_auto_recover((ming_component)i, now);
            /* 自动恢复可能刚拉起一个新进程 → 本轮不再重复处理。 */
            if (g_shutdown_requested)
                return;
            continue;
        }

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
            /* 契约 §4.1 D2：连续 3 次崩溃 → 进 D1（内置最小 WM）。
             * 注意 **不** 置 given_up：旧实现置了 given_up，于是 wm 再也
             * 不会被拉起，而 D1 要求"用内置最小 WM 模式"—— 那是一个**要跑
             * 起来的进程**（--minimal），不是"什么都不跑"。§4.2 规则 1
             * 「桌面永远可用」要求任何时刻都有一个 WM 在管窗口。 */
            mark_degraded(COMP_WM, DEGRADE_WM_BUILTIN_AFTER3);
            /* 立即用 --minimal 拉起（不等 60s）：用户此刻没有 WM，
             * 每一秒都是"桌面不可用"。D1 的降级态只影响**下一次**重启的
             * 参数，不阻止这次兜底启动。 */
            if (c->running) {
                ming_stop_child(c, MING_SESSION_STOP_GRACE_MS);
                peers_remove_pid(c->pid, spec[i].name);
            }
            (void)ming_reap(c);
            if (ming_spawn(&spec[i], NULL, respawn_args_for((ming_component)i),
                           c) == 0) {
                peers_add_pid(c->pid, spec[i].name);
                g_total_restarts++;
                c->sup.restart_count++;
                log_event("respawn", spec[i].name,
                          "D1 fallback: started with --minimal", 0,
                          c->sup.restart_count);
                recheck_ready_after_respawn((ming_component)i);
            } else {
                log_event("respawn-failed", spec[i].name,
                          "D1 --minimal spawn failed", -1, c->sup.restart_count);
            }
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
        /* 契约 §4.1 D2：wm 崩溃重启走 --replace（保留 X 连接与已有窗口）。 */
        if (ming_spawn(&spec[i], NULL, respawn_args_for((ming_component)i),
                       c) == 0) {
            peers_add_pid(c->pid, spec[i].name);  /* 崩溃重启：新 pid 入集合 */
        }
        g_total_restarts++;
        c->sup.last_restart_ms = now_ms_monotonic();
        log_event("respawn", spec[i].name, "after crash", 0, c->sup.restart_count);
        /* 重启后必须重新验证就绪：否则 components_up 又会变成假象。 */
        recheck_ready_after_respawn((ming_component)i);

        /* 契约 §4.1 D2：**连续 3 次崩溃 → 进 D1**。窗口期判定在纯逻辑层
         * （session-degrade.c）：相邻两次崩溃间隔 > 60s 就不算"连续"。
         * 这条窗口期不是可选的严谨性 —— 没有它，一台跑一天的机器上 wm 在
         * 09:00/14:00/20:00 各崩一次（每次都被成功 --replace 恢复、用户毫无
         * 感知）就会被误判"连续 3 次"并把桌面永久降级到 minimal。 */
        if (didx >= 0 && dead) {
            unsigned n = ming_degrade_note_crash(&g_degrade[didx], now,
                                                 (ming_degrade_component)didx);
            if (ming_degrade_crash_limit_reached(&g_degrade[didx])) {
                log_event("degrade", spec[i].name,
                          "3 consecutive crashes within window -> D1", exit_code,
                          c->sup.restart_count);
                mark_degraded((ming_component)i,
                              (ming_component)i == COMP_WM
                                  ? DEGRADE_WM_BUILTIN_AFTER3
                                  : DEGRADE_SHELL_NOBAR);
            } else {
                char d[96];
                snprintf(d, sizeof(d), "consecutive crash %u/%u", n,
                         MING_DEGRADE_CRASH_LIMIT);
                log_event("crash-streak", spec[i].name, d, exit_code,
                          c->sup.restart_count);
            }
        }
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
/* B22：do_lock() 现在返回成败 —— 合盖路径必须能判断"锁屏到底起没起来"，
 * 起不来就不能静默（要走 D13 兜底并记 event=lid-lock-failed）。
 * 其它调用点（休眠/挂起/空闲/IPC）忽略返回值，行为与以前完全一致。 */
static bool do_lock(void);                        /* 定义在下一节 */
static int lock_fallback_loginctl(void);          /* D13 兜底，定义在 do_lock 之后 */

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
    /* 契约 2.2 的副作用原文：「注销前必须把会话状态写入
     * ~/.local/state/ming/session.json，供下次登录恢复」；
     * 配置文档 §4.3 把它定为「步骤 5」—— 在关应用**之前**。
     * 顺序不可交换：之后进程就没了，写到后面等于永远不写（B20 的原形）。
     * 变异测试 m2 专门把这一行挪到 stop_all_children 之后，用例必须变红。 */
    restore_save(ming_restore_reason_for(MING_RESTORE_TRIGGER_LOGOUT), "logout");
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

static bool do_lock(void)
{
    /* 契约 2.1：拉起 ming-lock 全屏锁屏层（override-redirect）。
     * M2：锁屏是独立可执行 ming-lock（见 desktop/lock/），由会话直接 spawn；
     * 幂等（I-0）：已锁定时无操作。
     * 解锁：契约未定义 Unlock 方法（已知缺口）→ 靠锁屏进程自身退出（用户
     * 验证通过后 ming-lock 自行 exit），会话在收尸时复位 g_locked，见
     * sync_locked_state()。
     *
     * 返回值（B22）：true = 锁屏进程确实在跑（或本来就锁着）；
     *               false = 没起来。合盖路径据此决定是否走 D13 兜底。 */
    if (g_locked) {
        log_event("lock", "session", "already locked (I-0 no-op)", 0, 0);
        return true;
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
            return true;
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
    if (ming_spawn(&lock_spec, NULL, NULL, c) < 0) {
        /* spawn 失败：没有进程就绝不能留 locked=true，否则会话永久锁死。
         * 这里**只**如实记失败并返回 false；真正的 D13 兜底
         * （loginctl lock-session）由 lock_with_d13_fallback() 执行 ——
         * 兜底只在一处发生，避免"do_lock 里做一次、调用方又做一次"
         * 导致两条锁屏请求同时打到 logind。 */
        sync_locked_state("spawn failed, locked state cleared");
        log_event("lock-failed", "lock", "ming-lock spawn failed", -1, 0);
        return false;
    }
    g_locked = true;
    /* 锁屏进程也是会话拉起的组件：同样进 allowed-peers（否则 ming-lock
     * 自己调 Session1（例如"锁屏里点关机"）会被拒）。 */
    peers_add_pid(c->pid, "lock");
    log_event("lock", "lock", "ming-lock spawned", 0, 0);
    return true;
}

/* D13 兜底：让 **logind** 去锁屏。两条独立的路，按可靠性递减：
 *
 *   1. sd-bus 直连 → Session.Lock()（session-logind.c）。
 *      最可靠，但要求 libsystemd + system bus 都在。
 *   2. fork `loginctl lock-session`。loginctl 自己走 system bus，
 *      所以这条路在"没有 libsystemd 头但有 loginctl"的镜像里仍可用；
 *      最小镜像里 loginctl 可能没装 → 127。
 *
 * 两条都失败 → 返回 -1，调用方如实记 event=lid-lock-failed（不静默）。
 * 注意：loginctl 成功也只意味着"logind 收到了锁屏要求"，而 logind 的
 * 做法还是往会话总线发 Lock 信号 —— 如果连这条路都不通，就只能靠
 * ming-lock 自己的 X grab 兜着（契约 §2.1 的已知缺口）。 */
static int lock_fallback_loginctl(void)
{
    if (ming_logind_lock_session(g_power.logind) == 0) {
        log_event("lock-fallback", "lock", "D13 Session.Lock() via sd-bus", 0, 0);
        return 0;
    }
    pid_t p = fork();
    if (p < 0) {
        log_event("lock-fallback", "lock", strerror(errno), -1, 0);
        return -1;
    }
    if (p == 0) {
        execlp("loginctl", "loginctl", "lock-session", (char *)NULL);
        _exit(127); /* loginctl 不在 PATH（最小镜像常见） */
    }
    int st = 0;
    if (waitpid(p, &st, 0) < 0) {
        log_event("lock-fallback", "lock", strerror(errno), -1, 0);
        return -1;
    }
    int rc = -1;
    if (WIFEXITED(st))
        rc = WEXITSTATUS(st);
    else if (WIFSIGNALED(st))
        rc = -WTERMSIG(st);
    if (WIFEXITED(st) && rc == 0) {
        log_event("lock-fallback", "lock", "D13 loginctl lock-session", 0, 0);
        return 0;
    }
    char detail[128];
    snprintf(detail, sizeof(detail), "loginctl lock-session exit=%d", rc);
    log_event("lock-fallback", "lock", detail, rc, 0);
    return -1;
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
    /* 契约 §4.3：Shutdown 的步骤 5 = 写 session.json(saved_reason=shutdown)，
     * 必须在停组件与下电**之前**（之后进程就没了）。 */
    restore_save(ming_restore_reason_for(MING_RESTORE_TRIGGER_SHUTDOWN), "shutdown");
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
    /* 契约 §4.3：Reboot 的步骤 5 = 写 session.json(saved_reason=reboot)，
     * 必须在停组件与重启**之前**。 */
    restore_save(ming_restore_reason_for(MING_RESTORE_TRIGGER_REBOOT), "reboot");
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
    /* 契约 §4.3：`PrepareForSleep(true)` 之前写 session.json
     * (saved_reason=suspend)。必须早于锁屏与 logind 调用 ——
     * 机器一睡下去，会话就没有执行机会了。 */
    restore_save(ming_restore_reason_for(MING_RESTORE_TRIGGER_SUSPEND), "suspend");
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

/* ------------------------------------------------------------------ */
/* B22：合盖 / 电源键 / 睡眠的运行时接线                                 */
/* ------------------------------------------------------------------ */
/*
 * 结构（与空闲一节同样的三分法）：
 *   策略   session-power-events.c  纯函数：信号 + 状态 → 动作（可离线单测）
 *   总线   session-logind.c        sd-bus：连 system bus、订阅、搬信号
 *   本节                           接线：初始化时机、信号队列、执行动作、
 *                                  失败兜底、设置热重载
 *
 * 缺陷 B22 的完整因果链（修复前后对照）：
 *   修复前：modules/01_base.sh 写 HandleLidSwitch=lock
 *        → logind 合盖时往会话的 system bus 对象发 `Lock` 信号
 *        → ming-session 没有总线监听（grep dbus main.c = 7，全是注释/日志）
 *        → 信号无人接收 → 合盖关屏、会话不锁、开盖即见桌面
 *   修复后：本节订阅 `Lock` → 队列 → 纯逻辑判 LOCK → do_lock()
 *        → 失败则 event=lid-lock-failed + loginctl lock-session
 *
 * 为什么信号只入队、不在 sd-bus 回调里直接执行：
 *   sd-bus 的回调是在 sd_bus_process() 的栈上跑的，此时总线处于"正在读
 *   消息"的中间态。do_lock() 会 fork/exec（ming-lock），在那种状态下做
 *   重活既不必要也不好排查；更要紧的是**用户可见的时序**：先把这一批
 *   信号全部收完，再按顺序执行动作，避免"回调里 spawn 的进程还没起来，
 *   下一条信号又进来"造成的重入。所以回调只做一件事：塞队列。
 */

/* settings.json 的读取上限（与空闲一节同一个理由：配置再大也不该吃内存）。 */
#define MING_POWER_SETTINGS_MAX_BYTES (256 * 1024)

/* 带 D13 兜底的锁屏。B22 的合盖路径**必须**走这个，而不是直接 do_lock()：
 * do_lock() 只负责"尽力拉起 ming-lock"，起不来时必须有人接着做 loginctl。 */
static bool lock_with_d13_fallback(const char *signal_name);

/* 电源键计划日志（定义在本节末尾）。 */
static void power_key_plan_log(void);

/* 读 /run/ming-power/power-key-request。返回 true = 消费到一个新事件。
 * 定义在 power_key_plan_log() 之后；声明放这里是因为 power_events_tick()
 * 在文件更靠前的位置就要调用它。 */
static bool power_key_request_consume(char *out, size_t out_len);

/* 电源键请求文件（de-ming-2650）：路径 + 事件 mtime 的消费记录。
 * "该不该消费"的纯判据在 session-power-events.c
 * （ming_power_key_should_consume，可离线单测），这里只做文件 IO。
 * ming_power_key_seen 类型来自 session-power-events.h。 */
#define MING_POWER_KEY_REQ_PATH "/run/ming-power/power-key-request"
#define MING_POWER_KEY_REQ_MAX  64   /* 读上限；超长视为坏文件，不消费 */
static ming_power_key_seen g_power_key_seen;
/* 上次 stat 到的 mtime（**含被拒的**）：只用于日志去重 —— 不可信目录里的
 * 文件每 100ms 会被 stat 到一次，不按 mtime 去重的话日志每秒 10 行。 */
static struct timespec g_power_key_observed_mtime;
static bool g_power_key_observed_have;

/* idle_read_file 定义在下面的空闲一节；这里先声明，避免为读一个文件
 * 复制一份实现（settings.json 的读取规则必须只有一处）。 */
static char *idle_read_file(const char *path, size_t max_bytes);

/* 读 settings.json 里与电源相关的两个键（缺文件/缺键/非法值 → 契约默认）。
 * 与 idle_load_settings() 同样在**每次热重载**时调用（用户改设置不必重启会话）。 */
static void power_load_settings(void)
{
    bool lock_on_suspend = true;              /* 契约 §2.5 默认 true */
    char key[16] = "";
    bool have_key = false;

    const char *home = getenv("HOME");
    if (home != NULL && home[0] != '\0') {
        char path[512];
        snprintf(path, sizeof(path), "%s/.config/ming/settings.json", home);
        char *text = idle_read_file(path, MING_POWER_SETTINGS_MAX_BYTES);
        if (text != NULL) {
            ming_session_settings_load_json(text, &g_session_settings);
            bool b = true;
            if (ming_idle_json_bool(text, "session.lock_on_suspend", &b))
                lock_on_suspend = b;
            have_key = ming_power_json_str(text, "power.power_key", key,
                                           sizeof(key));
            free(text);
        } else {
            ming_session_settings_default(&g_session_settings);
        }
    } else {
        ming_session_settings_default(&g_session_settings);
    }
    g_power.lock_on_suspend = lock_on_suspend;

    /* 归一化：未知值 → "ask"（契约默认），绝不退化成 shutdown。 */
    snprintf(g_power.key_setting, sizeof(g_power.key_setting), "%s",
             have_key ? key : "");
    ming_power_key_action raw = ming_power_key_decide(have_key ? key : NULL);
    /* shell 是否可用 = "ask" 档能否弹确认框。M2 还没有 os.ming.Shell1
     * （M3 才实现），所以这里一律按"不可用"处理：ask → NONE。
     * 这不是偷懒 —— 见 session-power-events.h 里 ming_power_key_degrade()
     * 的说明：宁可电源键不响应，也不误关机。 */
    g_power.key_action = ming_power_key_degrade(raw, /* shell_available */ false);

    char detail[384];
    snprintf(detail, sizeof(detail),
             "power_key=%s raw=%s effective=%s lock_on_suspend=%s "
             "lock_on_screen_off=%s lock_on_resume=%s confirm_logout=%s "
             "confirm_shutdown=%s screen_lock_on_close=%s input_keymap=%s "
             "repeat_delay=%u repeat_rate=%u tap_to_click=%s slow_keys=%s",
             have_key ? key : "(default)",
             ming_power_key_action_name(raw),
             ming_power_key_action_name(g_power.key_action),
             g_power.lock_on_suspend ? "true" : "false",
             g_session_settings.lock_on_screen_off ? "true" : "false",
             g_session_settings.lock_on_resume ? "true" : "false",
             g_session_settings.confirm_logout ? "true" : "false",
             g_session_settings.confirm_shutdown ? "true" : "false",
             g_session_settings.screen_lock_on_close ? "true" : "false",
             g_session_settings.keymap, g_session_settings.repeat_delay,
             g_session_settings.repeat_rate,
             g_session_settings.tap_to_click ? "true" : "false",
             g_session_settings.slow_keys ? "true" : "false");
    log_event("power-settings", "session", detail, 0, 0);
}

/* 契约 §1.2 `input.im_module`（默认 "fcitx5"）：把输入法环境变量写进本进程，
 * 由所有子组件 exec 后继承。
 *
 * **为什么必须在拉起第一个组件之前调**：GTK/Qt 在进程启动时读
 * GTK_IM_MODULE / QT_IM_MODULE 决定加载哪个 IM 模块，之后不再是环境变量能
 * 改变的事。晚一步设，组件就已经按"没有输入法"初始化完了。
 *
 * **为什么这是 P0**：26.4.x 靠 `assets/ming-input-repair.py` 写 ~/.xinputrc、
 * 再由 Debian 的 im-config 把它 export 进 Xfce 会话。换栈后这两环都没有了，
 * ming-session 只设了 XDG_CURRENT_DESKTOP / DESKTOP_SESSION —— 于是
 * session-launch.c 照样把 fcitx5 拉起来，但没有任何 GTK/Qt 应用连得上它，
 * 中文用户一个字都打不出来。
 *
 * 失败不致命：读不到 settings → 用契约默认 fcitx5；setenv 失败 → 记账后继续。
 * 输入法不是会话能否起来的条件，记一条 warn 让排障有据即可。 */
static void ime_apply_at_startup(void)
{
    const char *raw = NULL;
    char value[64];
    bool have_key = false;
    int unrecognized = 0;
    int unset_count = 0;
    int failed = 0;
    int applied;
    const char *home = getenv("HOME");

    if (home != NULL && home[0] != '\0') {
        char path[512];
        snprintf(path, sizeof(path), "%s/.config/ming/settings.json", home);
        char *text = idle_read_file(path, MING_POWER_SETTINGS_MAX_BYTES);
        if (text != NULL) {
            have_key = ming_power_json_str(text, "input.im_module", value,
                                           sizeof(value));
            free(text);
        }
    }
    raw = have_key ? value : NULL;

    applied = ming_ime_apply(raw, &unset_count, &failed);
    const char *norm = ming_ime_module(raw, &unrecognized);

    char detail[224];
    snprintf(detail, sizeof(detail),
             "im_module=%s raw=%s applied=%d unset=%d failed=%d%s",
             norm, have_key ? value : "(default)", applied, unset_count, failed,
             unrecognized ? " (unrecognized -> fcitx5)" : "");
    log_event(unrecognized || failed > 0 ? "warn" : "ime-settings",
              "session", detail, failed > 0 ? -1 : 0, 0);
}

/* 执行一次"要求锁屏"：do_lock() → 失败则 D13 loginctl。
 * 返回 true = 某一条路成功了。 */
static bool lock_with_d13_fallback(const char *signal_name)
{
    if (do_lock())
        return true;

    /* 走到这里说明 ming-lock 没起来。**不能静默**：用户以为合盖会锁屏，
     * 实际上屏幕亮着回到桌面 —— 这正是 B22 被对抗性复盘抓到的形态。
     * 记 event=lid-lock-failed（名字沿用 PM 指定的那个），然后走 D13。 */
    ming_power_fallback fb = ming_power_lock_failed(&g_power.state);
    char detail[160];
    snprintf(detail, sizeof(detail),
             "signal=%s ming-lock did not start; D13 fallback=%s",
             signal_name ? signal_name : "-", ming_power_fallback_name(fb));
    log_event("lid-lock-failed", "session", detail, -1, 0);

    if (fb == MING_POWER_FALLBACK_LOGINCTL && lock_fallback_loginctl() != 0) {
        /* 两条路都断了：如实记第二条（不假装成功）。此时唯一的防线是
         * ming-lock 自己（如果它其实起来了）与下一次信号的幂等标记已清，
         * 下一次合盖会再试一次。 */
        log_event("lid-lock-failed", "session",
                  "loginctl lock-session also failed; screen may stay unlocked",
                  -1, 0);
        return false;
    }
    return true;
}

/* 一个信号 → 决策 → 动作。纯逻辑在 session-power-events.c，这里只执行。 */
static void power_handle_signal(ming_power_signal sig)
{
    const char *sig_name = ming_power_signal_name(sig);
    ming_power_decision d = ming_power_decide(&g_power.state, sig,
                                              g_power.lock_on_suspend);
    g_power.events++;

    if (d.action == MING_POWER_ACTION_NONE) {
        /* 忽略也要留痕（幂等吞掉的信号、未知信号、总线不可用都在这里）。
         * 排查"合盖没锁"时，这一行是判断"信号到没到"的唯一依据。 */
        char detail[192];
        snprintf(detail, sizeof(detail), "signal=%s action=none reason=%s",
                 sig_name, d.reason ? d.reason : "-");
        log_event("power-signal", "session", detail, 0, 0);
        return;
    }

    char detail[160];
    snprintf(detail, sizeof(detail), "signal=%s action=%s reason=%s",
             sig_name, ming_power_action_name(d.action), d.reason ? d.reason : "-");
    log_event("power-signal", "session", detail, 0, 0);

    if (d.action == MING_POWER_ACTION_LOCK)
        (void)lock_with_d13_fallback(sig_name);
}

/* sd-bus 回调：**只入队**（理由见本节开头的说明）。 */
static void on_logind_signal(ming_power_signal sig, void *userdata)
{
    (void)userdata;
    if (g_power.queue_len >= MING_POWER_QUEUE_CAP) {
        /* 队列满：丢弃并计数。丢的是"又来一次锁屏要求"这种重复信号
         * （幂等本来也会吞掉），但仍然要记，不能静默。 */
        g_power.queue_dropped++;
        return;
    }
    g_power.queue[g_power.queue_len++] = sig;
}

/* 把队列里的信号按到达顺序执行掉（在主循环里，不在总线回调里）。 */
static void power_dispatch_queue(void)
{
    if (g_power.queue_len == 0 && g_power.queue_dropped == 0)
        return;
    if (g_power.queue_dropped > 0) {
        char detail[96];
        snprintf(detail, sizeof(detail), "signal queue overflow, dropped=%u",
                 g_power.queue_dropped);
        log_event("power-queue", "session", detail, -1, 0);
        g_power.queue_dropped = 0;
    }
    unsigned n = g_power.queue_len;
    g_power.queue_len = 0;
    for (unsigned i = 0; i < n; i++)
        power_handle_signal(g_power.queue[i]);
}

/* 连接 system bus + 订阅信号。失败**不是**致命错误：
 * 记一条日志、把 state 置为停用，会话其它部分照常跑
 * （IPC 的 Session1.Lock() 仍然可以手动锁屏）。 */
static void power_events_init(void)
{
    if (g_power.init_tried)
        return;
    g_power.init_tried = true;

    ming_power_state_init(&g_power.state);
    g_power.queue_len = 0;
    g_power.queue_dropped = 0;
    g_power.events = 0;
    power_load_settings();
    /* 电源键计划**无条件**先记一条：即使总线连不上，真机上也应该能
     * `grep power-key-plan` 看到配置到底读对没有。 */
    power_key_plan_log();

    char diag[256] = "";
    g_power.logind = ming_logind_start(on_logind_signal, NULL, diag,
                                       sizeof(diag));
    if (g_power.logind == NULL || !ming_logind_available(g_power.logind)) {
        ming_power_set_enabled(&g_power.state, false);
        /* 如实说明：不是"合盖锁屏正常"，而是"不可用，已停用"。
         * 容器/CI 里没有 system bus 是常态，这条日志是唯一提示。 */
        log_event("lid-lock-unavailable", "session",
                  diag[0] ? diag : "no system bus / no logind", -1, 0);
        return;
    }
    ming_power_set_enabled(&g_power.state, true);
    char detail[256];
    snprintf(detail, sizeof(detail),
             "subscribed Session.Lock @ %s + Manager.PrepareForSleep/Shutdown",
             ming_logind_session_path(g_power.logind));
    log_event("lid-lock-ready", "session", detail, 0, 0);

    /* 电源键：logind 对 HandlePowerKey 的处理**不发任何信号**
     * （Inhibit("handle-power-key") 拿到的是"别人在处理"的锁，不是按键
     * 事件源），所以会话侧拿不到电源键按下这个事实。契约 §7.2 要求的是
     * logind 侧改成 HandlePowerKey=ignore + 由会话监听 ACPI —— 那是
     * modules/ 的改动，不在本次 B22 的范围内（本次只改 desktop/session/）。
     * 这里把**计划**算出来并记日志（见 power_key_plan_log()）：一旦
     * logind 侧配置到位，只需把事件源接到一个"读 g_power.key_action 并
     * 调 do_suspend()/do_shutdown()"的执行函数上，策略不用重写。 */
    log_event("power-key-unavailable", "session",
              "no power-key event source: logind emits no signal for it; "
              "requires HandlePowerKey=ignore + ACPI listener (modules/ change, "
              "out of B22 scope). plan logged, no action taken", -1, 0);
}

/* 每个 IPC tick（100ms）调一次：非阻塞地把总线消息搬进队列，再执行。
 * 位置与 idle_tick() 相同 —— 都在主循环里，不在信号处理器里。 */
static void power_events_tick(void)
{
    if (!g_power.init_tried)
        power_events_init();
    if (!ming_power_available(&g_power.state))
        return;

    int n = ming_logind_tick(g_power.logind);
    if (n < 0) {
        /* 总线断了（dbus-daemon 重启 / systemd 退出）：停用本功能，
         * 会话继续跑。不重连：一个 tick 100ms，重连风暴比不锁更糟。 */
        ming_power_set_enabled(&g_power.state, false);
        log_event("lid-lock-disabled", "session",
                  "system bus went away; lid-lock disabled for this session",
                  -1, 0);
        return;
    }
    power_dispatch_queue();

    /* 电源键事件文件（de-ming-2650）：logind 对 HandlePowerKey 不发信号，
     * 事件由 modules/ 的 ACPI 监听器落到 /run/ming-power。这里只做消费与
     * 动作分发，**决策**仍然全在 session-power-events.c（g_power.key_action
     * 已在 power_load_settings() 里归一化 + 降级）。 */
    char req[64];
    if (power_key_request_consume(req, sizeof(req))) {
        ming_power_key_action act =
            ming_power_key_decide(g_power.key_setting[0] ? g_power.key_setting
                                                          : NULL);
        /* shell 可用性：与 power_load_settings() 同一判据 —— M2 还没有
         * os.ming.Shell1 通道（见 main.c 恢复一节的注释），确认框弹不出来，
         * 这里按"不可用"处理。硬约束：ASK 绝不能退化成 shutdown；
         * degrade(ASK, false) = NONE，即不动作 + 留痕，与既有计划一致。 */
        act = ming_power_key_degrade(act, /* shell_available */ false);
        switch (act) {
        case MING_POWER_KEY_ASK:
            /* 确认框在 shell 里，当前无可靠调用途径（M6 才有 Shell1 通道）。
             * 走不到这里 —— degrade 已把 ASK 变成 NONE；万一未来 shell 可用
             * 而调用通道缺失，也只记日志，绝不退化为 shutdown。 */
            log_event("power-key-ask", "session",
                      "confirm dialog unavailable in session; no action", 0, 0);
            break;
        case MING_POWER_KEY_SUSPEND:
            do_suspend();
            break;
        case MING_POWER_KEY_SHUTDOWN:
            do_shutdown();
            break;
        case MING_POWER_KEY_NONE:
        default:
            break;
        }
        log_event("power-key", "session", ming_power_key_action_name(act), 0, 0);
    }
}

/* 电源键计划（供诊断/后续接线用）：把归一化后的动作打出来。
 * 现在没有任何事件源会调它，所以它在 power_events_init() 里被调用一次，
 * 目的只是让真机上 `grep power-key-plan` 能直接看到"配置读对没有"。 */
static void power_key_plan_log(void)
{
    char detail[192];
    snprintf(detail, sizeof(detail),
             "power_key=%s effective=%s shell_available=false",
             g_power.key_setting[0] ? g_power.key_setting : "(default)",
             ming_power_key_action_name(g_power.key_action));
    log_event("power-key-plan", "session", detail, 0, 0);
}

/* 读 /run/ming-power/power-key-request。返回 true = 消费到一个新事件。
 *
 * 事件协议（modules/ 侧的 ACPI 监听器每按一次键写一个新文件，写完立即
 * 落盘）：会话每 100ms 来取一次。mtime 就是事件身份 —— 写入器每按一次
 * 键必然产生一个新 mtime，所以"mtime 没变"= "还是上次消费过的那一个"。
 * **读完立即 unlink**：无论之后走哪一档动作，文件都不能留 —— 否则
 * logind 侧 HandlePowerKey=ignore 生效前，一次按键可能被两个渠道消费。
 */

/* 事件文件的 mtime（事件身份）。glibc 叫 st_mtim，Apple 的 SDK 叫
 * st_mtimespec（且 POSIX 宏模式下没有该成员）——main.c 虽然只在 Linux
 * 上真正构建，但 Mac 上的 clang 完整性检查要能过，这里收敛成一个取值函数。 */
static struct timespec power_key_req_mtime(const struct stat *st)
{
#if defined(__APPLE__)
    struct timespec ts;
    ts.tv_sec = st->st_mtime;
    ts.tv_nsec = st->st_mtimensec;
    return ts;
#else
    return st->st_mtim;
#endif
}

static bool power_key_request_consume(char *out, size_t out_len)
{
    struct stat st;
    if (stat(MING_POWER_KEY_REQ_PATH, &st) != 0)
        return false;                     /* 没有事件文件：安静返回 */

    /* 校验父目录：/run/ming-power 必须 uid==0 且不开放组/其他写位。
     * /run 本身只有 root 能建目录，这里防的是"有人先建了假目录"——
     * 事件文件驱动 suspend/shutdown，写权等于按别人电源键。 */
    bool dir_ok = false;
    {
        char dir[512];
        snprintf(dir, sizeof(dir), "%s", MING_POWER_KEY_REQ_PATH);
        char *slash = strrchr(dir, '/');
        struct stat dst;
        if (slash != NULL && slash != dir) {
            *slash = '\0';
            if (stat(dir, &dst) == 0 && dst.st_uid == 0 &&
                (dst.st_mode & (S_IWGRP | S_IWOTH)) == 0)
                dir_ok = true;
        }
    }
    bool size_ok = st.st_size > 0 && st.st_size <= MING_POWER_KEY_REQ_MAX;
    /* 日志去重：被拒的文件（目录不可信/尺寸坏）无法消费，也就永远不会
     * 进 g_power_key_seen；用单独的"上次观察到"记录避免每 100ms 刷日志。
     * 消费去重（同一 mtime 不重复消费）由 should_consume 负责。 */
    bool log_new = !g_power_key_observed_have ||
                   power_key_req_mtime(&st).tv_sec !=
                       g_power_key_observed_mtime.tv_sec ||
                   power_key_req_mtime(&st).tv_nsec !=
                       g_power_key_observed_mtime.tv_nsec;
    g_power_key_observed_mtime = power_key_req_mtime(&st);
    g_power_key_observed_have = true;

    struct timespec cur_mtime = power_key_req_mtime(&st);
    if (!ming_power_key_should_consume(&g_power_key_seen, &cur_mtime,
                                       dir_ok, size_ok)) {
        /* 只在"首次观察到这个 mtime"时记一条拒绝日志（否则不可信目录里
         * 的文件每 100ms 刷一行）。目录不可信或尺寸坏都算"未消费"。 */
        if (log_new)
            log_event("power-key-request", "session",
                      dir_ok ? "request file size invalid; ignored"
                             : "parent directory untrusted; ignored",
                      -1, 0);
        return false;
    }

    int fd = open(MING_POWER_KEY_REQ_PATH, O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        log_event("power-key-request", "session", "open failed", -1, 0);
        return false;
    }
    char buf[MING_POWER_KEY_REQ_MAX];
    ssize_t n = read(fd, buf, sizeof(buf));
    int saved_errno = errno;
    close(fd);
    /* 读完立即 unlink（在内容校验之前：坏文件也不能留——留着会被
     * 下一轮又 stat 到；日志里说明为什么被拒）。 */
    if (unlink(MING_POWER_KEY_REQ_PATH) != 0)
        log_event("power-key-request", "session",
                  "unlink failed; file left behind", -1, 0);
    if (n <= 0) {
        char d[96];
        snprintf(d, sizeof(d), "read failed/empty: %s",
                 n < 0 ? strerror(saved_errno) : "0 bytes");
        log_event("power-key-request", "session", d, n < 0 ? -1 : 0, 0);
        return false;
    }

    /* 内容即事件（当前协议里文件内容不携带额外字段，非空即一个按键）。
     * 送到 out 的是去尾换行的原文，供日志/后续扩展使用。 */
    size_t len = (size_t)n;
    while (len > 0 && (buf[len - 1] == '\n' || buf[len - 1] == '\r'))
        len--;
    if (len >= out_len)
        len = out_len - 1;                /* 理论不可达：读上限 64 == out_len */
    memcpy(out, buf, len);
    out[len] = '\0';

    g_power_key_seen.mtime = cur_mtime;
    g_power_key_seen.have = true;
    return true;
}

/* ------------------------------------------------------------------ */
/* 空闲检测 / 自动锁屏 / 息屏（契约 §1.9 / §1.10 / §2.5）                */
/* ------------------------------------------------------------------ */
/*
 * 结构（为什么这么分）：
 *   策略   session-idle.c      纯函数：idle 秒数 + 设置 → 该做什么
 *   X 查询 session-idle-x11.c  真 X：空闲秒数 / DPMS / 全屏窗口 / 背光
 *   本节                       把两者接起来：读设置、按 tick 轮询、
 *                              执行动作、维护"上次动作"以保证幂等
 *
 * 两个正交通道（重要）：
 *   只用一个"取最严重"的决策会让 power.idle_dim 与
 *   power.idle_sleep_display 在默认配置下**永远不生效**：
 *   lock_timeout(300) == idle_dim(300)，LOCK(3) > DIM(1)，而 600 秒时
 *   LOCK(3) 仍然 > BLANK(2)。所以这里跑两条独立的通道：
 *     显示器通道 → dim / blank（改显示器电源与背光）
 *     系统通道   → lock / suspend（锁屏、挂起）
 *   每条通道各自保存"上次动作"，各自只在**升级**时执行。
 *
 * 幂等：idle 每秒增长，决策每秒都返回同一个值。只在
 * ming_idle_action_is_upgrade() 为真时执行，否则每秒 spawn 一次
 * ming-lock / 每秒发一次 DPMS（用户会看到屏幕闪、日志被刷爆）。
 */

/* 轮询间隔：1s。空闲秒数的分辨率是毫秒，但 1s 轮询足够（最小阈值 300s），
 * 又不会给 10s 监督循环添负担（每次 tick 只是一次已缓存的 X 请求）。 */
#define MING_IDLE_TICK_MS 1000

/* settings.json 的读取上限：配置再大也不该吃掉内存。 */
#define MING_IDLE_SETTINGS_MAX_BYTES (256 * 1024)

static struct {
    bool                 enabled;        /* false = 空闲功能整体停用（已记日志） */
    bool                 tried_open;     /* 已经尝试过 open（不重复刷日志） */
    ming_idle_x11       *x11;
    ming_idle_settings   settings;
    bool                 settings_loaded;

    idle_action_t        last_display;   /* 显示器通道上次执行的动作 */
    idle_action_t        last_system;    /* 系统通道上次执行的动作 */

    /* 失败降级计数：连续 N 次查不到空闲秒数 → 整体停用（只记一次日志）。
     * 偶发一次失败（server 忙）不该关掉功能，所以不是"一次就停"。 */
    unsigned             idle_query_failures;
    bool                 logged_no_dpms;
    bool                 logged_no_dim;

    int64_t              last_tick_ms;
} g_idle;

/* 读一个小文件到 malloc 的缓冲（NUL 结尾）。失败返回 NULL。 */
static char *idle_read_file(const char *path, size_t max_bytes)
{
    FILE *f = fopen(path, "rb");
    if (f == NULL)
        return NULL;
    if (fseek(f, 0, SEEK_END) != 0) {
        fclose(f);
        return NULL;
    }
    long n = ftell(f);
    if (n <= 0 || (size_t)n > max_bytes) {
        fclose(f);
        return NULL;
    }
    rewind(f);
    char *buf = malloc((size_t)n + 1);
    if (buf == NULL) {
        fclose(f);
        return NULL;
    }
    size_t got = fread(buf, 1, (size_t)n, f);
    fclose(f);
    buf[got] = '\0';
    return buf;
}

/* 读 ~/.config/ming/settings.json（§1 settings.json）与
 * ~/.config/ming/shell.json（§2.5 components.*），归一化后存进 g_idle。
 *
 * 缺文件 / 缺键 / 非法值 → 契约默认值（不崩、不猜）。
 * 为什么 ming-session 也读 settings.json：契约 §0.3 的"唯一写入者"是
 * ming-settings，但读取方明确包括会话组件，且 §0.3 要求"bootstrap 时
 * 直接读一次" —— 空闲策略必须在 ming-settings 崩溃时仍然工作
 * （否则一次设置后端崩溃 = 永不锁屏）。 */
static void idle_load_settings(void)
{
    ming_idle_settings s = ming_idle_settings_default();

    const char *home = getenv("HOME");
    if (home != NULL && home[0] != '\0') {
        char path[512];
        snprintf(path, sizeof(path), "%s/.config/ming/settings.json", home);
        char *text = idle_read_file(path, MING_IDLE_SETTINGS_MAX_BYTES);
        if (text != NULL) {
            uint64_t v = 0;
            if (ming_idle_json_u64(text, "power.idle_dim", &v))
                s.dim_after = v;
            if (ming_idle_json_u64(text, "power.idle_sleep_display", &v))
                s.blank_after = v;
            if (ming_idle_json_u64(text, "power.idle_suspend", &v))
                s.suspend_after = v;
            if (ming_idle_json_u64(text, "session.lock_timeout", &v))
                s.lock_after = v;
            free(text);
        }

        /* §2.5 的 components.screensaver_inhibit 在 shell.json；
         * §2.5 又规定"与 settings.json 重复时以 settings.json 为准" →
         * 所以先读 shell.json，再让 settings.json 覆盖（顺序即优先级）。 */
        snprintf(path, sizeof(path), "%s/.config/ming/shell.json", home);
        char *shell = idle_read_file(path, MING_IDLE_SETTINGS_MAX_BYTES);
        if (shell != NULL) {
            bool b = true;
            if (ming_idle_json_bool(shell, "components.screensaver_inhibit", &b))
                s.inhibit_allowed = b;
            free(shell);
        }
        snprintf(path, sizeof(path), "%s/.config/ming/settings.json", home);
        char *text2 = idle_read_file(path, MING_IDLE_SETTINGS_MAX_BYTES);
        if (text2 != NULL) {
            bool b = true;
            if (ming_idle_json_bool(text2, "components.screensaver_inhibit", &b))
                s.inhibit_allowed = b;
            free(text2);
        }
    }

    g_idle.settings = ming_idle_settings_normalize(s);
    g_idle.settings_loaded = true;

    char detail[256];
    snprintf(detail, sizeof(detail),
             "dim=%llus blank=%llus suspend=%llus lock=%llus inhibit=%s",
             (unsigned long long)g_idle.settings.dim_after,
             (unsigned long long)g_idle.settings.blank_after,
             (unsigned long long)g_idle.settings.suspend_after,
             (unsigned long long)g_idle.settings.lock_after,
             g_idle.settings.inhibit_allowed ? "allowed" : "denied");
    log_event("idle-settings", "session", detail, 0, 0);
}

/* 首次尝试打开 X 侧。失败 → 记**一次**日志并整体停用空闲功能，
 * 会话其它部分完全不受影响（这是"优雅降级"的落地点）。 */
static void idle_init_once(void)
{
    if (g_idle.tried_open)
        return;
    g_idle.tried_open = true;

    if (!g_idle.settings_loaded)
        idle_load_settings();

    char diag[256] = "";
    g_idle.x11 = ming_idle_x11_open(diag, sizeof(diag));
    if (g_idle.x11 == NULL) {
        g_idle.enabled = false;
        /* 如实说明：不是"空闲功能正常"，而是"不可用，已停用"。
         * 会话继续跑，锁屏/挂起仍可由 IPC 手动触发。 */
        log_event("idle-unavailable", "session",
                  diag[0] ? diag : "no idle backend", -1, 0);
        return;
    }
    g_idle.enabled = true;
    log_event("idle-ready", "session", diag[0] ? diag : "idle engine ready", 0, 0);

    /* DPMS / 背光缺失时各记一次（不反复刷）。 */
    if (!ming_idle_x11_dpms_available(g_idle.x11)) {
        g_idle.logged_no_dpms = true;
        log_event("idle-degraded", "session",
                  "DPMS unavailable; BLANK falls back to nothing (no mask layer)",
                  -1, 0);
    }
    if (!ming_idle_x11_dim_available(g_idle.x11)) {
        g_idle.logged_no_dim = true;
        log_event("idle-degraded", "session",
                  "no writable backlight; DIM is a no-op (BLANK still applies)",
                  -1, 0);
    }
}

/* 执行显示器通道的动作（只在升级时被调用）。 */
static void idle_apply_display(idle_action_t action)
{
    char diag[192] = "";
    switch (action) {
    case IDLE_DIM:
        if (!ming_idle_x11_dim(g_idle.x11, true, diag, sizeof(diag))) {
            if (!g_idle.logged_no_dim) {
                g_idle.logged_no_dim = true;
                log_event("idle-dim-unavailable", "session", diag, -1, 0);
            }
        } else {
            log_event("idle-dim", "session", diag, 0, 0);
        }
        break;
    case IDLE_BLANK:
        /* 息屏：DPMS off。DPMS 不可用时**如实**记录 —— 不用 ming-shell 遮罩
         * 假装息屏（M3 的 shell 还没有遮罩方法面，见交付说明）。 */
        if (!ming_idle_x11_blank(g_idle.x11, diag, sizeof(diag))) {
            if (!g_idle.logged_no_dpms) {
                g_idle.logged_no_dpms = true;
                log_event("idle-blank-unavailable", "session", diag, -1, 0);
            }
        } else {
            log_event("idle-blank", "session", diag, 0, 0);
        }
        break;
    default:
        break;
    }
}

/* 执行系统通道的动作（只在升级时被调用）。 */
static void idle_apply_system(idle_action_t action)
{
    switch (action) {
    case IDLE_LOCK:
        /* 复用已有的 do_lock()：它已经处理了"已在锁屏"的幂等、
         * 独立槽位、allowed-peers 注册、spawn 失败回退 loginctl。 */
        log_event("idle-lock", "session", "lock_timeout reached", 0, 0);
        do_lock();
        break;
    case IDLE_SUSPEND:
        /* 复用已有的 do_suspend()：它内部已经先 do_lock() 再 logind Suspend。
         * 挂起失败只记日志，不重试（重试会反复锁屏）。 */
        log_event("idle-suspend", "session", "idle_suspend reached", 0, 0);
        if (do_suspend() != POWER_ACTION_OK)
            log_event("idle-suspend-failed", "session",
                      "suspend backend unavailable; staying awake", -1, 0);
        break;
    default:
        break;
    }
}

/* 有活动（idle 归零 / 动作降级）→ 恢复：DPMS on + 撤销变暗。
 * 这是"用户回来屏幕要亮"的实现；不做的话息屏后一动鼠标屏幕还是黑的
 * （X 不会自己把 DPMS off 撤回来 —— 我们不接管它的自动超时）。 */
static void idle_restore_display(idle_action_t prev)
{
    char diag[192] = "";
    if (prev == IDLE_BLANK) {
        if (ming_idle_x11_unblank(g_idle.x11, diag, sizeof(diag)))
            log_event("idle-unblank", "session", diag, 0, 0);
        else
            log_event("idle-unblank-failed", "session", diag, -1, 0);
    }
    if (prev == IDLE_DIM || prev == IDLE_BLANK) {
        if (ming_idle_x11_dim(g_idle.x11, false, diag, sizeof(diag)))
            log_event("idle-undim", "session", diag, 0, 0);
    }
}

/* 一次 tick：查空闲秒数 → 两个通道各判一次 → 只执行升级的动作。
 * 由 main 的 100ms IPC tick 里按 MING_IDLE_TICK_MS 节流调用。 */
static void idle_tick(void)
{
    if (!g_idle.enabled) {
        /* 首次调用时尝试初始化；失败后不再重试（tried_open 已置位）。
         * 这样"没有 X 的容器"里只留下一条 idle-unavailable 日志。 */
        idle_init_once();
        if (!g_idle.enabled)
            return;
    }

    /* 节流：IPC tick 是 100ms，空闲检测 1s 一次就够。 */
    int64_t now_ms = (int64_t)time(NULL) * 1000;
    if (g_idle.last_tick_ms != 0 &&
        now_ms - g_idle.last_tick_ms < MING_IDLE_TICK_MS)
        return;
    g_idle.last_tick_ms = now_ms;

    /* 设置热重载：用户改了设置不必重启会话（每 10 个 tick ≈ 10s 一次）。 */
    static unsigned reload_counter;
    if (++reload_counter >= 10u) {
        reload_counter = 0;
        idle_load_settings();
    }

    char diag[192] = "";
    uint64_t idle_seconds = 0;
    if (!ming_idle_x11_query_idle(g_idle.x11, &idle_seconds, diag, sizeof(diag))) {
        /* 单次失败不清状态、不动作（下一轮可能就好了）；连续 3 次失败 →
         * 整体停用并记一条日志（不让一个坏掉的扩展反复刷日志）。 */
        g_idle.idle_query_failures++;
        if (g_idle.idle_query_failures == 1) {
            log_event("idle-query-failed", "session", diag, -1, 0);
        } else if (g_idle.idle_query_failures >= 3) {
            g_idle.enabled = false;
            log_event("idle-disabled", "session",
                      "idle query failed 3x; idle features disabled for this session",
                      -1, 0);
        }
        return;
    }
    g_idle.idle_query_failures = 0;

    /* 抑制：全屏应用（播放器/演示/游戏）+ 契约开关 components.screensaver_inhibit。
     * 选择"检测 root 上的 _NET_WM_STATE_FULLSCREEN 窗口"而不是标志文件：
     *   · 不需要任何应用配合/写文件权限，普通播放器本来就会声明全屏；
     *   · 标志文件要额外定路径、权限、清理（崩溃后留下脏标志 = 永不锁屏）；
     *   · WM 已经在维护 _NET_WM_STATE（见 desktop/wm/src/wm.c:961）。 */
    char fdiag[192] = "";
    int fullscreen = ming_idle_x11_count_fullscreen(g_idle.x11, fdiag, sizeof(fdiag));
    bool inhibited = ming_idle_inhibited(fullscreen, g_idle.settings.inhibit_allowed);

    const ming_idle_settings *s = &g_idle.settings;

    /* --- 显示器通道 --- */
    idle_action_t disp = ming_idle_decide_display(idle_seconds, s->dim_after,
                                                  s->blank_after, inhibited);
    if (ming_idle_action_is_upgrade(g_idle.last_display, disp)) {
        idle_apply_display(disp);
        g_idle.last_display = disp;
    } else if (ming_idle_action_needs_restore(g_idle.last_display, disp)) {
        idle_restore_display(g_idle.last_display);
        g_idle.last_display = disp;
    }

    /* --- 系统通道 --- */
    idle_action_t sys = ming_idle_decide(idle_seconds, s->lock_after, s->dim_after,
                                         s->blank_after, s->suspend_after,
                                         inhibited);
    if (ming_idle_action_is_upgrade(g_idle.last_system, sys)) {
        idle_apply_system(sys);
        g_idle.last_system = sys;
    } else if (ming_idle_action_needs_restore(g_idle.last_system, sys)) {
        /* 系统通道降级：不需要额外恢复动作（锁屏由 ming-lock 自己退出、
         * 挂起由内核唤醒），但必须把"上次动作"降下来，否则下次到期时
         * 不会重新触发。 */
        g_idle.last_system = sys;
    }
}

/* 会话退出时收尾：把显示器交还给 On、还原背光、关连接。
 * 不做的话退出后屏幕可能一直是暗的/息屏的。 */
static void idle_shutdown(void)
{
    if (g_idle.x11 != NULL) {
        ming_idle_x11_close(g_idle.x11);
        g_idle.x11 = NULL;
    }
    g_idle.enabled = false;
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

    /* 契约 §4.2 规则 4 后半：「RestartComponent() 必须能从**任何**降级状态
     * 恢复回正常」。旧实现只清了 c->sup 的两个 bool，**没清** session-degrade
     * 的状态机 —— 于是 wm 已经进了 D1（level=minimal），用户手动
     * RestartComponent 拉起来的仍会是 --minimal（因为 respawn_args_for 看
     * 的正是 g_degrade[].level），"手动恢复"永远恢复不到带装饰的正常 WM。
     * 这是"降级不可恢复"的第二个形态（第一个是自动重试永不发生）。
     *
     * ming_degrade_force_retry 的关键语义：**无条件**清降级态并让重试立即
     * 到期 —— 不检查 retry_failures、不检查退避时间。用户显式表达"现在就试"
     * 的意图，任何"还在退避中，请稍候"都是在跟用户对着干，而且会让
     * "恢复不了"这个结论无法被证伪。 */
    {
        int didx = degrade_index(comp);
        if (didx >= 0) {
            ming_degrade_force_retry(&g_degrade[didx], now_ms_monotonic());
            ming_degrade_clear(&g_degrade[didx]);
            ming_degrade_clear_crashes(&g_degrade[didx]);
        }
    }
    /* 降级态已清 → respawn_args_for() 现在返回 wm 的 --replace
     * （正常模式），而不是 --minimal。这正是"能恢复回正常"的落地。 */
    if (ming_spawn(s, NULL, respawn_args_for(comp), c) < 0) {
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

    /* 契约 §1.2：输入法环境变量。**必须在这里**（拉起第一个组件之前），
     * 理由见 ime_apply_at_startup() 的注释 —— 这是 26.5.0 "中文打不了字"的修复点。 */
    ime_apply_at_startup();

    /* Contract input.accel_profile: apply before child components. xinput is
     * optional; absent/headless devices are logged and never block login. */
    power_load_settings();
    (void)ming_input_apply_accel(g_session_settings.accel_profile);

    /* 1. 建 session bus（§3 第 1 步）。容器/CI 无 dbus-daemon 时不致命：
     *    简化 IPC 承担方法面；真机由 systemd --user 提供 bus（M6 接 D-Bus）。 */
    if (getenv("DBUS_SESSION_BUS_ADDRESS") == NULL)
        log_event("warn", "session",
                  "no DBUS_SESSION_BUS_ADDRESS; simplified-IPC mode", 0, 0);

    /* 2. 建目录、读 session.json（§3 第 2 步）。B20 之前这里只建目录 +
     *    记日志 —— 文件从来没被写，也没被读。现在：
     *    · 建目录（$HOME/.local/state/ming，0600 文件的落点）；
     *    · 读 session.json + 读"正常收尾标记" → 纯逻辑算崩溃判定与恢复计划；
     *    · 写 running 标记（崩溃检测的基准）。
     *    必须**在拉起第一个组件之前**做：COMP_RESTORE 要用这份状态，
     *    而且越晚读越可能被别的东西改掉文件。 */
    const char *home = getenv("HOME");
    char path[512];
    snprintf(path, sizeof(path), MING_SESSION_LOG_DIR, home ? home : "/root");
    mkdir(path, 0700);
    restore_load_at_startup();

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

    /* 契约 §4.2 规则 3/4：降级状态机的初始状态 + degraded.json 的位置。
     * 必须**在拉起第一个组件之前**建好：launch_component 里就可能进降级态
     * （D1/D3 的就绪超时），那时 degrade_persist() 要能立刻写出文件。
     * 启动时**先删掉旧的 degraded.json** —— 它是上一个会话的残留，本次会话
     * 尚未降级；留着会让 UI 一登录就显示"桌面效果已简化"（假提示，
     * 违反规则 3 的本意：可见 ≠ 谎报）。 */
    degrade_path_init();
    for (int di = 0; di < DEGRADE_COMP_COUNT; di++)
        ming_degrade_init(&g_degrade[di], (ming_degrade_component)di);
    if (g_degraded_path[0] != '\0') {
        if (ming_degrade_remove_file(g_degraded_path) == 0)
            log_event("degrade-file", "session",
                      "stale degraded.json removed at session start", 0, 0);
    }

    /* 3..14 按 §3 的冻结顺序逐组件拉起。 */
    for (int i = 0; i < COMP_COUNT; i++) {
        if (g_shutdown_requested)
            break;
        /* The 27 desktop opens the settings and store GUIs on demand.
         * The shell owns notifications and checks OOBE completion at login. Starting
         * another shell here would create a supervised duplicate. */
        if (i == COMP_SETTINGS || i == COMP_STORE || i == COMP_NOTIFICATIONS ||
            i == COMP_OOBE) {
            log_event("spawn-skip", ming_component_table(NULL)[i].name,
                      (i == COMP_NOTIFICATIONS || i == COMP_OOBE) ? "owned-by-shell" : "on-demand", 0, 0);
            continue;
        }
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
        /* 空闲引擎：把显示器交还 On、还原背光（退出后屏幕不能一直是暗的）。 */
        idle_shutdown();
        /* 契约 §0.5：会话没起来 → allowed-peers 也不能留下（否则下次登录前
         * 它会一直存在，且里面可能留着已死的 pid）。 */
        peers_shutdown();
        if (g_log != NULL)
            fclose(g_log);
        return 1;
    }
    log_event("supervise", "session", "entering 10s supervision loop", 0, 0);

    /* B22：合盖/电源键/睡眠的总线订阅。
     *
     * 为什么在**这里**（IPC 起来之后、进入监督循环之前）：
     *   · 不能更早：订阅要用 system bus，而会话此时才刚确认自己"起来了"
     *     （IPC listen 失败会走上面的 abort 路径，没必要为一次注定失败的
     *     启动去连总线）；
     *   · 不能更晚：更晚就要等到第一次 supervise_once() 之后 —— 合盖
     *     发生在启动那几秒里的话，信号会漏掉（缺陷原形就是这个"漏掉"）；
     *   · 不能在组件拉起阶段（§3 冻结顺序）里插：那会打乱契约的启动顺序，
     *     而且 ming-lock 的 spawn 依赖 allowed-peers 已就绪（已就绪）。
     * 失败不致命：power_events_init() 内部记一条 lid-lock-unavailable
     * 并把功能停用，会话其余部分完全不受影响。 */
    power_events_init();

    /* 15. 10s 监督循环 + IPC 服务（同一循环内非阻塞轮询）。 */
    while (!g_shutdown_requested) {
        supervise_once();
        for (int i = 0; i < 100 && !g_shutdown_requested; i++) {
            ipc_serve_once();
            /* 每个 IPC tick 都回收一次：子进程随时可能死，不能等下一轮
             * 监督（10s）才收，否则 ps 里会堆 <defunct>。 */
            reap_all_orphans();
            /* 空闲检测：内部按 1s 节流（IPC tick 是 100ms），因此不会给
             * 监督循环添负担。首次调用时才去连 X；连不上就整体停用并
             * 记一条日志，会话其它部分不受影响。 */
            idle_tick();
            /* logind 信号：纯非阻塞轮询（sd_bus_process 读到 0 就返回），
             * 空转时只是一次 read() 返回 EAGAIN，比空闲检测还便宜。
             * 信号在这里被搬进队列并**在主循环里**执行动作 —— 绝不在
             * sd-bus 的回调栈上 fork/exec（见 power_dispatch_queue 的说明）。 */
            power_events_tick();
            /* 契约 §4.3：每 5 分钟自动快照（内部按 5 分钟节流，且只在窗口
             * 集合变化时写）。放在 IPC tick 里是为了"崩溃最多丢 5 分钟"，
             * 而不是"崩溃就全丢"——崩溃时进程来不及写终止快照。 */
            restore_snapshot_tick();
            usleep(100 * 1000);
        }
    }

    /* 退出路径：写 session.json。契约 §4.3 把「收到 SIGTERM」列为写入时机，
     * 且必须在**停止子进程之前**（之后 X 上的窗口已经没了，采集出来是空的）。
     * 终止路径（logout/shutdown/reboot/suspend）已经写过的话不重复写 ——
     * 重复写会把 saved_reason 覆盖成 logout（例如一次 shutdown 被记成 logout）。 */
    if (!g_restore_saved)
        restore_save(ming_restore_reason_for(MING_RESTORE_TRIGGER_SIGTERM),
                     "session exit");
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
    /* 空闲引擎收尾：DPMS 交还 On + 背光还原。必须在 log 关闭之前做，
     * 这样失败原因能进日志。 */
    idle_shutdown();
    /* B22：断开 system bus 并释放订阅。放在 log 关闭之前，若 flush 失败
     * 还能记一条（sd-bus 的 unref 本身不报错，这里只是保持顺序明确）。 */
    ming_logind_stop(g_power.logind);
    g_power.logind = NULL;
    ming_power_set_enabled(&g_power.state, false);
    if (g_ipc_listen_fd >= 0)
        close(g_ipc_listen_fd);
    /* 契约 §0.5：会话退出必须删掉 allowed-peers —— 它描述的是"本会话内"
     * 允许的 PID，会话结束即失效（下次登录的 pid 空间完全是另一批进程）。 */
    peers_shutdown();
    /* 崩溃检测的收尾：把 marker 改写成 "clean <reason>"。**必须**在
     * session.json 写完（上面）之后 —— 反过来会让"文件新、标记旧"的窗口
     * 出现，那种窗口里崩溃会被误判成 clean。 */
    if (g_session_marker_path[0] != '\0') {
        ming_save_reason mr = g_restore_saved ? g_restore_saved_reason
                                             : SAVE_REASON_LOGOUT;
        if (ming_restore_marker_write(g_session_marker_path, true,
                                      ming_save_reason_str(mr),
                                      now_sec_wallclock()) != 0)
            log_event("warn", "session",
                      "cannot rewrite session.alive as clean; next login may "
                      "report a false crash", -1, 0);
    }
    log_event("exit", "session", "clean", 0, 0);
    if (g_log != NULL)
        fclose(g_log);
    return 0;
}
