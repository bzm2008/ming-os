/* 职责：ming-session 的进程管理薄壳 —— fork/exec、就绪探测、存活性检查。
 *       所有"决策"都在 session-launch.c（纯逻辑，可单测）；本文件只做
 *       真实进程操作，不含策略。
 * 契约：docs/design/ming-desktop-ipc-summary.md §3/§4
 * 状态：M2 实现
 */
#ifndef MING_SESSION_PROC_H
#define MING_SESSION_PROC_H

#include "session-launch.h"

#include <sys/types.h>
#include <stdint.h>
#include <stdbool.h>

typedef struct {
    pid_t   pid;
    bool    running;
    ming_supervision_state sup;
} ming_child;

/* fork+exec 一个组件。argv0 为 binary 本身；envp 为 NULL 时继承环境。
 * 失败（fork 或 exec 前置错误）返回 -1。成功后 child->pid 有效。
 * 返回时已把 child->running 置 true，监督状态清零。 */
int ming_spawn(const ming_component_spec *spec, char *const envp[], ming_child *child);

/* 非阻塞回收：waitpid(WNOHANG)。进程仍在 → 返回 0 并保持 running；
 * 已退出 → 返回退出码（被信号杀死为负的信号号）并置 running=false。 */
int ming_reap(ming_child *child);

/* 就绪探测：settings 用 D-Bus 名字存活性（简化 IPC 阶段用 ping 包），
 * wm 用 _NET_SUPPORTING_WM_CHECK，shell 用 Shell1.Ready。
 * 返回 true=就绪。deadline_ms 为剩余毫秒数（由调用方循环控制）。 */
bool ming_probe_ready(ming_component comp, const ming_child *child,
                      uint64_t deadline_ms);

/* SIGTERM → 等 5s → SIGKILL（契约 2.6 副作用）。 */
void ming_stop_child(ming_child *child, unsigned grace_ms);

#endif /* MING_SESSION_PROC_H */
