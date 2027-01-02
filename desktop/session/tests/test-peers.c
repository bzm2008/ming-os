#ifndef _DEFAULT_SOURCE
#define _DEFAULT_SOURCE
#endif
/* 职责：会话内调用方识别（契约 §0.5 allowed-peers）的单元测试。
 *       被测对象是 session-peers.c：集合增删、序列化/解析、uid+pid 双条件
 *       判定，以及 allowed-peers 文件的原子写/读/删除。
 *       用例不依赖 socket、不依赖 SO_PEERCRED、不依赖 getuid() 的具体取值
 *       （uid/pid 都由用例显式传入），因此可在 macOS 上直接跑。
 * 契约：docs/design/ming-desktop-dbus-api.md §0.5（第 94-99 行）
 * 状态：M2 新增（P1-1 强化：uid 闸门 → uid + pid 双条件）
 */
#include <setjmp.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/stat.h>

#include <cmocka.h>

#include "session-peers.h"

/* ------------------------------------------------------------------ */
/* 集合：增 / 删 / 重复增 / 计数 / 成员判定                             */
/* ------------------------------------------------------------------ */

/* 1. 增：加入后能被查到，计数递增。 */
static void test_set_add(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);
    assert_int_equal(ming_peer_set_count(&s), 0);

    assert_int_equal(ming_peer_set_add(&s, 1234), 0);
    assert_int_equal(ming_peer_set_count(&s), 1);
    assert_true(ming_peer_set_contains(&s, 1234));
    assert_false(ming_peer_set_contains(&s, 1235));

    assert_int_equal(ming_peer_set_add(&s, 4321), 0);
    assert_int_equal(ming_peer_set_count(&s), 2);
    assert_true(ming_peer_set_contains(&s, 4321));
    ming_peer_set_free(&s);
}

/* 2. 删：移除后查不到，计数递减；再删同一个返回 1（幂等，不是错误）。 */
static void test_set_remove(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);
    assert_int_equal(ming_peer_set_add(&s, 100), 0);
    assert_int_equal(ming_peer_set_add(&s, 200), 0);
    assert_int_equal(ming_peer_set_add(&s, 300), 0);

    assert_int_equal(ming_peer_set_remove(&s, 200), 0);
    assert_int_equal(ming_peer_set_count(&s), 2);
    assert_false(ming_peer_set_contains(&s, 200));
    /* 删中间项不能把邻居弄丢（尾部填补实现的回归点）。 */
    assert_true(ming_peer_set_contains(&s, 100));
    assert_true(ming_peer_set_contains(&s, 300));

    assert_int_equal(ming_peer_set_remove(&s, 200), 1); /* 已不在 */
    assert_int_equal(ming_peer_set_count(&s), 2);
    ming_peer_set_free(&s);
}

/* 3. 重复增：返回 1（已在集合里），计数不变，不产生重复项。 */
static void test_set_add_duplicate(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);
    assert_int_equal(ming_peer_set_add(&s, 777), 0);
    assert_int_equal(ming_peer_set_add(&s, 777), 1);
    assert_int_equal(ming_peer_set_add(&s, 777), 1);
    assert_int_equal(ming_peer_set_count(&s), 1);

    /* 序列化也只能出现一次（否则文件里会有重复 pid 行）。 */
    char *text = ming_peer_set_serialize(&s);
    assert_non_null(text);
    assert_string_equal(text, "777\n");
    free(text);
    ming_peer_set_free(&s);
}

/* 4. 序列化格式：每行一个十进制 pid + '\n'，顺序为插入顺序。 */
static void test_set_serialize_format(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);
    assert_int_equal(ming_peer_set_add(&s, 1), 0);
    assert_int_equal(ming_peer_set_add(&s, 42), 0);
    assert_int_equal(ming_peer_set_add(&s, 4194304), 0); /* 上界 */
    char *text = ming_peer_set_serialize(&s);
    assert_non_null(text);
    assert_string_equal(text, "1\n42\n4194304\n");
    /* 末行必须有换行：否则与下一行的拼接会吃掉一个 pid。 */
    size_t n = strlen(text);
    assert_true(n > 0 && text[n - 1] == '\n');
    free(text);
    ming_peer_set_free(&s);
}

/* 5. 解析往返：serialize → parse → 成员与计数一致。 */
static void test_set_parse_roundtrip(void **state)
{
    (void)state;
    ming_peer_set a, b;
    ming_peer_set_init(&a);
    ming_peer_set_init(&b);
    assert_int_equal(ming_peer_set_add(&a, 8), 0);
    assert_int_equal(ming_peer_set_add(&a, 4096), 0);
    assert_int_equal(ming_peer_set_add(&a, 65535), 0);

    char *text = ming_peer_set_serialize(&a);
    assert_non_null(text);
    assert_int_equal(ming_peer_set_parse(&b, text), 0);
    assert_int_equal(ming_peer_set_count(&b), 3);
    assert_true(ming_peer_set_contains(&b, 8));
    assert_true(ming_peer_set_contains(&b, 4096));
    assert_true(ming_peer_set_contains(&b, 65535));
    assert_false(ming_peer_set_contains(&b, 9));

    /* 再序列化一次必须字节相同（往返稳定）。 */
    char *text2 = ming_peer_set_serialize(&b);
    assert_non_null(text2);
    assert_string_equal(text, text2);
    free(text);
    free(text2);
    ming_peer_set_free(&a);
    ming_peer_set_free(&b);
}

/* 6. 空集合：序列化为空字符串（不是 NULL），解析空内容得空集合，
 *    且空集合对任何 pid 都判 false（"谁都不允许"）。 */
static void test_set_empty(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);
    assert_int_equal(ming_peer_set_count(&s), 0);
    char *text = ming_peer_set_serialize(&s);
    assert_non_null(text);
    assert_string_equal(text, "");
    free(text);

    /* 空内容 / 只有换行 / NULL 之外的空串：都解析成空集合且不报错。 */
    assert_int_equal(ming_peer_set_parse(&s, ""), 0);
    assert_int_equal(ming_peer_set_count(&s), 0);
    assert_int_equal(ming_peer_set_parse(&s, "\n\n"), 0);
    assert_int_equal(ming_peer_set_count(&s), 0);

    assert_false(ming_peer_set_contains(&s, 1));
    assert_false(ming_peer_set_contains(&s, 0));
    ming_peer_set_free(&s);
}

/* 7. 畸形输入：解析必须**整段失败**并留下空集合（fail-closed），
 *    绝不允许"跳过坏行继续"——那会让攻击者用一行垃圾把校验带偏。 */
static void test_set_parse_malformed(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);

    const char *bad[] = {
        "abc\n",          /* 非数字 */
        "12x\n",          /* 数字里混字母 */
        "  12\n",         /* 前导空格（strtol 会接受，这里必须拒绝） */
        "+12\n",          /* 符号 */
        "-5\n",           /* 负数 */
        "12 34\n",        /* 一行两个 */
        "0\n",            /* pid 0 非法 */
        "12\nabc\n",      /* 好行 + 坏行：整体失败 */
        "1.5\n",          /* 小数 */
        "0x10\n",         /* 十六进制 */
    };
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        /* 先塞一个有效 pid，确认失败路径会把它清掉（不是"保留半截"）。 */
        assert_int_equal(ming_peer_set_add(&s, 99), 0);
        assert_int_equal(ming_peer_set_parse(&s, bad[i]), -1);
        assert_int_equal(ming_peer_set_count(&s), 0);
        assert_false(ming_peer_set_contains(&s, 99));
    }

    /* NULL 内容：拒绝，不崩。 */
    assert_int_equal(ming_peer_set_parse(&s, NULL), -1);
    ming_peer_set_free(&s);
}

/* 8. 越界 pid：> PID_MAX_LIMIT 一律拒绝（不做静默截断/折叠）。 */
static void test_set_pid_out_of_range(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);

    /* 合法上界可以进。 */
    assert_int_equal(ming_peer_set_add(&s, MING_PEER_PID_MAX), 0);
    assert_true(ming_peer_set_contains(&s, MING_PEER_PID_MAX));

    /* 越界 1 就不行。 */
    assert_int_equal(ming_peer_set_add(&s, MING_PEER_PID_MAX + 1), -1);
    assert_int_equal(ming_peer_set_count(&s), 1);

    /* 0 / 负数 / 极端值。 */
    assert_int_equal(ming_peer_set_add(&s, 0), -1);
    assert_int_equal(ming_peer_set_add(&s, -1), -1);
    assert_int_equal(ming_peer_set_add(&s, -99999), -1);
    assert_int_equal(ming_peer_set_remove(&s, 0), -1);
    assert_int_equal(ming_peer_set_remove(&s, -7), -1);
    assert_false(ming_peer_set_contains(&s, 0));
    assert_false(ming_peer_set_contains(&s, -7));

    /* 文本解析同样拒越界（"4194305\n"）。 */
    assert_int_equal(ming_peer_set_parse(&s, "4194305\n"), -1);
    assert_int_equal(ming_peer_set_count(&s), 0);
    ming_peer_set_free(&s);
}

/* 9. 容量上限：超过 MING_PEER_SET_MAX 的加入必须被拒（畸形输入不能吃光内存）。 */
static void test_set_capacity_limit(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);
    for (long i = 1; i <= MING_PEER_SET_MAX; i++)
        assert_int_equal(ming_peer_set_add(&s, (pid_t)i), 0);
    assert_int_equal(ming_peer_set_count(&s), MING_PEER_SET_MAX);
    assert_int_equal(ming_peer_set_add(&s, (pid_t)(MING_PEER_SET_MAX + 1)), -1);
    assert_int_equal(ming_peer_set_count(&s), MING_PEER_SET_MAX);
    ming_peer_set_free(&s);
}

/* ------------------------------------------------------------------ */
/* 授权判定：uid + pid 双条件（契约 §0.5）                              */
/* ------------------------------------------------------------------ */

/* 10. 核心：同 uid 但 pid 不在集合里 → 拒绝。
 *     **这正是契约点名排除的弱校验**（"谁在总线上"式），也是变异测试的靶子：
 *     把 session-peers.c 里 "if (!ming_peer_set_contains(...)) return
 *     MING_PEER_AUTH_NOT_IN_ALLOWED_SET;" 注释掉，本条必红。 */
static void test_auth_same_uid_pid_not_in_set(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);
    assert_int_equal(ming_peer_set_add(&s, 500), 0);

    const uid_t me = 1000;
    const pid_t self = 4242;

    /* 集合内的 pid：放行。 */
    assert_int_equal(ming_peer_authorize(me, 500, me, self, &s), MING_PEER_AUTH_OK);
    /* 同 uid 但 pid 不在集合里：必须拒绝。 */
    assert_int_equal(ming_peer_authorize(me, 501, me, self, &s),
                     MING_PEER_AUTH_NOT_IN_ALLOWED_SET);
    assert_string_equal(ming_peer_auth_str(MING_PEER_AUTH_NOT_IN_ALLOWED_SET),
                        "not-in-allowed-peers");
    ming_peer_set_free(&s);
}

/* 11. uid 条件仍然生效：别的 uid 即使 pid 恰好在集合里也要拒。 */
static void test_auth_foreign_uid_rejected(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);
    assert_int_equal(ming_peer_set_add(&s, 500), 0);

    /* 别人（uid 2000）撞上了我们的 pid：pid 在集合里也没用。 */
    assert_int_equal(ming_peer_authorize(2000, 500, 1000, 4242, &s),
                     MING_PEER_AUTH_NOT_SESSION_USER);
    /* uid 0 是例外（运维/取证）：契约与既有 uid 闸门都保留它。 */
    assert_int_equal(ming_peer_authorize(0, 99999, 1000, 4242, &s),
                     MING_PEER_AUTH_OK);
    ming_peer_set_free(&s);
}

/* 12. 会话本进程 pid 必须能连（它从不进集合），且这个例外**只**给 self。 */
static void test_auth_self_pid_allowed(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);
    const uid_t me = 1000;
    const pid_t self = 4242;

    /* 集合是空的，self 仍然放行。 */
    assert_int_equal(ming_peer_authorize(me, self, me, self, &s), MING_PEER_AUTH_OK);
    /* 相邻 pid 不行：self 例外不是"附近 pid 例外"。 */
    assert_int_equal(ming_peer_authorize(me, self + 1, me, self, &s),
                     MING_PEER_AUTH_NOT_IN_ALLOWED_SET);
    assert_int_equal(ming_peer_authorize(me, self - 1, me, self, &s),
                     MING_PEER_AUTH_NOT_IN_ALLOWED_SET);
    ming_peer_set_free(&s);
}

/* 13. 坏凭据：SO_PEERCRED 没拿到时 cred 全 0 → 一律 BAD_CRED（不是放行）。 */
static void test_auth_bad_credentials(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);
    const uid_t me = 1000;

    assert_int_equal(ming_peer_authorize(me, 0, me, 4242, &s),
                     MING_PEER_AUTH_BAD_CRED);
    assert_int_equal(ming_peer_authorize(me, -1, me, 4242, &s),
                     MING_PEER_AUTH_BAD_CRED);
    /* 集合指针为 NULL 同样视为凭据不可用（绝不当成"空集合就放行"）。 */
    assert_int_equal(ming_peer_authorize(me, 500, me, 4242, NULL),
                     MING_PEER_AUTH_BAD_CRED);
    ming_peer_set_free(&s);
}

/* ------------------------------------------------------------------ */
/* 文件层：原子写 / 读回 / 删除（真文件 IO，用 /tmp）                    */
/* ------------------------------------------------------------------ */

static void tmp_path(char *buf, size_t n, const char *name)
{
    snprintf(buf, n, "/tmp/ming-peers-test-%ld-%s", (long)getpid(), name);
}

/* 14. 原子写：文件存在、模式 0600、内容可解析回同一集合；不留 .tmp。 */
static void test_file_write_atomic(void **state)
{
    (void)state;
    char path[256], tmp[300];
    tmp_path(path, sizeof(path), "peers");
    tmp_path(tmp, sizeof(tmp), "peers.tmp");
    (void)unlink(path);
    (void)unlink(tmp);

    ming_peer_set s;
    ming_peer_set_init(&s);
    assert_int_equal(ming_peer_set_add(&s, 11), 0);
    assert_int_equal(ming_peer_set_add(&s, 22), 0);

    assert_int_equal(ming_peer_set_write_atomic(path, &s), 0);

    struct stat st;
    assert_int_equal(lstat(path, &st), 0);
    assert_true(S_ISREG(st.st_mode));
    /* 0600：授权输入不能给同组/其他用户写。 */
    assert_int_equal(st.st_mode & 07777, 0600);
    /* .tmp 必须已被 rename 掉，不留残留。 */
    assert_int_equal(lstat(tmp, &st), -1);

    /* 读回：集合一致。 */
    ming_peer_set back;
    ming_peer_set_init(&back);
    assert_int_equal(ming_peer_set_read_file(path, &back), 0);
    assert_int_equal(ming_peer_set_count(&back), 2);
    assert_true(ming_peer_set_contains(&back, 11));
    assert_true(ming_peer_set_contains(&back, 22));

    /* 覆盖写（第二次写同一个文件）：内容整体替换，不是追加。 */
    assert_int_equal(ming_peer_set_remove(&s, 11), 0);
    assert_int_equal(ming_peer_set_write_atomic(path, &s), 0);
    assert_int_equal(ming_peer_set_read_file(path, &back), 0);
    assert_int_equal(ming_peer_set_count(&back), 1);
    assert_true(ming_peer_set_contains(&back, 22));
    assert_false(ming_peer_set_contains(&back, 11));

    ming_peer_set_free(&s);
    ming_peer_set_free(&back);
    (void)ming_peer_set_unlink(path);
}

/* 15. 读回拒绝不可信文件：符号链接 / 权限不是 0600 / 不存在。
 *     路径被替换成符号链接是真实攻击面（把任意文件当授权名单读进来）。 */
static void test_file_read_rejects_untrusted(void **state)
{
    (void)state;
    char path[256], link[300], other[300];
    tmp_path(path, sizeof(path), "tgt");
    tmp_path(link, sizeof(link), "link");
    tmp_path(other, sizeof(other), "other");
    (void)unlink(path);
    (void)unlink(link);
    (void)unlink(other);

    ming_peer_set s, back;
    ming_peer_set_init(&s);
    ming_peer_set_init(&back);
    assert_int_equal(ming_peer_set_add(&s, 33), 0);
    assert_int_equal(ming_peer_set_write_atomic(path, &s), 0);

    /* 不存在 → -1。 */
    assert_int_equal(ming_peer_set_read_file(other, &back), -1);

    /* 符号链接 → -1（O_NOFOLLOW）。 */
    assert_int_equal(symlink(path, link), 0);
    assert_int_equal(ming_peer_set_read_file(link, &back), -1);

    /* 权限放宽到 0644 → -1（不是 0600 就不信）。 */
    assert_int_equal(chmod(path, 0644), 0);
    assert_int_equal(ming_peer_set_read_file(path, &back), -1);

    /* 恢复 0600 → 又能读。 */
    assert_int_equal(chmod(path, 0600), 0);
    assert_int_equal(ming_peer_set_read_file(path, &back), 0);
    assert_int_equal(ming_peer_set_count(&back), 1);

    (void)unlink(link);
    (void)ming_peer_set_unlink(path);
    ming_peer_set_free(&s);
    ming_peer_set_free(&back);
}

/* 16. unlink：删掉后不存在；重复删返回 0（幂等，会话退出路径要能重复跑）。 */
static void test_file_unlink_idempotent(void **state)
{
    (void)state;
    char path[256];
    tmp_path(path, sizeof(path), "gone");
    (void)unlink(path);

    ming_peer_set s;
    ming_peer_set_init(&s);
    assert_int_equal(ming_peer_set_add(&s, 44), 0);
    assert_int_equal(ming_peer_set_write_atomic(path, &s), 0);

    struct stat st;
    assert_int_equal(lstat(path, &st), 0);
    assert_int_equal(ming_peer_set_unlink(path), 0);
    assert_int_equal(lstat(path, &st), -1);
    assert_int_equal(ming_peer_set_unlink(path), 0); /* 再删一次仍成功 */
    ming_peer_set_free(&s);
}

/* 17. 写失败必须能被调用方看见（这里用不存在的目录）——main.c 据此
 *     fail-closed。返回 0 却什么都没写是最糟的行为。 */
static void test_file_write_failure_reported(void **state)
{
    (void)state;
    ming_peer_set s;
    ming_peer_set_init(&s);
    assert_int_equal(ming_peer_set_add(&s, 55), 0);
    assert_int_equal(ming_peer_set_write_atomic(
                         "/tmp/ming-peers-nonexistent-dir-xyz/peers", &s), -1);
    ming_peer_set_free(&s);
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        cmocka_unit_test(test_set_add),
        cmocka_unit_test(test_set_remove),
        cmocka_unit_test(test_set_add_duplicate),
        cmocka_unit_test(test_set_serialize_format),
        cmocka_unit_test(test_set_parse_roundtrip),
        cmocka_unit_test(test_set_empty),
        cmocka_unit_test(test_set_parse_malformed),
        cmocka_unit_test(test_set_pid_out_of_range),
        cmocka_unit_test(test_set_capacity_limit),
        cmocka_unit_test(test_auth_same_uid_pid_not_in_set),
        cmocka_unit_test(test_auth_foreign_uid_rejected),
        cmocka_unit_test(test_auth_self_pid_allowed),
        cmocka_unit_test(test_auth_bad_credentials),
        cmocka_unit_test(test_file_write_atomic),
        cmocka_unit_test(test_file_read_rejects_untrusted),
        cmocka_unit_test(test_file_unlink_idempotent),
        cmocka_unit_test(test_file_write_failure_reported),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
