/* 职责：greeter 的关机/重启请求 —— 请求路径构造、目录准备、原子写、
 *       失败分类与"请求已写但没人处理"的状态机。全部为**纯逻辑或纯 POSIX**，
 *       不依赖 GTK/GLib，因此可以在 macOS 上做类型检查与真单测。
 * 契约：docs/design/ming-desktop-ipc-summary.md §8 判断 4「关机/重启/注销/挂起
 *       只有 ming-session 能执行」→ greeter 阶段没有 ming-session，因此 greeter
 *       **不**直接调 logind（§7.2 的 Manager.PowerOff 是会话侧的路径，
 *       dbus-api.md:492 明说"polkit 交互在 greeter 阶段不可用"），只提交请求。
 *       docs/design/ming-desktop-dbus-api.md §0.2：面向用户的错误必须是
 *       ≤40 字的中文短句、无术语、无堆栈。
 * 状态：M2 修复 —— 原实现 fopen("/run/ming/...") 静默失败（目录从未创建、
 *       且没有任何消费者），本模块把每一步都变成可分类、可显示的错误。
 * 负责人：ming-greeter（登录界面）
 */
#ifndef MING_GREETER_POWER_H
#define MING_GREETER_POWER_H

#include <stdbool.h>
#include <stddef.h>

/* 请求目录：0700 root:root。由本模块按需创建（原来全仓 0 处创建 /run/ming）。 */
#define GREETER_POWER_RUN_DIR "/run/ming"

/* 请求已写入后等待"系统真的动起来"的上限。超时 → 明确告诉用户没人处理，
 * 绝不把"文件写成功"当成"正在关机"。 */
#define GREETER_POWER_RESPONSE_TIMEOUT_MS 20000u

typedef enum {
    GREETER_POWER_SHUTDOWN = 0,
    GREETER_POWER_REBOOT,
} greeter_power_kind;

typedef enum {
    GREETER_POWER_ERR_NONE = 0,
    GREETER_POWER_ERR_INVALID_KIND,   /* 未知 kind / 空目录 / 空指针 */
    GREETER_POWER_ERR_PATH_TOO_LONG,  /* 缓冲区装不下请求路径 */
    GREETER_POWER_ERR_NO_DIR,         /* /run/ming 不存在且建不出来 */
    GREETER_POWER_ERR_NOT_A_DIR,      /* /run/ming 存在但不是目录 */
    GREETER_POWER_ERR_UNSAFE_DIR,     /* 目录组/其他可写 → 拒绝写入（防伪造请求） */
    GREETER_POWER_ERR_PERMISSION,     /* EACCES / EPERM */
    GREETER_POWER_ERR_READ_ONLY,      /* EROFS */
    GREETER_POWER_ERR_NO_SPACE,       /* ENOSPC */
    GREETER_POWER_ERR_IO,             /* 其余 errno */
} greeter_power_error;

typedef enum {
    GREETER_POWER_IDLE = 0,      /* 没点过 */
    GREETER_POWER_PENDING,       /* 请求已写入，等系统响应 */
    GREETER_POWER_FAILED,        /* 写入失败（已显示原因） */
    GREETER_POWER_UNANSWERED,    /* 写入成功但超时无人处理（已显示原因） */
} greeter_power_state;

typedef enum {
    GREETER_POWER_EV_CLICKED = 0,  /* 用户点了按钮（含失败后重试） */
    GREETER_POWER_EV_SUBMITTED,    /* 请求文件写成功 */
    GREETER_POWER_EV_FAILED,       /* 写入失败 */
    GREETER_POWER_EV_TIMEOUT,      /* 等超时 */
} greeter_power_event;

/* kind → 文件名里的 token（"shutdown"/"reboot"）；未知返回 NULL。 */
const char *greeter_power_kind_token(greeter_power_kind kind);

/* kind → 界面用的中文词（"关机"/"重启"）；未知返回 NULL。 */
const char *greeter_power_kind_word(greeter_power_kind kind);

/* 构造请求路径 "<base_dir>/greeter-<token>-request"。
 * base_dir 末尾多余的 '/' 会被吃掉（"/run/ming/" 与 "/run/ming" 等价）。
 * 成功返回 0；kind 非法、base_dir 为空、装不下 → -1 且 buf 置空串。 */
int greeter_power_request_path(const char *base_dir, greeter_power_kind kind,
                               char *buf, size_t cap);

/* 构造原子写用的临时路径 "<final>.tmp.<pid>"。成功 0，装不下 -1。 */
int greeter_power_tmp_path(const char *final_path, long pid, char *buf, size_t cap);

/* errno → 分类。0 映射为 ERR_NONE。 */
greeter_power_error greeter_power_classify_errno(int err);

/* 分类 → 面向用户的**原因短语**（≤40 字，无术语、无 errno）。ERR_NONE 返回 ""。
 * 只有原因，不含"关机/重启"前缀 —— 前缀由 greeter_power_failure_text 按 kind 拼，
 * 否则重启失败会显示成"关机失败"（文案 bug）。 */
const char *greeter_power_error_text(greeter_power_error err);

/* 拼出完整的一句失败文案："关机失败：<原因>" / "重启失败：<原因>"。
 * 总是返回 buf；ERR_NONE 或参数非法时 buf 置空串。 */
const char *greeter_power_failure_text(greeter_power_kind kind, greeter_power_error err,
                                       char *buf, size_t cap);

/* 目录权限是否安全。拒绝**世界可写**（S_IWOTH）—— 那等于任何本地用户都能伪造
 * 一次关机。组可写（S_IWGRP）是**允许**的，因为真实部署里 greeter 以无特权的
 * `greeter` 用户运行（见 desktop/session/prototype/FINDINGS.md:98-99），
 * 它必须靠 `root:greeter 0770` 才能写；组内只有 greeter 一个成员。
 * mode 只取低 12 位。 */
bool greeter_power_dir_is_safe(unsigned mode);

/* 目录是否"组可写"（部署形态提示：说明靠 greeter 组授权，而不是属主）。 */
bool greeter_power_dir_needs_group_write(unsigned mode);

/* 确保 base_dir 存在且安全（不存在则 0700 创建）。返回分类错误。 */
greeter_power_error greeter_power_ensure_dir(const char *base_dir);

/* 提交一个电源请求：ensure_dir → 写 <path>.tmp.<pid> → fsync → rename → fsync(dir)。
 * 任何一步失败都会清掉临时文件并返回分类错误（不留下半截文件）。
 * out_path（可 NULL）总是被填上目标路径，便于日志定位。 */
greeter_power_error greeter_power_submit(greeter_power_kind kind, const char *base_dir,
                                         char *out_path, size_t out_cap);

/* 状态机。未列出的 (state,event) 组合一律保持原状态。 */
greeter_power_state greeter_power_next_state(greeter_power_state state,
                                             greeter_power_event event);

/* 该状态是否应当以"错误样式"显示（FAILED / UNANSWERED）。 */
bool greeter_power_state_is_error(greeter_power_state state);

/* 过渡态文案："正在关机…" / "正在重启…"。 */
const char *greeter_power_pending_label(greeter_power_kind kind);

/* 超时文案：明确说明没人响应 + 用户该怎么做。 */
const char *greeter_power_unanswered_text(greeter_power_kind kind);

/* 等待是否已超时（含边界：>= 上限即超时）。 */
bool greeter_power_should_timeout(unsigned long long elapsed_ms);

#endif /* MING_GREETER_POWER_H */
