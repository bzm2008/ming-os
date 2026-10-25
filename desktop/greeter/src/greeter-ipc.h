/* 职责：greetd-ipc 客户端 —— ming-greeter 与 greetd 之间的协议实现。
 *       协议（greetd-ipc(7)，已查证非猜测）：
 *         帧：<32 位本机字节序长度><UTF-8 JSON>
 *         请求：create_session{username} / post_auth_message_response{response?} /
 *               start_session{cmd[], env[]} / cancel_session
 *         响应：success / error{error_type, description} /
 *               auth_message{auth_message_type, auth_message}
 *         auth_message_type：visible | secret | info | error
 *         error_type：auth_error（可重试）| error（一般错误）
 *       socket 路径从 $GREETD_SOCK 读取。
 * 契约：docs/design/ming-desktop-ipc-summary.md（§1 greetd 段）
 * 状态：M2 实现
 */
#ifndef MING_GREETER_IPC_H
#define MING_GREETER_IPC_H

#include <stdbool.h>
#include <stddef.h>

typedef enum {
    GREETD_RESP_SUCCESS = 0,
    GREETD_RESP_AUTH_MESSAGE,
    GREETD_RESP_ERROR,
    GREETD_RESP_NONE,      /* 连接失败/EOF/解析失败 */
} greetd_resp_type;

typedef enum {
    GREETD_AUTH_VISIBLE = 0,
    GREETD_AUTH_SECRET,
    GREETD_AUTH_INFO,
    GREETD_AUTH_ERROR,
} greetd_auth_type;

typedef enum {
    GREETD_ERR_AUTH = 0,   /* auth_error：凭证错误，可重试 */
    GREETD_ERR_GENERAL,    /* error：一般错误 */
    GREETD_ERR_UNKNOWN,
} greetd_error_type;

typedef struct {
    greetd_resp_type type;
    greetd_auth_type auth_type;
    char auth_message[256];
    greetd_error_type error_type;
    char description[256];
} greetd_response;

/* 建立到 $GREETD_SOCK 的连接；返回 fd，失败 -1。 */
int greetd_connect(void);

/* 发送 create_session。成功返回 0 并把响应写入 resp。 */
int greetd_create_session(int fd, const char *username, greetd_response *resp);

/* 回答 auth_message。secret/visible 传用户输入；info/error 传 NULL/""，
 * 此时发出的 JSON **不带 response 字段**（协议要求，否则流程卡住）。
 * 返回 -1 表示没发出去（含 payload 被截断，绝不发半截 JSON）。 */
int greetd_post_auth_response(int fd, const char *response, greetd_response *resp);

/* 认证成功后请求启动会话。cmd 是 argv 数组（cmd[0]=程序名，其后每个参数一项，
 * 以 NULL 结尾）；env 为 "KEY=value" 字符串数组。
 * 返回 -1 表示 payload 超长被截断或连接失败（不会发送半截 JSON）。 */
int greetd_start_session(int fd, char *const cmd[], char *const env[],
                         greetd_response *resp);

/* 取消当前会话配置（用户点了返回/取消）。 */
int greetd_cancel_session(int fd, greetd_response *resp);

/* 便捷判定：resp 是否 auth_error（可重试）。 */
bool greetd_resp_is_auth_error(const greetd_response *resp);

#endif /* MING_GREETER_IPC_H */
