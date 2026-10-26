/* 职责：ming-wm 进程入口。解析参数 → 连接 X → intern 原子 → 进入 WM 主循环。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §1（唯一 EWMH 写入者）
 * 状态：M1 垂直切片
 * 负责人：ming-wm
 */
/* 契约 §7.4：CLOCK_MONOTONIC/nanosleep 需要 POSIX 特性宏，必须在所有系统头之前。 */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <xcb/xcb.h>

#include "ming-wm.h"

static void usage(const char *argv0)
{
    fprintf(stderr,
            "用法: %s [--display <name>] [--replace] [--minimal] [--probe-supported] "
            "[--renderer] [--version] [--help]\n"
            "  --display <name>     指定 DISPLAY（默认读环境变量）\n"
            "  --replace            接管已在运行的窗口管理器（ICCCM 2.8 MANAGER 握手；\n"
            "                       D2 崩溃重启走这条路，保留已有窗口）\n"
            "  --minimal            内置最小 WM 模式（D1）：仅 map/raise/close，\n"
            "                       不建 frame、不初始化合成器、不画标题栏\n"
            "  --probe-supported    打印本 WM 打算声明的 _NET_SUPPORTED 原子数后退出（M1 语义）\n"
            "  --dump-root-supported 读真实 root 的 _NET_SUPPORTED 原子数后退出（验收用；\n"
            "                       无 WM 时返回 4）\n"
            "  --renderer           打印合成器渲染路径后退出\n"
            "  --composite-status   打印合成器 enabled/active/profile 后退出\n"
            "  --version            打印版本后退出\n"
            "  --help               打印本帮助后退出\n",
            argv0);
}

int main(int argc, char **argv)
{
    const char *displayname = NULL;
    bool probe_only = false;
    bool dump_root = false;
    bool replace = false;
    bool minimal = false;
    xcb_connection_t *c;
    ming_atoms_t atoms;
    int screen_num = 0;
    int rc;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--display") == 0) {
            if (i + 1 >= argc) {
                usage(argv[0]);
                return MING_WM_EXIT_USAGE;
            }
            displayname = argv[++i];
        } else if (strcmp(argv[i], "--replace") == 0) {
            replace = true;
        } else if (strcmp(argv[i], "--minimal") == 0) {
            /* 契约 §4.1 D1 的内置最小 WM 模式。单独一个开关而不是
             * --degrade=minimal：参数解析越简单，降级路径上能出错的地方越少
             * （D1 的触发条件本身就是"正常路径起不来"）。 */
            minimal = true;
        } else if (strcmp(argv[i], "--probe-supported") == 0) {
            probe_only = true;
        } else if (strcmp(argv[i], "--dump-root-supported") == 0) {
            dump_root = true;
        } else if (strcmp(argv[i], "--renderer") == 0) {
            printf("%s\n", composite_renderer_name());
            return MING_WM_EXIT_OK;
        } else if (strcmp(argv[i], "--composite-status") == 0) {
            /* 诊断：合成器路径选择的完整事实（enabled / active / profile）。 */
            printf("renderer=%s active=%s enabled=%s profile=%s\n",
                   composite_renderer_name(),
                   composite_is_active() ? "yes" : "no",
                   composite_is_enabled() ? "yes" : "no",
                   composite_profile_name());
            return MING_WM_EXIT_OK;
        } else if (strcmp(argv[i], "--version") == 0) {
            printf("%s %s\n", MING_WM_NAME, MING_WM_VERSION);
            return MING_WM_EXIT_OK;
        } else if (strcmp(argv[i], "--help") == 0) {
            usage(argv[0]);
            return MING_WM_EXIT_OK;
        } else {
            fprintf(stderr, "%s: 未知参数 %s\n", argv[0], argv[i]);
            usage(argv[0]);
            return MING_WM_EXIT_USAGE;
        }
    }

    c = xcb_connect(displayname, &screen_num);
    if (c == NULL || xcb_connection_has_error(c) != 0) {
        fprintf(stderr, "%s: 无法连接 X server（DISPLAY=%s）\n", argv[0],
                displayname != NULL ? displayname : "(env)");
        if (c != NULL) {
            xcb_disconnect(c);
        }
        return MING_WM_EXIT_NO_DISPLAY;
    }

    if (!ewmh_intern_atoms(c, &atoms)) {
        fprintf(stderr, "%s: intern 原子失败\n", argv[0]);
        xcb_disconnect(c);
        return MING_WM_EXIT_X_ERROR;
    }

    if (dump_root) {
        /* 旧语义（验收用）：读真实 root 的 _NET_SUPPORTED，无 WM 时 rc=4。
         * 与 --probe-supported（M1 语义：打印"打算声明"的数量）严格区分。 */
        xcb_get_property_cookie_t ck = xcb_get_property(
            c, 0, xcb_setup_roots_iterator(xcb_get_setup(c)).data->root,
            atoms.v[MING_ATOM_NET_SUPPORTED], XCB_ATOM_ATOM, 0u, 256u);
        xcb_get_property_reply_t *rep = xcb_get_property_reply(c, ck, NULL);
        if (rep == NULL || xcb_get_property_value_length(rep) == 0) {
            printf("%s: root _NET_SUPPORTED absent\n", MING_WM_NAME);
            if (rep != NULL) { free(rep); }
            xcb_disconnect(c);
            return MING_WM_EXIT_NO_PROPERTY;
        }
        printf("%s: root _NET_SUPPORTED atoms=%u\n", MING_WM_NAME,
               (uint32_t)xcb_get_property_value_length(rep) / 4u);
        free(rep);
        xcb_disconnect(c);
        return MING_WM_EXIT_OK;
    }

    if (probe_only) {
        /* 诊断路径：打印本 WM 打算声明的 _NET_SUPPORTED 原子数 */
        xcb_atom_t list[128];
        size_t n = ewmh_supported_atoms(&atoms, list, sizeof(list) / sizeof(list[0]));
        xcb_screen_iterator_t iter = xcb_setup_roots_iterator(xcb_get_setup(c));
        printf("%s: screen=%ux%u supported_atoms=%zu renderer=%s\n",
               MING_WM_NAME,
               iter.data != NULL ? iter.data->width_in_pixels : 0u,
               iter.data != NULL ? iter.data->height_in_pixels : 0u,
               n, composite_renderer_name());
        xcb_disconnect(c);
        return MING_WM_EXIT_OK;
    }

    /* 契约硬件地板：无 GPU 也必须可用 → 默认走软件渲染回退。
     * compositor.enabled 由 composite_init 内部读 settings.json。
     *
     * 契约 §4.1 D1：--minimal **不初始化合成器**（"无合成"）。这不是省事：
     * D1 的触发条件就是"正常 WM 起不来"，而合成器（离屏 pixmap + Render +
     * Damage）是整条启动路径上最重、最容易在低配/驱动异常的机器上失败的一环。
     * 降级模式还去初始化它，等于把刚失败的那一步再走一遍。 */
    /* 修复回归（d239409 引入）：ming_minimal_does(OP_COMPOSITE) 的语义是
     * "minimal 模式是否执行这个 op"，而 minimal 本来就不初始化合成器
     * （k_minimal_ops[COMPOSITE] = false）。所以原条件
     *   ming_minimal_does(OP_COMPOSITE) && !minimal
     * 恒为 false —— 合成器在**任何模式**下都不初始化，包括正常模式。
     * 正确判据是"不在 minimal 模式"。 */
    if (!minimal) {
        xcb_screen_iterator_t iter = xcb_setup_roots_iterator(xcb_get_setup(c));
        composite_init(c, iter.data, true);
        printf("[ming-wm] renderer=%s active=%s profile=%s\n",
               composite_renderer_name(), composite_is_active() ? "yes" : "no",
               composite_profile_name());
    } else {
        printf("[ming-wm] minimal: compositor not initialized (D1)\n");
    }
    fflush(stdout);

    rc = wm_run(c, &atoms, replace, minimal);
    xcb_disconnect(c);
    return rc;
}
