"""Shared inbox for the dock, independent updates and the existing OTA interface."""
import os
from pathlib import Path
import subprocess
import threading
import time

import gi
gi.require_version('Gtk','4.0')
gi.require_version('Adw','1')
from gi.repository import Gtk, Gio, GLib, Adw, Gdk
import updates as u

CSS = """
window.inbox {background:#f4f8f6; color:#163e36; font-family:'Noto Sans CJK SC',sans-serif;}
.inbox headerbar {background:#ffffff; border:none;}
.inbox .hero {background-image:linear-gradient(118deg,#cff2e5,#edf9ee); border-radius:20px; padding:22px;}
.inbox .lead {font-size:24px;font-weight:700; color:#0b5245;}
.inbox .copy {color:#526e64; font-size:14px;}
.inbox button {border-radius:10px; padding:8px 16px; font-weight:600;}
.inbox button.primary {background:#086c55; color:white;}
.inbox button.primary:disabled {opacity:.55;}
.inbox .group {font-weight:700;font-size:16px;margin-top:10px;}
.inbox .symbol {background:#ffffff; color:#0a7259; border-radius:16px;padding:14px;}
.inbox .card {background:#fff; border:1px solid #e0eae5; border-radius:16px; padding:10px;}
.inbox .card row {background:transparent;border-radius:10px;color:#183c34;}
.inbox .card row:hover {background:#edf6f2;}
.inbox switch:checked {background:#087258;}
.inbox .notice {color:#815021; background:#fff2d9; border-radius:12px; padding:10px;}
"""
STATUS = {'offline':'未连接网络，显示上次检查结果。','partial':'部分来源暂不可用，保留已知版本。',
          'error':'无法完成检查，请稍后重试。','checking':'正在检查更新…','ready':'有可用更新',
          'current':'未发现新的更新。'}


def label(text, style=None, **kw):
    node = Gtk.Label(label=text, xalign=0, wrap=True, **kw)
    if style:
        node.add_css_class(style)
    return node


def button(title, action, primary=False):
    b=Gtk.Button(label=title, valign=Gtk.Align.CENTER)
    if primary:
        b.add_css_class('primary')
    b.connect('clicked',lambda *_:action())
    return b


def column(spacing=12):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=spacing)


def row(heading, detail, suffix, icon=None):
    r=Adw.ActionRow()
    r.set_use_markup(False)
    r.set_title(heading)
    r.set_subtitle(detail)
    if icon:
        r.add_prefix(Gtk.Image.new_from_icon_name(icon))
    r.add_suffix(suffix)
    r.set_activatable_widget(suffix)
    return r


class Center(Adw.ApplicationWindow):
    def __init__(self, app, directory=None):
        super().__init__(application=app, title='更新中心',default_width=820,default_height=682)
        self.directory=directory or u.CACHEDIR
        self.busy=False
        self.add_css_class('inbox')
        css=Gtk.CssProvider()
        css.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(),css,605)
        top=Adw.ToolbarView()
        self.set_content(top)
        top.add_top_bar(Adw.HeaderBar())
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        top.set_content(scroll)
        main=column(14)
        for side in ('start','end','top','bottom'):
            getattr(main,'set_margin_'+side)(24)
        scroll.set_child(main)
        self.alert=label('','notice',visible=False)
        main.append(self.alert)
        self.body=column()
        main.append(self.body)
        self.render()
        self.connect('close-request',self.close_request)

    def close_request(self,*_):
        if self.busy:
            self.message('请等待当前操作完成。')
        return self.busy

    def message(self, text):
        self.alert.set_text(text)
        self.alert.set_visible(bool(text))

    def perform(self,fn):
        if self.busy:
            return
        self.busy=True
        self.body.set_sensitive(False)
        self.message('正在处理，请稍候…')
        def done(message):
            self.busy=False
            self.body.set_sensitive(True)
            self.message(message)
            self.render()
            return False
        def work():
            try:
                message=fn()
            except Exception:
                message='暂时无法完成，请检查网络与更新服务。'
            GLib.idle_add(done,message)
        threading.Thread(target=work,daemon=True).start()

    def run(self,args):
        done=subprocess.run(['/usr/bin/pkexec',u.HELPER,*args],stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,universal_newlines=True,errors='replace')
        message=done.stdout.strip()[:300] or '未完成授权，未确认更新。'
        u.check(local_only=True)
        return message

    def check_now(self):
        def check():
            result=u.check(manual=True)
            return {0:'检查完成。',2:'已有检查正在进行，请稍后再试。'}.get(result,'部分来源暂时不可用，已保留上次结果。')
        self.perform(check)

    def confirm(self,apps):
        text='\n'.join(a['label']+'   '+a['installed']+' → '+a['candidate'] for a in apps)
        dialog=Adw.MessageDialog(transient_for=self,heading='更新选中的应用？',
             body=text+'\n\n请先保存并退出相关应用。本次不会安装系统镜像或重启电脑。')
        dialog.add_response('cancel','取消')
        dialog.add_response('download','仅下载')
        dialog.add_response('upgrade','授权并更新')
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.set_response_appearance('upgrade',Adw.ResponseAppearance.SUGGESTED)
        def reply(_,choice):
            if choice in ('upgrade','download'):
                args=['--'+choice]+[a['name']+'='+a['candidate'] for a in apps]
                self.perform(lambda:self.run(args))
        dialog.connect('response',reply)
        dialog.present()

    def render(self):
        while self.body.get_first_child():
            self.body.remove(self.body.get_first_child())
        data=u.load(self.directory/'summary-v1.json')
        apps=u.valid_apps(data.get('apps'))
        version=data.get('system_version')
        if not isinstance(version,str) or not u.VERSION.fullmatch(version):
            version=''
        checked=u.stamp(data.get('checked_at'))
        status=STATUS.get(str(data.get('status')),'尚未检查，请连接网络后检查。')
        hero=Gtk.Box(spacing=18)
        hero.add_css_class('hero')
        icon=Gtk.Image.new_from_icon_name('software-update-available-symbolic')
        icon.set_pixel_size(36)
        icon.add_css_class('symbol')
        icon.set_valign(Gtk.Align.CENTER)
        hero.append(icon)
        copy=column(4)
        copy.set_hexpand(True)
        count=len(apps)+bool(version)
        title='有 %d 项可更新' % count if count else '软件与系统更新'
        if data.get('restart_required'):
            title='重启后生效'
        copy.append(label(title,'lead'))
        copy.append(label(status,'copy'))
        if checked:
            copy.append(label(time.strftime('上次完整检查　%m月%d日 %H:%M',time.localtime(checked)),'copy'))
        hero.append(copy)
        hero.append(button('检查更新',self.check_now,True))
        self.body.append(hero)
        def section(title):
            self.body.append(label(title,'group'))
            box=Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            box.add_css_class('card')
            self.body.append(box)
            return box
        system=section('系统')
        def settings():
            subprocess.Popen(['/usr/local/bin/ming-settings','--page','update'])
        system.append(row('Ming OS '+version if version else 'Ming OS',
                          '查看版本说明、离线更新和重启选项',button('系统详情',settings),'computer-symbolic'))
        def refresh():
            self.perform(lambda:self.run(['--refresh']))
        group=section('应用')
        for a in apps:
            detail='%s  →  %s    ·    %s' % (a['installed'],a['candidate'],GLib.format_size(a['size']))
            group.append(row(a['label'],detail,button('更新',lambda item=a:self.confirm([item]))))
        if len(apps)>1:
            group.append(row('共 %d 个应用' % len(apps),'安装前会逐项检查版本和占用情况。',
                             button('全部更新',lambda:self.confirm(apps),True)))
        group.append(row('软件源索引','应用列表来自已验证的本地索引。可联网刷新，铭荼沿用自己的更新通道。',
                         button('刷新索引',refresh),'folder-download-symbolic'))
        choices=section('偏好与提醒')
        prefs=u.preferences()
        for key,title,note in [('auto_check','自动检查','联网后定时获取更新信息，不会自动安装或重启。'),
                               ('metered_ok','允许计费网络','使用手机热点时也允许后台检查。'),
                               ('notify','桌面通知','同一批更新只提示一次。')]:
            toggle=Gtk.Switch(active=prefs[key],valign=Gtk.Align.CENTER)
            def save(sw,_,k=key):
                values=u.preferences()
                values[k]=sw.get_active()
                try:
                    u.write(u.PREFS,values)
                except OSError:
                    self.message('无法保存偏好。')
            toggle.connect('notify::active',save)
            choices.append(row(title,note,toggle))
        if count:
            def later():
                try:
                    u.defer(self.directory)
                    self.message('已推迟四小时。')
                except OSError:
                    self.message('更新中心正在检查，请稍后再试。')
            choices.append(row('稍后提醒','延后四小时，更新不会自动安装。',button('稍后提醒',later)))


def launch():
    app=Adw.Application(application_id='os.ming.UpdateCenter')
    def activate(app):
        window=app.get_active_window() or Center(app)
        if not window.busy:
            window.render()
        window.present()
    app.connect('activate',activate)
    return app.run([])
