/* 职责：ming-lock 的认证核心实现 —— PAM 校验 + 失败计数/指数退避。
 *       独立于 X11，可单独编译进测试（desktop/lock/tests/）。
 * 状态：DE-MING-2650：替换原 M2 桩（环境变量 + 内置固定口令）。
 */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L   /* strdup（-Werror: implicit declaration）*/
#endif
#include "auth.h"

#include <security/pam_appl.h>

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define LOCK_PAM_SERVICE "ming-lock"
#define LOCK_PAM_CONF_DIR "/etc/pam.d/"
#define LOCK_BACKOFF_BASE 2
#define LOCK_BACKOFF_CAP 30
#define LOCK_BACKOFF_START_AT 3   /* 第 3 次失败起开始退避 */

static unsigned g_fail_count;

struct pam_conv_ctx {
    const char *pw;
};

/* PAM 配置完整性检查：/etc/pam.d/ming-lock 必须存在且至少有一条有效
 * 规则（非注释、非空行）。实测 libpam 1.5.3 对"空配置"会让
 * pam_authenticate 返回 PAM_SUCCESS（零模块 = 放行），这是 fail-open
 * 缺口 —— 所以这里先于 pam_start 拦下，缺失/空配置一律 -1（拒绝）。 */
static bool pam_config_valid(void)
{
    char path[256];
    snprintf(path, sizeof(path), LOCK_PAM_CONF_DIR LOCK_PAM_SERVICE);
    FILE *fp = fopen(path, "r");
    if (fp == NULL)
        return false;
    char line[512];
    bool has_rule = false;
    while (fgets(line, sizeof(line), fp) != NULL) {
        const char *p = line;
        while (*p == ' ' || *p == '\t')
            p++;
        if (*p != '\0' && *p != '\n' && *p != '#' && *p != '\r') {
            has_rule = true;
            break;
        }
    }
    fclose(fp);
    return has_rule;
}

/* PAM 会话回调：对所有 prompt 一律回填当前输入的口令。 */
static int conv_cb(int n, const struct pam_message **msg,
                   struct pam_response **resp, void *data)
{
    struct pam_conv_ctx *ctx = data;
    *resp = calloc((size_t)n, sizeof(struct pam_response));
    if (*resp == NULL)
        return PAM_BUF_ERR;
    for (int i = 0; i < n; i++) {
        if (msg[i]->msg_style == PAM_PROMPT_ECHO_OFF ||
            msg[i]->msg_style == PAM_PROMPT_ECHO_ON) {
            (*resp)[i].resp = strdup(ctx->pw ? ctx->pw : "");
            if ((*resp)[i].resp == NULL)
                return PAM_BUF_ERR;
        }
    }
    return PAM_SUCCESS;
}

/* 把 PAM 返回码分成两类：
 *   - 基础设施类（配置/模块/会话不可用）→ 调用方应看到 -1；
 *   - 真实认证失败（口令错、账户无效、pam_deny）→ 0。
 * 两类都必须拒绝解锁，区分只影响日志与"PAM 不可用"的可观测性。
 * 注意 PAM_AUTH_ERR(7) / PAM_PERM_DENIED(6) 不在此列 —— 实测空配置与
 * 错误口令都返回 7，无法据此区分，所以配置缺失靠 pam_config_valid() 拦。 */
static int pam_is_infra_error(int rc)
{
    switch (rc) {
    case PAM_OPEN_ERR:
    case PAM_SYMBOL_ERR:
    case PAM_SERVICE_ERR:
    case PAM_SYSTEM_ERR:
    case PAM_BUF_ERR:
    case PAM_AUTHINFO_UNAVAIL:
    case PAM_CRED_UNAVAIL:
    case PAM_CONV_ERR:
    case PAM_ABORT:
    case PAM_MODULE_UNKNOWN:
    case PAM_BAD_ITEM:
        return 1;
    default:
        return 0;
    }
}

static int no_prompt(int n, const struct pam_message **msg,
                     struct pam_response **resp, void *data)
{
    (void)data;
    if (n <= 0 || !msg || !resp)
        return PAM_CONV_ERR;
    *resp = NULL;
    for (int i = 0; i < n; i++) {
        if (!msg[i] || (msg[i]->msg_style != PAM_TEXT_INFO &&
                        msg[i]->msg_style != PAM_ERROR_MSG))
            return PAM_CONV_ERR;
    }
    *resp = calloc((size_t)n, sizeof(**resp));
    return *resp ? PAM_SUCCESS : PAM_BUF_ERR;
}

int lock_pam_allows_shade(const char *user)
{
    if (!user || !*user || !pam_config_valid())
        return 0;
    struct pam_conv conv = { no_prompt, NULL };
    pam_handle_t *ph = NULL;
    if (pam_start(LOCK_PAM_SERVICE, user, &conv, &ph) != PAM_SUCCESS)
        return 0;
    /* Never send an empty password. A module that asks for a credential
     * does not support a shade, even if shadow reports a missing password. */
    int rc = pam_authenticate(ph, PAM_SILENT);
    if (rc == PAM_SUCCESS)
        rc = pam_acct_mgmt(ph, PAM_SILENT);
    const void *actual = NULL;
    int ok = (rc == PAM_SUCCESS && pam_get_item(ph, PAM_USER, &actual) == PAM_SUCCESS
              && actual && strcmp(user, actual) == 0);
    pam_end(ph, rc);
    return ok;
}

int lock_deferred_account_valid(const char *user)
{
    if (!user || !*user || !pam_config_valid())
        return 0;
    /* A PAM config missing its account stack must not authorize dismissal. */
    FILE *config = fopen(LOCK_PAM_CONF_DIR LOCK_PAM_SERVICE, "r");
    if (!config)
        return 0;
    char line[256];
    bool found = false;
    while (fgets(line, sizeof(line), config))
        if (strcmp(line, "account    include     common-account\n") == 0)
            found = true;
    fclose(config);
    if (!found)
        return 0;
    struct pam_conv conv = { no_prompt, NULL };
    pam_handle_t *ph = NULL;
    if (pam_start(LOCK_PAM_SERVICE, user, &conv, &ph) != PAM_SUCCESS)
        return 0;
    int rc = pam_acct_mgmt(ph, PAM_SILENT);
    const void *actual = NULL;
    bool ok = rc == PAM_SUCCESS && pam_get_item(ph, PAM_USER, &actual) == PAM_SUCCESS &&
              actual && strcmp(user, actual) == 0;
    return pam_end(ph, rc) == PAM_SUCCESS && ok;
}

int password_ok(const char *user, const char *pw)
{
    /* 空用户 / 空口令一律拒绝：空口令绝不能被 PAM 的 nullok 之类放行。 */
    if (user == NULL || user[0] == '\0' || pw == NULL || pw[0] == '\0')
        return 0;
    /* 配置缺失/只剩注释 → -1。实测 libpam 1.5.3：缺配置时 pam_start 仍返回
     * SUCCESS，pam_authenticate 返回 7（与"口令错"同码），pam_acct_mgmt
     * 反而返回 SUCCESS。所以必须在 pam_start 之前自己判配置，否则"配置坏掉"
     * 会被误当成普通认证失败，甚至（若只看 acct_mgmt）变成放行。 */
    if (!pam_config_valid())
        return -1;
    struct pam_conv_ctx ctx = { pw };
    struct pam_conv conv = { conv_cb, &ctx };
    pam_handle_t *ph = NULL;
    if (pam_start(LOCK_PAM_SERVICE, user, &conv, &ph) != PAM_SUCCESS)
        return -1;
    int rc = pam_authenticate(ph, PAM_SILENT | PAM_DISALLOW_NULL_AUTHTOK);
    if (rc == PAM_SUCCESS)
        rc = pam_acct_mgmt(ph, PAM_SILENT);
    const void *actual = NULL;
    if (rc == PAM_SUCCESS && (pam_get_item(ph, PAM_USER, &actual) != PAM_SUCCESS
                             || !actual || strcmp(user, actual) != 0))
        rc = PAM_AUTH_ERR;
    pam_end(ph, rc);
    if (rc == PAM_SUCCESS)
        return 1;
    return pam_is_infra_error(rc) ? -1 : 0;
}

int lock_note_failure(void)
{
    g_fail_count++;
    if (g_fail_count < LOCK_BACKOFF_START_AT)
        return 0;
    int delay = LOCK_BACKOFF_BASE;
    for (unsigned shift = g_fail_count - LOCK_BACKOFF_START_AT;
         shift > 0 && delay < LOCK_BACKOFF_CAP; shift--)
        delay *= 2;
    return delay > LOCK_BACKOFF_CAP ? LOCK_BACKOFF_CAP : delay;
}

void lock_reset_failures(void)
{
    g_fail_count = 0;
}
