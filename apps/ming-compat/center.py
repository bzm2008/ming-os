#!/usr/bin/python3 -IB
"""Ming 软件安装. This process runs as the desktop user; never a privileged loader."""
import importlib.util
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))
import packages as pkg


def dispatch(plan, start=subprocess.Popen):
    pkg.check(plan)
    if plan.route == "deb":
        argv = ["/usr/local/bin/ming-store", "--local-deb", str(plan.file)]
    elif plan.route == "windows":
        argv = ["/usr/local/bin/ming-compat", str(plan.file)]
    elif plan.route == "archive":
        argv = ["/usr/bin/file-roller", str(plan.file)]
    elif plan.route == "store":
        argv = ["/usr/local/bin/ming-store", "--search="+plan.name.split()[0][:96]]
    else:
        raise pkg.Problem("无法打开此类软件。")
    return start(argv, cwd=Path.home(), stdin=subprocess.DEVNULL, close_fds=True)



_APPIMAGE_ID = re.compile(r"(?:[0-9a-f]{12}|[0-9a-f]{64})\Z")


def _helper_inventory(helper, fields, *flags):
    report = pkg.read_object([helper, "list", *flags], timeout=4)
    apps = report.get("apps")
    if not isinstance(apps, list):
        raise pkg.Problem("无法读取应用清单。")
    return [{key: item[key] for key in fields if key in item} for item in apps if isinstance(item, dict)]


def inventory():
    from flatpak27 import managed_inventory
    jobs = {
        "appimages": ("AppImage", lambda: _helper_inventory(pkg.APPIMAGE,
                        ("app_id", "name", "state", "ok", "size", "sha256"))),
        "wine": ("Windows", lambda: _helper_inventory(pkg.WINDOWS, ("app_id", "name", "state"), "--verified")),
        "flatpaks": ("Flatpak", managed_inventory),
    }
    report = dict(schema=1, unavailable=[])
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(jobs)) as executor:
        futures = {key: executor.submit(fn) for key, (_, fn) in jobs.items()}
        for key, (title, _) in jobs.items():
            try:
                result = futures[key].result()
                if key == "flatpaks":
                    result, missing = result
                    report["unavailable"].extend(missing)
                if key == "appimages" and any(item.get("ok") is not True for item in result):
                    report["unavailable"].append("部分 AppImage 记录")
                report[key] = result
            except (ImportError, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                report[key] = []
                report["unavailable"].append(title)
    return report


def show(filename, selection=None):
    import gi
    gi.require_version("Gtk","4.0")
    gi.require_version("Adw","1")
    from gi.repository import Adw, Gio, GLib, Gtk, Pango

    class Installer(Adw.ApplicationWindow):
        def __init__(self, app):
            super().__init__(application=app, title="软件安装", icon_name="ming-open-package")
            self.closed=False
            self.add_css_class("ming-pack")
            self.style = Adw.StyleManager.get_default()
            self.css = Gtk.CssProvider()
            self.css.load_from_path(str(Path(__file__).resolve().with_name("center.css")))
            self.css_attached = False
            self.styles = [self.style.connect("notify::"+prop,self.update_style)
                           for prop in ("dark","high-contrast")]
            self.update_style()
            self.set_default_size(562,548)
            self.busy = False
            self.serial = 0
            self.connect("close-request", self.closed_window)
            main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.set_content(main)
            top = Adw.HeaderBar()
            try:
                spec = importlib.util.spec_from_file_location(
                    "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
                csd = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(csd)
                csd.attach(self, top)
            except (ImportError, OSError, AttributeError, TypeError):
                pass
            top.set_title_widget(Adw.WindowTitle(title="软件安装"))
            top.add_css_class("flat")
            main.append(top)
            self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
                                       margin_top=10, margin_bottom=20, margin_start=20, margin_end=20)
            self.scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
            self.scroll.set_child(Adw.Clamp(child=self.content_box, maximum_size=628))
            main.append(self.scroll)
            self.footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                                  margin_start=20,margin_end=20,margin_bottom=20,margin_top=8)
            self.footer.add_css_class('pack-actions')
            main.append(self.footer)
            if filename:
                self.load(filename)
            else:
                self.library(selection)

        def update_style(self,*_):
            (self.add_css_class if self.style.get_dark() else self.remove_css_class)("dark")
            enabled=not self.style.get_high_contrast() and not self.closed
            if enabled and not self.css_attached:
                Gtk.StyleContext.add_provider_for_display(self.get_display(),self.css,
                                                          Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
                self.css_attached=True
            elif not enabled and self.css_attached:
                Gtk.StyleContext.remove_provider_for_display(self.get_display(),self.css)
                self.css_attached=False

        def closed_window(self, *_):
            if self.busy:
                return True
            self.closed = True
            for handler in self.styles:
                self.style.disconnect(handler)
            self.styles=[]
            self.update_style()
            self.serial += 1
            return False

        def clear(self):
            self.serial += 1
            for box in (self.content_box,self.footer):
                while box.get_first_child():
                    box.remove(box.get_first_child())
            self.scroll.get_vadjustment().set_value(0)

        def label(self, value, css="", selectable=False):
            item = Gtk.Label(label=str(value), xalign=0, wrap=True, selectable=selectable,
                             wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=48)
            if css:
                item.add_css_class(css)
            self.content_box.append(item)
            return item

        def heading(self, title, detail, icon):
            self.clear()
            banner = Gtk.Box(spacing=16,css_classes=["pack-summary"])
            if icon in ("ming-store","application-x-executable-symbolic"):
                art = Gtk.Image.new_from_file(str(Path(__file__).resolve().with_name("ming-open-package.svg")))
                art.set_pixel_size(58)
            else:
                art = Gtk.Image.new_from_icon_name(icon)
                art.set_pixel_size(34)
            art.set_valign(Gtk.Align.START)
            banner.append(art)
            copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=6,hexpand=True)
            for value,style in ((title,"pack-name"),(detail,"pack-detail")):
                safe="".join(c for c in str(value) if c.isprintable() or c=="\n")
                copy.append(Gtk.Label(label=safe,wrap=True,wrap_mode=Pango.WrapMode.WORD_CHAR,
                                      max_width_chars=34,xalign=0,css_classes=[style]))
            banner.append(copy)
            self.content_box.append(banner)

        def button(self, text, callback, primary=False, danger=False):
            tile = Gtk.Button()
            tile.set_child(Gtk.Label(label=text, wrap=True, justify=Gtk.Justification.CENTER))
            tile.set_size_request(-1,42)
            if primary:
                tile.add_css_class("pack-primary")
            if primary or danger:
                tile.add_css_class("destructive-action" if danger else "suggested-action")
            tile.connect("clicked",lambda _:callback())
            self.footer.append(tile)
            return tile

        def failure(self, message):
            self.heading("暂时无法完成",message,"dialog-warning-symbolic")
            self.button("选择其他文件",lambda:self.choose(),True)
            self.button("返回软件安装",self.library)

        def work(self, msg, task, done):
            self.clear()
            self.busy = True
            serial = self.serial
            self.content_box.append(Gtk.Spinner(spinning=True, margin_top=88))
            self.label(msg,"title-3")

            def finish(result,error):
                self.busy = False
                if self.closed or serial != self.serial:
                    return False
                if error:
                    self.failure(error)
                else:
                    try:
                        done(result)
                    except (KeyError, OSError, ValueError):
                        self.failure("无法打开处理程序，请检查本机软件组件。")
                return False

            def worker():
                try:
                    outcome = task()
                except pkg.Problem as exc:
                    GLib.idle_add(finish,None,str(exc)[:330])
                except (FileNotFoundError, ImportError):
                    GLib.idle_add(finish,None,"文件或所需组件不存在。请重新选择文件或检查系统更新。")
                except Exception:
                    GLib.idle_add(finish,None,"未能核对软件包。请检查文件格式、权限、剩余空间和运行环境。")
                else:
                    GLib.idle_add(finish,outcome,None)
            threading.Thread(target=worker,daemon=True).start()

        def choose(self, replace=None):
            picker=Gtk.FileChooserNative.new("选择软件包",self,Gtk.FileChooserAction.OPEN,"检查","取消")
            picker.set_modal(True)
            def selected(dialog,response):
                file = dialog.get_file() if response == Gtk.ResponseType.ACCEPT else None
                if file and file.get_path():
                    self.load(file.get_path(), replace)
                dialog.destroy()
                self.picker = None
            picker.connect("response",selected)
            self.picker=picker
            picker.show()

        def library(self, selected=None):
            def ready(results):
                if selected:
                    kind, app_id = selected
                    if kind == "appimage":
                        entry = next((i for i in results.get("apps", [])
                                      if i.get("app_id") == app_id and i.get("ok") is True), None)
                        if entry:
                            self.manage(entry)
                            return
                    else:
                        entry = next((i for i in results.get("flatpaks", []) if i.get("ref") == app_id), None)
                        if entry:
                            self.flatpak_item(entry)
                            return
                self.heading("安装本地软件","选择文件后先核对格式和运行环境，再由你决定是否安装。","ming-store")
                group=Adw.PreferencesGroup(title="管理应用")
                self.content_box.append(group)
                if selected:
                    self.label("应用清单已变化或暂不能读取。请重新选择应用。", "pack-warning")
                def row(name,detail,label,cb):
                    item=Adw.ActionRow()
                    item.set_use_markup(False)
                    item.set_title(name)
                    item.set_subtitle(detail)
                    btn=Gtk.Button(label=label,valign=Gtk.Align.CENTER)
                    btn.connect("clicked",lambda _:cb())
                    item.add_suffix(btn)
                    item.set_activatable_widget(btn)
                    group.add(item)
                row("应用商店","管理已安装的 Debian 和商店应用","打开",
                    lambda:subprocess.Popen(["/usr/local/bin/ming-store"]))
                row("Windows 兼容助手","安装程序、便携应用和独立 Wine 环境","管理",
                    lambda:subprocess.Popen(["/usr/local/bin/ming-compat"]))
                for item in results.get("apps",[]):
                    if item.get("ok"):
                        row(item["name"],"AppImage · 当前账户","管理",lambda value=item:self.manage(value))
                    elif item.get("state") == "removal_pending":
                        row("上次卸载中断", item["app_id"][:12], "继续卸载",
                            lambda value=item:self.work("正在移除…", lambda:pkg.read_object(
                                [pkg.APPIMAGE,"remove",value["app_id"]]), lambda _:self.library()))
                    else:
                        self.label(item.get("error") or "部分个人应用的记录不完整。请检查原始文件。","dim-label")
                if results.get("appimage_error"):
                    self.label("暂时无法读取此账户的 AppImage 清单。","dim-label")
                for item in results.get("flatpaks", []):
                    row(item["name"],"Flatpak · "+item["version"],"管理",
                        lambda value=item:self.flatpak_item(value))
                if results.get("flatpak_error"):
                    self.label("暂时无法读取此账户的 Flatpak 清单。","dim-label")
                self.button("选择软件包…",self.choose,True)
            def inventory():
                try:
                    result=pkg.read_object([pkg.APPIMAGE,"list"])
                except (ValueError,OSError,subprocess.SubprocessError):
                    result={"apps": [], "appimage_error": True}
                try:
                    from flatpak27 import list_apps
                    result["flatpaks"] = list_apps()
                except Exception:
                    result["flatpak_error"] = True
                return result
            self.work("正在核对个人应用…",inventory,ready)

        def flatpak_item(self, item):
            from flatpak27 import launch_app, remove_app, inspect_update, update_app
            def remove():
                self.heading("移除这个应用？",item["name"]+" 将从当前账户卸载。保留个人数据。",
                             "user-trash-symbolic")
                self.button("移除应用",lambda:self.work("正在卸载…",lambda:remove_app(item),
                                                     lambda _:self.library()),danger=True)
                self.button("取消",lambda:self.flatpak_item(item)).grab_focus()

            def review_update(plan):
                self.heading("确认更新" if plan["available"] else "已是当前版本",
                             plan["description"],"software-update-available-symbolic")
                if plan["available"]:
                    self.button("更新此应用",lambda:self.work("正在校验和更新…",
                                             lambda:update_app(plan),self.flatpak_item),True)
                self.button("返回",lambda:self.flatpak_item(item)).grab_focus()

            self.heading(item["name"],"Flatpak · "+item["version"]+" · "+item["arch"],
                         "application-x-executable-symbolic")
            self.label(item["ref"],"dim-label",True)
            self.label("已安装版本  "+item["commit"],"caption",True)
            self.button("打开",lambda:self.work("正在打开…",lambda:launch_app(item),lambda _:self.close()),True)
            if item["can_update"]:
                self.button("检查更新",lambda:self.work("正在核对签名与权限…",
                                                 lambda:inspect_update(item),review_update))
            else:
                self.label("没有已验证的更新来源。","dim-label")
            self.button("卸载…",remove)
            self.button("返回",self.library)

        def manage(self, item):
            def local_source():
                try:
                    from portable_store27 import source_for_install
                    return source_for_install(item)
                except (ImportError, OSError, RuntimeError, ValueError):
                    # A detached volume or incomplete record must not be
                    # mistaken for an approved channel or prevent management.
                    return None
            self.work("正在核对本机更新来源…", local_source, lambda source:self.show_appimage(item, source))

        def show_appimage(self, item, source):
            def confirm():
                self.heading("移除这个应用？","将移除 "+item["name"]+" 和它的启动入口，保留个人配置与原下载文件。",
                             "user-trash-symbolic")
                self.button("移除应用",lambda:self.work("正在移除…",
                    lambda:pkg.read_object([pkg.APPIMAGE,"remove",item["app_id"]]),lambda _:self.library()),danger=True)
                self.button("取消",lambda:self.manage(item)).grab_focus()
            def launch():
                try:
                    subprocess.Popen([pkg.APPIMAGE,"run",item["app_id"]],stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                except OSError:
                    self.failure("不能启动应用。请核对文件完整性与运行环境。")
            self.heading(item["name"],"AppImage · 已安装到当前账户。更新前请关闭正在使用的窗口。",
                         "application-x-executable-symbolic")
            self.label(item["sha256"],"dim-label",True)
            self.label(item["installed_file"],"pack-status",True)
            held = source and source["hold"]
            if not source:
                self.label("没有已验证的更新来源。请从发布者获取新版 AppImage，再选择新版本。","dim-label")
            elif held:
                self.label(held,"pack-warning")
            else:
                status = ("可更新到 " + source["latest"] if source["update"] else "已是商店当前版本")
                self.label("更新来源 · GitHub / " + source["repo"] + "\n当前 " + source["current"] + " · " + status,
                           "pack-detail")
                def review_channel():
                    from portable_ui27 import widget
                    self.heading(item["name"],"由 Ming 应用商店核对版本和存储位置，确认后才开始下载。",
                                 "application-x-executable-symbolic")
                    self.content_box.append(widget(source["app_id"]))
                    self.button("返回", self.library)
                action = Gtk.Button(label="查看商店更新…" if source["update"] else "查看商店版本…",
                                    halign=Gtk.Align.START)
                action.connect("clicked",lambda *_:review_channel())
                self.content_box.append(action)
            previous = item.get("previous_sha256")
            if previous and not held:
                def review():
                    self.heading("恢复上一个版本？","将切换到此前已确认的程序文件，保留当前版本和个人数据。",
                                 "document-revert-symbolic")
                    self.label("SHA256  "+previous,"caption",True)
                    self.button("确认恢复",lambda:self.work("正在校验此前版本…",lambda:pkg.read_object(
                        [pkg.APPIMAGE,"rollback","--sha256",previous,"--",item["app_id"]]),self.manage))
                    self.button("取消",lambda:self.manage(item)).grab_focus()
                restore = Gtk.Button(label="恢复上一版本…",halign=Gtk.Align.START)
                restore.connect("clicked",lambda *_:review())
                self.content_box.append(restore)
            if not held:
                self.button("打开",launch,True)
            self.button("选择新版本…",lambda:self.choose(item))
            self.button("卸载…",confirm)
            self.button("返回",self.library)

        def load(self, file, replace=None):
            self.work("正在检查软件包…",lambda:pkg.inspect(file, replacing=replace["app_id"] if replace else None),lambda plan:self.preview(plan,replace))

        def preview(self, plan, replace=None):
            if replace and plan.route!="appimage":
                self.failure("请选择同一个应用的新 AppImage 文件。")
                return
            if plan.route in ("deb","windows"):
                dispatch(plan)
                self.close()
                return
            self.heading(plan.name,plan.description,"application-x-executable-symbolic")
            self.label(pkg.NAMES[plan.kind]+"  ·  "+GLib.format_size(plan.stamp[2]),"pack-tag")
            self.label(str(plan.file),"pack-status",True)
            if plan.digest:
                self.label("SHA256  "+plan.digest,"caption",True)
            if plan.route=="appimage":
                self.label("无法确认发布者。应用运行后可以访问个人文件，请确认来源可信。","pack-warning")
                if replace:
                    self.label("更新将替换「"+replace["name"]+"」的程序文件，保留原来的图标入口。")
                if plan.placement:
                    self.label("安装到已授权内盘，需要连接原盘才能运行。","pack-detail")
                    self.label(plan.install_directory,"pack-status",True)
                def apply():
                    return pkg.install_appimage(plan, replace["app_id"] if replace else None)
                self.button("确认替换" if replace else "安装到我的账户",
                    lambda:self.work("正在复制并校验…",apply,self.manage),True)
            elif plan.route=="unpack":
                def extract():
                    directory = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
                    folder=Path(directory) if directory and Path(directory).is_dir() else Path.home()
                    self.work("正在解出已选文件…",lambda:pkg.unpack(plan,folder),self.preview)
                self.button("解出并查看安装包",extract,True)
            elif plan.route=="flatpak":
                from flatpak27 import install_ref
                self.button("确认安装",lambda:self.work("正在安装…",
                                                lambda:install_ref(plan),self.flatpak_item),True)
            elif plan.route in ("archive","store"):
                def handle():
                    try:
                        dispatch(plan)
                        self.close()
                    except (OSError,ValueError):
                        self.failure("暂时无法打开，请重新检查文件。")
                self.button("浏览压缩文件" if plan.route=="archive" else "在商店查找",handle,True)
            self.button("取消",self.close).grab_focus()

    app=Adw.Application(application_id="os.ming.PackageCenter",flags=Gio.ApplicationFlags.NON_UNIQUE)
    def activate(application):
        window=Installer(application)
        window.present()
    app.connect("activate",activate)
    return app.run([])


def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument("file",nargs="?")
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument("--inventory", action="store_true")
    modes.add_argument("--manage-appimage")
    modes.add_argument("--manage-flatpak")
    args=parser.parse_args(argv)
    if args.file and (args.inventory or args.manage_appimage is not None or args.manage_flatpak is not None):
        parser.error("文件安装与应用管理不能同时使用。")
    if os.getuid()!=os.geteuid() or not os.getuid():
        return 3
    if args.inventory:
        print(json.dumps(inventory(), ensure_ascii=False))
        return 0
    if args.manage_appimage is not None:
        if not _APPIMAGE_ID.fullmatch(args.manage_appimage):
            parser.error("AppImage 应用 ID 无效。")
        return show(None, ("appimage", args.manage_appimage))
    if args.manage_flatpak is not None:
        from flatpak27 import validated_ref
        try:
            validated_ref(args.manage_flatpak)
        except pkg.Problem:
            parser.error("Flatpak 应用 ID 无效。")
        return show(None, ("flatpak", args.manage_flatpak))
    if args.file and Path(args.file).suffix.lower() in (".deb",".exe",".msi"):
        try:
            plan=pkg.inspect(args.file)
            dispatch(plan)
            return 0
        except (ValueError,KeyError,OSError,subprocess.SubprocessError):
            # Present the inspection error on the desktop. No fallback that
            # might execute the unknown file through a different default app.
            pass
    return show(args.file)


if __name__ == "__main__":
    raise SystemExit(main())
