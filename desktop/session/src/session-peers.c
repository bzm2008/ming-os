/* 职责：会话内调用方识别（契约 §0.5）的实现，见 session-peers.h。
 *       前半段是**纯逻辑**（集合增删 + 序列化/解析 + 双条件判定），
 *       不碰 socket / SO_PEERCRED / getuid()，因此可在 macOS 上直接单测；
 *       后半段（peers 文件读写）是唯一做真实文件 IO 的部分。
 * 状态：M2 实现（P1-1 强化）
 */
#define _GNU_SOURCE
#define _POSIX_C_SOURCE 200809L

#include "session-peers.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

/* 可移植性垫片：O_NOFOLLOW 是 Linux/POSIX.1-2008 的标志，macOS 没有它。
 * 目标平台（Debian）有 —— 那里由内核在 open(2) 里拒绝符号链接，没有 TOCTOU
 * 窗口。没有该标志的宿主（本项目在 macOS 上做类型检查与单测）退化为
 * "lstat 判型后再 open"：行为等价（符号链接仍然被拒），只是理论上有
 * 一个极短的 TOCTOU 窗口 —— 仅存在于测试宿主，不影响产品路径。 */
#ifndef O_NOFOLLOW
#define MING_PEER_NO_O_NOFOLLOW 1
#define O_NOFOLLOW 0
#endif
#ifndef O_DIRECTORY
#define O_DIRECTORY 0
#endif

/* 以"拒绝符号链接"的语义打开路径。
 * 返回 fd；失败返回 -1 并保留 errno（EINVAL 表示目标是符号链接/非普通文件）。 */
static int open_nofollow(const char *path, int flags, mode_t mode)
{
#ifdef MING_PEER_NO_O_NOFOLLOW
    struct stat lst;
    if (lstat(path, &lst) == 0 && S_ISLNK(lst.st_mode)) {
        errno = EINVAL;
        return -1;
    }
#endif
    return open(path, flags | O_NOFOLLOW, mode);
}

/* ------------------------------------------------------------------ */
/* 集合：增 / 删 / 查 / 计数                                            */
/* ------------------------------------------------------------------ */

void ming_peer_set_init(ming_peer_set *s)
{
    if (s == NULL)
        return;
    s->pids = NULL;
    s->len = 0;
    s->cap = 0;
}

void ming_peer_set_clear(ming_peer_set *s)
{
    if (s == NULL)
        return;
    s->len = 0;   /* 保留已分配内存，供复用（解析失败/重建集合） */
}

void ming_peer_set_free(ming_peer_set *s)
{
    if (s == NULL)
        return;
    free(s->pids);
    s->pids = NULL;
    s->len = 0;
    s->cap = 0;
}

/* pid 合法性：内核 pid 一定 > 0，且不超过 PID_MAX_LIMIT。
 * 非法值一律拒绝而不是钳制 —— 钳制会把不同的 pid 折叠成同一个。 */
static bool pid_valid(pid_t pid)
{
    return pid > 0 && (long)pid <= MING_PEER_PID_MAX;
}

size_t ming_peer_set_count(const ming_peer_set *s)
{
    return s != NULL ? s->len : 0;
}

bool ming_peer_set_contains(const ming_peer_set *s, pid_t pid)
{
    if (s == NULL || s->pids == NULL || !pid_valid(pid))
        return false;
    for (size_t i = 0; i < s->len; i++) {
        if (s->pids[i] == pid)
            return true;
    }
    return false;
}

int ming_peer_set_add(ming_peer_set *s, pid_t pid)
{
    if (s == NULL || !pid_valid(pid))
        return -1;
    if (ming_peer_set_contains(s, pid))
        return 1;   /* 幂等：重复加入不产生重复项 */
    if (s->len >= MING_PEER_SET_MAX)
        return -1;  /* 硬上限：畸形输入不能把内存吃光 */
    if (s->len == s->cap) {
        size_t ncap = s->cap == 0 ? 8 : s->cap * 2;
        if (ncap > MING_PEER_SET_MAX)
            ncap = MING_PEER_SET_MAX;
        pid_t *np = realloc(s->pids, ncap * sizeof(*np));
        if (np == NULL)
            return -1;
        s->pids = np;
        s->cap = ncap;
    }
    s->pids[s->len++] = pid;
    return 0;
}

int ming_peer_set_remove(ming_peer_set *s, pid_t pid)
{
    if (s == NULL || !pid_valid(pid))
        return -1;
    for (size_t i = 0; i < s->len; i++) {
        if (s->pids[i] != pid)
            continue;
        /* 顺序无关的集合：用"尾部填补"避免 memmove 的复杂度，
         * 顺便让重复调用天然幂等。 */
        s->pids[i] = s->pids[s->len - 1];
        s->len--;
        return 0;
    }
    return 1;   /* 本来就不在 */
}

/* ------------------------------------------------------------------ */
/* 序列化 / 解析                                                        */
/* ------------------------------------------------------------------ */

char *ming_peer_set_serialize(const ming_peer_set *s)
{
    /* 每个 pid 最多 7 位十进制 + '\n'，留足余量。 */
    size_t cap = 16;
    if (s != NULL && s->len > 0)
        cap = s->len * 16;
    char *out = malloc(cap);
    if (out == NULL)
        return NULL;
    size_t off = 0;
    out[0] = '\0';
    for (size_t i = 0; s != NULL && i < s->len; i++) {
        int n = snprintf(out + off, cap - off, "%ld\n", (long)s->pids[i]);
        if (n < 0 || (size_t)n >= cap - off) {
            free(out);
            return NULL;
        }
        off += (size_t)n;
    }
    return out;
}

/* 解析一行十进制 pid。行内容必须**全是数字**且非空、不越界。
 * 不用 strtol 的宽松行为（它接受前导空白、'+'、以及"123abc"的 123），
 * 那些宽松点正是畸形输入能溜进集合的地方。 */
static int parse_pid_line(const char *line, size_t len, pid_t *out)
{
    if (len == 0 || len > 10)
        return -1;
    long v = 0;
    for (size_t i = 0; i < len; i++) {
        char c = line[i];
        if (c < '0' || c > '9')
            return -1;
        v = v * 10 + (c - '0');
        if (v > MING_PEER_PID_MAX)
            return -1;
    }
    if (v <= 0)
        return -1;
    *out = (pid_t)v;
    return 0;
}

int ming_peer_set_parse(ming_peer_set *s, const char *text)
{
    if (s == NULL || text == NULL)
        return -1;
    ming_peer_set_clear(s);
    const char *p = text;
    while (*p != '\0') {
        const char *nl = strchr(p, '\n');
        size_t len = nl != NULL ? (size_t)(nl - p) : strlen(p);
        if (len > 0) {
            /* 空行（只有 '\n'）忽略；其余任何畸形 → 整个解析失败。
             * 失败时保持空集合：解析不出来 = 谁都不允许（fail-closed），
             * 绝不退化成 uid-only 的弱校验。 */
            pid_t pid = 0;
            if (parse_pid_line(p, len, &pid) != 0) {
                ming_peer_set_clear(s);
                return -1;
            }
            (void)ming_peer_set_add(s, pid);  /* 重复行去重，不视为错误 */
        }
        if (nl == NULL)
            break;
        p = nl + 1;
    }
    return 0;
}

/* ------------------------------------------------------------------ */
/* 授权判定：uid + pid 双条件（契约 §0.5）                              */
/* ------------------------------------------------------------------ */

const char *ming_peer_auth_str(ming_peer_auth a)
{
    switch (a) {
    case MING_PEER_AUTH_OK:                  return "ok";
    case MING_PEER_AUTH_NOT_SESSION_USER:    return "not-session-user";
    case MING_PEER_AUTH_NOT_IN_ALLOWED_SET:  return "not-in-allowed-peers";
    case MING_PEER_AUTH_BAD_CRED:            return "bad-credentials";
    }
    return "unknown";
}

ming_peer_auth ming_peer_authorize(uid_t peer_uid, pid_t peer_pid,
                                   uid_t session_uid, pid_t self_pid,
                                   const ming_peer_set *allowed)
{
    /* 凭据本身不可用（SO_PEERCRED 没拿到时 cred 全 0）→ 不授权。 */
    if (peer_pid <= 0 || allowed == NULL)
        return MING_PEER_AUTH_BAD_CRED;

    /* 条件 1：uid 必须是会话所有者，或 root（运维/取证）。
     * **只有这一条不够** —— 同 uid 的任意进程都能调 logout/shutdown，
     * 正是契约明确排除的弱校验。 */
    if (peer_uid != session_uid && peer_uid != 0)
        return MING_PEER_AUTH_NOT_SESSION_USER;

    /* root 例外：契约把 root 列为运维/取证主体（与既有 uid 闸门一致）。
     * root 不受 PID 集合约束 —— 集合由用户会话维护，把 root 也算进去
     * 既无意义（root 可以改文件）也容易在重启后误拒。 */
    if (peer_uid == 0)
        return MING_PEER_AUTH_OK;

    /* 条件 2：pid 必须在会话允许集合里。会话本进程单独放行：它从不进集合
     * （不是自己的子进程），但会话自身的自检/测试客户端必须能连。 */
    if (peer_pid == self_pid)
        return MING_PEER_AUTH_OK;
    if (!ming_peer_set_contains(allowed, peer_pid))
        return MING_PEER_AUTH_NOT_IN_ALLOWED_SET;
    return MING_PEER_AUTH_OK;
}

/* ------------------------------------------------------------------ */
/* 文件层：allowed-peers 的原子写 / 读 / 删除（唯一做真实 IO 的部分）    */
/* ------------------------------------------------------------------ */

/* 把 len 字节写满。返回 0 成功。 */
static int write_full(int fd, const char *buf, size_t len)
{
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, buf + off, len - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            return -1;
        }
        if (n == 0)
            return -1;
        off += (size_t)n;
    }
    return 0;
}

/* 目录 fsync：rename 之后不 fsync 目录，崩溃时可能"文件内容新、目录项旧"。
 * 目录 fsync 失败不算致命（部分文件系统不支持），只影响断电时序。 */
static void fsync_dir_of(const char *path)
{
    char dir[1024];
    size_t n = strlen(path);
    if (n == 0 || n >= sizeof(dir))
        return;
    memcpy(dir, path, n + 1);
    char *slash = strrchr(dir, '/');
    if (slash == NULL)
        return;
    if (slash == dir)
        slash[1] = '\0';   /* 根目录 */
    else
        *slash = '\0';
    int dfd = open(dir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dfd < 0)
        return;
    (void)fsync(dfd);
    close(dfd);
}

int ming_peer_set_write_atomic(const char *path, const ming_peer_set *s)
{
    if (path == NULL || s == NULL) {
        errno = EINVAL;
        return -1;
    }
    char *body = ming_peer_set_serialize(s);
    if (body == NULL) {
        errno = ENOMEM;
        return -1;
    }

    /* 临时文件与正式文件同目录（跨文件系统 rename 会失败）。
     * O_NOFOLLOW：".tmp" 若被换成符号链接，必须失败而不是写到链接目标。 */
    char tmp[1200];
    int tn = snprintf(tmp, sizeof(tmp), "%s.tmp", path);
    if (tn < 0 || (size_t)tn >= sizeof(tmp)) {
        free(body);
        errno = ENAMETOOLONG;
        return -1;
    }

    int fd = open_nofollow(tmp,
                          O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
    if (fd < 0) {
        free(body);
        return -1;
    }
    /* 显式收紧权限并验证：不假设创建时的 mode 一定生效（umask 干扰）。
     * allowed-peers 是授权输入，世界可写就等于把授权交给任何人。 */
    if (fchmod(fd, 0600) != 0) {
        int saved = errno;
        close(fd);
        (void)unlink(tmp);
        free(body);
        errno = saved;
        return -1;
    }
    if (write_full(fd, body, strlen(body)) != 0) {
        int saved = errno;
        close(fd);
        (void)unlink(tmp);
        free(body);
        errno = saved;
        return -1;
    }
    /* 先 fsync 再 rename：rename 是原子替换，保证读方看到的是**完整**内容
     * （要么旧的、要么新的），绝不会看到半截 pid 列表。 */
    if (fsync(fd) != 0) {
        int saved = errno;
        close(fd);
        (void)unlink(tmp);
        free(body);
        errno = saved;
        return -1;
    }
    if (close(fd) != 0) {
        int saved = errno;
        (void)unlink(tmp);
        free(body);
        errno = saved;
        return -1;
    }
    if (rename(tmp, path) != 0) {
        int saved = errno;
        (void)unlink(tmp);
        free(body);
        errno = saved;
        return -1;
    }
    fsync_dir_of(path);
    free(body);
    return 0;
}

int ming_peer_set_read_file(const char *path, ming_peer_set *s)
{
    if (path == NULL || s == NULL) {
        errno = EINVAL;
        return -1;
    }
    ming_peer_set_clear(s);
    /* O_NOFOLLOW：路径被替换成符号链接时直接失败（否则会把攻击者指定的
     * 任意文件当成授权名单读进来）。 */
    int fd = open_nofollow(path, O_RDONLY | O_CLOEXEC, 0);
    if (fd < 0)
        return -1;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) ||
        st.st_uid != getuid() || (st.st_mode & 07777) != 0600 ||
        st.st_size < 0 || st.st_size > (off_t)(MING_PEER_SET_MAX * 16)) {
        close(fd);
        errno = EPERM;
        return -1;
    }
    size_t cap = (size_t)st.st_size + 1;
    char *buf = malloc(cap);
    if (buf == NULL) {
        close(fd);
        errno = ENOMEM;
        return -1;
    }
    size_t off = 0;
    while (off + 1 < cap) {
        ssize_t n = read(fd, buf + off, cap - 1 - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            free(buf);
            close(fd);
            return -1;
        }
        if (n == 0)
            break;
        off += (size_t)n;
    }
    close(fd);
    buf[off] = '\0';
    int rc = ming_peer_set_parse(s, buf);
    free(buf);
    return rc;
}

int ming_peer_set_unlink(const char *path)
{
    if (path == NULL) {
        errno = EINVAL;
        return -1;
    }
    if (unlink(path) == 0)
        return 0;
    if (errno == ENOENT)
        return 0;   /* 本来就不存在：幂等 */
    return -1;
}
