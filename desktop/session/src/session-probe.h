/* 职责：ming-session 就绪探测的**纯逻辑判据层**（可单测、不碰真进程 / X）。
 *       把 ming_probe_ready 里"给什么输入该判 ready"的规则抽出来：
 *       - 全局衰减 / settle 期限的判定
 *       - IPC ping 通道的判定
 *       - WM 探测字节包的判定（字节解析逻辑与 xcb 解耦，纯逻辑可测）
 *       依赖系统资源（xcb / socket / 进程存活）的探针在 session-probe-live.c。
 * 契约：docs/design/ming-desktop-ipc-summary.md §3（启动顺序）、§4（降级矩阵）
 * 状态：P0 修复（de-ming-2650：就绪探测恒真 → 真实判据）
 */
#ifndef MING_SESSION_PROBE_H
#define MING_SESSION_PROBE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "session-launch.h"

/* "进程存活超过一个探测周期"的判 settle 时长（毫秒）。
 * exec 失败的子进程会 _exit(127)，正常都在 300ms 内退出——超过此时长
 * 仍存活才承认"至少没立刻死"，用于没有更强判据的组件。 */
#define MING_PROBE_SETTLE_MS 300

/* WM 身份判据：_NET_SUPPORTING_WM_CHECK 指向的窗口其 _NET_WM_NAME 必须等于它。 */
#define MING_PROBE_WM_NAME "ming-wm"

/* ------------------------------------------------------------------ */
/* 纯逻辑：settle 判定                                                  */
/* ------------------------------------------------------------------ */

/* child 自 spawn 起已存活 elapsed_ms：超过一个探测周期（且仍在运行）
 * 才算通过存活判据。失败（exec 127）应在 settle 期内被 reap 发现。 */
bool ming_probe_settle_ok(uint64_t elapsed_ms);

/* ------------------------------------------------------------------ */
/* 纯逻辑：IPC ping 判定                                                */
/* ------------------------------------------------------------------ */

/* 组装 $XDG_RUNTIME_DIR/ming/<name>.sock 的路径。
 * name 为组件名；runtime 为 NULL 时回退 "/tmp"（与 ipc_listen 一致）。
 * 成功写 buf（ Always NUL 结尾）返回 buf；runtime 与 name 任意缺失返回 NULL。 */
char *ming_probe_sock_path(char *buf, size_t buf_len, const char *runtime,
                           const char *name);

/* IPC ping 通道判定：resp 为对端回包（NUL 结尾），往返耗时 rtt_ms 超过
 * deadline_ms 判超时失败。就绪 = 回包是 {"result":"ok"} 且未超时。 */
bool ming_probe_ipc_verdict(const char *resp, int rtt_ms, int deadline_ms);

/* ------------------------------------------------------------------ */
/* 纯逻辑：WM _NET_SUPPORTING_WM_CHECK 探测字节包判定                     */
/* ------------------------------------------------------------------ */

/* wm_probe_result：live 探针（xcb）把读到的原始字节交给这里下结论。 */
typedef struct {
    bool     present;        /* 读到了 _NET_SUPPORTING_WM_CHECK（非 0 窗口 id） */
    bool     name_matches;   /* 读到了指向窗口的 _NET_WM_NAME                    */
    uint32_t check_window;   /* SUPPORTING_WM_CHECK 值（诊断日志用）              */
    char     wm_name[64];    /* 指向窗口的 _NET_WM_NAME（NUL 结尾）               */
} ming_wm_probe_result;

/* 判定一个 WM 探测结果包：present 且 name_matches 且名字 == "ming-wm"。 */
bool ming_probe_wm_verdict(const ming_wm_probe_result *r);

#endif /* MING_SESSION_PROBE_H */
