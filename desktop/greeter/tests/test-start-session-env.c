/* 职责：greeter-ipc.c 的 greetd_start_session 边界单测 —— 专治 P2-2。
 *       旧实现用 `off += snprintf(...)` 累加：snprintf 返回「本该写入的长度」，
 *       超出剩余空间时 n >= space，`off` 会越过 sizeof(payload)（甚至下溢），
 *       随后 payload + off 越界写。本测试用**超长 env 列表**（最多 300 个变量）
 *       把缓冲区打爆，要求：
 *         1) 不崩溃、不越界（配合 -fsanitize=address 跑）
 *         2) 超长时干净失败（返回 -1 + resp 是 error），绝不发半截 JSON
 *         3) 正常长度时发出的 JSON 结构正确，且 cmd 是**分离的 argv 数组**
 * 状态：M2 回归测试
 */
#include "greeter-ipc.h"

#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static int g_failures;

#define CHECK(cond, ...)                                                       \
    do {                                                                       \
        if (!(cond)) {                                                         \
            g_failures++;                                                      \
            fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__);               \
            fprintf(stderr, __VA_ARGS__);                                      \
            fprintf(stderr, "\n");                                             \
        }                                                                      \
    } while (0)

typedef struct {
    int fd;            /* server 端 socket */
    char *payload;     /* 收到的 JSON（malloc） */
    size_t len;
    int frames;        /* 收到的帧数 */
    int reply;         /* 是否回一个 success */
} Peer;

static int read_exact(int fd, void *buf, size_t len)
{
    unsigned char *p = buf;
    size_t off = 0;
    while (off < len) {
        ssize_t n = read(fd, p + off, len - off);
        if (n <= 0)
            return -1;
        off += (size_t)n;
    }
    return 0;
}

static void *peer_thread(void *arg)
{
    Peer *peer = arg;
    unsigned char hdr[4];
    if (read_exact(peer->fd, hdr, sizeof(hdr)) < 0)
        return NULL; /* 客户端没发任何东西（超长被拒）→ EOF */
    size_t len = (size_t)hdr[0] | ((size_t)hdr[1] << 8) |
                 ((size_t)hdr[2] << 16) | ((size_t)hdr[3] << 24);
    if (len == 0 || len > (1u << 20))
        return NULL;
    peer->payload = malloc(len + 1);
    if (peer->payload == NULL)
        return NULL;
    if (read_exact(peer->fd, peer->payload, len) < 0) {
        free(peer->payload);
        peer->payload = NULL;
        return NULL;
    }
    peer->payload[len] = '\0';
    peer->len = len;
    peer->frames = 1;

    if (peer->reply) {
        const char *ok = "{\"type\": \"success\"}";
        uint32_t n = (uint32_t)strlen(ok);
        unsigned char out[4] = { (unsigned char)(n & 0xff),
                                 (unsigned char)((n >> 8) & 0xff),
                                 (unsigned char)((n >> 16) & 0xff),
                                 (unsigned char)((n >> 24) & 0xff) };
        if (write(peer->fd, out, sizeof(out)) < 0 ||
            write(peer->fd, ok, n) < 0)
            fprintf(stderr, "peer: reply failed\n");
    }
    return NULL;
}

static char *make_env(int i)
{
    char buf[64];
    snprintf(buf, sizeof(buf), "MING_TEST_ENV_VAR_%03d=value-%03d-padding", i, i);
    char *out = malloc(strlen(buf) + 1);
    if (out != NULL)
        memcpy(out, buf, strlen(buf) + 1);
    return out;
}

/* 跑一次 greetd_start_session；返回其返回值，payload 通过 out 取回。 */
static int run_once(char *const cmd[], char *const env[], int reply,
                    greetd_response *resp, char **payload_out, int *frames_out)
{
    int sv[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv) != 0) {
        perror("socketpair");
        exit(2);
    }
    Peer peer = { .fd = sv[1], .reply = reply };
    pthread_t th;
    if (pthread_create(&th, NULL, peer_thread, &peer) != 0) {
        perror("pthread_create");
        exit(2);
    }

    int rc = greetd_start_session(sv[0], cmd, env, resp);
    /* 关闭客户端端：超长路径下 peer 会读到 EOF 并退出。 */
    close(sv[0]);
    pthread_join(th, NULL);
    close(sv[1]);

    if (payload_out != NULL)
        *payload_out = peer.payload;
    else
        free(peer.payload);
    if (frames_out != NULL)
        *frames_out = peer.frames;
    return rc;
}

int main(void)
{
    greetd_response resp;

    /* ---- 1. 正常长度：JSON 结构正确，cmd 是分离的 argv ---- */
    {
        char *cmd[] = { "ming-session", "--session=ming-session", NULL };
        char *env[] = { "DISPLAY=:64", "XDG_SESSION_TYPE=x11", NULL };
        char *payload = NULL;
        int frames = 0;
        memset(&resp, 0, sizeof(resp));
        int rc = run_once(cmd, env, 1, &resp, &payload, &frames);
        CHECK(rc == 0, "normal case rc=%d (expected 0)", rc);
        CHECK(frames == 1, "normal case frames=%d (expected 1)", frames);
        CHECK(resp.type == GREETD_RESP_SUCCESS, "normal case resp.type=%d", resp.type);
        if (payload != NULL) {
            printf("normal payload: %s\n", payload);
            CHECK(strstr(payload, "\"cmd\": [\"ming-session\", \"--session=ming-session\"]") != NULL,
                  "cmd is not a separated argv array: %s", payload);
            CHECK(strstr(payload, "\"env\": [\"DISPLAY=:64\", \"XDG_SESSION_TYPE=x11\"]") != NULL,
                  "env array malformed: %s", payload);
        }
        free(payload);
    }

    /* ---- 2. 超长 env（200 个变量）：必须干净失败，不发半截 JSON ---- */
    {
        char *cmd[] = { "ming-session", "--session=ming-session", NULL };
        enum { NENV = 200 };
        char *env[NENV + 1];
        for (int i = 0; i < NENV; i++)
            env[i] = make_env(i);
        env[NENV] = NULL;
        char *payload = NULL;
        int frames = 0;
        memset(&resp, 0, sizeof(resp));
        int rc = run_once(cmd, env, 1, &resp, &payload, &frames);
        CHECK(rc == -1, "oversize case rc=%d (expected -1)", rc);
        CHECK(resp.type == GREETD_RESP_ERROR, "oversize resp.type=%d (expected error)", resp.type);
        CHECK(resp.description[0] != '\0', "oversize resp has no description");
        CHECK(frames == 0, "oversize case sent %d frame(s); half JSON must not be sent", frames);
        CHECK(payload == NULL, "oversize case unexpectedly sent a payload");
        printf("oversize(200 env): rc=%d desc=%s frames=%d\n", rc, resp.description, frames);
        for (int i = 0; i < NENV; i++)
            free(env[i]);
        free(payload);
    }

    /* ---- 3. 扫描：1..300 个 env 变量，任何长度都不能崩/越界 ---- */
    {
        int ok_sent = 0;
        int rejected = 0;
        for (int n = 1; n <= 300; n++) {
            char *cmd[] = { "ming-session", "--session=ming-session", NULL };
            char *env[301];
            for (int i = 0; i < n; i++)
                env[i] = make_env(i);
            env[n] = NULL;
            char *payload = NULL;
            int frames = 0;
            memset(&resp, 0, sizeof(resp));
            int rc = run_once(cmd, env, 1, &resp, &payload, &frames);
            if (rc == 0) {
                ok_sent++;
                CHECK(frames == 1, "n=%d rc=0 but frames=%d", n, frames);
                CHECK(payload != NULL && strncmp(payload, "{\"type\": \"start_session\"", 24) == 0,
                      "n=%d payload malformed", n);
                if (payload != NULL) {
                    /* 成功发出的 JSON 必须完整闭合，且能被长度校验。 */
                    CHECK(payload[strlen(payload) - 2] == ']' &&
                          payload[strlen(payload) - 1] == '}', "n=%d payload not closed: ...%s",
                          n, payload + (strlen(payload) > 40 ? strlen(payload) - 40 : 0));
                }
            } else {
                rejected++;
                CHECK(rc == -1, "n=%d unexpected rc=%d", n, rc);
                CHECK(frames == 0, "n=%d rejected but sent %d frame(s)", n, frames);
            }
            free(payload);
            for (int i = 0; i < n; i++)
                free(env[i]);
        }
        printf("sweep 1..300 env vars: sent=%d rejected=%d\n", ok_sent, rejected);
        CHECK(ok_sent > 0 && rejected > 0, "sweep did not cover both outcomes");
    }

    if (g_failures != 0) {
        fprintf(stderr, "start-session-env: %d check(s) FAILED\n", g_failures);
        return 1;
    }
    printf("start-session-env: ALL CHECKS PASS\n");
    return 0;
}
