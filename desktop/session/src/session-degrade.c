/* 职责：ming-session 的**降级状态机**（契约 §4.1 D1–D4 + §4.2 硬规则 3/4）的纯逻辑：
 *         1) 崩溃计数与"连续 3 次 → 转 D1"的**窗口期**判定（§4.1 D2）
 *         2) 降级状态的设置 / 到期 / 重试 / 清除（§4.2 规则 4"降级必须可恢复"）
 *         3) degraded.json 的序列化与解析（§4.2 规则 3"降级必须可见"）
 *       全部不碰进程、不碰文件、不碰时钟（时间由调用方传入），
 *       可在无 Linux 的机器上用 cmocka 穷举边界。
 *
 * 契约：docs/design/ming-desktop-ipc-summary.md
 *   §4.1 D1「2s 内 _NET_SUPPORTING_WM_CHECK 无效 → 重试一次 → 仍失败则用
 *            内置最小 WM 模式」
 *   §4.1 D2「运行中崩溃 → 立即 --replace；**连续 3 次** → 进 D1」
 *   §4.1 D3「Shell1.Ready 5s 超时 → 重试一次 → 仍失败则无 dock/顶栏运行」
 *   §4.1 D4「运行中崩溃 → 立即重启（≤1s）」
 *   §4.2 规则 1「桌面永远可用」/ 规则 2「不重置用户数据」
 *        规则 3「降级必须可见」/ 规则 4「降级必须可恢复，每 60s 尝试自动恢复」
 *        规则 5「不连锁」
 *
 * 状态：DE-MING-2650 P0（降级矩阵 D1–D4 的最后一个 P0）
 * 负责人：ming-session（会话总管）
 *
 * --- 为什么单独一个模块，而不是继续放在 session-launch.c ---
 *
 * session-launch.c 是"启动顺序 + 一次性决策"（给定输入返回一个枚举）。
 * 降级恢复是**带时间的状态机**：同一组输入在不同时刻会得出不同结论
 * （"现在还没到 60s，别动" vs "到点了，重试"）。这类逻辑最容易出的 bug 是
 * 边界（<= 还是 <、窗口期从哪一刻算、重试失败要不要把计时器推后），
 * 而它们全都无法在真机上稳定复现（要等 60s × N 轮）。
 * 抽成"时间由调用方传入"的纯函数后，60 秒可以被当成一个整数穷举 ——
 * 这是本模块存在的全部理由。
 *
 * --- 修复的现状缺陷 ---
 *
 * session-launch.c:154 的旧实现：`return st->degraded ? SUPERVISE_GIVE_UP
 * : SUPERVISE_RESTART;` —— 组件一旦降级就**永久放弃**，只等人工
 * RestartComponent。这直接违反 §4.2 规则 4（"ming-session 每 60s 尝试一次
 * 自动恢复"）：WM 一旦进了 minimal 模式，用户除非自己发现并手动重启组件，
 * 否则整个会话都跑在降级模式里。而 mark_degraded() 更只是打了一行日志
 * （main.c:155-176），既没有状态文件（规则 3 的"可见"无从谈起），
 * 也没有到期时间（规则 4 的"可恢复"无从谈起）。
 */

/* 特性宏必须在**所有系统头之前**（与 main.c / session-peers.c 同一套约定）。
 *   _GNU_SOURCE       → O_CLOEXEC / O_DIRECTORY（POSIX 2008 里 O_CLOEXEC 是
 *                       XSI/扩展位，严格 -std=c11 下不暴露）
 *   _POSIX_C_SOURCE   → fchmod / lstat / fsync / fchmod */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include "session-degrade.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

/* 可移植性垫片（与 session-peers.c 同一套约定）：O_NOFOLLOW / O_DIRECTORY
 * 是 Linux/POSIX.1-2008 标志，macOS 的类型检查宿主没有。目标平台（Debian）
 * 有 —— 那里由内核在 open(2) 里拒绝符号链接，没有 TOCTOU 窗口。
 * 没有该标志的宿主退化为"lstat 判型后再 open"：符号链接仍然被拒，
 * 只是理论上有极短的 TOCTOU 窗口（仅存在于测试宿主，不影响产品路径）。 */
#ifndef O_NOFOLLOW
#define MING_DEGRADE_NO_O_NOFOLLOW 1
#define O_NOFOLLOW 0
#endif
#ifndef O_DIRECTORY
#define O_DIRECTORY 0
#endif

/* ------------------------------------------------------------------ */
/* 组件名 ⇄ 枚举（degraded.json 的键是契约 §7 的小写单词）              */
/* ------------------------------------------------------------------ */

/* 契约 §7 表格："组件名（RestartComponent）| 小写单词 | shell、wm、settings、
 * store、updated"。这里只列**可能降级**的组件 —— 可选组件（store/updated/
 * 通知/输入法/音频/电源）崩溃就是重启，不构成"降级态"，不进 degraded.json。
 * 理由：契约 §4.1 的 D5–D8 给它们的处置都是"重启"，没有"降级模式"，
 * 把它们写进降级文件只会让 UI 弹一个用户无法理解的提示。 */
static const struct {
    const char *name;
    ming_degrade_component comp;
} k_degrade_names[] = {
    { "wm",      DEGRADE_COMP_WM },
    { "shell",   DEGRADE_COMP_SHELL },
    { "settings", DEGRADE_COMP_SETTINGS },
};

#define K_DEGRADE_NAME_COUNT \
    (sizeof(k_degrade_names) / sizeof(k_degrade_names[0]))

const char *ming_degrade_component_name(ming_degrade_component comp)
{
    for (size_t i = 0; i < K_DEGRADE_NAME_COUNT; i++) {
        if (k_degrade_names[i].comp == comp)
            return k_degrade_names[i].name;
    }
    return NULL;
}

bool ming_degrade_component_from_name(const char *name,
                                      ming_degrade_component *out)
{
    if (name == NULL || out == NULL)
        return false;
    for (size_t i = 0; i < K_DEGRADE_NAME_COUNT; i++) {
        if (strcmp(k_degrade_names[i].name, name) == 0) {
            *out = k_degrade_names[i].comp;
            return true;
        }
    }
    return false;
}

/* ------------------------------------------------------------------ */
/* 崩溃计数与"连续 3 次 → D1"的窗口期                                   */
/* ------------------------------------------------------------------ */

/* 契约 §4.1 D2 只说"连续 3 次崩溃"，没定义"连续"。**没有窗口期的裸计数是
 * 错的**：一台跑了一整天的机器，wm 在 09:00、14:00、20:00 各崩一次（三次都
 * 被成功 --replace 恢复，用户毫无感知），裸计数会在这时判定"连续 3 次"
 * 并把桌面永久降级到 minimal —— 用户会莫名其妙失去所有窗口装饰。
 *
 * 因此这里定义"连续" = **相邻两次崩溃的间隔都在窗口期内**（60s）。
 * 60s 的取值理由：
 *   · 下限：D4 要求 shell ≤1s 恢复、D2 要求 wm 立即 --replace，正常恢复
 *     后崩溃间隔应当以小时计。60s 远大于任何合理的恢复耗时。
 *   · 上限：契约 §4.2 规则 4 规定"每 60s 尝试一次自动恢复"，两者取同一
 *     常量可以让"重试周期"与"崩溃窗口期"对齐 —— 一轮自动恢复重试就是
 *     一个窗口期，用户能看到的因果链是"重试了还是崩 → 记一次"。
 *   · 必须是**同一常量**（MING_DEGRADE_WINDOW_MS）：两处用不同数字会让
 *     "重试导致崩溃"这一类循环在两个时间尺度上互相打架，边界不可推理。 */
#define MING_DEGRADE_WINDOW_MS 60000

unsigned ming_degrade_note_crash(ming_degrade_state *st, int64_t now_ms,
                                 ming_degrade_component comp)
{
    if (st == NULL)
        return 0;

    if (!st->crash_seeded) {
        /* 首次崩溃：计数 1，窗口从这一刻开始。 */
        st->crash_seeded = true;
        st->crash_count = 1;
        st->crash_window_start_ms = now_ms;
        st->last_crash_ms = now_ms;
        (void)comp;
        return st->crash_count;
    }

    /* 距**上一次**崩溃超过窗口期 → 之前那些崩溃不算"连续"，重新计数。
     * 注意判据是 last_crash_ms（相邻间隔）而不是 window_start_ms：
     * 用 window_start 会让"每 50s 崩一次"永远落在同一个窗口里，
     * 从而在 150s 后误判成连续 3 次（而实际上每次都被成功恢复）。 */
    if (now_ms - st->last_crash_ms > (int64_t)MING_DEGRADE_WINDOW_MS) {
        st->crash_count = 1;
        st->crash_window_start_ms = now_ms;
        st->last_crash_ms = now_ms;
        return st->crash_count;
    }

    st->crash_count++;
    st->last_crash_ms = now_ms;
    return st->crash_count;
}

bool ming_degrade_crash_limit_reached(const ming_degrade_state *st)
{
    if (st == NULL || !st->crash_seeded)
        return false;
    return st->crash_count >= MING_DEGRADE_CRASH_LIMIT;
}

/* 崩溃计数是否已过期（最后一次崩溃距 now 超过窗口期）。
 * 用途：监督循环里"组件健康存活了一段时间"就应当把计数清零，否则
 * "连续"这个词就没有意义 —— 一个撑过窗口期的组件已经证明它能跑。 */
bool ming_degrade_crash_expired(const ming_degrade_state *st, int64_t now_ms)
{
    if (st == NULL || !st->crash_seeded)
        return true;
    return (now_ms - st->last_crash_ms) > (int64_t)MING_DEGRADE_WINDOW_MS;
}

void ming_degrade_clear_crashes(ming_degrade_state *st)
{
    if (st == NULL)
        return;
    st->crash_seeded = false;
    st->crash_count = 0;
    st->crash_window_start_ms = 0;
    st->last_crash_ms = 0;
}

/* ------------------------------------------------------------------ */
/* 降级状态：设置 / 到期 / 重试 / 清除（§4.2 规则 3 + 4）                */
/* ------------------------------------------------------------------ */

void ming_degrade_init(ming_degrade_state *st, ming_degrade_component comp)
{
    if (st == NULL)
        return;
    /* component 必须由调用方钉死，**不能**靠 memset 归零得到：归零等于
     * 默认把状态当成 WM 的，于是 shell 的降级会被写进 degraded.json 的
     * "wm" 键 —— UI 于是提示"桌面效果已简化"，而真正坏的是外壳。
     * 这种错误在真机上极难发现（两个键都存在、格式也合法）。 */
    memset(st, 0, sizeof(*st));
    st->component = comp;
    st->level = DEGRADE_LEVEL_NONE;
    st->retry_failures = 0;
}

/* 进入降级态。retry_at = now + 60s（§4.2 规则 4 的自动恢复周期）。
 *
 * 注意"已在降级态时再次调用"的语义：**不重置** since（第一次降级的时刻是
 * 用户提示的基准 —— 重置会让提示永远显示"刚刚降级"），但**要**刷新
 * retry_at（每次重新判定失败都应该重新开始等一个完整周期，否则会退化成
 * "每轮监督都重试"，把退避机制彻底架空）。 */
/* 契约 §4.1 表格"用户可见"一列的**逐字**文案（冻结）。
 * 逐字照抄而不是自己改写成"更好听的句子"：这条文案是契约的一部分，
 * 验收时要能对上；UI 只负责显示，不负责措辞。 */
const char *ming_degrade_default_message(ming_degrade_level level)
{
    switch (level) {
    case DEGRADE_LEVEL_MINIMAL:
        return "桌面效果已简化，部分功能不可用";       /* D1 */
    case DEGRADE_LEVEL_NOBAR:
        return "桌面组件未启动，可点右上角按钮打开应用"; /* D3 */
    case DEGRADE_LEVEL_RESTART_ONLY:
        return "桌面组件已重启";                       /* D4（瞬态，通常不入档） */
    case DEGRADE_LEVEL_NONE:
        break;
    }
    return "";
}

void ming_degrade_enter(ming_degrade_state *st, ming_degrade_level level,
                        int64_t now_ms, int64_t now_epoch_s, const char *reason)
{
    ming_degrade_enter_msg(st, level, now_ms, now_epoch_s, reason, NULL);
}

void ming_degrade_enter_msg(ming_degrade_state *st, ming_degrade_level level,
                            int64_t now_ms, int64_t now_epoch_s,
                            const char *reason, const char *message)
{
    if (st == NULL)
        return;
    if (st->level == DEGRADE_LEVEL_NONE) {
        st->level = level;
        st->since_mono_ms = now_ms;
        st->since_epoch_s = now_epoch_s;
        st->reason[0] = '\0';
        if (reason != NULL && reason[0] != '\0') {
            snprintf(st->reason, sizeof(st->reason), "%s", reason);
        }
        snprintf(st->message, sizeof(st->message), "%s",
                 (message != NULL && message[0] != '\0')
                     ? message : ming_degrade_default_message(level));
    } else {
        /* 已在降级：**不重置 since**（它是用户提示"从什么时候开始"的基准，
         * 重置会让提示永远显示"刚刚降级"）。
         * 等级只允许**升级**（枚举序比较），不允许降级 —— 否则一次较弱的
         * 判定会把"无装饰"的严重状态降格成"能重启"，UI 提示随之变轻。
         * reason 只要调用方给了就刷新：它是"这一次为什么判定失败"的描述，
         * 保留首次的旧原因会让日志/提示与当前事实不符。 */
        if ((int)level > (int)st->level) {
            st->level = level;
        }
        if (reason != NULL && reason[0] != '\0') {
            snprintf(st->reason, sizeof(st->reason), "%s", reason);
        }
        /* message 跟随 level（显式给了就用显式的）。 */
        snprintf(st->message, sizeof(st->message), "%s",
                 (message != NULL && message[0] != '\0')
                     ? message : ming_degrade_default_message(st->level));
    }
    st->retry_at_ms = now_ms + (int64_t)MING_DEGRADE_RETRY_PERIOD_MS;
}

bool ming_degrade_is_degraded(const ming_degrade_state *st)
{
    return st != NULL && st->level != DEGRADE_LEVEL_NONE;
}

/* 是否到了自动恢复重试的时刻（§4.2 规则 4：每 60s 一次）。 */
bool ming_degrade_retry_due(const ming_degrade_state *st, int64_t now_ms)
{
    if (!ming_degrade_is_degraded(st))
        return false;
    return now_ms >= st->retry_at_ms;
}

/* 自动恢复重试的结果回填。
 *
 * ok = true  → 清除降级态（组件真的起来了，规则 4 达成闭环）
 * ok = false → 计数 +1，并把 retry_at 推后一个完整周期（**不是**指数退避）：
 *              契约 §4.2 规则 4 写的是"每 60s 尝试一次"，改成指数退避会让
 *              用户等 2 分钟、4 分钟…… 与契约不符，而且降级态的组件通常
 *              是"起不来"而不是"起得太频繁"，退避对它们没有意义。
 *              连续失败 3 次后停止自动重试（保留 RestartComponent 手动路径），
 *              否则一个永久损坏的组件会让会话每 60s fork 一次直到关机。 */
void ming_degrade_note_retry(ming_degrade_state *st, int64_t now_ms, bool ok)
{
    if (st == NULL)
        return;
    if (ok) {
        ming_degrade_clear(st);
        return;
    }
    st->retry_failures++;
    st->retry_at_ms = now_ms + (int64_t)MING_DEGRADE_RETRY_PERIOD_MS;
}

/* 是否还应继续自动重试。retry_failures 达到上限后停止 —— 但**不清除**
 * 降级态：degraded.json 必须继续如实记录"这个组件仍在降级"，只是我们不再
 * 每 60s 试一次。用户随时可以用 RestartComponent 强制再来（见
 * ming_degrade_force_retry）。 */
bool ming_degrade_should_auto_retry(const ming_degrade_state *st)
{
    if (!ming_degrade_is_degraded(st))
        return false;
    return st->retry_failures < MING_DEGRADE_RETRY_MAX_FAILURES;
}

/* §4.2 规则 4 后半："RestartComponent() 必须能从任何降级状态恢复回正常"。
 * 实现要点：**无条件**清除降级态并让重试立即到期 —— 不检查 retry_failures、
 * 不检查时间。这是用户显式表达"现在就试"的意图，任何"还在退避中，请稍候"
 * 都是在跟用户对着干（而且会让"恢复不了"这个结论无法被证伪）。 */
void ming_degrade_force_retry(ming_degrade_state *st, int64_t now_ms)
{
    if (st == NULL)
        return;
    /* 保留 level/since/reason（如果随后拉起失败，还要继续如实记录），
     * 只把"何时再试"重置为"立刻"。 */
    st->retry_failures = 0;
    st->retry_at_ms = now_ms;
}

void ming_degrade_clear(ming_degrade_state *st)
{
    if (st == NULL)
        return;
    /* 保留 component（清除的是"降级态"，不是"这是哪个组件的状态"）。 */
    ming_degrade_init(st, st->component);
}

const char *ming_degrade_level_name(ming_degrade_level level)
{
    switch (level) {
    case DEGRADE_LEVEL_NONE:         return "none";
    case DEGRADE_LEVEL_MINIMAL:      return "minimal";      /* D1：内置最小 WM */
    case DEGRADE_LEVEL_NOBAR:        return "nobar";        /* D3：无 dock/顶栏 */
    case DEGRADE_LEVEL_RESTART_ONLY: return "restart-only"; /* D4：仅重启 */
    }
    return "none";
}

/* ------------------------------------------------------------------ */
/* degraded.json（§4.2 规则 3"降级必须可见"）                            */
/* ------------------------------------------------------------------ */

/* 为什么是"session 写文件、UI 读文件"，而不是 session 弹通知：
 * 契约 §4.2 规则 3 要求"一次性用户可见提示（通知或顶栏图标）"。但通知守护
 * 与顶栏都住在 ming-shell 里 —— 而 D3/D4 恰恰是 shell 起不来/崩了。
 * 在 shell 里做提示，最需要提示的那一刻恰恰没有提示器（自举悖论）。
 * 因此本轮的分工是：
 *   · session 只负责**如实记录状态**（本文件 + 原子写），它永远在；
 *   · 显示责任交给 M3/M5 的 shell / settings —— 它们启动时读一次
 *     degraded.json，把"桌面效果已简化"显示出来；shell 自己崩了则由它
 *     重启后读文件补显示（这也顺带让 D4 的"短暂闪一下"变成可解释的）。
 * 这是 M3 之前唯一不依赖被降级组件自身的方案。 */

/* 契约给的示例：
 *   {"components":{"wm":{"level":"minimal","since":<ts>,"reason":"..."}}, ...}
 * 这里严格按这个形状输出（顶层 components 对象，键是组件名）。 */
int ming_degrade_json_serialize(const ming_degrade_state states[],
                                size_t nstates, char *out, size_t out_cap)
{
    size_t used = 0;
    bool any = false;

    if (out == NULL || out_cap == 0)
        return -1;
    /* states == NULL 但 nstates > 0 是**调用方 bug**，必须报错而不是返回 0。
     * 返回 0 的语义是"没有任何组件降级 → 删文件"—— 一次调用方 bug 就会让
     * session 把 degraded.json 删掉，降级提示从 UI 上消失（违反规则 3）。
     * 宁可保留旧文件、日志里报错，也不要静默丢掉"系统已降级"这个事实。 */
    if (states == NULL && nstates > 0)
        return -1;

    /* 先算一遍有多少条要写：全恢复时必须能删除文件（调用方据返回值判断）。 */
    for (size_t i = 0; i < nstates; i++) {
        if (ming_degrade_is_degraded(&states[i]))
            any = true;
    }
    if (!any) {
        /* 返回 0 且写出空串：调用方据此**删除** degraded.json。
         * 不写 "{}" —— 一个空对象文件会让 UI 以为"有降级信息可读"，
         * 于是每次启动都去解析一个永远为空的文件。 */
        out[0] = '\0';
        return 0;
    }

    int n = snprintf(out, out_cap, "{\"components\":{");
    if (n < 0 || (size_t)n >= out_cap)
        return -1;
    used = (size_t)n;

    bool first = true;
    for (size_t i = 0; i < nstates; i++) {
        const ming_degrade_state *st = &states[i];
        const char *name;
        if (!ming_degrade_is_degraded(st))
            continue;
        name = ming_degrade_component_name(st->component);
        if (name == NULL)
            continue;
        /* reason 是内部字符串（"D1 builtin-minimal-wm" 之类），但仍要转义：
         * 它可能被调用方塞进用户可见的错误信息（含引号/反斜杠/控制字符），
         * 一个未转义的引号会让整个文件变成非法 JSON，UI 于是**静默**丢掉
         * 降级提示 —— 恰好违反规则 3。 */
        n = snprintf(out + used, out_cap - used, "%s\"%s\":{\"level\":\"%s\","
                     "\"since\":%lld,\"message\":\"",
                     first ? "" : ",", name,
                     ming_degrade_level_name(st->level),
                     (long long)st->since_epoch_s);
        if (n < 0 || (size_t)n >= out_cap - used)
            return -1;
        used += (size_t)n;

        for (const char *p = st->message; *p != '\0'; p++) {
            char esc[8];
            size_t el;
            unsigned char ch = (unsigned char)*p;
            if (ch == '"' || ch == '\\') {
                esc[0] = '\\'; esc[1] = (char)ch; esc[2] = '\0'; el = 2;
            } else if (ch == '\n') { memcpy(esc, "\\n", 3); el = 2; }
            else if (ch == '\r')    { memcpy(esc, "\\r", 3); el = 2; }
            else if (ch == '\t')    { memcpy(esc, "\\t", 3); el = 2; }
            else if (ch < 0x20u) {
                snprintf(esc, sizeof(esc), "\\u%04x", (unsigned)ch);
                el = 6;
            } else {
                esc[0] = (char)ch; esc[1] = '\0'; el = 1;
            }
            if (used + el >= out_cap)
                return -1;
            memcpy(out + used, esc, el);
            used += el;
        }
        n = snprintf(out + used, out_cap - used, "\",\"reason\":\"");
        if (n < 0 || (size_t)n >= out_cap - used)
            return -1;
        used += (size_t)n;

        /* reason 是内部诊断字符串，同样要转义（理由见上）。 */
        for (const char *p = st->reason; *p != '\0'; p++) {
            char esc[8];
            size_t el;
            unsigned char ch = (unsigned char)*p;
            if (ch == '"' || ch == '\\') {
                esc[0] = '\\'; esc[1] = (char)ch; esc[2] = '\0'; el = 2;
            } else if (ch == '\n') { memcpy(esc, "\\n", 3); el = 2; }
            else if (ch == '\r')    { memcpy(esc, "\\r", 3); el = 2; }
            else if (ch == '\t')    { memcpy(esc, "\\t", 3); el = 2; }
            else if (ch < 0x20u) {
                snprintf(esc, sizeof(esc), "\\u%04x", (unsigned)ch);
                el = 6;
            } else {
                esc[0] = (char)ch; esc[1] = '\0'; el = 1;
            }
            if (used + el >= out_cap)
                return -1;
            memcpy(out + used, esc, el);
            used += el;
        }

        n = snprintf(out + used, out_cap - used, "\"}");
        if (n < 0 || (size_t)n >= out_cap - used)
            return -1;
        used += (size_t)n;
        first = false;
    }

    n = snprintf(out + used, out_cap - used, "}}\n");
    if (n < 0 || (size_t)n >= out_cap - used)
        return -1;
    used += (size_t)n;
    return (int)used;
}

/* 最小 JSON 解析：只认本模块自己写出的形状。
 *
 * 为什么不用通用 JSON 库：session 是 C11 零依赖（除 libxcb 可选），
 * 引一个 JSON 库为读一个 5 行的自有格式不值得，而且**解析器面积越大，
 * 被畸形文件打挂的机会越多**（degraded.json 在 $XDG_RUNTIME_DIR 下，
 * 同用户可写 —— 虽然信任边界内，但 session 是会话 leader，崩了全桌面没了）。
 * 因此这里只做"逐组件找 level/since"，任何不认识的内容跳过。
 * 测试覆盖：往返、畸形输入、空对象、缺字段、多余字段。 */
static bool find_json_string(const char *hay, const char *key,
                             char *out, size_t out_cap)
{
    const char *p = strstr(hay, key);
    if (p == NULL)
        return false;
    p += strlen(key);
    /* 允许 "key":"value" 之间有空白 */
    while (*p == ' ' || *p == '\t')
        p++;
    if (*p != ':')
        return false;
    p++;
    while (*p == ' ' || *p == '\t')
        p++;
    if (*p != '"')
        return false;
    p++;
    size_t i = 0;
    while (*p != '\0' && *p != '"') {
        if (i + 1 < out_cap)
            out[i++] = *p;
        p++;
    }
    out[i] = '\0';
    return true;
}

static bool find_json_int(const char *hay, const char *key, long long *out)
{
    const char *p = strstr(hay, key);
    if (p == NULL)
        return false;
    p += strlen(key);
    while (*p == ' ' || *p == '\t')
        p++;
    if (*p != ':')
        return false;
    p++;
    while (*p == ' ' || *p == '\t')
        p++;
    char *end = NULL;
    long long v = strtoll(p, &end, 10);
    if (end == p)
        return false;
    *out = v;
    return true;
}

/* 解析 degraded.json 的**单条**组件记录（调用方按组件名切出各自片段）。
 * 返回 false = 这段不是合法的组件记录（调用方应当忽略而不是报错：
 * 一个坏条目不该让整个降级状态丢失，否则规则 3 的"可见"就断了）。 */
bool ming_degrade_json_parse_component(const char *obj,
                                       ming_degrade_level *level_out,
                                       int64_t *since_out,
                                       char *reason_out, size_t reason_cap)
{
    /* message 由 ming_degrade_json_parse_component_msg 读取；这里保持原签名
     * （UI 侧只需要 level/since/reason 就能工作，message 是可选增强）。 */
    char lvl[32];

    if (obj == NULL || level_out == NULL || since_out == NULL)
        return false;
    if (!find_json_string(obj, "\"level\"", lvl, sizeof(lvl)))
        return false;
    if (strcmp(lvl, "minimal") == 0)
        *level_out = DEGRADE_LEVEL_MINIMAL;
    else if (strcmp(lvl, "nobar") == 0)
        *level_out = DEGRADE_LEVEL_NOBAR;
    else if (strcmp(lvl, "restart-only") == 0)
        *level_out = DEGRADE_LEVEL_RESTART_ONLY;
    else
        return false;

    long long since = 0;
    if (!find_json_int(obj, "\"since\"", &since))
        return false;
    *since_out = (int64_t)since;

    if (reason_out != NULL && reason_cap > 0) {
        if (!find_json_string(obj, "\"reason\"", reason_out, reason_cap))
            reason_out[0] = '\0';
    }
    return true;
}

bool ming_degrade_json_has_components(const char *body)
{
    if (body == NULL)
        return false;
    const char *p = strstr(body, "\"components\"");
    if (p == NULL)
        return false;
    /* 必须是非空对象：{"components":{}} 视为"没有降级"。 */
    p = strchr(p, '{');
    if (p == NULL)
        return false;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r')
        p++;
    return *p == '"';
}

/* ------------------------------------------------------------------ */
/* 文件层：degraded.json 的原子写 / 读 / 删除                          */
/*                                                                    */
/* 这一段是本文件唯一做真实 IO 的部分（其余全是纯逻辑）。之所以仍然放在 */
/* 同一文件里：格式（serialize/parse）与落盘必须一起演进 —— 拆到两个文件 */
/* 最容易出现的缺陷是"格式改了、原子写还在用旧的临时文件名约定"。      */
/* ------------------------------------------------------------------ */

/* 把 len 字节写满（EINTR 重试）。返回 0 成功。 */
static int degrade_write_full(int fd, const char *buf, size_t len)
{
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, buf + off, len - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            return -1;
        }
        if (n == 0)
            return -1;
        off += (size_t)n;
    }
    return 0;
}

/* 目录 fsync：rename 后不 fsync 目录，断电时可能"文件内容新、目录项旧"。
 * 失败不算致命（部分文件系统不支持），只影响断电时序。 */
static void degrade_fsync_dir_of(const char *path)
{
    char dir[600];
    size_t n = strlen(path);
    if (n == 0 || n >= sizeof(dir))
        return;
    memcpy(dir, path, n + 1);
    char *slash = strrchr(dir, '/');
    if (slash == NULL)
        return;
    if (slash == dir)
        slash[1] = '\0';
    else
        *slash = '\0';
    int dfd = open(dir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dfd < 0)
        return;
    (void)fsync(dfd);
    close(dfd);
}

/* 原子写 degraded.json。返回 0 成功。
 *
 * 为什么必须原子：读方是 ming-shell / ming-settings（另一个进程），它们在
 * 任意时刻可能来读。非原子写（O_TRUNC 后 write）会让读方看到一个**半截
 * JSON** —— 解析失败 → 降级提示不显示 → 恰好违反规则 3（降级必须可见）。
 * 做法与 allowed-peers 一致：同目录临时文件 → fchmod 0600 → fsync →
 * rename → fsync 目录。O_NOFOLLOW 防止临时文件被换成符号链接。 */
int ming_degrade_write_file(const char *path, const char *body, size_t len)
{
    if (path == NULL || body == NULL) {
        errno = EINVAL;
        return -1;
    }
    char tmp[700];
    int tn = snprintf(tmp, sizeof(tmp), "%s.tmp", path);
    if (tn < 0 || (size_t)tn >= sizeof(tmp)) {
        errno = ENAMETOOLONG;
        return -1;
    }
#ifdef MING_DEGRADE_NO_O_NOFOLLOW
    /* 没有 O_NOFOLLOW 的宿主：先 lstat 判型，符号链接直接拒绝。 */
    {
        struct stat lst;
        if (lstat(tmp, &lst) == 0 && S_ISLNK(lst.st_mode)) {
            errno = EINVAL;
            return -1;
        }
    }
#endif
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0)
        return -1;
    /* 显式收紧并验证权限：不假设创建时的 mode 生效（umask 干扰）。
     * degraded.json 里没有秘密，但它是**会话状态**，世界可写等于让任何
     * 本地进程能伪造"系统已降级"的提示。 */
    if (fchmod(fd, 0600) != 0) {
        int saved = errno;
        close(fd);
        (void)unlink(tmp);
        errno = saved;
        return -1;
    }
    if (degrade_write_full(fd, body, len) != 0) {
        int saved = errno;
        close(fd);
        (void)unlink(tmp);
        errno = saved;
        return -1;
    }
    if (fsync(fd) != 0) {
        int saved = errno;
        close(fd);
        (void)unlink(tmp);
        errno = saved;
        return -1;
    }
    if (close(fd) != 0) {
        int saved = errno;
        (void)unlink(tmp);
        errno = saved;
        return -1;
    }
    if (rename(tmp, path) != 0) {
        int saved = errno;
        (void)unlink(tmp);
        errno = saved;
        return -1;
    }
    degrade_fsync_dir_of(path);
    return 0;
}

/* 删掉 degraded.json（全恢复时调用）。文件不存在不算错误（幂等）：
 * 监督循环每轮都可能走到这里，EEXIST/ENOENT 都当成功。 */
int ming_degrade_remove_file(const char *path)
{
    if (path == NULL) {
        errno = EINVAL;
        return -1;
    }
    if (unlink(path) == 0)
        return 0;
    if (errno == ENOENT)
        return 0;
    return -1;
}

/* 带 message 的解析变体（UI 侧要显示契约文案时用）。
 * message_out 为 NULL 时等同 ming_degrade_json_parse_component。 */
bool ming_degrade_json_parse_component_msg(const char *obj,
                                           ming_degrade_level *level_out,
                                           int64_t *since_out,
                                           char *reason_out, size_t reason_cap,
                                           char *message_out, size_t message_cap)
{
    if (!ming_degrade_json_parse_component(obj, level_out, since_out,
                                           reason_out, reason_cap))
        return false;
    if (message_out != NULL && message_cap > 0) {
        if (!find_json_string(obj, "\"message\"", message_out, message_cap))
            message_out[0] = '\0';
    }
    return true;
}
