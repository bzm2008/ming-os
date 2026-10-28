/* 职责：输入法框架 → 会话环境变量（纯逻辑，见 session-ime.h 的完整说明）。
 *
 *       本文件**不含任何 X / dbus / 文件 I/O**：所有决策都是纯字符串运算，
 *       所以能在 Mac 上单测。真正读 settings.json 的那一步在 main.c，
 *       由它把 input.im_module 的原始值交进来。
 *
 * 契约：docs/design/ming-desktop-config-schema.md §1.2
 * 状态：de-ming-2650 P0（中文用户打不了字）
 * 负责人：ming-session（会话总管）
 */
#define _POSIX_C_SOURCE 200809L

#include <ctype.h>
#include <stdlib.h>
#include <string.h>

#include "session-ime.h"

/* 环境变量名（5 个，顺序即导出顺序；与 assets/ming-input-repair.py 的
 * .xinputrc 一致 —— 那份是 26.4.x 验证过的组合，不要随意增删）。 */
static const char *const k_ime_names[MING_IME_ENV_CAP] = {
    "GTK_IM_MODULE",
    "QT_IM_MODULE",
    "XMODIFIERS",
    "SDL_IM_MODULE",
    "GLFW_IM_MODULE",
};

/* XMODIFIERS 是 X11 的既有格式，必须带 "@im=" 前缀；其余四个直接是框架名。 */
#define MING_IME_XMOD_PREFIX "@im="

/* 把 raw 变成小写去空白的临时缓冲里比较。返回匹配到的框架名或 NULL。 */
static const char *ime_match(const char *raw)
{
    char buf[32];
    size_t n = 0u;
    const char *p = raw;

    if (raw == NULL)
        return NULL;
    /* 去前导空白 */
    while (*p != '\0' && isspace((unsigned char)*p))
        p++;
    /* 拷进缓冲（只保留非空白字符，允许 "fcitx 5" 之类写坏的形式被识别） */
    while (*p != '\0') {
        if (!isspace((unsigned char)*p)) {
            if (n + 1u >= sizeof(buf))
                return NULL;   /* 超长 → 不可识别 */
            buf[n++] = (char)tolower((unsigned char)*p);
        }
        p++;
    }
    buf[n] = '\0';
    if (n == 0u)
        return NULL;           /* 全空白 → 视同没配 */

    if (strcmp(buf, "fcitx5") == 0 || strcmp(buf, "fcitx") == 0)
        return MING_IME_FCITX5;
    if (strcmp(buf, "ibus") == 0)
        return MING_IME_IBUS;
    if (strcmp(buf, "none") == 0)
        return MING_IME_NONE;
    return NULL;
}

const char *ming_ime_module(const char *raw, int *unrecognized)
{
    const char *m;

    if (unrecognized != NULL)
        *unrecognized = 0;

    m = ime_match(raw);
    if (m != NULL)
        return m;

    /* 没配（NULL / 空 / 全空白）按契约默认；配了但不认识才算"不可识别"。 */
    if (raw != NULL) {
        const char *p = raw;
        while (*p != '\0' && isspace((unsigned char)*p))
            p++;
        if (*p != '\0' && unrecognized != NULL)
            *unrecognized = 1;
    }
    return MING_IME_FCITX5;
}

/* 框架 → 环境变量的"值"部分（不含 XMODIFIERS 的前缀）。
 * fcitx5 的值是 "fcitx"（不是 "fcitx5"）—— fcitx5 的既定约定。 */
static const char *ime_value(const char *module)
{
    if (strcmp(module, MING_IME_IBUS) == 0)
        return "ibus";
    if (strcmp(module, MING_IME_NONE) == 0)
        return NULL;
    return "fcitx";            /* fcitx5（以及任何回退） */
}

size_t ming_ime_env(const char *module,
                    const char **names, const char **values, size_t cap)
{
    const char *norm;
    const char *val;
    size_t want;
    size_t i;

    if (names == NULL || values == NULL || cap == 0u)
        return 0u;

    /* 允许直接传原始值：内部再归一化一次，调用方不必记得先归一化。 */
    norm = ming_ime_module(module, NULL);
    val = ime_value(norm);
    if (val == NULL)
        return 0u;             /* none → 不导出任何变量 */

    want = MING_IME_ENV_CAP;
    if (want > cap)
        want = cap;            /* cap 不足：只写前 cap 组，绝不越界 */

    for (i = 0u; i < want; i++) {
        names[i] = k_ime_names[i];
        /* XMODIFIERS 的值要带 "@im=" 前缀。 */
        if (strcmp(k_ime_names[i], "XMODIFIERS") == 0) {
            static const char *const xmod_fcitx = MING_IME_XMOD_PREFIX "fcitx";
            static const char *const xmod_ibus  = MING_IME_XMOD_PREFIX "ibus";
            values[i] = (strcmp(val, "ibus") == 0) ? xmod_ibus : xmod_fcitx;
        } else {
            values[i] = val;
        }
    }
    return want;
}

int ming_ime_apply(const char *module, int *unset_count, int *failed)
{
    const char *norm;
    size_t i;
    int ok = 0;
    int set_failed = 0;
    int un = 0;

    if (unset_count != NULL)
        *unset_count = 0;
    if (failed != NULL)
        *failed = 0;
    norm = ming_ime_module(module, NULL);

    if (strcmp(norm, MING_IME_NONE) == 0) {
        /* 切成"无"必须**清掉**可能继承来的旧值，否则 GTK 还会去连
         * 一个本不该存在的 fcitx5（见头文件的说明）。 */
        for (i = 0u; i < MING_IME_ENV_CAP; i++) {
            if (unsetenv(k_ime_names[i]) == 0)
                un++;
            else
                set_failed++;   /* unsetenv 很少失败（EINVAL 之类） */
        }
        if (unset_count != NULL)
            *unset_count = un;
        if (failed != NULL)
            *failed = set_failed;
        return 0;
    }

    {
        const char *names[MING_IME_ENV_CAP];
        const char *values[MING_IME_ENV_CAP];
        size_t n = ming_ime_env(norm, names, values, MING_IME_ENV_CAP);
        for (i = 0u; i < n; i++) {
            if (setenv(names[i], values[i], 1) == 0)
                ok++;
            else
                set_failed++;
        }
    }
    if (failed != NULL)
        *failed = set_failed;
    return ok;
}
