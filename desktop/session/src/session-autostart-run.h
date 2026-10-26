/* 职责：XDG Autostart 的**执行层** —— 扫描 autostart 目录、读文件、调用纯逻辑
 *       层（session-autostart.c）做判定，然后 fork+exec 拉起条目。
 *       条目失败只记 warn 并继续（绝不阻塞会话）；延迟条目在子进程里 sleep，
 *       不占会话的启动时间。
 * 契约：https://specifications.freedesktop.org/autostart-spec/
 *       目录优先级：/etc/xdg/autostart → $XDG_CONFIG_DIRS/autostart（若设置）
 *       → $XDG_CONFIG_HOME/autostart（默认 ~/.config/autostart）；同名条目
 *       后者覆盖前者。
 * 状态：26.5.0 新增（startup_apps 阶段从空壳改为真实现）
 * 负责人：ming-session（会话总管）
 */
#ifndef MING_SESSION_AUTOSTART_RUN_H
#define MING_SESSION_AUTOSTART_RUN_H

#include "session-autostart.h"

#include <stdbool.h>
#include <stddef.h>
#include <sys/types.h>   /* pid_t（on_spawn 回调用） */

/* 日志回调：event 为 "autostart" 或 "warn"；entry 为文件名（含 .desktop）；
 * detail 为 "spawned" / "skipped:<原因>" / "spawn-failed:<原因>"。 */
typedef void (*ming_autostart_log_fn)(const char *event, const char *entry,
                                      const char *detail, void *user);

/* 成功 fork+exec 一个条目后的回调（pid 为子进程 pid，entry 为文件名）。
 * 契约 §0.5 需要它：autostart 条目是**会话拉起的组件**，必须进
 * allowed-peers 的 PID 集合，否则它们连 get_status 都调不通。
 * 可为 NULL（纯逻辑单测/不关心 pid 的调用方）。 */
typedef void (*ming_autostart_spawn_fn)(pid_t pid, const char *entry,
                                        void *user);

typedef struct {
    const char *const *dirs;   /* NULL → 用 ming_autostart_default_dirs 的结果 */
    size_t ndirs;
    const char *desktop;       /* 写进子进程环境的 XDG_CURRENT_DESKTOP */
    const char *session;       /* 写进子进程环境的 DESKTOP_SESSION */
    ming_autostart_log_fn log; /* 可为 NULL（则不记日志） */
    ming_autostart_spawn_fn on_spawn; /* 可为 NULL；成功拉起后回报 pid */
    void *user;
    unsigned *spawned_out;     /* 可为 NULL */
    unsigned *skipped_out;     /* 可为 NULL */
    unsigned *failed_out;      /* 可为 NULL */
} ming_autostart_opts;

/* 按环境变量组装默认目录表（/etc/xdg/autostart、$XDG_CONFIG_DIRS/autostart、
 * $XDG_CONFIG_HOME/autostart）。返回条数；dirs 是 [cap][MING_AUTOSTART_PATH_MAX]。 */
size_t ming_autostart_default_dirs(char dirs[][MING_AUTOSTART_PATH_MAX],
                                   size_t cap);

/* 扫描 + 判定 + fork/exec 全部条目。返回启动成功的条目数（≥0）；
 * 参数非法返回 -1。单个条目失败不影响其余条目，也不影响返回值语义
 * （失败数在 failed_out 里）。 */
int ming_autostart_run(const ming_autostart_opts *opts);

#endif /* MING_SESSION_AUTOSTART_RUN_H */
