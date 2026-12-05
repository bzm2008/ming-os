/* 职责：输入法框架 → 会话环境变量（契约 §1.2 `input.im_module`）。
 *
 *       26.5.0 换栈后**中文用户打不了字**的根因：
 *         旧链路  assets/ming-input-repair.py 写 ~/.xinputrc
 *              →  im-config（Debian 包）读它并 export 进 Xfce 会话
 *         新链路  ming-session 只设了 XDG_CURRENT_DESKTOP / DESKTOP_SESSION，
 *              **没有任何 IM 环境变量**；greetd 也不读 .xinputrc。
 *         于是 session-launch.c 照样把 fcitx5 拉起来，但所有 GTK/Qt 应用
 *         都连不上它 —— GTK 靠 GTK_IM_MODULE 决定加载哪个 IM 模块，
 *         变量缺失时它根本不尝试连 fcitx5。
 *
 *       本模块只做三件事，全部纯逻辑、零 X 依赖、零 dbus 依赖：
 *         1. 把 settings 里的原始值归一成 "fcitx5" / "ibus" / "none"；
 *         2. 给出该框架应导出的 (名字, 值) 表；
 *         3. 把表应用进本进程环境（子进程 exec 后自然继承）。
 *
 * 契约：docs/design/ming-desktop-config-schema.md §1.2（input.im_module）
 * 状态：de-ming-2650 P0（中文用户打不了字）
 * 负责人：ming-session（会话总管）
 */
#ifndef MING_SESSION_IME_H
#define MING_SESSION_IME_H

#include <stddef.h>

/* 归一化后的框架名（返回值是静态字符串，永不返回 NULL）。 */
#define MING_IME_FCITX5 "fcitx5"
#define MING_IME_IBUS   "ibus"
#define MING_IME_NONE   "none"

/* 一个框架最多导出几个变量。目前是 5 个（GTK/Qt/X11/SDL/GLFW）。 */
#define MING_IME_ENV_CAP 5

/* settings 原始值 → 归一化框架名。
 *
 * 接受 NULL / 空串 / 任意大小写 / 前后空白；无法识别或不是
 * fcitx5|ibus|none 时回退 fcitx5（契约默认值）。
 *
 * **为什么回退 fcitx5 而不是 none**：回退到 none 等于"静默放弃中文输入"，
 * 而 fcitx5 是契约默认、也是 Ming OS 镜像里装的那一个。多设几个环境变量
 * 而 fcitx5 恰好没跑，GTK 只是这条链路不通（和现在一样）；但回退到 none
 * 则连"用户自己装了 ibus"这种情况也不再被支持。
 *
 * 若 raw 非空且不可识别，会通过 *unrecognized 报告（可为 NULL）。
 * 空白串与 NULL 视为"没配"，不算不可识别。 */
const char *ming_ime_module(const char *raw, int *unrecognized);

/* 该框架应导出的环境变量表。
 *
 * module 是 ming_ime_module() 的返回值（也接受原始值，内部再归一化一次）。
 * 写入 names[] / values[]，最多 cap 组，返回**实际写入**的组数。
 *
 * "none" → 返回 0（不导出任何变量）。
 * cap 不足时只写前 cap 组，返回值即实际写入数，绝不越界。
 * names/values 为 NULL 或 cap==0 时返回 0。
 *
 * 注意 XMODIFIERS 的值带 "@im=" 前缀（X11 的既定格式），
 * 其余四个的值就是框架的**变量值** —— 对 fcitx5 而言是 "fcitx"
 * （不是 "fcitx5"），这是 fcitx5 的既定约定，与
 * assets/ming-input-repair.py 的 .xinputrc 内容逐字一致。 */
size_t ming_ime_env(const char *module,
                    const char **names, const char **values, size_t cap);

/* 把环境变量表应用进本进程环境（setenv）。
 *
 * 返回实际 setenv 成功的组数；-1 表示参数非法。
 *
 * **module == none 时会 unset 掉这 5 个变量**（而不是留着旧值）：
 * 用户把输入法切成"无"之后，会话里可能还残留着上次登录继承来的
 * GTK_IM_MODULE=fcitx，那时 GTK 仍会去连一个不该存在的 fcitx5。
 * 返回 0（没有变量被"设置"），unset 的组数通过 *unset_count 报告。
 *
 * setenv/unsetenv 失败不返回错误（它们只会在 ENOMEM/EINVAL 时失败，
 * 此时继续启动会话比中止更符合"小白用户"的预期）—— 失败组数通过
 * *failed 报告，调用方负责记日志。 */
int ming_ime_apply(const char *module, int *unset_count, int *failed);

#endif /* MING_SESSION_IME_H */
