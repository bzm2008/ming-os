/* 职责：greeter-power.c 的纯逻辑单测 —— 专治「关机/重启按钮是纯空壳」这条缺陷。
 *       覆盖四类：① 请求路径构造 ② errno → 失败分类 → 用户文案
 *       ③ 目录安全性判定 ④ 状态机（含"写成功但没人处理"的超时路径）。
 *       本文件**不碰 GTK/GLib**，因此能在 macOS 与容器里直接编译运行
 *       （main.c 在本机类型检查里本来就失败，见 meson.build 的已知限制）。
 * 状态：M2 回归测试
 */
#define _POSIX_C_SOURCE 200809L
#if defined(__APPLE__)
/* macOS：_POSIX_C_SOURCE 会隐藏 mkdtemp 的声明，补一个 Darwin 扩展宏。
 * 目标平台（Debian/glibc）不需要，因此包在条件编译里。 */
#define _DARWIN_C_SOURCE 1
#endif

#include "greeter-power.h"

#include <dirent.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int g_failures;
static int g_checks;

#define CHECK(cond, ...)                                                       \
    do {                                                                       \
        g_checks++;                                                            \
        if (!(cond)) {                                                         \
            g_failures++;                                                      \
            fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__);               \
            fprintf(stderr, __VA_ARGS__);                                      \
            fprintf(stderr, "\n");                                             \
        }                                                                      \
    } while (0)

/* 校验一个字节串是合法 UTF-8（用于"截断不得劈开汉字"的断言）。 */
static int utf8_is_valid(const char *s)
{
    const unsigned char *p = (const unsigned char *)s;
    while (*p != '\0') {
        int extra;
        if (*p < 0x80) { p++; continue; }
        else if ((*p & 0xE0) == 0xC0) extra = 1;
        else if ((*p & 0xF0) == 0xE0) extra = 2;
        else if ((*p & 0xF8) == 0xF0) extra = 3;
        else return 0;
        p++;
        for (int i = 0; i < extra; i++) {
            if ((*p & 0xC0) != 0x80)
                return 0;
            p++;
        }
    }
    return 1;
}

/* 统计 UTF-8 字符数（契约：面向用户的文案 ≤40 字）。 */
static size_t utf8_len(const char *s)
{
    size_t n = 0;
    for (const unsigned char *p = (const unsigned char *)s; *p != '\0'; p++) {
        if ((*p & 0xC0) != 0x80)
            n++;
    }
    return n;
}

/* ---- 1. 请求路径构造 ---- */
static void test_request_path(void)
{
    char buf[128];

    /* 1a. 关机路径 = 原实现的意图路径，一字不差 */
    CHECK(greeter_power_request_path("/run/ming", GREETER_POWER_SHUTDOWN, buf,
                                     sizeof(buf)) == 0,
          "shutdown path build failed");
    CHECK(strcmp(buf, "/run/ming/greeter-shutdown-request") == 0,
          "shutdown path = %s", buf);
    printf("1a shutdown path: %s\n", buf);

    /* 1b. 重启路径 */
    CHECK(greeter_power_request_path("/run/ming", GREETER_POWER_REBOOT, buf,
                                     sizeof(buf)) == 0,
          "reboot path build failed");
    CHECK(strcmp(buf, "/run/ming/greeter-reboot-request") == 0,
          "reboot path = %s", buf);
    printf("1b reboot path: %s\n", buf);

    /* 1c. 末尾斜杠必须被吃掉：/run/ming/ 与 /run/ming 等价（不得拼出 //） */
    CHECK(greeter_power_request_path("/run/ming/", GREETER_POWER_SHUTDOWN, buf,
                                     sizeof(buf)) == 0,
          "trailing slash build failed");
    CHECK(strcmp(buf, "/run/ming/greeter-shutdown-request") == 0,
          "trailing slash not normalized: %s", buf);

    /* 1d. 缓冲区太小 → 失败且 buf 置空，绝不返回截断的路径 */
    char small[16];
    memset(small, 'X', sizeof(small));
    CHECK(greeter_power_request_path("/run/ming", GREETER_POWER_SHUTDOWN, small,
                                     sizeof(small)) == -1,
          "oversize path not rejected");
    CHECK(small[0] == '\0', "rejected path left garbage: %c", small[0]);

    /* 1e. 非法输入：NULL 目录 / 空目录 / 未知 kind 全部失败 */
    CHECK(greeter_power_request_path(NULL, GREETER_POWER_SHUTDOWN, buf,
                                     sizeof(buf)) == -1,
          "NULL base_dir accepted");
    CHECK(greeter_power_request_path("", GREETER_POWER_SHUTDOWN, buf,
                                     sizeof(buf)) == -1,
          "empty base_dir accepted");
    CHECK(greeter_power_request_path("/run/ming", (greeter_power_kind)99, buf,
                                     sizeof(buf)) == -1,
          "unknown kind accepted");

    /* 1f. 临时路径：<final>.tmp.<pid>，且能装进比 final 稍大的缓冲 */
    char tmp[160];
    CHECK(greeter_power_tmp_path("/run/ming/greeter-shutdown-request", 4242, tmp,
                                 sizeof(tmp)) == 0,
          "tmp path build failed");
    CHECK(strcmp(tmp, "/run/ming/greeter-shutdown-request.tmp.4242") == 0,
          "tmp path = %s", tmp);
    /* 临时文件必须与目标同目录（否则 rename 跨文件系统会 EXDEV 失败） */
    CHECK(strncmp(tmp, "/run/ming/", 10) == 0, "tmp not in same dir: %s", tmp);
    printf("1f tmp path: %s\n", tmp);
}

/* ---- 2. errno → 分类 → 用户文案 ---- */
static void test_error_classification(void)
{
    CHECK(greeter_power_classify_errno(0) == GREETER_POWER_ERR_NONE, "errno 0");
    CHECK(greeter_power_classify_errno(EACCES) == GREETER_POWER_ERR_PERMISSION, "EACCES");
    CHECK(greeter_power_classify_errno(EPERM) == GREETER_POWER_ERR_PERMISSION, "EPERM");
    CHECK(greeter_power_classify_errno(EROFS) == GREETER_POWER_ERR_READ_ONLY, "EROFS");
    CHECK(greeter_power_classify_errno(ENOSPC) == GREETER_POWER_ERR_NO_SPACE, "ENOSPC");
    CHECK(greeter_power_classify_errno(ENOENT) == GREETER_POWER_ERR_NO_DIR, "ENOENT");
    CHECK(greeter_power_classify_errno(ENOTDIR) == GREETER_POWER_ERR_NOT_A_DIR, "ENOTDIR");
    CHECK(greeter_power_classify_errno(ENAMETOOLONG) == GREETER_POWER_ERR_PATH_TOO_LONG,
          "ENAMETOOLONG");
    /* 未列举的 errno 必须落到通用分类，不能返回 ERR_NONE（否则又变静默） */
    CHECK(greeter_power_classify_errno(EIO) == GREETER_POWER_ERR_IO, "EIO");
    CHECK(greeter_power_classify_errno(EBADF) == GREETER_POWER_ERR_IO, "EBADF");
    printf("2a errno->class: EACCES=%d EROFS=%d ENOSPC=%d EIO=%d\n",
           greeter_power_classify_errno(EACCES), greeter_power_classify_errno(EROFS),
           greeter_power_classify_errno(ENOSPC), greeter_power_classify_errno(EIO));

    /* 2b. 每条失败原因都必须非空、且 ≤40 字（契约 §0.2）。
     *     空串 = 界面上一片空白 = 用户视角的静默失败。 */
    const greeter_power_error all[] = {
        GREETER_POWER_ERR_INVALID_KIND, GREETER_POWER_ERR_PATH_TOO_LONG,
        GREETER_POWER_ERR_NO_DIR,       GREETER_POWER_ERR_NOT_A_DIR,
        GREETER_POWER_ERR_UNSAFE_DIR,   GREETER_POWER_ERR_PERMISSION,
        GREETER_POWER_ERR_READ_ONLY,    GREETER_POWER_ERR_NO_SPACE,
        GREETER_POWER_ERR_IO,
    };
    for (size_t i = 0; i < sizeof(all) / sizeof(all[0]); i++) {
        const char *t = greeter_power_error_text(all[i]);
        CHECK(t != NULL && t[0] != '\0', "err %d has empty text", (int)all[i]);
        CHECK(t != NULL && utf8_len(t) <= 40, "err %d text too long (%zu chars)",
              (int)all[i], t != NULL ? utf8_len(t) : (size_t)0);
    }
    CHECK(greeter_power_error_text(GREETER_POWER_ERR_NONE)[0] == '\0',
          "ERR_NONE must be empty");
    printf("2b all %zu failure reasons non-empty, <=40 chars\n",
           sizeof(all) / sizeof(all[0]));

    /* 2c. 完整文案必须按 kind 拼前缀：重启失败不能显示成"关机失败"。
     *     这条是自查发现的文案 bug（原因表原本写死了"关机失败："）。 */
    char msg[128];
    greeter_power_failure_text(GREETER_POWER_SHUTDOWN, GREETER_POWER_ERR_PERMISSION, msg,
                               sizeof(msg));
    CHECK(strncmp(msg, "关机失败：", strlen("关机失败：")) == 0,
          "shutdown msg = %s", msg);
    CHECK(utf8_len(msg) <= 40, "shutdown msg too long: %zu", utf8_len(msg));
    char reboot_msg[128];
    greeter_power_failure_text(GREETER_POWER_REBOOT, GREETER_POWER_ERR_PERMISSION,
                               reboot_msg, sizeof(reboot_msg));
    CHECK(strncmp(reboot_msg, "重启失败：", strlen("重启失败：")) == 0,
          "reboot msg = %s", reboot_msg);
    CHECK(strstr(reboot_msg, "关机") == NULL, "reboot msg wrongly says 关机: %s",
          reboot_msg);
    /* 两条文案必须真的不同，否则等于没按 kind 区分 */
    CHECK(strcmp(msg, reboot_msg) != 0, "shutdown/reboot texts collapsed");
    /* 超小缓冲区也必须给出非空、且**合法 UTF-8** 的文案：
     * 劈开一个汉字会在屏幕上显示成 "重启\uFFFD"，对失败提示来说等于乱码。 */
    for (size_t cap = 2; cap <= 20; cap++) {
        char tiny[24];
        memset(tiny, 'X', sizeof(tiny));
        greeter_power_failure_text(GREETER_POWER_REBOOT, GREETER_POWER_ERR_NO_SPACE, tiny,
                                   cap);
        CHECK(tiny[0] != '\0', "cap=%zu produced empty message", cap);
        CHECK(utf8_is_valid(tiny), "cap=%zu produced invalid UTF-8: %s", cap, tiny);
        CHECK(strlen(tiny) < cap, "cap=%zu overflowed (%zu bytes)", cap, strlen(tiny));
    }
    printf("2c tiny-buffer sweep cap=2..20: always non-empty, always valid UTF-8\n");
    /* ERR_NONE → 空串（成功时不该显示任何错误） */
    char none[64];
    greeter_power_failure_text(GREETER_POWER_SHUTDOWN, GREETER_POWER_ERR_NONE, none,
                               sizeof(none));
    CHECK(none[0] == '\0', "ERR_NONE produced a message: %s", none);
    printf("2c kind-aware texts: %s | %s\n", msg, reboot_msg);

    /* 2d. 文案必须区分"权限不足"与"磁盘满" —— 用户要做的事完全不同 */
    CHECK(strcmp(greeter_power_error_text(GREETER_POWER_ERR_PERMISSION),
                 greeter_power_error_text(GREETER_POWER_ERR_NO_SPACE)) != 0,
          "permission/no-space texts collapsed");
}

/* ---- 3. 目录安全性 ---- */
static void test_dir_safety(void)
{
    /* 只拒绝世界可写。组可写必须放行：真实部署里 greeter 是无特权用户
     * （FINDINGS.md:98-99），只能靠 root:greeter 0770 写进来。 */
    CHECK(greeter_power_dir_is_safe(0700), "0700 must be safe");
    CHECK(greeter_power_dir_is_safe(0755), "0755 must be safe (no write bits)");
    CHECK(greeter_power_dir_is_safe(0770), "0770 must be safe (greeter group)");
    CHECK(!greeter_power_dir_is_safe(0777), "0777 must be unsafe (world-writable)");
    CHECK(!greeter_power_dir_is_safe(0702), "0702 must be unsafe (other-writable)");
    CHECK(!greeter_power_dir_is_safe(0703), "0703 must be unsafe (other-writable)");
    /* 组可写标记只用于部署形态提示，不参与安全判定 */
    CHECK(greeter_power_dir_needs_group_write(0770), "0770 should report group-write");
    CHECK(!greeter_power_dir_needs_group_write(0700), "0700 should not report group-write");
    printf("3 dir safety: 0700=%d 0770=%d 0777=%d 0702=%d\n",
           greeter_power_dir_is_safe(0700), greeter_power_dir_is_safe(0770),
           greeter_power_dir_is_safe(0777), greeter_power_dir_is_safe(0702));
}

/* ---- 4. 状态机 ---- */
static void test_state_machine(void)
{
    /* 4a. 正常路径：点击 → 提交成功 → 保持 PENDING（绝不自动跳到"成功"） */
    greeter_power_state s = GREETER_POWER_IDLE;
    s = greeter_power_next_state(s, GREETER_POWER_EV_CLICKED);
    CHECK(s == GREETER_POWER_PENDING, "click did not enter PENDING (got %d)", (int)s);
    s = greeter_power_next_state(s, GREETER_POWER_EV_SUBMITTED);
    CHECK(s == GREETER_POWER_PENDING, "submit left PENDING (got %d)", (int)s);
    CHECK(!greeter_power_state_is_error(s), "PENDING must not render as error");

    /* 4b. 写文件失败：必须变成 FAILED（→ 界面显示原因），不是回到 IDLE */
    greeter_power_state f = greeter_power_next_state(GREETER_POWER_PENDING,
                                                     GREETER_POWER_EV_FAILED);
    CHECK(f == GREETER_POWER_FAILED, "failure did not reach FAILED (got %d)", (int)f);
    CHECK(greeter_power_state_is_error(f), "FAILED must render as error");

    /* 4c. 重试：FAILED 再点击必须回到 PENDING（按钮不能卡死） */
    CHECK(greeter_power_next_state(GREETER_POWER_FAILED, GREETER_POWER_EV_CLICKED) ==
              GREETER_POWER_PENDING,
          "retry from FAILED broken");

    /* 4d. 写成功但无人处理 → 超时 → UNANSWERED（这条是本缺陷的核心场景：
     *     旧实现写成功后什么都不显示，用户面对的是"点了没反应"） */
    greeter_power_state u = greeter_power_next_state(GREETER_POWER_PENDING,
                                                     GREETER_POWER_EV_TIMEOUT);
    CHECK(u == GREETER_POWER_UNANSWERED, "timeout did not reach UNANSWERED (got %d)",
          (int)u);
    CHECK(greeter_power_state_is_error(u), "UNANSWERED must render as error");
    CHECK(greeter_power_next_state(GREETER_POWER_UNANSWERED, GREETER_POWER_EV_CLICKED) ==
              GREETER_POWER_PENDING,
          "retry from UNANSWERED broken");

    /* 4e. 迟到的超时不得改写终态：IDLE/FAILED 收到 EV_TIMEOUT 保持不变 */
    CHECK(greeter_power_next_state(GREETER_POWER_IDLE, GREETER_POWER_EV_TIMEOUT) ==
              GREETER_POWER_IDLE,
          "spurious timeout corrupted IDLE");
    CHECK(greeter_power_next_state(GREETER_POWER_FAILED, GREETER_POWER_EV_TIMEOUT) ==
              GREETER_POWER_FAILED,
          "spurious timeout overwrote FAILED");
    printf("4 state machine: idle->pending->pending, ->failed, ->unanswered, retries ok\n");

    /* 4f. 超时阈值判定（含边界） */
    CHECK(!greeter_power_should_timeout(0), "t=0 must not timeout");
    CHECK(!greeter_power_should_timeout(GREETER_POWER_RESPONSE_TIMEOUT_MS - 1),
          "t=limit-1 must not timeout");
    CHECK(greeter_power_should_timeout(GREETER_POWER_RESPONSE_TIMEOUT_MS),
          "t=limit must timeout");
    CHECK(greeter_power_should_timeout(GREETER_POWER_RESPONSE_TIMEOUT_MS + 1),
          "t=limit+1 must timeout");

    /* 4g. 过渡态与超时文案必须按 kind 区分，且非空 */
    CHECK(strcmp(greeter_power_pending_label(GREETER_POWER_SHUTDOWN),
                 greeter_power_pending_label(GREETER_POWER_REBOOT)) != 0,
          "pending labels collapsed");
    CHECK(strstr(greeter_power_pending_label(GREETER_POWER_SHUTDOWN), "关机") != NULL,
          "shutdown pending label wrong: %s",
          greeter_power_pending_label(GREETER_POWER_SHUTDOWN));
    CHECK(strstr(greeter_power_pending_label(GREETER_POWER_REBOOT), "重启") != NULL,
          "reboot pending label wrong: %s",
          greeter_power_pending_label(GREETER_POWER_REBOOT));
    CHECK(strstr(greeter_power_unanswered_text(GREETER_POWER_SHUTDOWN), "没有响应") != NULL,
          "unanswered text must say the system did not respond: %s",
          greeter_power_unanswered_text(GREETER_POWER_SHUTDOWN));
    printf("4g labels: %s | %s\n", greeter_power_pending_label(GREETER_POWER_SHUTDOWN),
           greeter_power_unanswered_text(GREETER_POWER_SHUTDOWN));
}

/* ---- 5. 真文件系统：ensure_dir + 原子提交 ---- */
static void test_submit_roundtrip(void)
{
    /* 用临时目录模拟 /run（不能假设本机有 /run/ming，更不该往真 /run 写）。 */
    char base[] = "/tmp/ming-power-test-XXXXXX";
    char *dir = mkdtemp(base);
    CHECK(dir != NULL, "mkdtemp failed");
    if (dir == NULL)
        return;

    char base_dir[256];
    snprintf(base_dir, sizeof(base_dir), "%s/run-ming", dir);

    /* 5a. 目录不存在 → ensure_dir 必须真的建出来（旧实现从不创建 → 这是根因之一） */
    struct stat st;
    CHECK(stat(base_dir, &st) != 0, "test dir unexpectedly exists");
    CHECK(greeter_power_ensure_dir(base_dir) == GREETER_POWER_ERR_NONE,
          "ensure_dir failed");
    CHECK(stat(base_dir, &st) == 0 && S_ISDIR(st.st_mode), "dir not created");
    CHECK((st.st_mode & 07777) == 0700, "dir mode = %o (expected 0700)",
          st.st_mode & 07777);
    printf("5a created %s mode=0%o\n", base_dir, st.st_mode & 07777);

    /* 5b. 提交 → 目标文件存在、内容正确、且**没有**残留 .tmp 文件 */
    char out[256];
    greeter_power_error e = greeter_power_submit(GREETER_POWER_SHUTDOWN, base_dir, out,
                                                 sizeof(out));
    CHECK(e == GREETER_POWER_ERR_NONE, "submit failed: %s",
          greeter_power_error_text(e));
    CHECK(strstr(out, "greeter-shutdown-request") != NULL, "out path = %s", out);
    CHECK(access(out, F_OK) == 0, "request file missing: %s", out);
    FILE *f = fopen(out, "r");
    CHECK(f != NULL, "cannot open request file");
    if (f != NULL) {
        char line[32] = { 0 };
        CHECK(fgets(line, sizeof(line), f) != NULL, "request file empty");
        CHECK(strcmp(line, "shutdown\n") == 0, "request content = %s", line);
        fclose(f);
    }
    /* 原子写的可见证据：目录里只应剩目标文件（不得残留 .tmp.*）。
     * 用 opendir 数条目，不调 shell —— 测试必须在无 bash 的容器里也能跑。 */
    {
        int entries = 0;
        int leftover = 0;
        DIR *d = opendir(base_dir);
        CHECK(d != NULL, "opendir(%s) failed", base_dir);
        if (d != NULL) {
            struct dirent *de;
            while ((de = readdir(d)) != NULL) {
                if (strcmp(de->d_name, ".") == 0 || strcmp(de->d_name, "..") == 0)
                    continue;
                entries++;
                if (strstr(de->d_name, ".tmp.") != NULL)
                    leftover++;
            }
            closedir(d);
        }
        CHECK(entries == 1, "leftover files: %d entries (expected 1)", entries);
        CHECK(leftover == 0, "%d temp file(s) left behind", leftover);
        printf("5b %s has %d entry(ies), %d .tmp leftover\n", base_dir, entries, leftover);
    }

    /* 5c. 不安全目录（0777）必须被拒绝，不能"反正写进去了" */
    char unsafe[256];
    snprintf(unsafe, sizeof(unsafe), "%s/unsafe", dir);
    CHECK(mkdir(unsafe, 0777) == 0, "mkdir unsafe failed");
    chmod(unsafe, 0777);
    CHECK(greeter_power_ensure_dir(unsafe) == GREETER_POWER_ERR_UNSAFE_DIR,
          "0777 dir accepted");
    greeter_power_error ue = greeter_power_submit(GREETER_POWER_REBOOT, unsafe, NULL, 0);
    CHECK(ue == GREETER_POWER_ERR_UNSAFE_DIR, "submit into 0777 dir returned %d",
          (int)ue);
    printf("5c unsafe dir rejected: %s\n", greeter_power_error_text(ue));

    /* 5d. 目标是普通文件（不是目录）→ NOT_A_DIR，不能崩溃 */
    char notdir[256];
    snprintf(notdir, sizeof(notdir), "%s/plainfile", dir);
    FILE *nf = fopen(notdir, "w");
    if (nf != NULL)
        fclose(nf);
    CHECK(greeter_power_ensure_dir(notdir) == GREETER_POWER_ERR_NOT_A_DIR,
          "plain file accepted as dir");
    printf("5d plain file rejected as dir: %s\n",
           greeter_power_error_text(GREETER_POWER_ERR_NOT_A_DIR));

    /* 5e. 真实部署形态：无特权 greeter 用户靠 root:greeter 0770 写入。
     *     预建的组可写目录必须**放行**，否则无特权 greeter 永远写不进去，
     *     又会退化成"点了没反应"。 */
    char groupw[256];
    snprintf(groupw, sizeof(groupw), "%s/groupw", dir);
    CHECK(mkdir(groupw, 0770) == 0, "mkdir groupw failed");
    chmod(groupw, 0770);
    CHECK(greeter_power_ensure_dir(groupw) == GREETER_POWER_ERR_NONE,
          "0770 pre-created dir must be accepted (unprivileged greeter user)");
    char gpath[256];
    greeter_power_error ge = greeter_power_submit(GREETER_POWER_REBOOT, groupw, gpath,
                                                  sizeof(gpath));
    CHECK(ge == GREETER_POWER_ERR_NONE, "submit into 0770 dir failed: %s",
          greeter_power_error_text(ge));
    CHECK(access(gpath, F_OK) == 0, "0770 request file missing");
    printf("5e 0770 dir accepted, request written: %s\n", gpath);
    unlink(gpath);
    rmdir(groupw);

    /* 5f. base_dir = NULL 时退回默认 GREETER_POWER_RUN_DIR（不在本机真写，
     *     只断言"默认值被用上"这一路径构造，不触碰 /run）。 */
    char defpath[128];
    CHECK(greeter_power_request_path(GREETER_POWER_RUN_DIR, GREETER_POWER_REBOOT, defpath,
                                     sizeof(defpath)) == 0,
          "default run dir path build failed");
    CHECK(strcmp(defpath, "/run/ming/greeter-reboot-request") == 0,
          "default path = %s", defpath);

    /* 清理（不调 shell：逐层删掉本测试自己建的东西） */
    unlink(out);
    unlink(notdir);
    rmdir(unsafe);
    rmdir(base_dir);
    rmdir(dir);
}

int main(void)
{
    test_request_path();
    test_error_classification();
    test_dir_safety();
    test_state_machine();
    test_submit_roundtrip();

    if (g_failures != 0) {
        fprintf(stderr, "greeter-power: %d of %d check(s) FAILED\n", g_failures, g_checks);
        return 1;
    }
    printf("greeter-power: ALL %d CHECKS PASS\n", g_checks);
    return 0;
}
