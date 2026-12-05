/* 职责：XDG Autostart 执行层的实现（见 session-autostart-run.h）。
 *       这里只做"目录扫描 + 读文件 + fork/exec"；"该不该起"全部委托给
 *       session-autostart.c 的纯函数，便于单测。
 * 契约：https://specifications.freedesktop.org/autostart-spec/
 * 状态：26.5.0 新增（startup_apps 阶段从空壳改为真实现）
 */
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE

#include "session-autostart-run.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

/* .desktop 文件大小上限：真实条目都在几 KB 内；超过即视为异常并跳过。 */
#define AUTOSTART_FILE_MAX (64 * 1024)
/* 单次扫描最多处理的条目数（防御性上限，正常机器 10~40 条）。 */
#define AUTOSTART_MAX_ENTRIES 256

typedef struct {
    char name[MING_AUTOSTART_NAME_MAX];
    char path[MING_AUTOSTART_PATH_MAX];
    bool used;
} autostart_slot;

/* ------------------------------------------------------------------ */
/* 默认目录表                                                          */
/* ------------------------------------------------------------------ */

static void join_path(char *out, size_t cap, const char *base, const char *leaf)
{
    if (base == NULL || base[0] == '\0') {
        out[0] = '\0';
        return;
    }
    if (base[strlen(base) - 1] == '/')
        snprintf(out, cap, "%s%s", base, leaf);
    else
        snprintf(out, cap, "%s/%s", base, leaf);
}

static bool dir_already(char dirs[][MING_AUTOSTART_PATH_MAX], size_t n,
                        const char *cand)
{
    for (size_t i = 0; i < n; i++) {
        if (strcmp(dirs[i], cand) == 0)
            return true;
    }
    return false;
}

size_t ming_autostart_default_dirs(char dirs[][MING_AUTOSTART_PATH_MAX],
                                   size_t cap)
{
    if (dirs == NULL || cap == 0)
        return 0;

    size_t n = 0;
    /* 1. 系统级（优先级最低）。 */
    if (n < cap)
        snprintf(dirs[n++], MING_AUTOSTART_PATH_MAX, "/etc/xdg/autostart");

    /* 2. $XDG_CONFIG_DIRS/autostart（未设置时默认 /etc/xdg，已含在上一步）。 */
    const char *cfg_dirs = getenv("XDG_CONFIG_DIRS");
    if (cfg_dirs != NULL && cfg_dirs[0] != '\0') {
        char tmp[512];
        snprintf(tmp, sizeof(tmp), "%s", cfg_dirs);
        char *save = NULL;
        for (char *tok = strtok_r(tmp, ":", &save); tok != NULL;
             tok = strtok_r(NULL, ":", &save)) {
            char cand[MING_AUTOSTART_PATH_MAX];
            join_path(cand, sizeof(cand), tok, "autostart");
            if (cand[0] != '\0' && !dir_already(dirs, n, cand) && n < cap)
                snprintf(dirs[n++], MING_AUTOSTART_PATH_MAX, "%s", cand);
        }
    }

    /* 3. $XDG_CONFIG_HOME/autostart（默认 ~/.config/autostart，优先级最高）。 */
    const char *cfg_home = getenv("XDG_CONFIG_HOME");
    char cand[MING_AUTOSTART_PATH_MAX];
    if (cfg_home != NULL && cfg_home[0] != '\0') {
        join_path(cand, sizeof(cand), cfg_home, "autostart");
    } else {
        const char *home = getenv("HOME");
        char base[512];
        join_path(base, sizeof(base), home ? home : "/root", ".config");
        join_path(cand, sizeof(cand), base, "autostart");
    }
    if (cand[0] != '\0' && !dir_already(dirs, n, cand) && n < cap)
        snprintf(dirs[n++], MING_AUTOSTART_PATH_MAX, "%s", cand);

    return n;
}

/* ------------------------------------------------------------------ */
/* TryExec 的真实判定                                                  */
/* ------------------------------------------------------------------ */

static bool is_executable(const char *path)
{
    return path != NULL && path[0] != '\0' && access(path, X_OK) == 0;
}

static bool tryexec_exists(const char *path, void *user)
{
    (void)user;
    if (path == NULL || path[0] == '\0')
        return false;
    if (strchr(path, '/') != NULL)
        return is_executable(path);   /* 含斜杠：按路径直接判 */

    /* 不含斜杠：按 PATH 搜索（与 execvp 语义一致）。 */
    const char *pathenv = getenv("PATH");
    if (pathenv == NULL || pathenv[0] == '\0')
        pathenv = "/usr/local/bin:/usr/bin:/bin";
    char tmp[1024];
    snprintf(tmp, sizeof(tmp), "%s", pathenv);
    char *save = NULL;
    for (char *tok = strtok_r(tmp, ":", &save); tok != NULL;
         tok = strtok_r(NULL, ":", &save)) {
        char cand[MING_AUTOSTART_PATH_MAX];
        join_path(cand, sizeof(cand), tok, path);
        if (is_executable(cand))
            return true;
    }
    return false;
}

/* ------------------------------------------------------------------ */
/* 读文件                                                              */
/* ------------------------------------------------------------------ */

static char *read_file(const char *path)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return NULL;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size > AUTOSTART_FILE_MAX) {
        close(fd);
        return NULL;
    }
    size_t cap = (size_t)st.st_size + 1;
    char *buf = malloc(cap + 1);
    if (buf == NULL) {
        close(fd);
        return NULL;
    }
    size_t got = 0;
    while (got < cap) {
        ssize_t r = read(fd, buf + got, cap - got);
        if (r < 0) {
            if (errno == EINTR)
                continue;
            free(buf);
            close(fd);
            return NULL;
        }
        if (r == 0)
            break;
        got += (size_t)r;
    }
    buf[got] = '\0';
    close(fd);
    return buf;
}

/* ------------------------------------------------------------------ */
/* 扫描：同名条目由后面的目录覆盖前面的                                 */
/* ------------------------------------------------------------------ */

static bool has_desktop_suffix(const char *name)
{
    size_t n = strlen(name);
    return n > 8 && strcmp(name + n - 8, ".desktop") == 0;
}

static void scan_dir(autostart_slot *slots, size_t *count, const char *dir)
{
    DIR *d = opendir(dir);
    if (d == NULL) {
        /* 目录不存在是正常的（干净 HOME / 无系统级 autostart）——不报错。 */
        return;
    }
    struct dirent *de;
    while ((de = readdir(d)) != NULL) {
        if (de->d_name[0] == '.')
            continue;
        if (!has_desktop_suffix(de->d_name))
            continue;
        if (strlen(de->d_name) >= MING_AUTOSTART_NAME_MAX)
            continue;

        char path[MING_AUTOSTART_PATH_MAX];
        join_path(path, sizeof(path), dir, de->d_name);
        struct stat st;
        if (stat(path, &st) != 0 || !S_ISREG(st.st_mode))
            continue;

        /* 同名：后扫描的目录覆盖前者（spec 的优先级规则）。 */
        bool replaced = false;
        for (size_t i = 0; i < *count; i++) {
            if (slots[i].used && strcmp(slots[i].name, de->d_name) == 0) {
                snprintf(slots[i].path, sizeof(slots[i].path), "%s", path);
                replaced = true;
                break;
            }
        }
        if (replaced)
            continue;
        if (*count >= AUTOSTART_MAX_ENTRIES)
            continue;
        autostart_slot *s = &slots[*count];
        size_t name_len = strlen(de->d_name);
        /* The bound above makes this copy provably safe and preserves the
         * reject-on-overlong policy instead of silently truncating names. */
        memcpy(s->name, de->d_name, name_len + 1);
        snprintf(s->path, sizeof(s->path), "%s", path);
        s->used = true;
        (*count)++;
    }
    closedir(d);
}

/* ------------------------------------------------------------------ */
/* fork + exec 一个条目                                                */
/* ------------------------------------------------------------------ */

/* 返回 0 = 已启动（含"延迟启动"）；-1 = 启动失败（原因写进 err）。
 * 用 close-on-exec 管道确认 exec 是否真的成功：exec 成功时 fd 被内核关闭，
 * 父进程立刻读到 EOF；exec 失败时子进程把 errno 写回，父进程据此记 warn。
 * 关键点：写端必须 O_CLOEXEC，否则 exec 后 fd 仍开着，父进程会**阻塞到
 * 子进程退出**——那就等于用 autostart 卡住整个会话启动。
 * pid_out：成功时写子进程 pid（可为 NULL）。契约 §0.5 要用它把 autostart
 * 条目加进 allowed-peers 的 PID 集合。 */
static int spawn_entry(const ming_autostart_entry *e, const char *desktop,
                       const char *session, char *err, size_t err_len,
                       pid_t *pid_out)
{
    char buf[MING_AUTOSTART_EXEC_MAX];
    char *argv[MING_AUTOSTART_MAX_ARGS + 1];
    char diag[96] = "";
    int argc = ming_autostart_build_argv(e->exec, buf, sizeof(buf), argv,
                                        MING_AUTOSTART_MAX_ARGS + 1, diag,
                                        sizeof(diag));
    if (argc < 1) {
        snprintf(err, err_len, "Exec unparsable (%.100s)", e->exec);
        return -1;
    }

    /* 回执管道：两端都设 close-on-exec（用 fcntl 而不是 pipe2，保持可移植）。
     * 这一步是"不阻塞会话"的关键：写端若没有 CLOEXEC，exec 成功后 fd 仍开着，
     * 父进程的 read() 会一直等到子进程退出。 */
    int pfd[2];
    if (pipe(pfd) != 0) {
        snprintf(err, err_len, "pipe: %s", strerror(errno));
        return -1;
    }
    if (fcntl(pfd[0], F_SETFD, FD_CLOEXEC) != 0
        || fcntl(pfd[1], F_SETFD, FD_CLOEXEC) != 0) {
        snprintf(err, err_len, "fcntl: %s", strerror(errno));
        close(pfd[0]);
        close(pfd[1]);
        return -1;
    }

    pid_t pid = fork();
    if (pid < 0) {
        snprintf(err, err_len, "fork: %s", strerror(errno));
        close(pfd[0]);
        close(pfd[1]);
        return -1;
    }
    if (pid == 0) {
        /* 子进程：恢复默认信号处置（会话把 SIGPIPE 设成了 SIG_IGN）。 */
        signal(SIGPIPE, SIG_DFL);
        signal(SIGTERM, SIG_DFL);
        signal(SIGINT, SIG_DFL);
        signal(SIGCHLD, SIG_DFL);
        close(pfd[0]);

        /* 契约要求：autostart 条目的环境里声明本会话的身份。 */
        if (desktop != NULL && desktop[0] != '\0')
            setenv("XDG_CURRENT_DESKTOP", desktop, 1);
        if (session != NULL && session[0] != '\0')
            setenv("DESKTOP_SESSION", session, 1);

        if (e->delay_s > 0) {
            /* 延迟在子进程里睡，绝不占用会话启动时间。
             * 先关掉回执管道：父进程立刻拿到 EOF 并继续下一条目。 */
            close(pfd[1]);
            sleep((unsigned)e->delay_s);
        }

        execvp(argv[0], argv);
        int saved = errno;
        (void)!write(pfd[1], &saved, sizeof(saved));
        _exit(127);
    }

    /* 父进程：读回执。EOF = exec 成功（close-on-exec 生效）；收到 errno = 失败。
     * 延迟条目已在子进程里先关闭写端，这里同样立刻得到 EOF。 */
    close(pfd[1]);
    int child_errno = 0;
    ssize_t r;
    do {
        r = read(pfd[0], &child_errno, sizeof(child_errno));
    } while (r < 0 && errno == EINTR);
    close(pfd[0]);

    if (r == (ssize_t)sizeof(child_errno)) {
        snprintf(err, err_len, "exec failed: %s", strerror(child_errno));
        int status = 0;
        (void)waitpid(pid, &status, 0);   /* 收尸，不留僵尸 */
        return -1;
    }
    if (pid_out != NULL)
        *pid_out = pid;
    return 0;
}

/* ------------------------------------------------------------------ */
/* 主流程                                                              */
/* ------------------------------------------------------------------ */

int ming_autostart_run(const ming_autostart_opts *opts)
{
    if (opts == NULL)
        return -1;

    char default_dirs[MING_AUTOSTART_MAX_DIRS][MING_AUTOSTART_PATH_MAX];
    const char *dir_ptrs[MING_AUTOSTART_MAX_DIRS];
    const char *const *dirs = opts->dirs;
    size_t ndirs = opts->ndirs;
    if (dirs == NULL || ndirs == 0) {
        /* 注意：不能把 char[][PATH] 直接强转成 const char **——
         * 那样 dirs[i] 会按指针步长（8 字节）去索引 512 字节的行，
         * 读到数组中间的内存（实测直接段错误）。必须显式建指针表。 */
        ndirs = ming_autostart_default_dirs(default_dirs, MING_AUTOSTART_MAX_DIRS);
        for (size_t i = 0; i < ndirs; i++)
            dir_ptrs[i] = default_dirs[i];
        dirs = dir_ptrs;
    }

    static autostart_slot slots[AUTOSTART_MAX_ENTRIES];
    size_t count = 0;
    for (size_t i = 0; i < ndirs && i < MING_AUTOSTART_MAX_DIRS; i++) {
        if (dirs[i] != NULL)
            scan_dir(slots, &count, dirs[i]);
    }

    /* 按文件名排序：启动顺序稳定、日志可比对（spec 未规定顺序）。 */
    for (size_t i = 0; i + 1 < count; i++) {
        for (size_t j = 0; j + 1 < count - i; j++) {
            if (strcmp(slots[j].name, slots[j + 1].name) > 0) {
                autostart_slot tmp = slots[j];
                slots[j] = slots[j + 1];
                slots[j + 1] = tmp;
            }
        }
    }

    ming_autostart_ctx ctx;
    ctx.desktop = (opts->desktop != NULL && opts->desktop[0] != '\0')
                  ? opts->desktop : MING_AUTOSTART_DESKTOP;
    ctx.tryexec = tryexec_exists;
    ctx.user = NULL;

    unsigned spawned = 0, skipped = 0, failed = 0;
    for (size_t i = 0; i < count; i++) {
        char *text = read_file(slots[i].path);
        if (text == NULL) {
            failed++;
            if (opts->log != NULL)
                opts->log("warn", slots[i].name, "spawn-failed:unreadable", opts->user);
            continue;
        }
        ming_autostart_entry e;
        bool ok = ming_autostart_parse(text, &e);
        free(text);
        if (!ok) {
            skipped++;
            if (opts->log != NULL)
                opts->log("autostart", slots[i].name,
                          "skipped:no-[Desktop Entry]", opts->user);
            continue;
        }
        size_t nlen = strlen(slots[i].name);
        if (nlen >= sizeof(e.name))
            nlen = sizeof(e.name) - 1;
        memcpy(e.name, slots[i].name, nlen);
        e.name[nlen] = '\0';

        const char *reason = NULL;
        if (ming_autostart_decide(&e, &ctx, &reason) == MING_AUTOSTART_ACTION_SKIP) {
            skipped++;
            if (opts->log != NULL) {
                char detail[96];
                snprintf(detail, sizeof(detail), "skipped:%s",
                         reason ? reason : "unknown");
                opts->log("autostart", slots[i].name, detail, opts->user);
            }
            continue;
        }

        char err[192] = "";
        pid_t child_pid = 0;
        if (spawn_entry(&e, ctx.desktop, opts->session, err, sizeof(err),
                        &child_pid) == 0) {
            spawned++;
            /* 契约 §0.5：autostart 条目是会话拉起的组件，必须进
             * allowed-peers 的 PID 集合（否则它们连 get_status 都调不通）。 */
            if (opts->on_spawn != NULL && child_pid > 0)
                opts->on_spawn(child_pid, slots[i].name, opts->user);
            if (opts->log != NULL) {
                char detail[128];
                if (e.delay_s > 0)
                    snprintf(detail, sizeof(detail), "spawned:delay=%ds", e.delay_s);
                else
                    snprintf(detail, sizeof(detail), "spawned");
                opts->log("autostart", slots[i].name, detail, opts->user);
            }
        } else {
            /* 单个条目失败只记 warn，继续下一条（绝不阻塞会话）。 */
            failed++;
            if (opts->log != NULL) {
                char detail[256];
                snprintf(detail, sizeof(detail), "spawn-failed:%s", err);
                opts->log("warn", slots[i].name, detail, opts->user);
            }
        }
    }

    if (opts->spawned_out != NULL)
        *opts->spawned_out = spawned;
    if (opts->skipped_out != NULL)
        *opts->skipped_out = skipped;
    if (opts->failed_out != NULL)
        *opts->failed_out = failed;
    return (int)spawned;
}
