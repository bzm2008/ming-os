/* 职责：ming-lock 认证核心（auth.c）的单测 —— 独立于 X11，纯命令行。
 * 用法：test-auth <user> <pw>  → 打印 password_ok 返回值（1/0/-1）。
 *       test-auth --backoff    → 打印 8 次失败各自的退避秒数。
 * 用途：DE-MING-2650 验收（PAM 接入 / fail-closed / 退避）。
 */
#include "../src/auth.h"

#include <stdio.h>
#include <string.h>

int main(int argc, char **argv)
{
    if (argc == 2 && strcmp(argv[1], "--backoff") == 0) {
        for (int i = 0; i < 8; i++) {
            int d = lock_note_failure();
            printf("fail#%d -> backoff %ds\n", i + 1, d);
        }
        return 0;
    }
    if (argc == 3) {
        int rc = password_ok(argv[1], argv[2]);
        printf("password_ok(%s, ***) = %d\n", argv[1], rc);
        return rc == 1 ? 0 : 1;
    }
    /* 无参数：空口令/空用户必须拒绝（fail-closed 基线）。 */
    printf("password_ok(NULL, \"x\")    = %d (expect 0)\n", password_ok(NULL, "x"));
    printf("password_ok(\"root\", NULL) = %d (expect 0)\n", password_ok("root", NULL));
    printf("password_ok(\"root\", \"\")   = %d (expect 0)\n", password_ok("root", ""));
    return 0;
}
