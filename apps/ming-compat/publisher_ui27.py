"""Optional GTK 4 details pane inside the existing Store, no new launcher."""
import threading

import flatpak27 as fp
import publisher27 as channel

ACTIONS = {"source": "添加个人软件源", "runtime": "仅安装共享运行时", "install": "安装此应用",
           "update": "更新此应用"}


def widget(app_id, on_change=None, on_shortcut=None):
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk, GLib, Pango

    item = channel._entry(app_id)
    pane = Gtk.ScrolledWindow(hexpand=True, vexpand=True, min_content_height=240)
    pane.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    pane.set_child(body)

    def label(text):
        row = Gtk.Label(label=text, xalign=0, wrap=True, selectable=True, max_width_chars=68,
                        wrap_mode=Pango.WrapMode.WORD_CHAR)
        body.append(row)
        return row

    def button(text, callback, *, danger=False):
        row = Gtk.Button(label=text, halign=Gtk.Align.START)
        if danger:
            row.add_css_class("destructive-action")
        row.connect("clicked", lambda *_: callback())
        body.append(row)
        return row

    def reset():
        while body.get_first_child():
            body.remove(body.get_first_child())
        label(item["name"] + " · Flatpak").add_css_class("title-3")
        pane.get_vadjustment().set_value(0)

    def background(message, work, done, *, changed=False):
        reset()
        label(message)
        spinner = Gtk.Spinner(spinning=True, halign=Gtk.Align.START)
        body.append(spinner)

        def fail(reason):
            reset()
            label(reason)
            button("返回", start)
            return False

        def complete(result):
            done(result)
            if changed and on_change:
                on_change()
            return False

        def run():
            try:
                result = work()
            except fp.Problem as exc:
                GLib.idle_add(fail, str(exc))
            except Exception:
                GLib.idle_add(fail, "未能完成核验。请在兼容中心检查个人软件源、运行时及已安装状态。")
            else:
                GLib.idle_add(complete, result)

        threading.Thread(target=run, daemon=True).start()

    def installed(record):
        reset()
        label(f'此账户已安装 {record["version"]}，来自 {record["origin"]}。')
        label(record["commit"])
        button("打开", lambda: background("正在启动…", lambda: fp.launch_app(record), installed))
        button("检查更新与权限", inspect)
        button("卸载…", lambda: ask_remove(record))

    def apply_shortcut(plan):
        result=channel.apply(plan,confirmed=True)
        if (on_shortcut and plan["action"] in ("install","update")
                and result.get("ok") is True and result.get("type")=="flatpak"
                and isinstance(result.get("app_id"),str)):
            try:
                on_shortcut(plan["action"],result["app_id"])
            except (OSError,ValueError,RuntimeError,TypeError):
                pass
        return result

    def remove_shortcut(record):
        result=fp.remove_app(record)
        if on_shortcut and result.get("ok") is True and result.get("ref")==record.get("ref"):
            try:
                on_shortcut("remove",record["app_id"])
            except (OSError,ValueError,RuntimeError,TypeError,KeyError):
                pass
        return result

    def ask_remove(record):
        reset()
        label("仅从当前账户卸载该应用，保留应用资料、共享运行时和个人软件源。")
        button("取消", lambda: installed(record)).grab_focus()
        button("确认卸载", lambda: background("正在卸载…", lambda: remove_shortcut(record),
                                               lambda _: start("已卸载，保留了应用资料。"), changed=True), danger=True)

    def finish(record):
        if record["type"] == "flatpak":
            installed(record)
        else:
            start(("个人软件源已添加。" if record["type"] == "source" else "运行时已安装。")
                  + "尚未安装或更新应用。")

    def show_plan(plan):
        reset()
        label(plan["description"])
        if plan["action"] == "current":
            label("此账户已是当前版本。")
            button("返回", start)
            return
        button("取消", start)
        button(ACTIONS[plan["action"]], lambda: background(
            "正在执行本次确认的操作，请保持窗口打开…",
            lambda: apply_shortcut(plan), finish, changed=True))

    def inspect():
        background("正在核验个人软件源、发布身份和安装计划…", lambda: channel.review(app_id), show_plan)

    def start(message=""):
        reset()
        if message:
            label(message)
        label(item["summary"])
        label(f'{item["publisher"]} · {item["license"]}\n{item["verification_url"]}\n'
              "将向 Flathub 查询此应用及运行时信息。添加个人软件源、安装运行时和安装应用分别由你确认。"
              "仅适用于 x86_64。可在兼容中心管理已安装应用。")
        button("检查软件源与安装计划", inspect)
        button("查看本机安装状态", lambda: background(
            "正在检查本机…", lambda: next((r for r in fp.list_apps() if r["app_id"] == app_id), None),
            lambda record: installed(record) if record else start("此账户尚未安装此应用。")))

    start()
    return pane
