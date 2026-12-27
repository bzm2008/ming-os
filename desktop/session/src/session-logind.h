/* 职责：logind 的 **D-Bus 适配层** —— 唯一一个碰 sd-bus 的文件。
 *
 *       它只做三件事：
 *         1. 连 system bus（连不上就返回 NULL + 原因，功能整体停用）
 *         2. 订阅 org.freedesktop.login1.Session 的 `Lock` 信号
 *            与 org.freedesktop.login1.Manager 的 `PrepareForSleep` /
 *            `PrepareForShutdown` 信号，收到就回调（只回调，不决策）
 *         3. 提供 Session.Lock() 调用（D13 兜底的第一档）
 *
 *       **不做任何决策**：收到什么信号 → 该做什么，全在
 *       session-power-events.c（纯逻辑、可离线单测）。本文件里没有一句
 *       "如果合盖就锁屏"，只有"把信号搬进队列"。
 *
 *       为什么用 sd-bus 而不是 GDBus：glib 的 GDBus 要把总线挂到
 *       GMainContext 上（会话主循环是自己写的 100ms tick，不是 glib 的），
 *       要么嵌一个 glib 主循环、要么跨线程，代价都比 sd-bus 大得多；
 *       sd-bus 只要 `sd_bus_process()` 在一个 fd 上非阻塞轮询即可，与
 *       session-idle-x11.c 的"薄层 + 轮询"模式完全一致。
 *       为什么不是 dbus-send 子进程（main.c 里 logind_call 的做法）：
 *       dbus-send **不能订阅信号**，它只发一次方法调用就退出。B22 的
 *       核心恰恰是"收信号"。
 *
 *       为什么用编译期可选依赖而不是硬依赖：
 *       容器 / CI / 无 systemd 的环境里既没有 system bus 也没有
 *       libsystemd。缺头文件时本文件退化成"永远返回 NULL + 原因"的
 *       桩，接口签名一字不变，main.c 里没有 #ifdef（与 session-idle-x11.c
 *       的降级模式一致：降级路径只有一条，且只记一次日志）。
 *
 * 契约：docs/design/ming-desktop-dbus-api.md §7.2（logind 对接表）
 * 状态：de-ming-2650 B22（合盖不锁屏）
 * 负责人：ming-session（会话总管）
 */
#ifndef MING_SESSION_LOGIND_H
#define MING_SESSION_LOGIND_H

#include <stdbool.h>
#include <stddef.h>

#include "session-power-events.h"

/* 收到一个信号时的回调。
 *
 * **在 ming_logind_tick() 内部被调用**（即主循环里，不是信号处理器、
 * 不是另一个线程）。但调用方仍然不应该在这里做重活：main.c 的实现是
 * 只把 sig 塞进一个小队列，回到主循环后再决策+动作。原因见
 * main.c 的 on_logind_signal()。 */
typedef void (*ming_logind_cb)(ming_power_signal sig, void *userdata);

/* 不透明句柄。 */
typedef struct ming_logind ming_logind;

/* 连 system bus 并订阅信号。
 *
 * 失败（无 system bus / 无 logind / 无 libsystemd）→ 返回 NULL，并把
 * 人能读懂的原因写进 diag（调用方记一条日志后**继续跑会话**）。
 * 绝不因为 logind 不可用就退出会话 —— 合盖锁屏是增强功能，
 * 锁屏本身仍可由 IPC 的 Session1.Lock() 手动触发。 */
ming_logind *ming_logind_start(ming_logind_cb cb, void *userdata,
                               char *diag, size_t diag_len);

/* 断开并释放。h 为 NULL 安全。 */
void ming_logind_stop(ming_logind *h);

/* 本适配层是否可用（h 非 NULL 且总线已连接）。 */
bool ming_logind_available(const ming_logind *h);

/* 处理积压的总线消息（**非阻塞**）。
 * 返回本次处理的信号条数（0 = 没有信号，正常情况）。
 * 由主循环每个 IPC tick 调一次 —— 与 idle_tick() 同一位置。 */
int ming_logind_tick(ming_logind *h);

/* 调 Session.Lock()（D13 兜底的第一档：sd-bus 直连比 fork loginctl 快，
 * 而且 loginctl 在最小镜像里可能没装）。
 * 返回 0 = logind 受理；-1 = 无适配层 / 调用失败 / 超时。
 * 调用方在 -1 时再退到 `loginctl lock-session` 子进程。 */
int ming_logind_lock_session(ming_logind *h);
/* Publish the session lock to logind without blocking the actual lock. */
int ming_logind_locked_hint(ming_logind *h, bool locked);

/* 本次订阅的会话对象路径（日志/诊断用，便于在真机上 gdbus 对照）。
 * 未连接时返回 ""。 */
const char *ming_logind_session_path(const ming_logind *h);

#endif /* MING_SESSION_LOGIND_H */
