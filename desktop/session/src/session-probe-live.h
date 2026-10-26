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

#include "session-restore.h"   /* B20：ming_session_state（快照的数据结构） */

/* 简化 IPC 探针：$XDG_RUNTIME_DIR/ming/<component_name>.sock 存在且
 * ping 回 {"result":"ok"}。diag 写入失败原因（诊断日志用）。 */
bool ming_live_probe_ipc_ready(const char *runtime, const char *component_name,
                               char *diag, size_t diag_len);

/* WM 探针：xcb 读 root 的 _NET_SUPPORTING_WM_CHECK（非 0）且指向窗口的
 * _NET_WM_NAME == "ming-wm"。构建时无 libxcb 则恒 false（diag 说明），
 * 调用方退化为存活 settle。 */
bool ming_live_probe_wm_ready(char *diag, size_t diag_len);

/* B23：桌面上**是否已经有**窗口管理器在跑（不管是谁）。
 * 判据：root 的 _NET_SUPPORTING_WM_CHECK 非 0，或 WM_S0 选择有 owner。
 * 会话在启动 ming-wm **之前**用它决定要不要带 --replace（契约 §3 第 5 步
 * 「启动 ming-wm（--replace 若已有）」）：不带的话新 WM 会撞
 * EXIT_ALREADY_WM → D1 → minimal 也起不来 → 有窗口、无装饰的裸 X。
 * 无 libxcb 的构建恒返回 false（保守：不接管，按原路径启动）。 */
bool ming_live_probe_wm_occupied(char *diag, size_t diag_len);

/* B20：采集当前会话的快照（契约 §4.1 的 workspaces / displays / windows）。
 * 只填这三个部分，调用方已填的 schema_version / saved_at / saved_reason /
 * session_id 原样保留。返回 true = 至少连上了 X；false = 连不上（diag 说明），
 * 此时 session.json 仍会被写（工作区记默认值、窗口表为空）——
 * 契约 §4.3 要求的是"写"，不是"写全"。
 *
 * 无 libxcb 的构建恒返回 false 且不填任何字段（会话日志里会明说）。 */
bool ming_live_collect_snapshot(ming_session_state *st, char *diag,
                                size_t diag_len);

#endif /* MING_SESSION_PROBE_LIVE_H */
