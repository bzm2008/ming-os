/* 职责：ming-session 就绪探测的纯逻辑判据实现（见 session-probe.h）。
 *       本文件**不碰**进程、socket、X —— 全部输入由调用方给出，因此可在
 *       cmocka 里直接验证"什么情况该判 ready"。
 * 状态：P0 修复（de-ming-2650：就绪探测恒真 → 真实判据）
 */
#include "session-probe.h"

#include <stdio.h>
#include <string.h>

ming_probe_kind ming_probe_kind_for(ming_component comp)
{
    switch (comp) {
    case COMP_WM:
        /* 唯一能证明"WM 真的接管了"的判据：EWMH 身份属性。 */
        return MING_PROBE_KIND_WM;
    case COMP_SETTINGS:
    case COMP_SHELL:
    case COMP_NOTIFICATIONS:
        /* 这三个组件对外提供 IPC 服务，能 ping 通才算真的起来了。 */
        return MING_PROBE_KIND_IPC;
    case COMP_RESTORE:
    case COMP_STARTUP_APPS:
        /* internal 步骤：没有独立进程，由 main 直接处理。 */
        return MING_PROBE_KIND_NONE;
    default:
        /* store/updated/input-method/audio/power/oobe：没有自己的 IPC 契约，
         * 只要求"进程撑过一个探测周期"，足以发现 exec 失败（127）。 */
        return MING_PROBE_KIND_SETTLE;
    }
}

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
    if (deadline_ms > 0 && rtt_ms > deadline_ms)
        return false;
    /* 简化 IPC 的 ok 回包形如 {"result":"ok",...}。 */
    return strstr(resp, "\"result\":\"ok\"") != NULL;
}

bool ming_probe_ipc_or_settle(bool ipc_present, bool ipc_ok, uint64_t elapsed_ms)
{
    if (ipc_present)
        return ipc_ok;              /* 通道在：以通道为准，ping 不通就是没就绪 */
    return ming_probe_settle_ok(elapsed_ms); /* 通道不存在：退回存活 settle */
}

bool ming_probe_wm_verdict(const ming_wm_probe_result *r)
{
    if (r == NULL)
        return false;
    if (!r->present || !r->name_matches)
        return false;
    return strcmp(r->wm_name, MING_PROBE_WM_NAME) == 0;
}

unsigned ming_probe_wait_ms(ming_component comp, unsigned spec_ready_ms)
{
    if (ming_probe_kind_for(comp) == MING_PROBE_KIND_NONE)
        return 0;
    if (spec_ready_ms > 0)
        return spec_ready_ms;
    /* 没有契约上限的组件：给"一个探测周期 + 余量"，让 exec 失败先暴露。 */
    return (unsigned)MING_PROBE_SETTLE_MS + 200u;
}

ming_ready_action ming_probe_ready_action(ming_component comp, bool critical,
                                          unsigned attempt)
{
    switch (comp) {
    case COMP_SETTINGS:
    case COMP_WM:
    case COMP_SHELL:
        /* 契约 §3 的冻结链（settings 用默认值继续 / wm→D1 / shell→D3）。 */
        return ming_ready_decision(comp, attempt);
    default:
        /* §4.2 规则 1：可选组件不就绪不阻塞会话，带 warning 继续。 */
        return critical ? READY_ACTION_FATAL : READY_ACTION_PROCEED_WARN;
    }
}
