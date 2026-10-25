/* 职责：ming-session 就绪探针（依赖真实系统资源的部分）的接口。
 *       纯逻辑判据在 session-probe.h；这里只暴露"真探"入口：
 *       - ming_live_probe_ipc_ready：unix socket 存在且 ping 通
 *       - ming_live_probe_wm_ready：xcb 读 _NET_SUPPORTING_WM_CHECK + _NET_WM_NAME
 * 状态：P0 修复（de-ming-2650）
 */
#ifndef MING_SESSION_PROBE_LIVE_H
#define MING_SESSION_PROBE_LIVE_H

#include <stddef.h>
#include <stdbool.h>

/* 简化 IPC 探针：$XDG_RUNTIME_DIR/ming/<component_name>.sock 存在且
 * ping 回 {"result":"ok"}。diag 写入失败原因（诊断日志用）。 */
bool ming_live_probe_ipc_ready(const char *runtime, const char *component_name,
                               char *diag, size_t diag_len);

/* WM 探针：xcb 读 root 的 _NET_SUPPORTING_WM_CHECK（非 0）且指向窗口的
 * _NET_WM_NAME == "ming-wm"。构建时无 libxcb 则恒 false（diag 说明），
 * 调用方退化为存活 settle。 */
bool ming_live_probe_wm_ready(char *diag, size_t diag_len);

#endif /* MING_SESSION_PROBE_LIVE_H */
