/* 职责：ming-session 的降级状态机 —— 纯逻辑层（无进程操作、无文件 IO、
 *       无时钟读取）。把契约 §4.1 D1–D4 与 §4.2 硬规则 3/4 中**带时间**的
 *       那部分抽出来，让 60 秒可以被当成一个整数穷举。
 *
 * 契约：docs/design/ming-desktop-ipc-summary.md
 *   §4.1 D1（wm 起不来 → 重试一次 → 内置最小 WM 模式）
 *   §4.1 D2（wm 崩溃 → 立即 --replace；**连续 3 次** → 进 D1）
 *   §4.1 D3（shell 起不来 → 重试一次 → 无 dock/顶栏 + 右上角"应用"按钮）
 *   §4.1 D4（shell 崩溃 → 立即重启 ≤1s）
 *   §4.2 规则 1（桌面永远可用）/ 2（不重置用户数据）
 *        规则 3（降级必须可见）/ 4（降级必须可恢复：RestartComponent 能从
 *        任何降级态恢复；ming-session 每 60s 尝试一次自动恢复）
 *        规则 5（不连锁）
 *
 * 状态：DE-MING-2650 P0（降级矩阵 D1–D4 的最后一个 P0）
 * 负责人：ming-session（会话总管）
 *
 * --- 与 session-launch.c 的分工 ---
 *
 * session-launch.c：**启动顺序**与**一次性**决策（给定输入 → 一个动作）。
 * session-degrade.c：**跨时间的状态**（同一组输入在不同时刻结论不同）。
 * 两者不重叠：launch 回答"现在该不该重启"，degrade 回答"降级到什么时候、
 * 什么时候该再试、试几次算够"。
 */
#ifndef MING_SESSION_DEGRADE_H
#define MING_SESSION_DEGRADE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* ------------------------------------------------------------------ */
/* 可降级组件                                                          */
/* ------------------------------------------------------------------ */

/* 只列**可能进入降级态**的组件。契约 §4.1 的 D5–D8（settings/store/updated/
 * 通知）处置都是"重启"，没有"降级模式" —— 把它们写进 degraded.json 只会
 * 让 UI 弹一个用户无法理解的提示，违反规则 3 的本意（可见 ≠ 噪音）。 */
typedef enum {
    DEGRADE_COMP_WM = 0,
    DEGRADE_COMP_SHELL,
    DEGRADE_COMP_SETTINGS,
    DEGRADE_COMP_COUNT
} ming_degrade_component;

/* 契约 §7 的小写单词名（"wm" / "shell" / "settings"），也是 degraded.json 的键。
 * 未知组件返回 NULL（调用方不得回退到"随便一个名字"：那会写出错误的键）。 */
const char *ming_degrade_component_name(ming_degrade_component comp);

/* 名字 → 组件。未知名字返回 false 且不写 *out。 */
bool ming_degrade_component_from_name(const char *name,
                                      ming_degrade_component *out);

/* ------------------------------------------------------------------ */
/* 降级等级（与 §4.1 的 D 编号对应）                                    */
/* ------------------------------------------------------------------ */

typedef enum {
    DEGRADE_LEVEL_NONE = 0,      /* 正常 */
    DEGRADE_LEVEL_MINIMAL,       /* D1：wm 跑在内置最小模式（无装饰无合成） */
    DEGRADE_LEVEL_NOBAR,         /* D3：无 dock/顶栏（shell 起不来） */
    DEGRADE_LEVEL_RESTART_ONLY,  /* D4：shell 崩溃但能重启（瞬态，通常不入档） */
} ming_degrade_level;

/* 序列化用的字符串（"none" / "minimal" / "nobar" / "restart-only"）。 */
const char *ming_degrade_level_name(ming_degrade_level level);

/* ------------------------------------------------------------------ */
/* 冻结常量                                                            */
/* ------------------------------------------------------------------ */

/* D2：连续崩溃达到此数 → 进 D1（内置最小 WM）。 */
#define MING_DEGRADE_CRASH_LIMIT 3u

/* §4.2 规则 4：每 60s 尝试一次自动恢复。
 * **同时**是 D2 的"连续"窗口期（理由见 session-degrade.c 的说明：
 * 两个时间尺度必须是同一个常量，否则"重试导致崩溃"的循环无法推理）。 */
#define MING_DEGRADE_RETRY_PERIOD_MS 60000u

/* 自动重试的失败上限。达到后停止自动重试（保留 RestartComponent 手动路径），
 * 否则一个永久损坏的组件会让会话每 60s fork 一次直到关机。
 * 3 次 = 3 个 60s 周期 ≈ 3 分钟，足够覆盖"组件本身修好了但需要时间"的情形。 */
#define MING_DEGRADE_RETRY_MAX_FAILURES 3u

/* ------------------------------------------------------------------ */
/* 状态                                                                */
/* ------------------------------------------------------------------ */

typedef struct {
    /* --- 崩溃计数（D2 的"连续 3 次"）--- */
    bool     crash_seeded;          /* 是否已经记过至少一次崩溃 */
    unsigned crash_count;           /* 窗口期内的连续崩溃次数 */
    int64_t  crash_window_start_ms; /* 本轮计数窗口的起点（诊断用） */
    int64_t  last_crash_ms;         /* 上一次崩溃时刻（"连续"的判据） */

    /* --- 降级态（D1/D3）--- */
    ming_degrade_component component; /* 本状态属于哪个组件 */
    ming_degrade_level     level;     /* NONE = 未降级 */
    /* since_epoch_s：首次进入降级态的**墙钟秒**。写进 degraded.json 供 UI
     * 显示"从什么时候开始降级"。必须是墙钟 —— 单调钟的零点在重启后无意义
     * （UI 会显示 1970 年）。所以**判定**用下面的单调钟，**展示**用这个。 */
    int64_t                since_epoch_s;
    /* 以下三个都是**单调钟毫秒**（跨 NTP 跳变不影响判定）。 */
    int64_t                since_mono_ms;   /* 进入降级态的时刻（单调，内部用） */
    int64_t                retry_at_ms;     /* 下一次自动恢复重试的时刻 */
    unsigned               retry_failures; /* 自动重试累计失败次数 */
    char                   reason[128];    /* 诊断用原因（写进 degraded.json 的 reason） */
    /* 契约 §4.1 表格"用户可见"一列**逐字**规定的提示语，写进 degraded.json 的
     * message 字段。为什么由 session 提供而不是 UI 自己硬编码：
     *   · 只有 session 知道"降级的是哪一个组件、降到什么程度"；
     *   · 提示语是契约冻结的文案（"桌面效果已简化，部分功能不可用"），
     *     散落在多个 UI 里迟早会漂移；
     *   · M3 的 shell 只需要把 message 原样显示，不必理解 D1/D3 的区别。
     * 这是规则 3「降级必须可见」从"记录了状态"变成"能显示正确文案"的关键一步。 */
    char                   message[192];
} ming_degrade_state;

/* 初始化并钉死所属组件（level = NONE，计数清零）。
 * component 必须显式传入 —— 靠 memset 归零会让所有组件的状态都变成 WM 的。 */
void ming_degrade_init(ming_degrade_state *st, ming_degrade_component comp);

/* ------------------------------------------------------------------ */
/* 崩溃计数与"连续 3 次 → D1"的窗口期                                    */
/* ------------------------------------------------------------------ */

/* 记一次崩溃，返回**本次之后的**连续崩溃计数（>=1）。
 *
 * "连续"的判据：相邻两次崩溃的间隔 <= MING_DEGRADE_RETRY_PERIOD_MS（60s）。
 * 超过则之前的不算连续，从 1 重新计数。
 * 这条规则的存在理由：一台跑一天的机器上 wm 在 09:00/14:00/20:00 各崩一次
 * （每次都被 --replace 成功恢复），裸计数会误判"连续 3 次"并把桌面永久
 * 降级到 minimal —— 用户莫名失去所有窗口装饰。 */
unsigned ming_degrade_note_crash(ming_degrade_state *st, int64_t now_ms,
                                 ming_degrade_component comp);

/* 计数是否已达 D2 的阈值（连续 3 次 → 转 D1）。 */
bool ming_degrade_crash_limit_reached(const ming_degrade_state *st);

/* 计数是否已过期（距最后一次崩溃超过窗口期 → 组件已证明它能撑住）。
 * 监督循环据此清零计数。 */
bool ming_degrade_crash_expired(const ming_degrade_state *st, int64_t now_ms);

/* 清零崩溃计数（组件健康存活过一个完整周期时调用）。 */
void ming_degrade_clear_crashes(ming_degrade_state *st);

/* ------------------------------------------------------------------ */
/* 降级态：设置 / 到期 / 重试 / 清除（§4.2 规则 3 + 4）                  */
/* ------------------------------------------------------------------ */

/* 进入降级态：level + since（首次）+ reason，retry_at = now + 60s。
 *
 * 已在降级态时：
 *   · since **不重置**（它是用户提示"从什么时候开始降级"的基准）；
 *   · level 只允许**升级**（不允许把"无装饰"降格成"能重启"）；
 *   · reason **刷新**（它是"这一次为什么失败"的描述）；
 *   · retry_at 刷新为一个完整周期（重新判定失败应重新等满 60s，
 *     否则退化成"每轮监督都重试"，退避机制被架空）。 */
/* 进入降级态。
 *
 * 时间有两个参数，**不能合并**：
 *   now_ms   单调钟毫秒 —— 用于 retry_at 的到期判定（跨 NTP 跳变不影响）。
 *   now_epoch_s 墙钟秒 —— 写进 degraded.json 的 since，供 UI 显示"从何时开始"。
 *             传 0 表示"调用方不关心展示时间"（since_epoch_s 记 0）。
 * 单测里两者通常传同一个整数（用例只关心边界，不关心时钟种类）。 */
void ming_degrade_enter(ming_degrade_state *st, ming_degrade_level level,
                        int64_t now_ms, int64_t now_epoch_s,
                        const char *reason);

/* 同上，并附带契约 §4.1 表格"用户可见"一列的**逐字文案**（写进 message 字段）。
 * message 为 NULL 时按 level 取默认文案（见 ming_degrade_default_message）。 */
void ming_degrade_enter_msg(ming_degrade_state *st, ming_degrade_level level,
                            int64_t now_ms, int64_t now_epoch_s,
                            const char *reason, const char *message);

/* 契约 §4.1 "用户可见"列的冻结文案：
 *   D1 minimal      → "桌面效果已简化，部分功能不可用"
 *   D3 nobar        → "桌面组件未启动，可点右上角按钮打开应用"
 *   D4 restart-only → "桌面组件已重启"（D4 只要求"短暂闪一下"，不入档）
 *   NONE            → "" */
const char *ming_degrade_default_message(ming_degrade_level level);

bool ming_degrade_is_degraded(const ming_degrade_state *st);

/* 是否到了自动恢复重试的时刻（now >= retry_at_ms）。 */
bool ming_degrade_retry_due(const ming_degrade_state *st, int64_t now_ms);

/* 自动恢复重试的结果回填：
 *   ok=true  → 清除降级态（规则 4 的闭环）
 *   ok=false → retry_failures++ 且 retry_at 推后一个完整周期
 *              （**不是**指数退避：契约写的是"每 60s 一次"）。 */
void ming_degrade_note_retry(ming_degrade_state *st, int64_t now_ms, bool ok);

/* 是否还应继续自动重试（retry_failures < 上限）。停止重试**不清除**降级态：
 * degraded.json 仍如实记录，只是不再自动拉。 */
bool ming_degrade_should_auto_retry(const ming_degrade_state *st);

/* §4.2 规则 4 后半：RestartComponent() 必须能从任何降级状态恢复。
 * **无条件**清降级态并让重试立即到期（不检查 retry_failures、不检查时间）。 */
void ming_degrade_force_retry(ming_degrade_state *st, int64_t now_ms);

/* 完全清除（组件恢复正常）。 */
void ming_degrade_clear(ming_degrade_state *st);

/* ------------------------------------------------------------------ */
/* degraded.json（§4.2 规则 3"降级必须可见"）                            */
/* ------------------------------------------------------------------ */

/* 序列化。states[i].component 决定键名（契约 §7 的小写单词）。
 *
 * 返回：
 *   > 0  → 写出的字节数（不含 NUL），out 里是合法 JSON，以 '\n' 结尾
 *   = 0  → **没有任何组件降级**（out 被置为空串；调用方应删除 degraded.json）
 *   < 0  → 缓冲区不足 / 参数非法 / states==NULL 而 nstates>0（调用方 bug）。
 *          凡 <0 一律**保留旧文件**：写半截 JSON 会让 UI 解析失败 → 降级提示
 *          消失；把"调用方 bug"误当成"全恢复"去删文件更糟（规则 3 直接失效）。
 *
 * 全恢复时必须能删除文件，而不是留下 {"components":{}}：空对象会让 UI
 * 以为"有降级信息可读"，于是每次启动都去解析一个永远为空的文件。 */
int ming_degrade_json_serialize(const ming_degrade_state states[],
                                size_t nstates, char *out, size_t out_cap);

/* 解析单条组件记录（调用方按组件名切出各自片段后调用）。
 * 返回 false = 不是合法记录（调用方应忽略该条目，不要让一个坏条目
 * 丢掉整个降级状态 —— 那会违反规则 3 的"可见"）。 */
bool ming_degrade_json_parse_component(const char *obj,
                                       ming_degrade_level *level_out,
                                       int64_t *since_out,
                                       char *reason_out, size_t reason_cap);

/* 带 message 的解析变体（UI 侧要显示契约文案时用）。message_out 为 NULL
 * 时等同 ming_degrade_json_parse_component。 */
bool ming_degrade_json_parse_component_msg(const char *obj,
                                           ming_degrade_level *level_out,
                                           int64_t *since_out,
                                           char *reason_out, size_t reason_cap,
                                           char *message_out, size_t message_cap);

/* 整个文件里是否至少有一个组件条目（用于"全恢复 → 删文件"的反向判定）。 */
bool ming_degrade_json_has_components(const char *body);

/* ------------------------------------------------------------------ */
/* 文件层（本模块唯一做真实 IO 的部分；与上面纯逻辑分开标注）            */
/* ------------------------------------------------------------------ */

/* 原子写 degraded.json：同目录临时文件 → fchmod 0600 → fsync → rename →
 * fsync 目录。返回 0 成功。
 *
 * 为什么必须原子：读方是 ming-shell / ming-settings（**另一个进程**），
 * 它们在任意时刻可能来读。非原子写（O_TRUNC 后 write）会让读方看到半截
 * JSON → 解析失败 → 降级提示不显示 → 恰好违反 §4.2 规则 3。 */
int ming_degrade_write_file(const char *path, const char *body, size_t len);

/* 删掉 degraded.json（全恢复时调用）。文件不存在算成功（幂等）。 */
int ming_degrade_remove_file(const char *path);

#endif /* MING_SESSION_DEGRADE_H */
