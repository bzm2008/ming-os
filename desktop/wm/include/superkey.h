/* superkey.h —— 「裸 <Super> 松开」手势的**纯逻辑**状态机。
 *
 * 契约：
 *   `:467` launcher.toggle  <Super>  打开/关闭启动器  是
 *
 * ## 为什么裸 Super 不能用普通的"抓取-分派"
 *
 * `xcb_grab_key` 的被动 grab 是**按下即匹配**的。如果照普通键位那样
 * 「抓到就分派」，那么用户按 `<Super>d` 时的**第一个** KeyPress 事件是
 * 单独一个 Super —— 于是**每按一次 Super+D 都会先弹一次启动器**，
 * 然后再执行显示桌面。用户看到的是启动器闪一下。
 *
 * 正确语义是「**轻点** Super（按下后没按别的键、很快松开）」才切启动器。
 * 那需要 KeyRelease 处理 + 一个三态状态机。
 *
 * ## 三个状态
 *
 * ```
 *   IDLE               —— 没有 Super 按着
 *   DOWN_CLEAN         —— Super 按着，且期间**没**按过别的键（可能是轻点）
 *   DOWN_DIRTY         —— Super 按着，但期间按过别的键（是组合键的前缀，不触发）
 * ```
 *
 * 转移：
 * ```
 *   IDLE       --press(super)-->              DOWN_CLEAN
 *   DOWN_CLEAN --press(非 super)-->            DOWN_DIRTY
 *   DOWN_DIRTY --press(任意)-->                DOWN_DIRTY
 *   DOWN_*     --release(super)-->             IDLE  （clean 且未超时才报告"触发"）
 * ```
 *
 * ## 为什么还需要"时长阈值"
 *
 * 光靠 `DOWN_CLEAN` 已经能挡掉绝大多数误触发（组合键会先把状态弄脏）。
 * 阈值是**第二道保险**：
 *   · 部分输入法 / 远程桌面会把修饰键的 Release **延迟上报**，
 *     导致"按住 Super 很久后松开"仍被当成轻点；
 *   · 用户按住 Super 看快捷键提示（某些桌面有这个功能）时不该弹启动器。
 *
 * 默认 400ms —— 轻点通常 < 200ms，正常按住思考通常 > 600ms，
 * 400ms 落在两者中间。
 *
 * ## 为什么单独成文件
 *
 * 不碰 X、不碰 wm_t，只有整数与布尔 —— 这样能在 Mac 上用普通单测覆盖
 * 全部分支，不需要 Xvfb（照 `snap.c` / `cycle.c` 的模式）。
 * 键盘层的时间来源是 `now_ms()`（`CLOCK_MONOTONIC`，契约 §7.4 禁止墙钟）。
 */
#ifndef MING_WM_SUPERKEY_H
#define MING_WM_SUPERKEY_H

#include <stdbool.h>
#include <stdint.h>

/* 轻点判定阈值。400ms 的依据见文件头。 */
#define MING_SUPERKEY_TAP_MS 400u

typedef enum {
    MING_SUPERKEY_IDLE = 0,      /* 没有 Super 按着 */
    MING_SUPERKEY_DOWN_CLEAN,    /* Super 按着，期间没按过别的键 */
    MING_SUPERKEY_DOWN_DIRTY     /* Super 按着，期间按过别的键（组合前缀） */
} ming_superkey_state_t;

typedef struct {
    ming_superkey_state_t state;
    uint64_t down_at_ms;         /* 进入 DOWN_* 的时刻（单调时钟） */
    uint32_t tap_count;          /* 累计触发次数 —— 供测试与诊断 */
    uint32_t reject_slow;        /* 因超阈值被拒的次数 */
    uint32_t reject_dirty;       /* 因是组合键前缀被拒的次数 */
} ming_superkey_t;

/* 归零（`{0}` 也行，但显式函数让调用点的意图清楚）。 */
void ming_superkey_reset(ming_superkey_t *sk);

/* Super **按下**。重复按下（已经 down 时又来一次 press）**不重置**起始时刻
 * —— 键盘自动重复会连发 KeyPress，若每次重置，按住不放就永远超不了阈值，
 * 「长按不触发」的保护会失效。 */
void ming_superkey_press_super(ming_superkey_t *sk, uint64_t now_ms);

/* **非** Super 的键按下。如果 Super 正按着，把状态弄脏。
 * 返回是否真的改变了状态（供调用方决定要不要记日志）。 */
bool ming_superkey_press_other(ming_superkey_t *sk);

/* Super **松开**。返回 true 表示"这是一次轻点，应当切启动器"。
 *
 * 判定条件（全满足才触发）：
 *   ① 当前状态是 `DOWN_CLEAN`（期间没按过别的键）
 *   ② `now_ms - down_at_ms < tap_ms`
 *
 * 无论触发与否，调用后状态一律回到 `IDLE`。 */
bool ming_superkey_release_super(ming_superkey_t *sk, uint64_t now_ms,
                                 uint32_t tap_ms);

/* 当前是否正按着 Super（两种 DOWN 状态都算）。
 * 键盘层用它判断"要不要把这个按键事件当作组合键前缀"。 */
bool ming_superkey_is_down(const ming_superkey_t *sk);

/* 只读的诊断查询（测试与日志用）。 */
const char *ming_superkey_state_name(ming_superkey_state_t state);

#endif /* MING_WM_SUPERKEY_H */
