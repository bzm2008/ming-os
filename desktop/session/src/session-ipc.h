/* 职责：ming-session 的简化 IPC 层 —— 当前 M2 阶段用 Unix socket +
 *       长度前缀 JSON（与 greetd-ipc 同帧格式），对外提供 os.ming.Session1
 *       的方法面（Logout / Lock / Hibernate / Suspend / Reboot / Shutdown /
 *       GetStatus / RestartComponent）。
 *
 *       ⚠ 待 M6 换成真 D-Bus（sd-bus 或 GDBus，总线名 os.ming.Session，
 *       路径 /os/ming/Session，接口 os.ming.Session1，见
 *       docs/design/ming-desktop-dbus-api.md §2）。此处的 socket 路径
 *       $XDG_RUNTIME_DIR/ming/session.sock 只是 M2 的占位实现，便于在
 *       无 dbus-daemon 的环境（容器 CI）里端到端验证方法语义。
 * 状态：M2 实现（简化 IPC）
 */
#ifndef MING_SESSION_IPC_H
#define MING_SESSION_IPC_H

#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

#define MING_SESSION_IPC_NAME "session.sock"

/* 单帧读取的超时（毫秒）。会话的 accept 之后紧跟 recv_frame，**一个连上却
 * 不发帧的客户端以前能把整个监督循环挂死**（supervise_once 永不执行 →
 * 组件崩溃不再重启）。现在 recv_frame 用 poll() 等数据，超时就放弃该连接。
 * 500ms 足够本机正常客户端（shell/settings/dock）发完一帧，又远短于
 * 监督周期（10s），不会让一次坏连接拖过一个监督周期。 */
#define MING_SESSION_IPC_READ_TIMEOUT_MS 500

/* recv_frame 的失败原因（供调用方记日志：超时与对端断开要能区分开）。 */
typedef enum {
    MING_IPC_RECV_OK = 0,
    MING_IPC_RECV_ERROR,        /* read/poll 真错误 */
    MING_IPC_RECV_TIMEOUT,      /* poll 超时：对端连上但不发帧 */
    MING_IPC_RECV_PEER_CLOSED,  /* 对端在发完一帧前就关了 */
    MING_IPC_RECV_BAD_FRAME,    /* 长度前缀非法（0 或 > 4MiB） */
    MING_IPC_RECV_NOMEM,
} ming_ipc_recv_status;

/* 带失败原因与超时的读帧。timeout_ms <= 0 时用 MING_SESSION_IPC_READ_TIMEOUT_MS。
 * 成功返回 malloc 的 payload（调用方 free）；失败返回 NULL 并写 *status_out
 * （可为 NULL）。**任何路径都不会无限阻塞。** */
char *ming_ipc_recv_frame_ex(int fd, int timeout_ms,
                             ming_ipc_recv_status *status_out);

/* GetStatus 返回的状态结构（JSON 序列化后经 IPC 下发）。 */
typedef struct {
    const char *phase;          /* "starting" | "running" | "degraded" */
    unsigned    components_up;  /* 存活子组件数 */
    unsigned    components_total;
    bool        locked;
    unsigned    restart_count_total;
} ming_session_status;

/* 方法标识。
 * 契约 §2.3 要求重启的方法名是 "reboot"，而历史 IPC 线一直用 "restart"。
 * 两者是**同一个方法**：MING_METHOD_RESTART 保留为 MING_METHOD_REBOOT 的
 * 别名（同值），解析层同时接受 "reboot" 与 "restart" 两个字符串。 */
typedef enum {
    MING_METHOD_NONE = 0,
    MING_METHOD_LOGOUT,
    MING_METHOD_LOCK,
    MING_METHOD_HIBERNATE,
    MING_METHOD_SUSPEND,        /* 契约 §2.5：login1 Suspend */
    MING_METHOD_REBOOT,         /* 契约 §2.3：login1 Reboot（IPC 名 "reboot"） */
    MING_METHOD_RESTART = MING_METHOD_REBOOT, /* 别名：IPC 名 "restart" */
    MING_METHOD_SHUTDOWN,       /* 契约 §2.4：login1 PowerOff */
    MING_METHOD_RESTART_COMPONENT,
    MING_METHOD_GET_STATUS,
    MING_METHOD_PING,
} ming_ipc_method;

/* 解析一行 JSON 请求（无长度前缀，层内已解包）→ 方法。
 * 非法/未知 → MING_METHOD_NONE。component 参数只对
 * MING_METHOD_RESTART_COMPONENT 有意义，其余置 NULL。 */
ming_ipc_method ming_ipc_parse_request(const char *json, char *component_buf,
                                       size_t buf_len);

/* 组装响应 JSON（成功）：status 可为 NULL（非 GetStatus 时）。 */
/* 返回 malloc 出的字符串，调用方 free。 */
char *ming_ipc_format_ok(const ming_session_status *status);
/* 组装错误响应（契约错误名 os.ming.Error.<Name>）。 */
char *ming_ipc_format_error(const char *error_name, const char *message);

/* 帧格式：32 位本机字节序长度 + payload（与 greetd-ipc 一致，便于工具复用）。
 * 写一帧；成功返回 0。 */
int ming_ipc_send_frame(int fd, const char *payload);
/* 读一帧；返回 malloc 的 payload（调用方 free），失败返回 NULL。
 * 走 ming_ipc_recv_frame_ex，带 MING_SESSION_IPC_READ_TIMEOUT_MS 超时，
 * 因此不会因为对端不发帧而永久阻塞。 */
char *ming_ipc_recv_frame(int fd);

#endif /* MING_SESSION_IPC_H */
