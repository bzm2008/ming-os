/* 职责：空闲检测的**X 侧薄层**（唯一依赖真 X server 的部分）。
 *       - 空闲秒数：MIT-SCREEN-SAVER 扩展的 QueryInfo（协议 minor 1）
 *       - 显示器电源：DPMS 扩展的 ForceLevel / Enable
 *       - 真实变暗：sysfs backlight（X 协议没有"变暗"这一级，见下）
 *       - 全屏窗口计数：root 的 _NET_CLIENT_LIST + 每个窗口的 _NET_WM_STATE
 *
 *       本层的**唯一职责是把真实资源翻译成策略层要的数字/布尔**；
 *       任何"该不该做"的判断都不在这里（那在 session-idle.c，可离线单测）。
 *
 * 契约：docs/design/ming-desktop-config-schema.md §1.9 / §2.5
 * 状态：de-ming-2650 P0
 * 负责人：ming-session（会话总管）
 *
 * --- 为什么用 raw 请求而不是 xcb-screensaver / xcb-dpms ---
 * 项目只依赖 libxcb 核心库（见 meson.build 的 dependency('xcb')）。
 * libxcb-screensaver 与 libxcb-dpms 是**额外的**共享库，装不装不确定；
 * 而这两个扩展的线协议只有几个定长请求。用 xcb_query_extension 取
 * major opcode + xcb_send_request 发原始请求，零新增依赖，且能在扩展
 * 缺失时干净地返回"不可用"而不是把连接打死。
 *
 * --- "变暗"为什么走 sysfs backlight 而不是 DPMS ---
 * DPMS 只有 On/Standby/Suspend/Off 四档，**没有"变暗"**。用 Standby 当变暗
 * 是错的：300s 就把屏幕切到待机，600s 的息屏就没有意义了（产品上是回退）。
 * 真实变暗 = 降低背光亮度 = 写 /sys/class/backlight/<dev>/brightness，这也是
 * brightnessctl / xfce4-power-manager 的实际做法。没有可写背光时（台式机
 * 外接显示器、虚拟机、无权限）DIM **如实降级为 no-op 并记一次日志**，
 * 由 600s 的 BLANK（DPMS off）承担省电。
 */
#ifndef MING_SESSION_IDLE_X11_H
#define MING_SESSION_IDLE_X11_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* 不透明句柄：本层内部持有 xcb 连接、扩展 opcode、root 窗口、intern 的原子、
 * 以及背光路径与"变暗前的原始亮度"。调用方（main.c）只把它当句柄传。 */
typedef struct ming_idle_x11 ming_idle_x11;

/* 打开连接并探测两个扩展。
 * 成功返回非 NULL；失败返回 NULL 并把原因写进 diag（调用方记**一次**日志，
 * 然后禁用空闲功能 —— 会话其它部分完全不受影响）。
 * 不因扩展缺失而失败：扩展缺失只是对应能力位为 false（见下面的查询函数），
 * 空闲秒数查不到才是致命（没有 idle 就无法做任何空闲策略）。 */
ming_idle_x11 *ming_idle_x11_open(char *diag, size_t diag_len);
void ming_idle_x11_close(ming_idle_x11 *x);

/* 查询当前空闲秒数。失败返回 false 并写 diag。
 * 失败不是致命的：调用方把本轮当作"无法判断"跳过（不清状态、不动作），
 * 连续失败由调用方决定是否整体禁用（见 main.c 的 idle_tick）。 */
bool ming_idle_x11_query_idle(ming_idle_x11 *x, uint64_t *idle_seconds_out,
                              char *diag, size_t diag_len);

/* root 上带 _NET_WM_STATE_FULLSCREEN 的窗口数。查询失败返回 -1
 * （策略层把负数当 0 —— 查询出问题不能反过来把用户锁死）。 */
int ming_idle_x11_count_fullscreen(ming_idle_x11 *x, char *diag, size_t diag_len);

/* DPMS 扩展是否可用（X server 支持且已探测到）。 */
bool ming_idle_x11_dpms_available(const ming_idle_x11 *x);

/* 强制 DPMS 级别：0=On 1=Standby 2=Suspend 3=Off。
 * 返回 false 表示扩展不可用或请求被 X 拒绝（diag 里有原因）。 */
bool ming_idle_x11_dpms_force(ming_idle_x11 *x, int level, char *diag,
                              size_t diag_len);

/* 息屏（DPMS Off）。等价于 dpms_force(3)，单独命名是因为它是最常用的一个。 */
bool ming_idle_x11_blank(ming_idle_x11 *x, char *diag, size_t diag_len);

/* 恢复：DPMS 回到 On。有活动（idle 归零）时调用。
 * 幂等：DPMS 不可用时返回 false 且不改任何状态。 */
bool ming_idle_x11_unblank(ming_idle_x11 *x, char *diag, size_t diag_len);

/* 真实变暗：dim=true 写背光到 DIM_FRACTION，dim=false 还原原值。
 * 没有可写背光时返回 false（diag 说明原因），调用方据此**只记一次**日志，
 * 之后不再重试 —— 反复写不存在的东西只会刷日志。 */
bool ming_idle_x11_dim(ming_idle_x11 *x, bool dim, char *diag, size_t diag_len);

/* 该实例是否拥有可用的背光后端（供调用方决定要不要记录"变暗不可用"）。 */
bool ming_idle_x11_dim_available(const ming_idle_x11 *x);

#endif /* MING_SESSION_IDLE_X11_H */
