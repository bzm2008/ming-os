/* 职责：会话恢复（`session.json`）的**纯逻辑层** —— 缺陷 B20 的修复核心。
 *
 *       缺陷 B20 的原形（修复前）：
 *         · `grep -n fopen desktop/session/src/main.c` 只有 g_log —— 会话
 *           **从未写过** session.json（契约 §4.1 冻结的最小字段集一个都没落盘）；
 *         · `COMP_RESTORE` 是 `(internal)` 步骤，`launch_component()` 只打一条
 *           `NOT IMPLEMENTED` 的 warn 就 return 0 —— 恢复从未实现；
 *         · 于是"崩溃后下次登录恢复会话"整条链路是空的：连 saved_reason
 *           都没写，下次启动更无从判断上次是不是异常结束。
 *
 *       本模块把三件事抽成**可在 macOS / 真 Linux 上用 cmocka 穷举**的纯函数，
 *       与真实 IO 明确分层（`*_file` 前缀的几个函数是本模块唯一的文件层）：
 *
 *         1. `session.json` 的结构（契约 §4.1 冻结字段集）与序列化/解析
 *            —— 畸形 JSON 必须回退默认值且**不崩**（契约 §4.2 规则 2 / D11）。
 *         2. 崩溃判定：`saved_reason` + 时间戳 + 正常收尾标记 → 是否判为 crash
 *            （`ming_restore_plan()`）。ming-session 自己崩溃时来不及写
 *            session.json，所以"文件里写着什么"必须配合"上次有没有走正常
 *            收尾路径"才判得准（见下方 marker 一节）。
 *         3. 恢复动作：每种 `saved_reason` / 每种窗口该做什么（`ming_restore_plan()`
 *            的 verdict + `ming_restore_window_action_for()`）。
 *
 *       真实的"从 X 收集当前窗口/工作区/显示器"在 session-probe-live.c
 *       （需要 xcb）；真正的 fork/exec 在 main.c。本文件不做任何 syscall。
 *
 * 契约（原文见交付说明的核对表）：
 *   docs/design/ming-desktop-config-schema.md
 *     §4.1 最小字段集（冻结）+ 字段表
 *     §4.2 恢复规则（拓扑变化 / 应用卸载 / 超过 7 天 / crash 提示 /
 *          restore_apps=false / 渐进恢复）
 *     §4.3 写入时机与原子性（Logout/Reboot/Shutdown 步骤 5、PrepareForSleep(true)、
 *          SIGTERM、每 5 分钟快照；临时文件 → rename；≤50ms；上限 256 KB）
 *   docs/design/ming-desktop-dbus-api.md
 *     §2.2 Logout 副作用："注销前必须把会话状态写入
 *          ~/.local/state/ming/session.json，供下次登录恢复"
 *     §2.6 RestartComponent("wm") 的 --replace 特殊路径
 *   docs/design/ming-desktop-ipc-summary.md
 *     §3 第 2 步"建目录、读 session.json（若 restore_apps）"、
 *        第 13 步"会话恢复（按 session.json 渐进恢复窗口，不抢焦点）"
 *   docs/design/ming-desktop-config-schema.md §4.2 规则 2（不重置用户数据）
 *
 * 状态：de-ming-2650 B20 修复（会话恢复从未实现）
 * 负责人：ming-session（会话总管）
 */
#ifndef MING_SESSION_RESTORE_H
#define MING_SESSION_RESTORE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "session-launch.h" /* ming_save_reason（§4.1 的 saved_reason 取值） */

/* ------------------------------------------------------------------ */
/* 冻结常量（契约 §4.1 / §4.2 / §4.3）                                   */
/* ------------------------------------------------------------------ */

/* 契约 §4.1 字段表第一行：`schema_version` = 当前 1。 */
#define MING_RESTORE_SCHEMA_VERSION 1u

/* 数组上限。契约只规定"文件 ≤ 256 KB"，没有规定条数上限；这里给的是
 * 内存上限（防住一个恶意/损坏文件把会话撑爆）。超出部分**丢弃并记日志**，
 * 绝不静默截断到"看起来正常"。
 * 64 个窗口远超契约的实测预期（"2 GB 机器上不该有 500 个窗口"），
 * 而 64 × 约 440 字节 ≈ 28 KB，仍远小于 256 KB。 */
#define MING_RESTORE_MAX_WINDOWS  64u
#define MING_RESTORE_MAX_DISPLAYS  8u
#define MING_RESTORE_MAX_WS       16u

#define MING_RESTORE_APP_ID_MAX    96u
#define MING_RESTORE_CLASS_MAX     64u
#define MING_RESTORE_TITLE_MAX    128u
#define MING_RESTORE_NAME_MAX      64u
#define MING_RESTORE_ID_MAX        64u

/* 契约 §4.3：「文件大小上限 256 KB；超过时按 stack_index 从低到高丢弃窗口
 * （保留最上层的）」。 */
#define MING_RESTORE_FILE_MAX (256u * 1024u)

/* 契约 §4.2：「saved_at 超过 7 天 → 仍恢复，但不恢复窗口位置
 * （只恢复应用与工作区）」。 */
#define MING_RESTORE_STALE_SECS (7 * 24 * 3600)

/* 契约 §4.3：「每 5 分钟自动快照（仅在窗口集合变化时）」。
 * 与 session-launch.h 的 MING_SNAPSHOT_PERIOD_MS 是**同一个**契约数字，
 * 这里给出明确别名，避免两处各写一个 300000 而漂移。 */
#define MING_RESTORE_SNAPSHOT_PERIOD_MS MING_SNAPSHOT_PERIOD_MS

/* 契约 §4.2：「超过 3 个失败 → 通知"部分应用未能恢复"」。 */
#define MING_RESTORE_MAX_SPAWN_FAILURES 3u

/* ------------------------------------------------------------------ */
/* §4.1 的数据结构                                                     */
/* ------------------------------------------------------------------ */

/* `windows[]` 的一项。字段与契约 §4.1 的字段表**一一对应**，顺序也一样；
 * 没有多发明任何字段（例如不存应用内部状态 —— 契约明确"不保存窗口内容、
 * 应用内部状态、未保存的文档、剪贴板、滚动位置"）。 */
typedef struct {
    char     app_id[MING_RESTORE_APP_ID_MAX];       /* 应用 id（用于找 .desktop） */
    char     wm_class_instance[MING_RESTORE_CLASS_MAX]; /* wm_class[0]（回退匹配） */
    char     wm_class_class[MING_RESTORE_CLASS_MAX];    /* wm_class[1] */
    char     title[MING_RESTORE_TITLE_MAX];         /* 仅用于 UI 展示 */
    unsigned workspace;                             /* 所属工作区（0 基） */
    int      x, y;                                  /* 客户端区域几何（x/y 可为负） */
    unsigned width, height;
    bool     maximized;
    bool     fullscreen;                            /* 只记录，恢复时**不**自动全屏 */
    char     display[MING_RESTORE_NAME_MAX];        /* 所在显示器名 */
    unsigned stack_index;                           /* 叠放序号（0 = 最底） */
} ming_restore_window;

typedef struct {
    char     name[MING_RESTORE_NAME_MAX];           /* RandR 输出名 */
    int      x, y;
    unsigned width, height;
    bool     primary;
} ming_restore_display;

typedef struct {
    unsigned count;                                  /* 工作区数 */
    unsigned current;                                /* 当前工作区（0 基） */
    unsigned n_names;                                /* names 里有效的条数 */
    char     names[MING_RESTORE_MAX_WS][MING_RESTORE_NAME_MAX];
} ming_restore_workspaces;

/* 一份完整的 session.json。`loaded` / `reason_valid` 是**解析结果的状态位**，
 * 不是文件字段：解析失败时调用方必须能用"默认值"继续（D11 / §4.2 规则 2），
 * 而不是把半个状态当成真的。 */
typedef struct {
    unsigned            schema_version;
    int64_t             saved_at;                   /* Unix 秒 */
    ming_save_reason    reason;
    bool                reason_valid;               /* saved_reason 是否是五个合法值之一 */
    char                session_id[MING_RESTORE_ID_MAX];
    ming_restore_workspaces workspaces;
    unsigned            n_displays;
    ming_restore_display displays[MING_RESTORE_MAX_DISPLAYS];
    unsigned            n_windows;
    ming_restore_window windows[MING_RESTORE_MAX_WINDOWS];
    bool                loaded;                     /* 本结构是否来自一份可解析的文件 */
} ming_session_state;

/* 清空为"没有状态"的默认值（reason = LOGOUT 但 reason_valid = false，
 * 这样任何"读不到/读坏了"的路径都不会被误判成一次正常 logout）。 */
void ming_restore_state_init(ming_session_state *st);

/* `saved_reason` 字符串 → 枚举。契约 §4.1 的五个值：
 * logout / shutdown / reboot / suspend / crash。其它（含 NULL/空串）→ false。 */
bool ming_save_reason_parse(const char *s, ming_save_reason *out);

/* ------------------------------------------------------------------ */
/* 序列化 / 解析（纯逻辑，不碰文件）                                     */
/* ------------------------------------------------------------------ */

/* 序列化成契约 §4.1 的 JSON（以 '\n' 结尾）。
 * 返回 > 0 字节数（不含 NUL）；< 0 = 缓冲区不足 / 参数非法。
 * 调用方**必须先**用 ming_restore_trim_to_size() 把体积压到 256 KB 以内。 */
int ming_restore_json_serialize(const ming_session_state *st, char *out,
                                size_t out_cap);

/* 解析。返回 false = 不是一份可用的 session.json（畸形/空/NULL）→ 调用方
 * 用默认值继续且**不得崩溃**（契约 §4.2 规则 2、D11）。
 *
 * 宽松策略（与"宁可少恢复，不可崩"一致）：
 *   · 缺字段 → 该字段保持默认值（不整体失败）；
 *   · 未知字段 → 忽略（向前兼容：将来加字段时旧会话不能因此读不出来）；
 *   · schema_version 不匹配 → 解析成功但 loaded=false（按"没有状态"处理：
 *     不同 schema 的语义可能完全不同，硬套会把窗口丢到屏幕外）；
 *   · saved_reason 非法 → reason_valid=false（崩溃判定的一个判据）。 */
bool ming_restore_json_parse(const char *body, ming_session_state *out);

/* 契约 §4.3 的体积上限：序列化超过 max_bytes 时按 stack_index **从低到高**
 * 丢弃窗口（保留最上层的）。返回保留下来的窗口数（st 被就地裁剪）。
 * 丢到 1 个窗口仍超限 → 继续丢到 0（此时只剩 workspaces/displays，
 * 体积必然远小于上限）。 */
unsigned ming_restore_trim_to_size(ming_session_state *st, size_t max_bytes);

/* ------------------------------------------------------------------ */
/* 崩溃判定 + 恢复动作（纯逻辑）                                         */
/* ------------------------------------------------------------------ */

/* 判定结论的成因。分档而不是一个 bool，是为了让日志与 UI 能如实说明
 * "为什么判成 crash"（也是单测的断言点）。 */
typedef enum {
    MING_RESTORE_CAUSE_NONE = 0,      /* 没有可用状态（首次登录 / 文件缺失 / 损坏） */
    MING_RESTORE_CAUSE_CLEAN,         /* 上次正常结束（logout/shutdown/reboot/suspend） */
    MING_RESTORE_CAUSE_CRASH_REASON,  /* saved_reason == "crash"（明写的崩溃） */
    MING_RESTORE_CAUSE_CRASH_UNKNOWN, /* saved_reason 不是五个合法值（畸形/被截断） */
    MING_RESTORE_CAUSE_CRASH_NO_MARK, /* 没有正常收尾标记 → 上次没走终止路径 */
    MING_RESTORE_CAUSE_CRASH_STALE,   /* 正常值但文件陈旧 + 无收尾标记（快照残留） */
} ming_restore_cause;

const char *ming_restore_cause_name(ming_restore_cause c);

/* 崩溃判定的输入事实（全部由调用方探测后传入；本模块不读时钟、不读文件）。
 *
 * 为什么需要 `clean_exit_mark` 而不是只看 saved_reason：
 *   ming-session 崩溃时**来不及写** session.json，文件里留着的是上一次
 *   5 分钟快照（或上一次正常退出的内容）。只看 saved_reason 会把"上次是
 *   crash"读成"上次是 logout"，于是崩溃永远检测不到、用户永远看不到
 *   "上次会话异常结束"。所以会话启动时写一个 marker（`session.alive`，
 *   内容是 "running …"），正常终止路径把它改写成 "clean …"：
 *     marker 缺失 → 无法判断（首次登录）→ 不判 crash；
 *     marker 是 "clean …" → 上次走了终止路径 → 按 saved_reason 判；
 *     marker 是 "running …" → 上次没走终止路径 → **crash**。
 * marker 是**实现细节**，不是 session.json 的字段（契约 §4.1 的字段集是
 * 冻结的，不允许加字段）；它和 session.json 同目录、同样 0600。 */
typedef struct {
    bool    loaded;          /* session.json 读到了且可解析 */
    bool    clean_exit_mark; /* 上次会话留下的正常收尾标记（见上） */
    int64_t now_s;           /* 当前墙钟秒 */
} ming_restore_facts;

/* 恢复计划（判定 + 动作）。 */
typedef struct {
    bool               restore;           /* 是否执行恢复 */
    bool               is_crash;          /* 上次异常结束 */
    bool               announce_crash;    /* 恢复后提示一次"上次会话异常结束"（§4.2） */
    bool               restore_windows;   /* 读 windows[] 并重启应用（§4.2 restore_apps） */
    bool               restore_geometry;  /* 应用记录的位置（陈旧 → false，§4.2） */
    unsigned           window_candidates; /* 可尝试恢复的窗口条数 */
    ming_restore_cause cause;
    const char        *why;               /* 判据说明（日志/单测断言共用） */
} ming_restore_verdict;

/* 核心纯函数：session.json 的内容 + 事实 → 恢复动作。
 *
 * 判定顺序（**顺序即优先级**，见 session-restore.c 的注释）：
 *   1. 没有可解析的状态                → restore=false, cause=NONE
 *   2. saved_reason 非法               → crash(CRASH_UNKNOWN)
 *   3. saved_reason == crash           → crash(CRASH_REASON)
 *   4. 文件陈旧（>7 天）且无收尾标记    → crash(CRASH_STALE)
 *   5. 无收尾标记                      → crash(CRASH_NO_MARK)
 *   6. 其它                            → clean(CLEAN)
 * 恢复动作（§4.2）：
 *   · 任何情况下都恢复（包括 crash —— 契约要求 crash 后恢复并提示）；
 *   · restore_geometry 仅在 saved_at 距今 ≤ 7 天时为 true
 *     （未来时间戳 = 时钟回拨 → 同样不信任几何）；
 *   · restore_windows = restore_apps（false → 完全不读 windows[]，
 *     只恢复工作区数与当前工作区）；
 *   · announce_crash = is_crash（恢复后显示一次提示）。
 *
 * st 为 NULL 或 st->loaded=false 时返回"无状态"。facts 为 NULL 视为
 * 无收尾标记且 now=0（fail safe：不乐观判定为 clean）。 */
ming_restore_verdict ming_restore_plan(const ming_session_state *st,
                                       const ming_restore_facts *facts,
                                       bool restore_apps);

/* 时间判据（单独暴露：单测与日志都要直接用）：
 * saved_at 距 now_s 超过 max_age_s（默认用 MING_RESTORE_STALE_SECS）→ true。
 * saved_at 在未来（时钟回拨/NTP 跳变）→ 同样 true（不信任不可解释的时间戳）。
 * max_age_s <= 0 → 用契约默认值。 */
bool ming_restore_age_is_stale(int64_t saved_at, int64_t now_s,
                               int64_t max_age_s);

/* 单个窗口的恢复动作。 */
typedef enum {
    MING_RESTORE_WINDOW_RELAUNCH = 0,   /* 按 app_id 找 .desktop 重启应用 */
    MING_RESTORE_WINDOW_SKIP_DISABLED,  /* session.restore_apps=false */
    MING_RESTORE_WINDOW_SKIP_NO_APP_ID, /* app_id 不可用 → 跳过该窗口，不报错（§4.2） */
} ming_restore_window_action;

ming_restore_window_action ming_restore_window_action_for(
    const ming_restore_window *w, const ming_restore_verdict *v);

/* app_id 是否可用于找 .desktop：非空、无 '/'、无 NUL、长度 < 上限。
 * 带 '/' 的 app_id 会让路径穿越到别处（"../../etc/passwd"），必须拒绝。 */
bool ming_restore_app_id_usable(const char *app_id);

/* app_id → .desktop 文件名（"os.ming.app.files" → "os.ming.app.files.desktop"）。
 * 返回写入长度，<0 = 缓冲区不足/参数非法。 */
int ming_restore_desktop_name(const char *app_id, char *out, size_t cap);

/* 恢复时"应用启动失败"的计数是否已到通知阈值（§4.2：超过 3 个失败 → 通知）。 */
bool ming_restore_should_notify_partial(unsigned failures);

/* ------------------------------------------------------------------ */
/* 写入时机（契约 §4.3）                                                */
/* ------------------------------------------------------------------ */

/* 写入触发器。契约 §4.3 逐字列出四处：
 *   Session1.Logout/Reboot/Shutdown 的步骤 5、PrepareForSleep(true)、
 *   收到 SIGTERM、每 5 分钟自动快照（仅在窗口集合变化时）。 */
typedef enum {
    MING_RESTORE_TRIGGER_LOGOUT = 0,
    MING_RESTORE_TRIGGER_SHUTDOWN,
    MING_RESTORE_TRIGGER_REBOOT,
    MING_RESTORE_TRIGGER_SUSPEND,
    MING_RESTORE_TRIGGER_SIGTERM,
    MING_RESTORE_TRIGGER_SNAPSHOT,
} ming_restore_trigger;

/* 写入相对"停子进程/下电"的时机。
 * 终止路径**必须**是 BEFORE_STOP：契约 §4.3 的"步骤 5"在关应用之前，
 * 而且之后进程就没了 —— 写到后面等于永远不写（B20 的原形）。 */
typedef enum {
    MING_RESTORE_WRITE_BEFORE_STOP = 0, /* 必须在停止子进程/下电之前写 */
    MING_RESTORE_WRITE_AT_RUNTIME,      /* 运行期定时写（快照） */
} ming_restore_write_when;

ming_restore_write_when ming_restore_write_when_for(ming_restore_trigger t);

/* 触发器 → 落盘的 saved_reason。快照不写文件（它复用上一次的 reason），
 * 所以 SNAPSHOT 返回 SAVE_REASON_CRASH 是**故意**的保守值：万一快照被
 * 当成终止快照读出来，判成 crash 比判成 clean 安全（宁可多提示一次
 * "上次会话异常结束"，也不要把一次真崩溃吞掉）。 */
ming_save_reason ming_restore_reason_for(ming_restore_trigger t);

const char *ming_restore_trigger_name(ming_restore_trigger t);

/* ------------------------------------------------------------------ */
/* 正常收尾标记（崩溃检测的实现细节，**不是** session.json 的字段）        */
/* ------------------------------------------------------------------ */

/* 会话启动时写 "running <session_id> <epoch>\n"；正常终止路径改写
 * "clean <reason> <epoch>\n"。返回 0 成功。 */
int ming_restore_marker_write(const char *path, bool clean, const char *detail,
                              int64_t now_s);

/* 读 marker 并判定"上次是否正常收尾"。
 *   *present_out = marker 是否存在（可为 NULL）
 *   返回 true = 上次正常收尾（内容以 "clean" 开头）；false = 不是。
 * 文件不存在/不可读/内容畸形 → false + *present_out=false（fail safe：
 * 判不了就当作"没有标记"，由 ming_restore_plan 的规则决定不判 crash）。 */
bool ming_restore_marker_is_clean(const char *path, bool *present_out);

/* 纯逻辑：marker 文本 → 是否 clean。畸形/空 → false。 */
bool ming_restore_marker_parse(const char *content, bool *clean_out);

/* ------------------------------------------------------------------ */
/* 文件层（本模块唯一做真实 IO 的部分）                                  */
/* ------------------------------------------------------------------ */

/* 原子写 session.json：同目录临时文件 → fchmod 0600 → fsync → **rename** →
 * fsync 目录。返回 0 成功。
 *
 * 为什么必须原子（契约 §4.3）：读方可能是另一个进程（shell 的"将恢复：
 * 主目录"预览、设置页），任意时刻可能来读；O_TRUNC 后 write 会让它看到
 * 半截 JSON → 解析失败 → 恢复预览消失。
 * 为什么必须快（契约 §4.3「≤ 50 ms」）：它在会话终止路径上。 */
int ming_restore_write_file(const char *path, const char *body, size_t len);

/* 读整个文件（上限 cap-1 字节）。返回 >0 = 读到的字节数；0 = 文件不存在；
 * <0 = 读失败/文件过大（过大同样按"读不到"处理：契约 §4.3 的上限是 256 KB，
 * 超过它的文件一定不是我们写的，不解析更安全）。 */
int ming_restore_read_file(const char *path, char *buf, size_t cap);

/* 一步到位：填好 st（saved_at / reason / session_id 由调用方给）→ 裁剪到
 * 256 KB → 序列化 → 原子写。返回 0 成功；<0 失败（errno 保留原因）。
 * `bytes_out`（可为 NULL）拿写出的字节数。 */
int ming_restore_save(const char *path, ming_session_state *st, size_t *bytes_out);

/* 删掉 session.json（仅用于"状态已不可信"的显式场景；正常路径**不删**，
 * 契约 §4.2 规则 2：不重置用户数据）。文件不存在算成功（幂等）。 */
int ming_restore_remove_file(const char *path);

#endif /* MING_SESSION_RESTORE_H */
