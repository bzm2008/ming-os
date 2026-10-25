/* 职责：ming-lock 认证核心（auth.c）的单测 —— 独立于 X11，纯命令行。
 * 用法：
 *   test-auth --nullcases              空口令/空用户必须全部拒绝（返回 0）
 *   test-auth --expect <N> <user> <pw> 断言 password_ok == N（0/1/-1）
 *   test-auth --backoff                打印 8 次失败各自的退避秒数
 *   test-auth <user> <pw>              直接打印 password_ok 返回值
 * 用途：DE-MING-2650 验收（PAM 接入 / fail-closed / 退避）。
 * 退出码：0=断言通过，1=断言失败，2=用法错误。
 */
#include "../src/auth.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int fail_count;

static void expect_eq(const char *label, int got, int want)
{
    int ok = (got == want);
    printf("  %-42s got=%2d want=%2d  %s\n", label, got, want,
           ok ? "PASS" : "FAIL");
    if (!ok)
        fail_count++;
}

int main(int argc, char **argv)
{
    if (argc == 2 && strcmp(argv[1], "--backoff") == 0) {
        /* 第 3 次失败起退避：0/0/2/4/8/16/30/30（封顶 30s）。 */
        static const int want[8] = { 0, 0, 2, 4, 8, 16, 30, 30 };
        for (int i = 0; i < 8; i++) {
            int d = lock_note_failure();
            int ok = (d == want[i]);
            printf("fail#%d -> backoff %2ds (want %2ds)  %s\n", i + 1, d, want[i],
                   ok ? "PASS" : "FAIL");
            if (!ok)
                fail_count++;
        }
        printf("%s (%d failure(s))\n",
               fail_count ? "BACKOFF FAIL" : "BACKOFF PASS", fail_count);
        return fail_count ? 1 : 0;
    }

    if (argc == 2 && strcmp(argv[1], "--nullcases") == 0) {
        /* 空口令绝不能被当成"通过"——PAM 的 nullok 之类会放行空口令。 */
        expect_eq("password_ok(NULL, \"x\")", password_ok(NULL, "x"), 0);
        expect_eq("password_ok(\"\", \"x\")", password_ok("", "x"), 0);
        expect_eq("password_ok(\"root\", NULL)", password_ok("root", NULL), 0);
        expect_eq("password_ok(\"root\", \"\")", password_ok("root", ""), 0);
        printf("%s (%d failure(s))\n",
               fail_count ? "NULLCASES FAIL" : "NULLCASES PASS", fail_count);
        return fail_count ? 1 : 0;
    }

    if (argc == 5 && strcmp(argv[1], "--expect") == 0) {
        int want = atoi(argv[2]);
        int got = password_ok(argv[3], argv[4]);
        printf("  password_ok(%s, ***) = %d (want %d)  %s\n", argv[3], got, want,
               got == want ? "PASS" : "FAIL");
        return got == want ? 0 : 1;
    }

    if (argc == 3) {
        int rc = password_ok(argv[1], argv[2]);
        printf("password_ok(%s, ***) = %d\n", argv[1], rc);
        return rc == 1 ? 0 : 1;
    }

    fprintf(stderr,
            "usage: test-auth --nullcases | --expect <N> <user> <pw> | "
            "--backoff | <user> <pw>\n");
    return 2;
}
