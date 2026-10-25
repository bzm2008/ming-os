/* 职责：XDG Autostart 的**纯逻辑层**（可单测、不碰目录 IO、不 fork）。
 *       把 autostart-spec 里"一个 .desktop 条目该不该起、起什么 argv"的规则
 *       全部抽成纯函数：
 *       - [Desktop Entry] 组的最小解析（Type/Exec/TryExec/Hidden/
 *         OnlyShowIn/NotShowIn/X-GNOME-Autostart-enabled/Delay）
 *       - Exec 的字段码展开（%f %F %u %U 丢弃、%% → %、其它 %x 丢弃并记录）
 *       - Exec 的引号/反斜杠分词（freedesktop 的引号规则）
 *       - 启动与否的判定（返回可读的跳过原因，日志直接用它）
 *       目录扫描 + fork/exec 在 session-autostart-run.c。
 * 契约：https://specifications.freedesktop.org/autostart-spec/
 *       换栈前 xfce4-session 消费 ~/.config/autostart/ 下的 .desktop；换栈后由本
 *       模块承担，否则**输入法（fcitx5）/音频会话/启动代理在换栈那一刻不自启**。
 * 状态：26.5.0 新增（startup_apps 阶段从空壳改为真实现）
 * 负责人：ming-session（会话总管）
 */
#ifndef MING_SESSION_AUTOSTART_H
#define MING_SESSION_AUTOSTART_H

#include <stdbool.h>
#include <stddef.h>

/* 会话对外声明的桌面名。OnlyShowIn/NotShowIn 按它判断，子进程环境里也写它。 */
#define MING_AUTOSTART_DESKTOP "Ming"
#define MING_AUTOSTART_SESSION "ming"

#define MING_AUTOSTART_MAX_ARGS   32
#define MING_AUTOSTART_MAX_DIRS   8
#define MING_AUTOSTART_NAME_MAX   128
#define MING_AUTOSTART_EXEC_MAX   512
#define MING_AUTOSTART_PATH_MAX   512
#define MING_AUTOSTART_LIST_MAX   256
#define MING_AUTOSTART_TYPE_MAX   32

/* 一个 autostart 条目的**已解析**形态（纯数据，不含指针指向自身）。 */
typedef struct {
    char name[MING_AUTOSTART_NAME_MAX];       /* 文件名（含 .desktop），扫描层填 */
    char type[MING_AUTOSTART_TYPE_MAX];       /* Type，缺省视为 Application */
    char exec[MING_AUTOSTART_EXEC_MAX];       /* Exec 原始值（未展开） */
    char try_exec[MING_AUTOSTART_PATH_MAX];   /* TryExec（可为空） */
    char only_show_in[MING_AUTOSTART_LIST_MAX]; /* 分号分隔，可为空 */
    char not_show_in[MING_AUTOSTART_LIST_MAX];  /* 分号分隔，可为空 */
    bool hidden;                              /* Hidden=true → 不启动 */
    bool enabled;                             /* X-GNOME-Autostart-enabled，缺省 true */
    int  delay_s;                             /* X-GNOME-Autostart-Delay 秒，缺省 0 */
    bool has_exec;                            /* 见到过 Exec 键（Exec 是必填） */
} ming_autostart_entry;

/* 清空一个条目（enabled=true、其余空/0）。 */
void ming_autostart_entry_init(ming_autostart_entry *e);

/* 解析 .desktop 文本，只认 [Desktop Entry] 组。
 * 返回 true = 文本里有 [Desktop Entry] 组（哪怕组内为空）；
 * 返回 false = 没有该组 / text 为 NULL（调用方按"跳过"处理）。 */
bool ming_autostart_parse(const char *text, ming_autostart_entry *out);

/* 分号分隔列表是否含 name（大小写敏感，与 spec 一致）。空列表返回 false。 */
bool ming_autostart_list_contains(const char *list, const char *name);

/* TryExec 的判定钩子：返回 true = 存在且可执行。测试可替换；NULL = 视为存在。 */
typedef bool (*ming_autostart_tryexec_fn)(const char *path, void *user);

typedef struct {
    const char *desktop;            /* XDG_CURRENT_DESKTOP 名；NULL/空 → "Ming" */
    ming_autostart_tryexec_fn tryexec;
    void *user;
} ming_autostart_ctx;

typedef enum {
    MING_AUTOSTART_ACTION_SPAWN = 0,
    MING_AUTOSTART_ACTION_SKIP,
} ming_autostart_action;

/* 该条目要不要起。reason_out（可为 NULL）拿跳过原因（静态串）：
 * "Type" / "Hidden=true" / "X-GNOME-Autostart-enabled=false" /
 * "OnlyShowIn" / "NotShowIn" / "no-Exec" / "TryExec" / "invalid-entry"。
 * 判定顺序按 spec + 兼容习惯：Type → Hidden → GNOME-enabled →
 * OnlyShowIn → NotShowIn → Exec 必填 → TryExec。 */
ming_autostart_action ming_autostart_decide(const ming_autostart_entry *e,
                                            const ming_autostart_ctx *ctx,
                                            const char **reason_out);

/* Exec 展开 + 分词。成功返回 argc（≥1），argv 指向 buf 内部（NUL 分隔）；
 * argv 以 NULL 结尾（需要 argv_cap ≥ argc+1）。
 * 失败（空 Exec / buf 或 argv 容量不足）返回 -1。
 * 字段码规则：%f %F %u %U 丢弃；%% → 字面 %；其余 %x（含 %i %c %k %d）
 * 丢弃并把出现过的字母记进 diag（调用方据此记日志）。 */
int ming_autostart_build_argv(const char *exec_raw, char *buf, size_t buf_len,
                              char *argv[], size_t argv_cap,
                              char *diag, size_t diag_len);

#endif /* MING_SESSION_AUTOSTART_H */
