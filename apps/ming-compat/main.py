#!/usr/bin/python3 -I
"""Manual, opt-in Windows compatibility. Selecting a file never executes it."""
import importlib.util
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


def launch(path=None, query='', selected=None):
    import gi
    gi.require_version('Gtk','4.0')
    gi.require_version('Adw','1')
    from gi.repository import Adw,Gio,GLib,Gtk
    app=Adw.Application(application_id='os.ming.Compatibility',flags=Gio.ApplicationFlags.NON_UNIQUE)
    def activate(app):
        window=Adw.ApplicationWindow(application=app, title='Windows 应用兼容助手', icon_name="ming-compat", default_width=640,default_height=580)
        view=Adw.ToolbarView()
        window.set_content(view)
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
        scroll=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        view.set_content(scroll)
        box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=16)
        for k in ('start','end','top','bottom'):
            getattr(box,'set_margin_'+k)(24)
        scroll.set_child(box)
        theme=Gtk.IconTheme.get_for_display(window.get_display())
        mark='ming-compat' if path is None and theme.has_icon('ming-compat') else 'application-x-executable-symbolic'
        image=Gtk.Image.new_from_icon_name(mark)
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
        manager='/usr/local/bin/ming-wine-installer'

        def worker(argv,done,timeout=960):
            box.set_sensitive(False)
            def finish(completed):
                box.set_sensitive(True)
                try:
                    message=done(completed) if completed else '未完成操作，请检查运行环境或稍后重试。'
                except (ValueError,KeyError,TypeError):
                    message='兼容组件未返回有效结果。'
                status.set_text(message)
                return False
            def job():
                try:
                    p=subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL,universal_newlines=True,errors='replace',
                                     cwd=Path.home(),timeout=timeout,check=False,shell=False)
                except (OSError,subprocess.SubprocessError):
                    p=None
                GLib.idle_add(finish,p)
            threading.Thread(target=job,daemon=True).start()

        def confirm(title,body,label,callback):
            prompt=Adw.MessageDialog(transient_for=window,heading=title,body=body)
            prompt.add_response('cancel','取消')
            prompt.add_response('go',label)
            prompt.set_default_response('cancel')
            prompt.set_close_response('cancel')
            prompt.connect('response',lambda _,key:callback() if key=='go' else None)
            prompt.present()

        def prepare(_):
            confirm('安装兼容环境？','将从系统仓库安装 64 位 Wine 和字体。安装完成后请重新打开助手。'
                    '这一步不会运行 Windows 文件。','安装环境',
                    lambda:worker(['/usr/bin/pkexec','/usr/local/sbin/ming-wine-on-demand'],
                                  lambda p:'环境已安装。请重新打开兼容助手。' if not p.returncode
                                  else '授权或安装未完成，请检查仓库和可用空间。'))

        managed=Adw.PreferencesGroup(title='本机 Windows 应用')
        managed.set_visible(False)

        def manage(item):
            app_id=str(item.get('app_id',''))
            if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}',app_id)
                    or item.get('state') not in ('installed','installed_with_refresh_warning')):
                return
            name=str(item.get('name') or app_id)[:80]
            row=Adw.ActionRow()
            row.set_use_markup(False)
            row.set_title(name)
            row.set_subtitle('64 位' if item.get('architecture')=='win64' else '32 位')
            managed.add(row)
            managed.set_visible(True)

            def operation(command):
                def completed(p):
                    result=json.loads(p.stdout)
                    if p.returncode or not result.get('ok'):
                        return str(result.get('error') or '未完成操作。')[:200]
                    if command in ('uninstall', 'archive'):
                        managed.remove(row)
                        notice = ('已从列表移除，整个兼容环境已保留在 ~/.local/share/ming-wine/recovery/。'
                                  if command == 'archive' else
                                  '已卸载。剩余文件保留在 ~/.local/share/ming-wine/recovery/。')
                        return notice + str(result.get('cleanup_warning') or '')
                    return '进程已启动。请在应用窗口确认是否可用。'
                worker([manager,command,app_id],completed,330)
            choices = [('打开', lambda _: operation('launch'))]
            if selected is not None:
                choices.append(('移除并保留数据', lambda _: confirm('从列表移除 Windows 应用？',
                    '请先关闭 '+name+'。应用的完整兼容环境会移到恢复目录，不运行厂商卸载程序，也不会释放这部分空间。',
                    '移除并保留数据', lambda: operation('archive'))))
            else:
                choices.append(('卸载', lambda _: confirm('卸载 Windows 应用？',
                    name+' 将交给厂商卸载程序处理，可能删除兼容环境内的文件。请先备份重要资料。',
                    '卸载', lambda: operation('uninstall'))))
            for label,callback in choices:
                button=Gtk.Button(label=label,valign=Gtk.Align.CENTER)
                button.connect('clicked',callback)
                row.add_suffix(button)

        def install(review,portable=False):
            try:
                if os.geteuid()==0 or not stamp or identity(path)!=stamp:
                    raise ValueError()
            except (ValueError,OSError):
                status.set_text('文件或用户已变化。请重新打开文件并确认。')
                return
            def result(p):
                report=json.loads(p.stdout)
                if p.returncode or not report.get('ok'):
                    return str(report.get('error') or '未找到可用的启动入口。')[:200]
                manage(report['metadata'])
                return '已创建应用入口。请选择“打开”检查实际运行情况。'
            worker([manager,'portable' if portable else 'install',str(path),'--reviewed',review['identity']],result)

        def inspected(p):
            review=json.loads(p.stdout)
            if p.returncode or not review.get('ok'):
                return str(review.get('error') or '无法核对该文件。')[:200]
            label='64 位' if review['architecture']=='win64' else '32 位'
            detail='%s · %s · %s' % (review['kind'].upper(),label,GLib.format_size(review['size']))
            needs='检测到的运行要求：'+'、'.join(review['requirements'])
            extra='。此应用还可能需要厂商运行库，驱动及反作弊组件未验证。'
            if review['architecture']=='win32' and not (shutil.which('wine32') or os.access('/usr/lib/wine/wine',os.X_OK)):
                return detail+'。本机没有 32 位 Wine 组件，请优先选择 x64 或 Linux 版本。'
            if runtime:
                action(wine,'确认来源后运行',needs+extra,'继续',lambda _:confirm('运行该 Windows 文件？',
                       str(path.name)+'\n'+detail+'\nSHA256 '+review['sha256'][:16]+'…\n'
                       '未验证发布者签名。程序会以你的身份运行，能访问个人文件。','确认运行',
                       lambda:install(review)))
                if review['kind']=='exe':
                    action(wine,'单文件便携应用','仅适用于不需要安装和配套文件的 EXE。','添加到应用',
                           lambda _:confirm('添加便携应用？',path.name+'\n会复制到独立的本机目录。'
                                            '本次不会运行这个程序。仅在信任来源后打开。','添加',
                                            lambda:install(review,portable=True)))
            else:
                action(wine,'安装兼容环境',needs+extra,'准备',prepare)
            return detail+'。仅完成文件检查，未运行程序。'

        if stamp:
            status.set_text('正在本机检查文件类型、架构和内容摘要…')
            worker([manager,'inspect',str(path)],inspected,180)
        elif not path:
            if not runtime:
                action(wine,'安装兼容环境','按需下载 64 位 Wine 和字体。','准备',prepare)
            def listed(p):
                items=json.loads(p.stdout)
                for item in items.get('apps',[]):
                    if selected is None or (isinstance(item, dict) and item.get('app_id') == selected):
                        manage(item)
                if selected is not None and not managed.get_visible():
                    return '应用清单已变化或暂不能读取。请返回商店刷新。'
                return '仅打开此窗口不会运行应用或卸载程序。' if selected else '请先尝试原生版本。仅打开此窗口不会运行安装包。'
            worker([manager,'list'] + (['--verified'] if selected is not None else []),listed,15)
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
        box.append(managed)
        window.present()
    app.connect('activate',activate)
    return app.run([])


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('path',nargs='?',type=Path)
    parser.add_argument('--search',default='')
    parser.add_argument('--manage')
    args=parser.parse_args()
    if args.manage is not None and (args.path is not None or args.search
                                    or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', args.manage)):
        parser.error('Windows 应用 ID 无效。')
    raise SystemExit(launch(args.path,args.search,args.manage))
