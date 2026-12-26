#!/usr/bin/python3 -I
"""Manual, opt-in Windows compatibility. Selecting a file never executes it."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import threading

KNOWN = (
    (r'wechat|weixin|微信','微信','微信'),
    (r'qq(?:nt)?(?:setup)?[._ -]?\d*|腾讯qq','QQ','QQ'),
    (r'qqmusic|cloudmusic|酷狗|music','音乐','VLC'),
    (r'powerpnt|excel|office|word|wps|ppt','WPS Office','LibreOffice'),
    (r'pdf|acrobat','PDF','铭阅'),
    (r'chrome|edge|firefox','Firefox','若蘅'),
    (r'photoshop|illustrator|lightroom','GIMP','Inkscape'),
    (r'notepad|sublime|code','VS Code','文本编辑器'),
    (r'winrar|7z|bandizip|haozip','压缩管理器','7zip'),
    (r'tencentmeeting|voov|腾讯会议','腾讯会议','Zoom'),
    (r'feishu|飞书','飞书','钉钉'),
    (r'steam','Steam','Steam'),
    (r'vlc|potplayer|mpv','VLC','mpv'),
)


def targets(name):
    for pattern,native,alternative in KNOWN:
        if re.search(pattern,name,re.I):
            return native,alternative
    title=re.sub(r'(?i)(?:setup|installer|install|[-_. ]*x(?:64|86)|[._ -]+\d.*$)','',name).strip(' -_.')
    return title[:60] or name[:60],''


def identity(path):
    info=path.lstat()
    if (not path.is_absolute() or not stat.S_ISREG(info.st_mode) or not info.st_size
            or path.suffix.lower() not in ('.exe','.msi') or path.resolve()!=path):
        raise ValueError('请选择本地普通 EXE 或 MSI 文件。')
    return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns


def launch(path=None, query=''):
    import gi
    gi.require_version('Gtk','4.0')
    gi.require_version('Adw','1')
    from gi.repository import Adw,Gio,GLib,Gtk
    app=Adw.Application(application_id='os.ming.Compatibility',flags=Gio.ApplicationFlags.NON_UNIQUE)
    def activate(app):
        window=Adw.ApplicationWindow(application=app, title='Windows 应用兼容助手', default_width=640,default_height=580)
        view=Adw.ToolbarView()
        window.set_content(view)
        view.add_top_bar(Adw.HeaderBar())
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        view.set_content(scroll)
        box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=16)
        for k in ('start','end','top','bottom'):
            getattr(box,'set_margin_'+k)(24)
        scroll.set_child(box)
        image=Gtk.Image.new_from_icon_name('application-x-executable-symbolic')
        image.set_pixel_size(44)
        box.append(image)
        heading=Gtk.Label(label=path.name if path else query or '打开 Windows 安装包',wrap=True,css_classes=['title-2'])
        heading.set_max_width_chars(42)
        box.append(heading)
        status=Gtk.Label(label='请先尝试原生版本。仅打开此窗口不会运行安装包。',wrap=True)
        box.append(status)
        stamp=None
        if path:
            try:
                stamp=identity(path)
            except (OSError,ValueError):
                status.set_text('文件不可用，请重新选择普通 EXE 或 MSI 文件。')
        def action(group,title,description,label,callback):
            item=Adw.ActionRow()
            item.set_use_markup(False)
            item.set_title(title)
            item.set_subtitle(description)
            b=Gtk.Button(label=label,valign=Gtk.Align.CENTER)
            b.connect('clicked',callback)
            item.add_suffix(b)
            item.set_activatable_widget(b)
            group.add(item)
            return b
        def start(*argv):
            try:
                subprocess.Popen(list(argv),cwd=Path.home())
            except OSError:
                status.set_text('暂时无法启动，请检查应用是否已安装。')
        choices=Adw.PreferencesGroup(title='推荐方案')
        box.append(choices)
        native,other=targets(path.stem if path else query)
        action(choices,'查找原生版本',native or '从应用商店搜索 Linux 应用。','去商店',
               lambda _:start('/usr/local/bin/ming-store','--search='+native))
        if other and native!=other:
            action(choices,'查找替代软件',other,'查看',lambda _:start('/usr/local/bin/ming-search','--query',other))
        wine=Adw.PreferencesGroup(title='使用 Wine',description='独立前缀不等于安全沙箱。Windows 程序仍可能访问个人文件。仅运行你信任的程序。')
        box.append(wine)
        runtime=bool(shutil.which('wine') and shutil.which('wineboot'))
        def worker(argv,done):
            box.set_sensitive(False)
            def finish(message):
                box.set_sensitive(True)
                status.set_text(message)
                return False
            def job():
                try:
                    p=subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL,universal_newlines=True,errors='replace',cwd=Path.home())
                    message=done(p)
                except (OSError,ValueError,KeyError):
                    message='未完成操作，请检查运行环境。'
                GLib.idle_add(finish,message)
            threading.Thread(target=job,daemon=True).start()
        def confirm(runtime_only):
            prompt=Adw.MessageDialog(transient_for=window,heading='安装兼容环境？' if runtime_only else '确认运行该安装包？',
                body=('将从系统仓库安装 64 位 Wine 和字体。不会运行你的文件。安装完成后请重新打开助手。'
                      if runtime_only else str(path)+'\n请确认来源可信。运行此程序不需要管理员权限。'))
            prompt.add_response('cancel','取消')
            prompt.add_response('go','安装环境' if runtime_only else '确认运行')
            prompt.set_default_response('cancel')
            prompt.set_close_response('cancel')
            def reply(_,key):
                if key!='go':
                    return
                if runtime_only:
                    worker(['/usr/bin/pkexec','/usr/local/sbin/ming-wine-on-demand'],
                           lambda p:'环境已安装。请重新打开兼容助手。' if not p.returncode else '授权或安装未完成，请检查仓库和可用空间。')
                    return
                try:
                    if os.geteuid()==0 or not stamp or identity(path)!=stamp:
                        raise ValueError()
                except (ValueError,OSError):
                    status.set_text('文件或用户已变化。请重新打开文件并确认。')
                    return
                def result(p):
                    report=json.loads(p.stdout)
                    return '操作完成，请查看开始菜单。' if p.returncode==0 and report.get('ok') else str(report.get('error') or '未找到可用的启动入口。')[:150]
                worker(['/usr/local/bin/ming-wine-installer','install',str(path)],result)
            prompt.connect('response',reply)
            prompt.present()
        if not runtime:
            action(wine,'安装兼容环境','按需下载，占用空间较大。部分 32 位程序和硬件驱动无法运行。','准备',lambda _:confirm(True))
        elif stamp:
            action(wine,'尝试运行','将以当前用户运行，不能保证 Windows 软件兼容。','继续',lambda _:confirm(False))
        def pick(_):
            file=Gtk.FileChooserNative(title='选择 Windows 安装包',transient_for=window,action=Gtk.FileChooserAction.OPEN)
            mask=Gtk.FileFilter()
            mask.set_name('Windows 安装包')
            mask.add_suffix('exe')
            mask.add_suffix('msi')
            file.add_filter(mask)
            def chosen(dialog,response):
                f=dialog.get_file() if response==Gtk.ResponseType.ACCEPT else None
                if f and f.get_path():
                    start('/usr/local/bin/ming-compat',f.get_path())
                    window.close()
                dialog.destroy()
            file.connect('response',chosen)
            file.show()
        action(wine,'选择其他文件','支持 .exe 和 .msi。','浏览',pick)
        window.present()
    app.connect('activate',activate)
    return app.run([])


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('path',nargs='?',type=Path)
    parser.add_argument('--search',default='')
    args=parser.parse_args()
    raise SystemExit(launch(args.path,args.search))
