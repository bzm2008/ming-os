/* 职责：ming-lock 的认证核心 —— PAM 校验 + 失败计数/指数退避。
 *       独立于 X11，可单独编译进测试（desktop/lock/tests/）。
 * 契约：docs/design/ming-desktop-dbus-api.md（§2.1 Lock）
 * 状态：DE-MING-2650：替换原 M2 桩（环境变量 + 内置固定口令）。
 * 负责人：ming-shell（锁屏层）
 */
#ifndef MING_LOCK_AUTH_H
#define MING_LOCK_AUTH_H

/* 密码校验（PAM，服务 ming-lock，/etc/pam.d/ming-lock）。
 * 返回：1=通过；0=认证失败（含口令错、账户无效、空口令/空用户）；
 *      -1=PAM 本身不可用（缺配置或缺模块）。
 * 硬性要求：fail-closed —— 调用方对 0 和 -1 都必须拒绝解锁，
 * 绝不允许任何路径变成"免密放行"。 */
int password_ok(const char *user, const char *pw);

/* A privacy shade is not a login credential. Use only after a trusted status
 * probe has separately established NP for the owner of the current session. */
int lock_pam_allows_shade(const char *user);
/* Only a separately proven, explicitly deferred local session may use this
 * account-only check. It is never an authentication result. */
int lock_deferred_account_valid(const char *user);

/* 记一次失败，并返回本次应退避的秒数：0/0/0/2/4/8/…（封顶 30）。 */
int lock_note_failure(void);

/* 清空失败计数（成功解锁后调用，避免永久累积）。 */
void lock_reset_failures(void);

#endif /* MING_LOCK_AUTH_H */
