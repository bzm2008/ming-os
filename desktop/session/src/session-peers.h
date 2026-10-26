/* 职责：会话内调用方识别（契约 §0.5）—— "会话内允许的 PID 集合" 的
 *       增删 / 序列化 / 解析，以及 uid+pid **双条件**授权判定。
 *       本文件的"集合层"与"判定层"是**纯逻辑**：不碰 socket、不碰
 *       SO_PEERCRED、不碰 getuid()/getpid()（会话 uid 与自身 pid 由调用方
 *       传入）→ 可在无 Linux 的机器上单测。
 *       "文件层"（allowed-peers 的原子写 / 读 / unlink）放在同一文件末尾，
 *       单独一段，只有那一小段做真实文件 IO。
 *
 * 契约：docs/design/ming-desktop-dbus-api.md §0.5（第 94-99 行）：
 *   - 会话内调用方识别：比较 GetConnectionUnixProcessID(sender) 与会话内
 *     允许的 PID 集合（由 ming-session 维护并写入
 *     /run/user/<uid>/ming/allowed-peers，模式 0600）。
 *     **不**使用"谁在总线上"这种弱校验。
 *   - token 是一次性凭证（另一层，见 TOKEN-DESIGN.md，本轮不实现）。
 *
 * 文件格式（本实现选定，可靠解析优先）：
 *   每行一个十进制 pid + '\n'。空行忽略。禁止其它字符（不做注释语法：
 *   注释只会给解析器增加歧义面）。重复行在解析时去重。
 *
 * 状态：M2 实现（P1-1 强化：uid 闸门 → uid + pid 双条件）
 */
#ifndef MING_SESSION_PEERS_H
#define MING_SESSION_PEERS_H

#include <stdbool.h>
#include <stddef.h>
#include <sys/types.h>

/* pid 上界：Linux PID_MAX_LIMIT = 4 * 1024 * 1024（4194304）。
 * 超出即视为畸形输入（不是"截断到上界"——静默截断会把两个不同的 pid
 * 折叠成同一个，正是授权判断最怕的那类 bug）。 */
#define MING_PEER_PID_MAX 4194304L

/* 集合容量硬上限：会话的组件数是个位数到几十，4096 已经极宽松。
 * 有上限才能保证畸形/超长输入不会把内存吃光。 */
#define MING_PEER_SET_MAX 4096

typedef struct {
    pid_t *pids;    /* 无序、无重复（集合语义） */
    size_t len;
    size_t cap;
} ming_peer_set;

/* 生命周期。init 后集合为空，可安全 free（幂等）。 */
void ming_peer_set_init(ming_peer_set *s);
/* 清空但保留已分配的内存（解析失败/会话重启时复用）。 */
void ming_peer_set_clear(ming_peer_set *s);
void ming_peer_set_free(ming_peer_set *s);

/* 加入一个 pid。
 * 返回 0 = 新加入；1 = 已在集合里（幂等，不重复存）；-1 = 非法 pid
 * （<=0 或 > MING_PEER_PID_MAX）或内存不足 / 超过 MING_PEER_SET_MAX。 */
int ming_peer_set_add(ming_peer_set *s, pid_t pid);

/* 移除一个 pid。
 * 返回 0 = 已移除；1 = 本来就不在（幂等）；-1 = 非法 pid 或 s == NULL。 */
int ming_peer_set_remove(ming_peer_set *s, pid_t pid);

/* 成员判定。非法 pid / NULL 集合一律 false（**不存在"默认放行"的分支**）。 */
bool ming_peer_set_contains(const ming_peer_set *s, pid_t pid);

size_t ming_peer_set_count(const ming_peer_set *s);

/* 序列化为文件内容（malloc，调用方 free）：每行 "<十进制 pid>\n"，
 * 空集合返回空字符串（不是 NULL）。失败返回 NULL。 */
char *ming_peer_set_serialize(const ming_peer_set *s);

/* 解析文件内容进 s（**先清空 s**）。
 * 返回 0 = 成功；-1 = 畸形（非数字 / 越界 / 行内多余字符 / 空指针）。
 * 畸形时 s 保持**空集合**——即"解析不出来 = 谁都不允许"，与 fail-closed
 * 一致（绝不能因为解析失败而退化成 uid-only 的弱校验）。 */
int ming_peer_set_parse(ming_peer_set *s, const char *text);

/* ------------------------------------------------------------------ */
/* 授权判定（纯逻辑：uid + pid 双条件）                                 */
/* ------------------------------------------------------------------ */

typedef enum {
    MING_PEER_AUTH_OK = 0,
    MING_PEER_AUTH_NOT_SESSION_USER,   /* uid 不是会话所有者也不是 root */
    MING_PEER_AUTH_NOT_IN_ALLOWED_SET, /* uid 对，但 pid 不在会话允许集合里 */
    MING_PEER_AUTH_BAD_CRED,           /* 凭据本身非法（pid <= 0 / set == NULL） */
} ming_peer_auth;

/* 契约 §0.5 的判定，**两个条件都要满足**：
 *   1. peer_uid == session_uid（或 peer_uid == 0：root 运维/取证）
 *   2. peer_pid 在 allowed 集合里（root 例外；会话自身 self_pid 也视为在集合里）
 *
 * 为什么"本进程 pid"要显式放行：会话自己的测试客户端/自检路径是同 uid 的
 * 兄弟进程，但它们由 ming-session 自己 fork（spawn_tracked 会把 pid 加进
 * 集合）；而 ming-session **本进程**从不进集合（它不是自己的子进程），
 * 若不留 self 分支，会话自身的自检调用会被自己拒掉。
 *
 * 明确不做的事：**没有**"uid 相同就放行"的分支 —— 那正是契约点名排除的
 * 弱校验（同 uid 的任意进程都能调 logout/shutdown）。
 * session_uid / self_pid 由调用方传入（不在此处调 getuid()/getpid()），
 * 这样单测可以给出确定的取值。 */
ming_peer_auth ming_peer_authorize(uid_t peer_uid, pid_t peer_pid,
                                   uid_t session_uid, pid_t self_pid,
                                   const ming_peer_set *allowed);

/* 判定结果的稳定字符串（日志用）。 */
const char *ming_peer_auth_str(ming_peer_auth a);

/* ------------------------------------------------------------------ */
/* 文件层：$XDG_RUNTIME_DIR/ming/allowed-peers（0600，原子写）           */
/* ------------------------------------------------------------------ */

/* 原子写：写 "<path>.tmp"（O_NOFOLLOW，0600）→ fsync → rename → fsync 目录。
 * 返回 0 成功；-1 失败（已尽力清掉 .tmp，绝不留半截文件顶替正式文件）。
 * 失败**不会**降级成"用别的路径"或"用别的校验"——调用方的处理见 main.c
 * 的 peers_persist()。 */
int ming_peer_set_write_atomic(const char *path, const ming_peer_set *s);

/* 读并校验：必须是本用户所有、模式 0600 的**普通文件**（拒符号链接）。
 * 返回 0 成功（s 为文件内容）；-1 不存在/不可信/畸形（s 为空集合）。
 * 供测试与将来跨服务校验用；会话自身以内存集合为准（见 main.c）。 */
int ming_peer_set_read_file(const char *path, ming_peer_set *s);

/* 删除文件（会话退出时调用）。返回 0 已删除或本来就不存在；-1 其它错误。 */
int ming_peer_set_unlink(const char *path);

#endif /* MING_SESSION_PEERS_H */
