/* 职责：ming-greeter 进程入口 —— greetd 的 GTK4 登录界面。流程：
 *        连接 greetd 的 IPC socket（$GREETD_SOCK）→ 提交 CreateSession →
 *        读 Prompt/Error/AuthMessage → 认证成功 → StartSession(ming-session)。
 *       界面包含：用户选择、密码/指纹输入、会话选择、无障碍选项、关机/重启。
 * 契约：docs/design/ming-desktop-ipc-summary.md（§1 greetd 段、§6 套接字清单）
 *       docs/design/ming-desktop-config-schema.md（§5 令牌：greeter 也读 tokens.json）
 * 状态：M2 实现（GTK4 + libadwaita；无终端可操作：纯指针+键盘登录）
 * 负责人：ming-greeter（登录界面）
 */
#include "greeter-ipc.h"
#include "greeter-power.h"
#include "greeter-auto-login.h"

#include <adwaita.h>
#include <glib.h>
#include <glib/gstdio.h>
#include <gtk/gtk.h>

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/stat.h>

/* ------------------------------------------------------------------ */
/* 应用状态                                                             */
/* ------------------------------------------------------------------ */

typedef struct {
    int greetd_fd;

    /* 控件 */
    GtkDropDown *user_drop;
    GtkDropDown *session_drop;
    GtkPasswordEntry *password;   /* secret 输入（掩码） */
    GtkEntry *visible_entry;      /* visible 输入（明文） */
    GtkStack *input_stack;        /* "secret" | "visible" */
    GtkButton *login_btn;
    GtkButton *shutdown_btn;
    GtkButton *reboot_btn;
    GtkLabel *message;
    GtkStack *stack;          /* "login" | "busy" */
    GtkSpinner *spinner;

    /* 认证态 */
    char username[128];
    greetd_auth_type input_mode;  /* 当前在收集哪种输入 */
    bool authing;
    bool started;
    bool auto_login;

    /* 电源请求态（关机/重启）。见 greeter-power.h 的状态机。 */
    greeter_power_state power_state;
} GreeterApp;

static GreeterApp g_app = { .greetd_fd = -1,
                            .input_mode = GREETD_AUTH_SECRET,
                            .power_state = GREETER_POWER_IDLE };

    /* 用户清单（M2：/etc/passwd 解析，uid>=1000 或 root；真机由 AccountsService 提供） */
typedef struct {
    char name[64];
    char gecos[128];
} GreeterUser;

static GreeterUser g_users[32];
static size_t g_user_count;
static int g_default_user;

static void load_users(void)
{
    g_user_count = 0;
    g_default_user = -1;
    FILE *f = fopen("/etc/passwd", "r");
    if (f == NULL)
        return;
    char line[512];
    while (fgets(line, sizeof(line), f) != NULL && g_user_count < 32) {
        char *fields[7];
        int nf = 0;
        char *p = line;
        for (nf = 0; nf < 7; nf++) {
            fields[nf] = p;
            char *c = strchr(p, ':');
            if (c == NULL)
                break;
            *c = '\0';
            p = c + 1;
        }
        if (nf < 6)
            continue;
        int uid = atoi(fields[2]);
        bool ok = (uid == 0) || (uid >= 1000 && uid < 65534);
        if (!ok)
            continue;
        /* shell 为 nologin/false 的系统账号跳过 */
        if (strstr(fields[6], "nologin") != NULL || strcmp(fields[6], "false") == 0)
            continue;
        snprintf(g_users[g_user_count].name, sizeof(g_users[0].name), "%s", fields[0]);
        snprintf(g_users[g_user_count].gecos, sizeof(g_users[0].gecos), "%s",
                 fields[4][0] ? fields[4] : fields[0]);
        if (uid >= 1000 && g_default_user < 0)
            g_default_user = (int)g_user_count;
        g_user_count++;
    }
    fclose(f);
    if (g_default_user < 0 && g_user_count > 0)
        g_default_user = 0;
}

/* 会话清单（M2：xsessions 目录下的 .desktop 文件名；契约：默认 ming-session） */
#define MAX_SESSIONS 16
static char g_sessions[MAX_SESSIONS][64];
static size_t g_session_count;
static int g_default_session;

static void add_session(const char *name)
{
    for (size_t i = 0; i < g_session_count; i++) {
        if (strcmp(g_sessions[i], name) == 0)
            return;
    }
    if (g_session_count < MAX_SESSIONS) {
        snprintf(g_sessions[g_session_count], sizeof(g_sessions[0]), "%s", name);
        if (strcmp(name, "ming-session") == 0)
            g_default_session = (int)g_session_count;
        g_session_count++;
    }
}

static void load_sessions(void)
{
    g_session_count = 0;
    g_default_session = 0;
    add_session("ming-session");
    const char *dirs[] = { "/usr/share/xsessions", "/usr/local/share/xsessions" };
    for (size_t d = 0; d < sizeof(dirs) / sizeof(dirs[0]); d++) {
        GDir *dir = g_dir_open(dirs[d], 0, NULL);
        if (dir == NULL)
            continue;
        const char *entry;
        while ((entry = g_dir_read_name(dir)) != NULL) {
            if (!g_str_has_suffix(entry, ".desktop"))
                continue;
            char *base = g_strndup(entry, strlen(entry) - strlen(".desktop"));
            add_session(base);
            g_free(base);
        }
        g_dir_close(dir);
    }
}

/* ------------------------------------------------------------------ */
/* UI 辅助                                                             */
/* ------------------------------------------------------------------ */

static void set_message(const char *text, bool is_error)
{
    gtk_label_set_text(g_app.message, text ? text : "");
    GtkWidget *w = GTK_WIDGET(g_app.message);
    if (is_error)
        gtk_widget_add_css_class(w, "error");
    else
        gtk_widget_remove_css_class(w, "error");
}

static void set_busy(bool busy, const char *label)
{
    gtk_stack_set_visible_child_name(g_app.stack, busy ? "busy" : "login");
    if (busy && label != NULL)
        gtk_label_set_text(GTK_LABEL(gtk_stack_get_child_by_name(g_app.stack, "busy")),
                           label);
    gtk_widget_set_sensitive(GTK_WIDGET(g_app.login_btn), !busy);
    gtk_widget_set_sensitive(GTK_WIDGET(g_app.password), !busy);
}

/* 输入框：按 greetd 要求的类型在「密码框（掩码）」与「明文框」之间切换。 */
static void show_input_mode(greetd_auth_type type)
{
    g_app.input_mode = type;
    gtk_stack_set_visible_child_name(g_app.input_stack,
                                     type == GREETD_AUTH_VISIBLE ? "visible" : "secret");
    GtkWidget *target = (type == GREETD_AUTH_VISIBLE)
                            ? GTK_WIDGET(g_app.visible_entry)
                            : GTK_WIDGET(g_app.password);
    gtk_widget_grab_focus(target);
}

/* 取当前输入框里的文本（按 input_mode 决定取哪个控件）。 */
static const char *current_input(void)
{
    if (g_app.input_mode == GREETD_AUTH_VISIBLE)
        return gtk_editable_get_text(GTK_EDITABLE(g_app.visible_entry));
    return gtk_editable_get_text(GTK_EDITABLE(g_app.password));
}

static void clear_input(void)
{
    gtk_editable_set_text(GTK_EDITABLE(g_app.password), "");
    gtk_editable_set_text(GTK_EDITABLE(g_app.visible_entry), "");
}

/* 把一条 auth_message 转成「greeter 应该做的动作」：
 *   secret  → 显示提示 + 掩码输入，等用户输入后 post(response)
 *   visible → 显示提示 + 明文输入，等用户输入后 post(response)
 *   info    → 仅展示；**必须**立即 post 空响应继续，否则流程卡死
 *   error   → 仅展示；同上，立即 post 空响应继续
 * 返回 true 表示已经在内部回了空响应，下一条响应写入 follow（调用方应继续处理）。 */
static bool handle_auth_message(const greetd_response *resp, greetd_response *follow)
{
    switch (resp->auth_type) {
    case GREETD_AUTH_SECRET:
        set_message(resp->auth_message, false);
        show_input_mode(GREETD_AUTH_SECRET);
        return false;
    case GREETD_AUTH_VISIBLE:
        set_message(resp->auth_message, false);
        show_input_mode(GREETD_AUTH_VISIBLE);
        return false;
    case GREETD_AUTH_INFO:
    case GREETD_AUTH_ERROR:
    default:
        set_message(resp->auth_message, resp->auth_type == GREETD_AUTH_ERROR);
        /* 纯信息类：显示后立刻回一个不带 response 字段的
         * post_auth_message_response，让 greetd/PAM 继续往下走。 */
        return greetd_post_auth_response(g_app.greetd_fd, NULL, follow) == 0;
    }
}

/* 把 greetd 推来的一串 auth_message 走完：info/error 自动回空响应并继续，
 * 直到需要用户输入（secret/visible）或到达终态（success/error/EOF）。
 * 结果写回 resp。 */
static void drive_auth(greetd_response *resp)
{
    /* 上限防病态循环：正常 PAM 对话远小于 64 轮。 */
    for (int guard = 0; guard < 64; guard++) {
        if (resp->type != GREETD_RESP_AUTH_MESSAGE)
            return;
        greetd_response follow;
        if (!handle_auth_message(resp, &follow))
            return; /* 需要用户输入 */
        *resp = follow;
    }
    set_message("登录服务交互轮次过多，请重试", true);
    resp->type = GREETD_RESP_ERROR;
    resp->error_type = GREETD_ERR_GENERAL;
    snprintf(resp->description, sizeof(resp->description), "%s", "auth loop limit");
}

static bool load_auto_login(void)
{
    const char *home = getenv("HOME");
    char path[512];
    struct stat st;
    FILE *f;
    char text[65536];
    size_t n;
    bool configured = false;
    if (home == NULL || home[0] == '\0') {
        fprintf(stderr, "ming-greeter: auto-login disabled: HOME unavailable\n");
        return false;
    }
    snprintf(path, sizeof(path), "%s/.config/ming/settings.json", home);
    if (stat(path, &st) != 0 || st.st_uid != 0) {
        fprintf(stderr, "ming-greeter: auto-login disabled: settings not root-owned\n");
        return false;
    }
    f = fopen(path, "rb");
    if (f == NULL) {
        fprintf(stderr, "ming-greeter: auto-login disabled: cannot read settings\n");
        return false;
    }
    n = fread(text, 1, sizeof(text) - 1, f);
    fclose(f);
    text[n] = '\0';
    const char *p = strstr(text, "\"auto_login\"");
    if (p != NULL) {
        p = strchr(p, ':');
        if (p != NULL) {
            p++;
            while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
            configured = strncmp(p, "true", 4) == 0;
        }
    }
    if (!configured)
        return false;
    greeter_auto_login_result result = greeter_auto_login_decide(true, st.st_uid,
                                                                  g_default_user >= 0 ? 0 : (uid_t)-1);
    if (result != GREETER_AUTO_LOGIN_ALLOWED) {
        fprintf(stderr, "ming-greeter: auto-login disabled: policy denied (%d)\n", result);
        return false;
    }
    fprintf(stderr, "ming-greeter: auto-login enabled for default user\n");
    return true;
}

static void do_login(void)
{
    if (g_app.started)
        return;

    if (!g_app.authing) {
        /* 第一次点击：create_session。 */
        guint idx = gtk_drop_down_get_selected(g_app.user_drop);
        if (idx == GTK_INVALID_LIST_POSITION || idx >= g_user_count) {
            set_message("请选择用户", true);
            return;
        }
        const char *password = current_input();
        if (!g_app.auto_login && (password == NULL || password[0] == '\0')) {
            set_message("请输入密码", true);
            return;
        }
        g_app.greetd_fd = greetd_connect();
        if (g_app.greetd_fd < 0) {
            set_message("无法连接登录服务（greetd），请重启后再试", true);
            return;
        }
        snprintf(g_app.username, sizeof(g_app.username), "%s",
                 g_users[idx].name);
        greetd_response resp;
        if (greetd_create_session(g_app.greetd_fd, g_app.username, &resp) < 0) {
            set_message("登录服务通信失败，请重试", true);
            close(g_app.greetd_fd);
            g_app.greetd_fd = -1;
            return;
        }
        if (resp.type == GREETD_RESP_AUTH_MESSAGE) {
            g_app.authing = true;
            /* info/error 链在这里被自动答完；需要输入时返回，本轮输入继续作答。 */
            drive_auth(&resp);
            if (resp.type == GREETD_RESP_AUTH_MESSAGE) {
                if (g_app.input_mode == GREETD_AUTH_VISIBLE) {
                    /* 第一问就是 visible（例如要用户名/OTP）：明文框还是空的，
                     * 不能拿空串去作答，等用户输入后回车。 */
                    gtk_editable_set_text(GTK_EDITABLE(g_app.password), "");
                    return;
                }
                goto submit_input;
            }
        } else if (resp.type == GREETD_RESP_ERROR) {
            set_message(resp.description, true);
            close(g_app.greetd_fd);
            g_app.greetd_fd = -1;
            return;
        } else if (resp.type == GREETD_RESP_SUCCESS) {
            g_app.authing = true;
            goto session_ready;
        }
    }

submit_input:
    /* post_auth_message_response：提交本轮输入（secret 或 visible）。 */
    {
        greetd_response resp;
        const char *answer = current_input();
        if (greetd_post_auth_response(g_app.greetd_fd, answer, &resp) < 0) {
            set_message("登录服务通信失败，请重试", true);
            close(g_app.greetd_fd);
            g_app.greetd_fd = -1;
            g_app.authing = false;
            return;
        }

        if (resp.type == GREETD_RESP_AUTH_MESSAGE) {
            /* greetd 又问了一轮（多因子 / info / error 提示链）。 */
            clear_input();
            drive_auth(&resp);
            if (resp.type == GREETD_RESP_AUTH_MESSAGE) {
                if (g_app.input_mode == GREETD_AUTH_VISIBLE)
                    show_input_mode(GREETD_AUTH_VISIBLE); /* 等用户填明文 */
                return;
            }
        }
        if (greetd_resp_is_auth_error(&resp)) {
            /* D12 路径之前的第一层：密码错 → 可读文案 + 重试。 */
            set_message("用户名或密码不正确，请重试", true);
            clear_input();
            show_input_mode(GREETD_AUTH_SECRET);
            return;
        }
        if (resp.type == GREETD_RESP_ERROR || resp.type == GREETD_RESP_NONE) {
            set_message(resp.description[0] ? resp.description
                                            : "登录服务通信失败，请重试", true);
            g_app.authing = false;
            close(g_app.greetd_fd);
            g_app.greetd_fd = -1;
            return;
        }

session_ready:
        /* 认证成功 → start_session(ming-session)。 */
        set_busy(true, "正在进入桌面…");
        guint sidx = gtk_drop_down_get_selected(g_app.session_drop);
        const char *session = (sidx != GTK_INVALID_LIST_POSITION && sidx < g_session_count)
                                  ? g_sessions[sidx] : "ming-session";

        /* greetd 的 start_session 要的是**argv 数组**：argv[0] 是程序名，
         * argv[1..] 是独立参数。绝不能把 "--session=X" 拼进 argv[0]
         * （那会被当成一个整串参数，会话起不来）。 */
        char session_arg[96];
        snprintf(session_arg, sizeof(session_arg), "--session=%s", session);
        char *cmd[] = { "ming-session", session_arg, NULL };

        /* 会话环境：透传 DISPLAY / XAUTHORITY / XDG_*（原型 FINDINGS 的结论：
         * X server 与 auth 由登录层持有，greeter 只负责透传）。 */
        char *env[32];
        size_t ne = 0;
        const char *names[] = { "DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
                                "XDG_SESSION_TYPE", "LANG", "PATH" };
        for (size_t i = 0; i < sizeof(names) / sizeof(names[0]) && ne < 31; i++) {
            const char *v = getenv(names[i]);
            if (v != NULL)
                env[ne++] = g_strdup_printf("%s=%s", names[i], v);
        }
        env[ne] = NULL;

        int rc = greetd_start_session(g_app.greetd_fd, cmd, env, &resp);
        for (size_t i = 0; i < ne; i++)
            g_free(env[i]);

        if (rc < 0 || resp.type == GREETD_RESP_ERROR) {
            set_message("会话启动失败，请重试", true);
            set_busy(false, NULL);
            close(g_app.greetd_fd);
            g_app.greetd_fd = -1;
            g_app.authing = false;
            return;
        }

        /* 契约：会话在 greeter 进程退出后启动。 */
        g_app.started = true;
        close(g_app.greetd_fd);
        g_app.greetd_fd = -1;
        GtkRoot *root = gtk_widget_get_root(GTK_WIDGET(g_app.stack));
        if (root != NULL && GTK_IS_WINDOW(root)) {
            GtkApplication *app = gtk_window_get_application(GTK_WINDOW(root));
            if (app != NULL)
                g_application_quit(G_APPLICATION(app));
        }
    }
}

static void on_login_clicked(GtkButton *btn, gpointer user_data)
{
    (void)btn;
    (void)user_data;
    do_login();
}

static void on_password_activate(GtkPasswordEntry *entry, gpointer user_data)
{
    (void)entry;
    (void)user_data;
    do_login();
}

/* ------------------------------------------------------------------ */
/* 关机 / 重启                                                          */
/* ------------------------------------------------------------------ */

/* 契约依据（docs/design/）：
 *  - ipc-summary.md §8 判断 4：「关机/重启/注销/挂起只有 ming-session 能执行。」
 *    greeter 阶段**没有** ming-session，所以 greeter 只能**提交请求**，
 *    不能自己执行动作 —— 这也是本模块不直接调 logind 的原因。
 *  - dbus-api.md §7.2 的 Manager.PowerOff/Reboot 是**会话侧**路径；
 *    dbus-api.md:492 明说「polkit 交互在 greeter 阶段不可用」，
 *    所以走 system bus 调 login1 在 greeter 里必然拿不到授权。
 *  - ipc-summary.md 降级原则 3「降级必须可见」同样适用于这里：
 *    失败/无人响应都必须在界面上说出来，绝不静默。
 *
 * 因此实现为：原子写请求文件 + 用户可见的过渡态 + 超时后明确告知没人处理。
 * 消费者不在 greeter 内（本任务只改 greeter/）——见 greeter-power.h 与交付说明。
 */

/* 电源请求的"正在等待"计时器。超时后必须告诉用户系统没响应，
 * 而不是让界面永远停在"正在关机…"（那和原缺陷一样是死路）。 */
static guint g_power_timeout_id;
static greeter_power_kind g_power_kind = GREETER_POWER_SHUTDOWN;

static void power_set_busy(bool busy)
{
    /* 等待期间禁用两个电源按钮 + 登录按钮：防止重复提交，也让"已受理"可见。 */
    gtk_widget_set_sensitive(GTK_WIDGET(g_app.shutdown_btn), !busy);
    gtk_widget_set_sensitive(GTK_WIDGET(g_app.reboot_btn), !busy);
    gtk_widget_set_sensitive(GTK_WIDGET(g_app.login_btn), !busy);
}

static void power_clear_timeout(void)
{
    if (g_power_timeout_id != 0) {
        g_source_remove(g_power_timeout_id);
        g_power_timeout_id = 0;
    }
}

static gboolean on_power_timeout(gpointer user_data)
{
    (void)user_data;
    g_power_timeout_id = 0;
    /* 请求写成功了，但没有任何东西执行它 —— 必须说出来。 */
    g_app.power_state = greeter_power_next_state(g_app.power_state,
                                                 GREETER_POWER_EV_TIMEOUT);
    set_message(greeter_power_unanswered_text(g_power_kind), true);
    power_set_busy(false);
    fprintf(stderr, "ming-greeter: power request unanswered after %ums\n",
            (unsigned)GREETER_POWER_RESPONSE_TIMEOUT_MS);
    return G_SOURCE_REMOVE;
}

static void do_power_action(greeter_power_kind kind)
{
    power_clear_timeout();
    g_power_kind = kind;
    g_app.power_state = greeter_power_next_state(g_app.power_state,
                                                 GREETER_POWER_EV_CLICKED);

    /* ① 过渡态：点击后**立刻**给出可见反馈，不等文件 IO 结果。 */
    set_message(greeter_power_pending_label(kind), false);
    power_set_busy(true);

    char path[256];
    greeter_power_error err = greeter_power_submit(kind, GREETER_POWER_RUN_DIR, path,
                                                   sizeof(path));

    if (err != GREETER_POWER_ERR_NONE) {
        /* ② 失败必须可见：分类过的中文原因，不是静默。 */
        char msg[128];
        greeter_power_failure_text(kind, err, msg, sizeof(msg));
        g_app.power_state = greeter_power_next_state(g_app.power_state,
                                                     GREETER_POWER_EV_FAILED);
        set_message(msg, true);
        power_set_busy(false);
        fprintf(stderr, "ming-greeter: power request failed: kind=%s err=%d (%s) path=%s\n",
                greeter_power_kind_token(kind), (int)err, greeter_power_error_text(err),
                path[0] ? path : "(unbuilt)");
        return;
    }

    /* ③ 写成功：仍然停在"正在…"过渡态，并起超时计时。
     *    绝不把"文件写成功"当成"正在关机" —— 旧实现正是这样静默失败的。 */
    g_app.power_state = greeter_power_next_state(g_app.power_state,
                                                 GREETER_POWER_EV_SUBMITTED);
    g_power_timeout_id = g_timeout_add(GREETER_POWER_RESPONSE_TIMEOUT_MS,
                                       on_power_timeout, NULL);
    fprintf(stderr, "ming-greeter: power request written: %s\n", path);
}

static void on_shutdown_clicked(GtkButton *btn, gpointer user_data)
{
    (void)btn;
    (void)user_data;
    do_power_action(GREETER_POWER_SHUTDOWN);
}

static void on_reboot_clicked(GtkButton *btn, gpointer user_data)
{
    (void)btn;
    (void)user_data;
    do_power_action(GREETER_POWER_REBOOT);
}

/* ------------------------------------------------------------------ */
/* UI 构建                                                             */
/* ------------------------------------------------------------------ */

/* 契约：登录界面必须占满整屏（无窗口装饰、无任务栏、无桌面露出）。
 * 不依赖 WM：greeter 由 greetd 直接拉起，前面可能**没有**窗口管理器，
 * 此时 gtk_window_fullscreen() 的 EWMH 请求没人处理。所以两条路一起走：
 *   1) 手工把窗口尺寸设成显示器尺寸 + 去掉装饰（无 WM 也生效）；
 *   2) 再请求 fullscreen（有 WM 时由 WM 保证覆盖 panel/dock）。
 * 显示器尺寸在 realize 之后才可靠，故用 "map" 再校正一次。 */
static void apply_fullscreen(GtkWidget *win)
{
    GdkDisplay *display = gdk_display_get_default();
    GdkMonitor *mon = NULL;
    if (display != NULL) {
        /* GTK4：显示器列表是 GListModel（旧的 get_n_monitors 已废弃/移除）。 */
        GListModel *mons = gdk_display_get_monitors(display);
        if (mons != NULL && g_list_model_get_n_items(mons) > 0)
            mon = g_list_model_get_item(mons, 0);
    }

    int w = 1280;
    int h = 720;
    if (mon != NULL) {
        GdkRectangle geo;
        gdk_monitor_get_geometry(mon, &geo);
        if (geo.width > 0 && geo.height > 0) {
            w = geo.width;
            h = geo.height;
        }
        g_object_unref(mon);
    }

    gtk_window_set_decorated(GTK_WINDOW(win), FALSE);
    gtk_window_set_resizable(GTK_WINDOW(win), TRUE);
    gtk_window_set_default_size(GTK_WINDOW(win), w, h);
    gtk_widget_set_size_request(win, w, h);
    gtk_window_fullscreen(GTK_WINDOW(win));
    fprintf(stderr, "ming-greeter: fullscreen %dx%d (monitor=%s)\n", w, h,
            mon != NULL ? "yes" : "fallback");
}

static void on_window_map(GtkWidget *win, gpointer user_data)
{
    (void)user_data;
    /* 映射后再压一次尺寸：某些后端会忽略 map 前的 set_default_size。 */
    apply_fullscreen(win);
}

static GtkWidget *build_ui(void)
{
    GtkWidget *win = adw_window_new();
    gtk_window_set_title(GTK_WINDOW(win), "Ming OS");
    gtk_window_set_resizable(GTK_WINDOW(win), FALSE);
    gtk_widget_add_css_class(win, "greeter-root");
    apply_fullscreen(win);

    /* 背景层：全屏渐变底（M2 用 CSS；tokens.css 接入在 M3 视觉统一时做）。
     * 契约要求「铺满屏幕、无窗口装饰」——所以窗口自身的主题装饰必须全部清掉：
     * 圆角、边框、阴影、margin 任意一项残留都会在屏幕最外圈留一条浅色/白色
     * 边（实测 4px），视觉上就是「没铺满」。.greeter-root 负责渐变，
     * window/decoration 负责把主题装饰归零。 */
    GtkCssProvider *provider = gtk_css_provider_new();
    gtk_css_provider_load_from_string(provider,
        "window.greeter-root, window.greeter-root.background,"
        " window.greeter-root > .background, window {"
        "  background-color: #0e1319; background-image: none;"
        "  border: none; border-radius: 0; box-shadow: none; margin: 0; padding: 0; }\n"
        "decoration { box-shadow: none; margin: 0; padding: 0;"
        "  border-radius: 0; border: none; }\n"
        ".greeter-root { background: linear-gradient(180deg, #1b2430 0%, #0e1319 100%); }\n"
        ".greeter-card { background: rgba(255,255,255,0.06); border-radius: 16px; "
        "  padding: 32px; }\n"
        ".greeter-title { color: #ffffff; font-size: 26px; font-weight: 700; }\n"
        ".greeter-subtitle { color: rgba(255,255,255,0.6); font-size: 13px; }\n"
        ".greeter-label { color: rgba(255,255,255,0.85); }\n"
        ".greeter-message { color: rgba(255,255,255,0.7); min-height: 18px; }\n"
        ".greeter-message.error { color: #ff8a80; }\n"
        ".greeter-login { margin-top: 12px; font-weight: 700; }\n");
    gtk_style_context_add_provider_for_display(
        gdk_display_get_default(), GTK_STYLE_PROVIDER(provider),
        GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);

    /* 根容器铺满整屏（窗口背景渐变即整屏底），内容靠上下弹性空位居中。 */
    GtkWidget *root = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
    gtk_widget_set_valign(root, GTK_ALIGN_FILL);
    gtk_widget_set_halign(root, GTK_ALIGN_FILL);
    gtk_widget_set_hexpand(root, TRUE);
    gtk_widget_set_vexpand(root, TRUE);
    adw_window_set_content(ADW_WINDOW(win), root);

    GtkWidget *card = gtk_box_new(GTK_ORIENTATION_VERTICAL, 12);
    gtk_widget_add_css_class(card, "greeter-card");
    gtk_widget_set_halign(card, GTK_ALIGN_CENTER);

    GtkWidget *title = gtk_label_new("Ming OS");
    gtk_widget_add_css_class(title, "greeter-title");
    GtkWidget *subtitle = gtk_label_new("选择用户并输入密码登录");
    gtk_widget_add_css_class(subtitle, "greeter-subtitle");

    /* 用户选择 */
    GtkWidget *user_label = gtk_label_new("用户");
    gtk_widget_set_halign(user_label, GTK_ALIGN_START);
    gtk_widget_add_css_class(user_label, "greeter-label");
    GtkStringList *user_list = gtk_string_list_new(NULL);
    for (size_t i = 0; i < g_user_count; i++)
        gtk_string_list_append(user_list, g_users[i].gecos);
    g_app.user_drop = GTK_DROP_DOWN(gtk_drop_down_new(
        G_LIST_MODEL(user_list), NULL));
    if (g_default_user >= 0)
        gtk_drop_down_set_selected(g_app.user_drop, (guint)g_default_user);
    gtk_widget_set_size_request(GTK_WIDGET(g_app.user_drop), 320, -1);

    /* 会话选择 */
    GtkWidget *session_label = gtk_label_new("会话");
    gtk_widget_set_halign(session_label, GTK_ALIGN_START);
    gtk_widget_add_css_class(session_label, "greeter-label");
    GtkStringList *session_list = gtk_string_list_new(NULL);
    for (size_t i = 0; i < g_session_count; i++)
        gtk_string_list_append(session_list, g_sessions[i]);
    g_app.session_drop = GTK_DROP_DOWN(gtk_drop_down_new(
        G_LIST_MODEL(session_list), NULL));
    gtk_drop_down_set_selected(g_app.session_drop, (guint)g_default_session);
    gtk_widget_set_size_request(GTK_WIDGET(g_app.session_drop), 320, -1);

    /* 密码（secret：掩码） */
    GtkWidget *pw_label = gtk_label_new("密码");
    gtk_widget_set_halign(pw_label, GTK_ALIGN_START);
    gtk_widget_add_css_class(pw_label, "greeter-label");
    g_app.password = GTK_PASSWORD_ENTRY(gtk_password_entry_new());
    gtk_password_entry_set_show_peek_icon(g_app.password, TRUE);
    gtk_widget_set_size_request(GTK_WIDGET(g_app.password), 320, -1);
    g_signal_connect(g_app.password, "activate",
                     G_CALLBACK(on_password_activate), NULL);

    /* 明文输入（greetd auth_message_type=visible 时使用，如用户名/OTP/口令） */
    g_app.visible_entry = GTK_ENTRY(gtk_entry_new());
    gtk_widget_set_size_request(GTK_WIDGET(g_app.visible_entry), 320, -1);
    g_signal_connect(g_app.visible_entry, "activate",
                     G_CALLBACK(on_password_activate), NULL);

    /* 输入区：同一位置按 greetd 要求切换掩码/明文。 */
    g_app.input_stack = GTK_STACK(gtk_stack_new());
    gtk_stack_add_named(g_app.input_stack, GTK_WIDGET(g_app.password), "secret");
    gtk_stack_add_named(g_app.input_stack, GTK_WIDGET(g_app.visible_entry), "visible");
    gtk_stack_set_visible_child_name(g_app.input_stack, "secret");

    /* 消息行 */
    g_app.message = GTK_LABEL(gtk_label_new(""));
    gtk_widget_add_css_class(GTK_WIDGET(g_app.message), "greeter-message");
    gtk_label_set_wrap(g_app.message, TRUE);

    /* 登录按钮 + busy 页 */
    g_app.login_btn = GTK_BUTTON(gtk_button_new_with_label("登录"));
    gtk_widget_add_css_class(GTK_WIDGET(g_app.login_btn), "suggested-action");
    gtk_widget_add_css_class(GTK_WIDGET(g_app.login_btn), "greeter-login");
    g_signal_connect(g_app.login_btn, "clicked", G_CALLBACK(on_login_clicked), NULL);

    g_app.spinner = GTK_SPINNER(gtk_spinner_new());
    gtk_widget_set_size_request(GTK_WIDGET(g_app.spinner), 24, 24);

    GtkWidget *login_page = gtk_box_new(GTK_ORIENTATION_VERTICAL, 10);
    gtk_box_append(GTK_BOX(login_page), title);
    gtk_box_append(GTK_BOX(login_page), subtitle);
    gtk_box_append(GTK_BOX(login_page), user_label);
    gtk_box_append(GTK_BOX(login_page), GTK_WIDGET(g_app.user_drop));
    gtk_box_append(GTK_BOX(login_page), session_label);
    gtk_box_append(GTK_BOX(login_page), GTK_WIDGET(g_app.session_drop));
    gtk_box_append(GTK_BOX(login_page), pw_label);
    gtk_box_append(GTK_BOX(login_page), GTK_WIDGET(g_app.input_stack));
    gtk_box_append(GTK_BOX(login_page), GTK_WIDGET(g_app.message));
    gtk_box_append(GTK_BOX(login_page), GTK_WIDGET(g_app.login_btn));

    GtkWidget *busy_box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 12);
    gtk_widget_set_valign(busy_box, GTK_ALIGN_CENTER);
    gtk_widget_set_halign(busy_box, GTK_ALIGN_CENTER);
    GtkWidget *busy_label = gtk_label_new("正在进入桌面…");
    gtk_widget_add_css_class(busy_label, "greeter-title");
    gtk_box_append(GTK_BOX(busy_box), GTK_WIDGET(g_app.spinner));
    gtk_box_append(GTK_BOX(busy_box), busy_label);

    g_app.stack = GTK_STACK(gtk_stack_new());
    gtk_stack_add_named(g_app.stack, login_page, "login");
    gtk_stack_add_named(g_app.stack, busy_box, "busy");
    gtk_stack_set_visible_child_name(g_app.stack, "login");
    gtk_box_append(GTK_BOX(card), GTK_WIDGET(g_app.stack));
    gtk_box_append(GTK_BOX(root), card);

    /* 底部：关机 / 重启（无终端操作硬要求） */
    GtkWidget *power_row = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 12);
    gtk_widget_set_halign(power_row, GTK_ALIGN_CENTER);
    gtk_widget_set_margin_top(power_row, 16);
    g_app.reboot_btn = GTK_BUTTON(gtk_button_new_with_label("重启"));
    g_app.shutdown_btn = GTK_BUTTON(gtk_button_new_with_label("关机"));
    gtk_widget_add_css_class(GTK_WIDGET(g_app.reboot_btn), "flat");
    gtk_widget_add_css_class(GTK_WIDGET(g_app.shutdown_btn), "flat");
    g_signal_connect(g_app.reboot_btn, "clicked", G_CALLBACK(on_reboot_clicked), NULL);
    g_signal_connect(g_app.shutdown_btn, "clicked", G_CALLBACK(on_shutdown_clicked), NULL);
    gtk_box_append(GTK_BOX(power_row), GTK_WIDGET(g_app.reboot_btn));
    gtk_box_append(GTK_BOX(power_row), GTK_WIDGET(g_app.shutdown_btn));
    gtk_box_append(GTK_BOX(root), power_row);

    g_signal_connect(win, "map", G_CALLBACK(on_window_map), NULL);
    return win;
}

static void on_activate(GtkApplication *app, gpointer user_data)
{
    (void)user_data;
    load_users();
    load_sessions();

    if (g_user_count == 0) {
        /* 连用户清单都读不到：至少给一个手输占位，不让界面死锁。 */
        snprintf(g_users[0].name, sizeof(g_users[0].name), "%s", getlogin() ? getlogin() : "user");
        snprintf(g_users[0].gecos, sizeof(g_users[0].gecos), "%s", g_users[0].name);
        g_user_count = 1;
        g_default_user = 0;
    }

    GtkWidget *win = build_ui();
    gtk_application_add_window(app, GTK_WINDOW(win));

    if (getenv("GREETD_SOCK") == NULL) {
        set_message("警告：未设置 GREETD_SOCK（不在 greetd 环境下，仅预览界面）", true);
        fprintf(stderr, "ming-greeter: GREETD_SOCK not set; UI preview mode\n");
    }
    gtk_window_present(GTK_WINDOW(win));
    gtk_widget_grab_focus(GTK_WIDGET(g_app.password));
    g_app.auto_login = load_auto_login();
    if (g_app.auto_login)
        do_login();
}

int main(int argc, char **argv)
{
    /* 锁定 X11 后端：greeter 运行在 greetd 起的 X 上，不允许抢 Wayland。 */
    g_setenv("GDK_BACKEND", "x11", FALSE);

    AdwApplication *app = adw_application_new("os.ming.Greeter",
                                              G_APPLICATION_NON_UNIQUE);
    g_signal_connect(app, "activate", G_CALLBACK(on_activate), NULL);
    int rc = g_application_run(G_APPLICATION(app), argc, argv);
    g_object_unref(app);
    return rc;
}
