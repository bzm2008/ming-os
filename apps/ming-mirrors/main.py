#!/usr/bin/python3 -I
import importlib.util
from pathlib import Path
import sys
import subprocess
import threading
sys.path.insert(0,str(Path(__file__).resolve().parent))
import mirrors as m


def ui():
    import gi
    gi.require_version('Gtk','4.0')
    gi.require_version('Adw','1')
    from gi.repository import Gtk, GLib, Adw, Gio
    app=Adw.Application(application_id='os.ming.Mirrors')
    def activate(app):
        if app.get_active_window():
            app.get_active_window().present()
            return
        window=Adw.ApplicationWindow(application=app,title='软件源',default_width=690,default_height=580)
        view=Adw.ToolbarView()
        header = Adw.HeaderBar()
        try:
            spec = importlib.util.spec_from_file_location(
                "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
            csd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(csd)
            csd.attach(window, header)
        except (ImportError, OSError, AttributeError, TypeError):
            pass
        view.add_top_bar(header)
        window.set_content(view)
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        view.set_content(scroll)
        box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=16)
        for k in ('top','bottom','start','end'):
            getattr(box,'set_margin_'+k)(24)
        scroll.set_child(box)
        status=Gtk.Label(label='验证 Debian 主仓库、更新和安全索引，不会下载应用。',wrap=True,xalign=0,hexpand=True)
        check=Gtk.Button(label='检测来源',valign=Gtk.Align.CENTER,css_classes=['suggested-action','pill'])
        hero=Gtk.Box(spacing=12)
        hero.append(status)
        hero.append(check)
        box.append(hero)
        group=Adw.PreferencesGroup(title='系统软件仓库',description='切换前核验签名。国内镜像不可用时由 Debian 官方仓库接替。')
        box.append(group)
        rows={}
        def refresh():
            current=m.active()
            for key,(r,b) in rows.items():
                b.set_label('重新验证' if key==current else '选择')
                title='自动选择' if key=='auto' else m.MIRRORS[key][0]
                r.set_title(('正在使用　' if key==current else '')+title)
        def finish(key,results,error):
            box.set_sensitive(True)
            if results:
                for result in results:
                    rows[result['id']][0].set_subtitle(('三项通过 · %d 毫秒'%result['ms']) if result['ok'] else result['message'])
                selected=m.preferred(results)
                status.set_text('本次检测推荐 '+m.MIRRORS[selected[0]][0] if selected else '没有通过检测的软件源，未修改配置。')
            else:
                status.set_text(error or '已验证并刷新索引，应用列表将自动更新。')
            refresh()
            return False
        def run(key=None):
            box.set_sensitive(False)
            status.set_text('正在检测来源…' if not key else '等待授权，验证所选仓库并刷新索引…')
            def worker():
                try:
                    if key is None:
                        GLib.idle_add(finish,key,m.measure(),'')
                        return
                    result=subprocess.run(['/usr/bin/pkexec','/usr/local/sbin/ming-set-mirror',key],
                                          stdout=subprocess.PIPE,universal_newlines=True)
                    if result.returncode==0:
                        subprocess.run(['/usr/local/bin/ming-updates','--local'],timeout=60)
                    message='' if result.returncode==0 else result.stdout.strip()[:120] or '未获得操作授权。'
                except Exception:
                    message='操作未完成，请检查网络与软件源。'
                GLib.idle_add(finish,key,None,message)
            threading.Thread(target=worker,daemon=True).start()
        for key in m.PROFILES:
            button=Gtk.Button(valign=Gtk.Align.CENTER)
            button.connect('clicked',lambda _,k=key:run(k))
            r=Adw.ActionRow(subtitle='按签名、时效与响应速度选择优先级' if key=='auto' else m.MIRRORS[key][1])
            r.add_suffix(button)
            r.set_activatable_widget(button)
            group.add(r)
            rows[key]=r,button
        check.connect('clicked',lambda _:run())
        refresh()
        box.append(Gtk.Label(label='这里仅管理系统仓库。星火、厂商和 Ming 应用源在商店中分别显示。',wrap=True,xalign=0,css_classes=['dim-label']))
        window.present()
    app.connect('activate',activate)
    return app.run([])


if __name__=='__main__':
    if sys.argv[1:]==['--probe']:
        print(m.json.dumps(m.measure(),ensure_ascii=False))
    elif len(sys.argv)==1:
        raise SystemExit(ui())
    else:
        raise SystemExit(2)
