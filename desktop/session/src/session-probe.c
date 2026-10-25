/* 职责：ming-session 就绪探测的纯逻辑判据实现（见 session-probe.h）。
 * 状态：P0 修复（de-ming-2650）
 */
#include "session-probe.h"

#include <stdio.h>
#include <string.h>

bool ming_probe_settle_ok(uint64_t elapsed_ms)
{
    return elapsed_ms >= (uint64_t)MING_PROBE_SETTLE_MS;
}

char *ming_probe_sock_path(char *buf, size_t buf_len, const char *runtime,
                           const char *name)
{
    if (buf == NULL || buf_len == 0)
        return NULL;
    buf[0] = '\0';
    if (runtime == NULL || runtime[0] == '\0')
        runtime = "/tmp";
    if (name == NULL || name[0] == '\0')
        return NULL;
    int n = snprintf(buf, buf_len, "%s/ming/%s.sock", runtime, name);
    if (n < 0 || (size_t)n >= buf_len)
        return NULL;
    return buf;
}

bool ming_probe_ipc_verdict(const char *resp, int rtt_ms, int deadline_ms)
{
    if (resp == NULL)
        return false;
    if (rtt_ms > deadline_ms)
        return false;
    /* 简化 IPC 的 ok 回包形如 {"result":"ok",...}。 */
    return strstr(resp, "\"result\":\"ok\"") != NULL;
}

bool ming_probe_wm_verdict(const ming_wm_probe_result *r)
{
    if (r == NULL)
        return false;
    if (!r->present || !r->name_matches)
        return false;
    return strcmp(r->wm_name, MING_PROBE_WM_NAME) == 0;
}
