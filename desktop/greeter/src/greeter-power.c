/* 职责：greeter 关机/重启请求的实现（见 greeter-power.h 的契约说明）。
 *       纯 POSIX + 纯逻辑，**不依赖 GTK/GLib** —— 这样它既能在 macOS 上做
 *       类型检查，也能在容器里被真单测覆盖（main.c 做不到，见 meson.build 注释）。
 * 状态：M2 修复
 */
#define _POSIX_C_SOURCE 200809L

#include "greeter-power.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

/* ------------------------------------------------------------------ */
/* 常量表                                                              */
/* ------------------------------------------------------------------ */

#define TOKEN_SHUTDOWN "shutdown"
#define TOKEN_REBOOT   "reboot"

const char *greeter_power_kind_token(greeter_power_kind kind)
{
    switch (kind) {
    case GREETER_POWER_SHUTDOWN: return TOKEN_SHUTDOWN;
    case GREETER_POWER_REBOOT:   return TOKEN_REBOOT;
    default:                     return NULL;
    }
}

const char *greeter_power_kind_word(greeter_power_kind kind)
{
    switch (kind) {
    case GREETER_POWER_SHUTDOWN: return "关机";
    case GREETER_POWER_REBOOT:   return "重启";
    default:                     return NULL;
    }
}

/* ------------------------------------------------------------------ */
/* 路径构造（纯逻辑，可单测）                                            */
/* ------------------------------------------------------------------ */

int greeter_power_request_path(const char *base_dir, greeter_power_kind kind,
                               char *buf, size_t cap)
{
    if (buf == NULL || cap == 0)
        return -1;
    buf[0] = '\0';
    if (base_dir == NULL || base_dir[0] == '\0')
        return -1;
    const char *token = greeter_power_kind_token(kind);
    if (token == NULL)
        return -1;

    /* 吃掉末尾多余的 '/'："/run/ming/" 与 "/run/ming" 必须等价，
     * 否则会拼出 "/run/ming//greeter-..."（能工作，但日志与断言都难看）。
     * 全 '/' 的根目录保留一个 '/'，避免拼出相对路径 "greeter-..."。 */
    size_t n = strlen(base_dir);
    while (n > 1 && base_dir[n - 1] == '/')
        n--;
    if (n == 1 && base_dir[0] == '/')
        n = 1;

    int need = snprintf(buf, cap, "%.*s/greeter-%s-request", (int)n, base_dir, token);
    if (need < 0 || (size_t)need >= cap) {
        buf[0] = '\0';
        return -1;
    }
    return 0;
}

int greeter_power_tmp_path(const char *final_path, long pid, char *buf, size_t cap)
{
    if (buf == NULL || cap == 0)
        return -1;
    buf[0] = '\0';
    if (final_path == NULL || final_path[0] == '\0')
        return -1;
    if (pid < 0)
        return -1;
    int need = snprintf(buf, cap, "%s.tmp.%ld", final_path, pid);
    if (need < 0 || (size_t)need >= cap) {
        buf[0] = '\0';
        return -1;
    }
    return 0;
}

/* ------------------------------------------------------------------ */
/* 失败分类与文案                                                       */
/* ------------------------------------------------------------------ */

greeter_power_error greeter_power_classify_errno(int err)
{
    switch (err) {
    case 0:       return GREETER_POWER_ERR_NONE;
    case EACCES:
    case EPERM:   return GREETER_POWER_ERR_PERMISSION;
    case EROFS:   return GREETER_POWER_ERR_READ_ONLY;
    case ENOSPC:
    case EDQUOT:  return GREETER_POWER_ERR_NO_SPACE;
    case ENAMETOOLONG:
                  return GREETER_POWER_ERR_PATH_TOO_LONG;
    case ENOENT:  return GREETER_POWER_ERR_NO_DIR;
    case ENOTDIR: return GREETER_POWER_ERR_NOT_A_DIR;
    default:      return GREETER_POWER_ERR_IO;
    }
}

/* 契约（dbus-api.md §0.2）：面向用户的 message 是 ≤40 字的中文短句，
 * 无术语、无堆栈、无 errno。技术细节只进 stderr / 日志。
 * 这里只给**原因**，前缀（关机/重启）由 greeter_power_failure_text 拼。 */
const char *greeter_power_error_text(greeter_power_error err)
{
    switch (err) {
    case GREETER_POWER_ERR_NONE:
        return "";
    case GREETER_POWER_ERR_INVALID_KIND:
        return "请求类型无效";
    case GREETER_POWER_ERR_PATH_TOO_LONG:
        return "请求路径过长";
    case GREETER_POWER_ERR_NO_DIR:
        return "无法创建请求目录";
    case GREETER_POWER_ERR_NOT_A_DIR:
        return "请求位置被占用";
    case GREETER_POWER_ERR_UNSAFE_DIR:
        return "请求目录不安全";
    case GREETER_POWER_ERR_PERMISSION:
        return "权限不足，请联系管理员";
    case GREETER_POWER_ERR_READ_ONLY:
        return "系统分区只读";
    case GREETER_POWER_ERR_NO_SPACE:
        return "磁盘空间不足";
    case GREETER_POWER_ERR_IO:
    default:
        return "无法记录请求";
    }
}

/* 把 src 拷进 buf，必要时在 **UTF-8 字符边界**上截断。
 * 直接 snprintf 截断会把一个汉字劈成两半，屏幕上显示成 "重启\uFFFD"（乱码）——
 * 对一个"必须让用户看懂"的失败提示来说，这比空串好不了多少。 */
static void copy_utf8_truncated(const char *src, char *buf, size_t cap)
{
    if (buf == NULL || cap == 0)
        return;
    size_t len = strlen(src);
    if (len < cap) {
        memcpy(buf, src, len + 1);
        return;
    }
    /* 预留 1 字节给 '\0'，然后回退到最近的字符起始字节。 */
    size_t n = cap - 1;
    while (n > 0 && ((unsigned char)src[n] & 0xC0) == 0x80)
        n--;
    if (n == 0) {
        /* cap < 4：连一个 3 字节的汉字都放不下。退回一个可见的 ASCII 占位，
         * 而不是空串 —— 空串就是用户视角的静默失败，这是本缺陷的原始症状。
         * 调用方应使用 >= 64 字节的缓冲（main.c 用 256）。 */
        buf[0] = '?';
        buf[1 < cap ? 1 : 0] = '\0';
        return;
    }
    memcpy(buf, src, n);
    buf[n] = '\0';
}

const char *greeter_power_failure_text(greeter_power_kind kind, greeter_power_error err,
                                       char *buf, size_t cap)
{
    if (buf == NULL || cap == 0)
        return buf;
    buf[0] = '\0';
    if (err == GREETER_POWER_ERR_NONE)
        return buf;
    const char *word = greeter_power_kind_word(kind);
    if (word == NULL)
        word = "操作";
    int need = snprintf(buf, cap, "%s失败：%s", word, greeter_power_error_text(err));
    if (need < 0 || (size_t)need >= cap) {
        /* 缓冲区不够：退成一句更短的，但仍要按 UTF-8 边界截断。 */
        char fallback[64];
        int fn = snprintf(fallback, sizeof(fallback), "%s失败", word);
        if (fn > 0 && (size_t)fn < sizeof(fallback))
            copy_utf8_truncated(fallback, buf, cap);
        else
            copy_utf8_truncated("操作失败", buf, cap);
    }
    return buf;
}

bool greeter_power_dir_is_safe(unsigned mode)
{
    /* 只拒绝**世界可写**：/run/ming 里放的是电源请求，S_IWOTH 等于任何本地
     * 用户都能伪造一次关机。
     * 组可写（S_IWGRP）必须**放行**：真实部署里 greeter 是无特权的 `greeter`
     * 用户（FINDINGS.md:98-99），只能靠 `root:greeter 0770` 写进来。
     * 若这里拒绝组可写，无特权 greeter 永远写不进去 —— 又会退化成静默失败。 */
    return (mode & S_IWOTH) == 0;
}

bool greeter_power_dir_needs_group_write(unsigned mode)
{
    return (mode & S_IWGRP) != 0;
}

/* ------------------------------------------------------------------ */
/* 目录准备                                                             */
/* ------------------------------------------------------------------ */

greeter_power_error greeter_power_ensure_dir(const char *base_dir)
{
    if (base_dir == NULL || base_dir[0] == '\0')
        return GREETER_POWER_ERR_INVALID_KIND;

    struct stat st;
    if (stat(base_dir, &st) == 0) {
        if (!S_ISDIR(st.st_mode))
            return GREETER_POWER_ERR_NOT_A_DIR;
        if (!greeter_power_dir_is_safe((unsigned)st.st_mode))
            return GREETER_POWER_ERR_UNSAFE_DIR;
        return GREETER_POWER_ERR_NONE;
    }
    int stat_err = errno;
    if (stat_err != ENOENT) {
        /* EACCES 之类：父目录不可达，mkdir 也救不了。 */
        return greeter_power_classify_errno(stat_err);
    }

    /* 不存在 → 用 0700 建出来。
     * 部署形态（重要）：
     *   · greetd 以 root 起 greeter（config.toml 未指定 user）→ 这里成功。
     *   · 若配置成无特权 `greeter` 用户（FINDINGS.md:98-99 描述的真实部署），
     *     本调用会 EACCES —— 打包侧必须预建 `/run/ming` 0770 root:greeter。
     *     届时本函数会走上面的 stat 分支（目录已存在），组可写被放行。
     * 两种情况都不会静默：EACCES 会被分类成"权限不足，请联系管理员"。 */
    if (mkdir(base_dir, 0700) != 0) {
        int mk_err = errno;
        if (mk_err == EEXIST) {
            /* 竞态：别人刚建好，按已存在再判一次安全性。 */
            if (stat(base_dir, &st) != 0)
                return greeter_power_classify_errno(errno);
            if (!S_ISDIR(st.st_mode))
                return GREETER_POWER_ERR_NOT_A_DIR;
            if (!greeter_power_dir_is_safe((unsigned)st.st_mode))
                return GREETER_POWER_ERR_UNSAFE_DIR;
            return GREETER_POWER_ERR_NONE;
        }
        return greeter_power_classify_errno(mk_err);
    }
    return GREETER_POWER_ERR_NONE;
}

/* ------------------------------------------------------------------ */
/* 原子提交                                                             */
/* ------------------------------------------------------------------ */

/* 把目录项落盘：rename 之后必须 fsync 目录，否则断电后文件可能消失。 */
static int fsync_dir(const char *dir)
{
    int fd = open(dir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0)
        return -1;
    int rc = fsync(fd);
    int saved = errno;
    close(fd);
    errno = saved;
    return rc;
}

static int write_all(int fd, const char *buf, size_t len)
{
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, buf + off, len - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            return -1;
        }
        if (n == 0) {
            errno = EIO;
            return -1;
        }
        off += (size_t)n;
    }
    return 0;
}

greeter_power_error greeter_power_submit(greeter_power_kind kind, const char *base_dir,
                                         char *out_path, size_t out_cap)
{
    if (out_path != NULL && out_cap > 0)
        out_path[0] = '\0';

    const char *token = greeter_power_kind_token(kind);
    if (token == NULL)
        return GREETER_POWER_ERR_INVALID_KIND;
    const char *dir = (base_dir != NULL && base_dir[0] != '\0')
                          ? base_dir : GREETER_POWER_RUN_DIR;

    char final_path[256];
    if (greeter_power_request_path(dir, kind, final_path, sizeof(final_path)) != 0)
        return GREETER_POWER_ERR_PATH_TOO_LONG;
    if (out_path != NULL && out_cap > 0)
        snprintf(out_path, out_cap, "%s", final_path);

    char tmp_path[288];
    if (greeter_power_tmp_path(final_path, (long)getpid(), tmp_path, sizeof(tmp_path)) != 0)
        return GREETER_POWER_ERR_PATH_TOO_LONG;

    greeter_power_error derr = greeter_power_ensure_dir(dir);
    if (derr != GREETER_POWER_ERR_NONE)
        return derr;

    int fd = open(tmp_path, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
    if (fd < 0)
        return greeter_power_classify_errno(errno);

    /* 内容 = kind token + '\n'：消费者只看文件是否存在，但内容让日志能自解释。 */
    char payload[64];
    int plen = snprintf(payload, sizeof(payload), "%s\n", token);
    if (plen < 0 || (size_t)plen >= sizeof(payload)) {
        close(fd);
        unlink(tmp_path);
        return GREETER_POWER_ERR_IO;
    }

    if (write_all(fd, payload, (size_t)plen) != 0 || fsync(fd) != 0) {
        int w_err = errno;
        close(fd);
        unlink(tmp_path);
        return greeter_power_classify_errno(w_err);
    }
    if (close(fd) != 0) {
        int c_err = errno;
        unlink(tmp_path);
        return greeter_power_classify_errno(c_err);
    }

    /* 原子替换：读者要么看到旧文件，要么看到完整的新文件，绝不看到半截。 */
    if (rename(tmp_path, final_path) != 0) {
        int r_err = errno;
        unlink(tmp_path);
        return greeter_power_classify_errno(r_err);
    }
    if (fsync_dir(dir) != 0) {
        /* 文件已经在位且内容完整，只是"改名"这件事可能没落盘。
         * 对电源请求而言这仍然是成功（消费者读的是目录项），只记日志。 */
        fprintf(stderr, "ming-greeter: power request: fsync(%s) failed: %s\n",
                dir, strerror(errno));
    }
    return GREETER_POWER_ERR_NONE;
}

/* ------------------------------------------------------------------ */
/* 状态机（纯逻辑，可单测）                                              */
/* ------------------------------------------------------------------ */

greeter_power_state greeter_power_next_state(greeter_power_state state,
                                             greeter_power_event event)
{
    switch (event) {
    case GREETER_POWER_EV_CLICKED:
        /* 任何状态点击（含失败后重试、超时后重试）都回到"等系统响应"。
         * 已经在 PENDING 时重复点击也保持 PENDING —— 按钮此时已禁用，
         * 这里只是防御性兜底，不允许把状态打回 IDLE。 */
        return GREETER_POWER_PENDING;
    case GREETER_POWER_EV_SUBMITTED:
        /* 请求写成功。IDLE 收到是防御（不该发生），也按 PENDING 处理。 */
        if (state == GREETER_POWER_IDLE || state == GREETER_POWER_PENDING)
            return GREETER_POWER_PENDING;
        return state;
    case GREETER_POWER_EV_FAILED:
        return GREETER_POWER_FAILED;
    case GREETER_POWER_EV_TIMEOUT:
        /* 只有"真的在等"才可能超时；其余状态收到迟到超时不得改变结论。 */
        if (state == GREETER_POWER_PENDING)
            return GREETER_POWER_UNANSWERED;
        return state;
    default:
        return state;
    }
}

bool greeter_power_state_is_error(greeter_power_state state)
{
    return state == GREETER_POWER_FAILED || state == GREETER_POWER_UNANSWERED;
}

const char *greeter_power_pending_label(greeter_power_kind kind)
{
    switch (kind) {
    case GREETER_POWER_SHUTDOWN: return "正在关机…";
    case GREETER_POWER_REBOOT:   return "正在重启…";
    default:                     return "正在处理…";
    }
}

const char *greeter_power_unanswered_text(greeter_power_kind kind)
{
    /* 关键：把"请求已记录但没人执行"和"写入失败"分开说。
     * 这条文案存在的理由就是原缺陷 —— 静默无操作。 */
    switch (kind) {
    case GREETER_POWER_SHUTDOWN:
        return "关机请求已记录，但系统没有响应。请长按电源键关机。";
    case GREETER_POWER_REBOOT:
        return "重启请求已记录，但系统没有响应。请长按电源键重启。";
    default:
        return "系统没有响应，请长按电源键。";
    }
}

bool greeter_power_should_timeout(unsigned long long elapsed_ms)
{
    return elapsed_ms >= (unsigned long long)GREETER_POWER_RESPONSE_TIMEOUT_MS;
}
