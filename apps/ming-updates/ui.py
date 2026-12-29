"""Shared inbox for the Dock, independent applications and the system updater."""
import importlib.util
import subprocess
import threading
import time

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Gio, GLib, Adw, Gdk, Pango
import updates as u
from beta import Panel as DeviceUpdates, paired


CSS = """
window.inbox {background:#f5f8f7; color:#183d35;}
.inbox headerbar {background:#fff; border:none;}
.inbox .hero {background-image:linear-gradient(118deg,#d3f2e6,#ecf7f0); border-radius:18px; padding:18px 20px;}
.inbox .lead {font-size:1.52em; font-weight:700; color:#0b5245;}
.inbox .copy {color:#426359;}
.inbox .time {font-size:.92em; color:#516f65;}
.inbox .actions button {border-radius:10px; padding:7px 14px; font-weight:600;}
.inbox button.primary {background:#087055; color:white;}
.inbox button.primary:hover {background:#075c48;}
.inbox button.primary:disabled {opacity:.55;}
.inbox .group {font-weight:700; font-size:1.12em;}
.inbox .symbol {background:#fff; color:#0a7259; border-radius:16px; padding:13px;}
.inbox .card {background:#fff; border:1px solid #dfe9e5; border-radius:15px; padding:4px;}
.inbox .card row {background:transparent; border-radius:10px; color:#183c34;}
.inbox .card row:hover {background:#edf6f2;}
.inbox .card row .subtitle {opacity:.8;}
.inbox .card row image {color:#227761;}
.inbox switch:checked {background:#087258;}
.inbox .notice {color:#794316; background:#ffefd1; border-radius:12px; padding:10px;}
.inbox .progress {background:#e1f3ea; color:#164d40; padding:9px 18px;}
window.inbox.dark, .inbox.dark headerbar {background:#172421; color:#eff8f4;}
.inbox.dark .hero, .inbox.dark .progress {background:#20463d; color:#e3f8ee;}
.inbox.dark .lead, .inbox.dark .card row image {color:#a7f2d6;}
.inbox.dark .copy, .inbox.dark .time {color:#c4ddd4;}
.inbox.dark .card {background:#24342f; border-color:#314a41;}
.inbox.dark .card row {color:#eff8f4;}
.inbox.dark .card row:hover {background:#334b42;}
"""
ICONS = {
    'ming-music': 'audio-x-generic-symbolic', 'ming-recorder': 'media-record-symbolic', 'ming-papyrus-workbench': 'x-office-document-symbolic',
    'ming-calculator': 'accessories-calculator-symbolic', 'ming-search': 'system-search-symbolic',
    'firefox-esr': 'web-browser-symbolic', 'mpv': 'video-x-generic-symbolic', 'eog': 'image-x-generic-symbolic',
}


def label(text, style=None, **kw):
    node = Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, **kw)
    if style:
        node.add_css_class(style)
    return node


def button(title, action, primary=False):
    b = Gtk.Button(label=title, valign=Gtk.Align.CENTER)
    if primary:
        b.add_css_class('primary')
    b.connect('clicked', lambda *_: action())
    return b


def column(spacing=12):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)


def row(heading, detail, suffix=None, icon=None):
    r = Adw.ActionRow()
    r.set_use_markup(False)
    r.set_title(heading)
    r.set_subtitle(detail)
    if icon:
        r.add_prefix(Gtk.Image.new_from_icon_name(icon))
    if suffix:
        r.add_suffix(suffix)
        r.set_activatable_widget(suffix)
    return r


def timestamp(value):
    return time.strftime('%Y-%m-%d  %H:%M', time.localtime(value))


def package_size(apps):
    if not apps or any(not app['size'] for app in apps):
        return '下载量未知'
    return GLib.format_size(sum(app['size'] for app in apps))


class Center(Adw.ApplicationWindow):
    def __init__(self, app, directory=None):
        super().__init__(application=app, title='更新中心', icon_name="ming-updates", default_width=800, default_height=682)
        self.directory = directory or u.CACHEDIR
        self.busy = False
        self.message_timer = 0
        self.snapshot = None
        self.add_css_class('inbox')
        self.css = Gtk.CssProvider()
        self.css.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self.css, 605)
        self.style = Adw.StyleManager.get_default()
        self.theme_id = self.style.connect('notify::dark', self.theme_changed)
        self.theme_changed()
        top = Adw.ToolbarView()
        self.set_content(top)
        header = Adw.HeaderBar()
        try:
            spec = importlib.util.spec_from_file_location(
                "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
            csd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(csd)
            csd.attach(self, header)
        except (ImportError, OSError, AttributeError):
            pass
        header.pack_start(button('更新记录', self.show_history))
        self.ai = button('AI 解释', self.explain)
        header.pack_end(self.ai)
        top.add_top_bar(header)
        self.alert = label('', 'progress', visible=False)
        top.add_top_bar(self.alert)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        top.set_content(scroll)
        self.body = column(10)
        self.body.add_css_class('actions')
        for side in ('start', 'end', 'top', 'bottom'):
            getattr(self.body, 'set_margin_'+side)(20)
        clamp = Adw.Clamp(maximum_size=900, tightening_threshold=740)
        clamp.set_child(self.body)
        scroll.set_child(clamp)
        self.beta = DeviceUpdates(self,button,row)
        self.render()
        # APT and OTA stay in the scheduler. Observe atomic file replacements
        # and coalesce their create/move/change events into one GTK update.
        self.pending = 0
        self.monitor = None
        try:
            path = Gio.File.new_for_path(str(self.directory/'summary-v1.json'))
            self.monitor = path.monitor_file(Gio.FileMonitorFlags.NONE, None)
            self.monitor.connect('changed', self.on_change)
        except GLib.Error:
            pass
        self.timer = GLib.timeout_add_seconds(60, self.tick)
        self.connect('unrealize', self.cleanup)
        self.connect('close-request', self.close_request)

    def theme_changed(self, *_):
        if self.style.get_dark():
            self.add_css_class('dark')
        else:
            self.remove_css_class('dark')

    def cleanup(self, *_):
        self.beta.close()
        if self.monitor:
            self.monitor.cancel()
        if self.pending:
            GLib.source_remove(self.pending)
        if self.message_timer:
            GLib.source_remove(self.message_timer)
        GLib.source_remove(self.timer)
        self.style.disconnect(self.theme_id)
        Gtk.StyleContext.remove_provider_for_display(Gdk.Display.get_default(), self.css)

    def on_change(self, *_):
        if not self.pending:
            self.pending = GLib.timeout_add(100, self.refresh)

    def refresh(self):
        self.pending = 0
        if not self.busy:
            self.render()
        return GLib.SOURCE_REMOVE

    def tick(self):
        if not self.busy and self.get_mapped():
            self.render()
        return GLib.SOURCE_CONTINUE

    def close_request(self, *_):
        if self.busy or self.beta.staging:
            self.message('请等待当前操作完成。')
            return True
        if self.beta.pending or self.beta.download or self.beta.pair:
            self.beta.cancel()
        return False

    def message(self, text):
        if self.message_timer:
            GLib.source_remove(self.message_timer)
            self.message_timer = 0
        self.alert.set_text(text)
        self.alert.set_visible(bool(text))
        if text and not self.busy:
            def dismiss():
                self.message_timer = 0
                self.alert.set_visible(False)
                return GLib.SOURCE_REMOVE
            self.message_timer = GLib.timeout_add_seconds(10, dismiss)

    def open(self, name, *args):
        try:
            subprocess.Popen(['/usr/local/bin/'+name, *args], start_new_session=True)
        except OSError:
            self.message('无法打开此组件，请在应用商店检查安装状态。')

    def perform(self, fn, progress):
        if self.busy:
            return
        self.busy = True
        self.body.set_sensitive(False)
        self.ai.set_sensitive(False)
        self.message(progress)

        def done(message):
            self.busy = False
            self.body.set_sensitive(True)
            self.ai.set_sensitive(True)
            self.message(message)
            self.render()
            if paired() and not self.beta.staging and not self.beta.pending and not self.beta.download and not self.beta.pair:
                self.beta.run('check')
            return GLib.SOURCE_REMOVE

        def work():
            try:
                message = fn()
            except Exception:
                message = '操作未完成，请检查网络和更新服务。'
            GLib.idle_add(done, message)

        threading.Thread(target=work, daemon=True).start()

    def run(self, kind, apps):
        if kind in ('upgrade', 'download') and u.space_warning(u.disk_free(), apps):
            return '可用空间不足，请释放空间后再试。'
        args = ['--'+kind] + [a['name']+'='+a['candidate'] for a in apps]
        try:
            result = subprocess.run(['/usr/bin/pkexec', u.HELPER, *args], stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, universal_newlines=True, errors='replace')
            status = {0: 'ok', 126: 'cancel', 127: 'cancel'}.get(result.returncode, 'failed')
            message = result.stdout.strip()[:300] or u.EVENTS[kind][status]
        except OSError:
            status = 'failed'
            message = '无法启动授权服务。'
        if not u.remember(self.directory, kind, status, apps):
            message += ' 未能保存操作记录。'
        if status != 'cancel':
            try:
                if u.check(self.directory, local_only=True):
                    message += ' 请稍后重新检查版本。'
            except OSError:
                message += ' 未能刷新本地版本。'
        return message

    def check_now(self):
        if self.beta.staging or self.beta.download or self.beta.pending or self.beta.pair:
            self.message("请等待本次内测操作结束。")
            return
        def check():
            result = u.check(self.directory, manual=True)
            return '已有检查正在进行，完成后会自动刷新。' if result == 2 else ''
        self.perform(check, '正在检查系统版本和本地应用索引…')

    def ask(self, heading, body, choices, action):
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response('cancel', '取消')
        for key, title in choices:
            dialog.add_response(key, title)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.set_response_appearance(choices[-1][0], Adw.ResponseAppearance.SUGGESTED)
        dialog.connect('response', lambda _, key: action(key) if key in dict(choices) else None)
        dialog.present(self)

    def confirm(self, apps):
        if u.space_warning(u.disk_free(), apps):
            self.message('空间不足，请先释放空间。下载后需预留至少 512 MiB。')
            return
        text = '\n'.join(a['label']+'   '+a['installed']+' → '+a['candidate'] for a in apps)
        size = package_size(apps)
        estimate = '下载量约 '+size if all(a['size'] for a in apps) else size
        text += '\n\n%s。请保存工作并退出相关应用。不会安装系统镜像或重启电脑。' % estimate
        self.ask('更新选中的应用？', text, [('download', '仅下载'), ('upgrade', '授权并更新')],
                 lambda kind: self.perform(lambda: self.run(kind, apps),
                                           '正在等待授权并下载…' if kind == 'download' else '正在等待授权并更新应用…'))

    def refresh_index(self):
        self.ask('刷新应用索引？', '授权后将联网读取已配置的软件源，可能产生流量费用。不会安装应用。',
                 [('refresh', '授权并刷新')],
                 lambda kind: self.perform(lambda: self.run(kind, []), '正在等待授权并刷新应用索引…'))

    def explain(self):
        query = u.explanation(self.data, self.state, self.low)
        self.ask('在智能搜索中解释更新？', query+'\n\n只预填以上文字，不含应用名、版本号或日志。联网回答需在搜索中另行选择。',
                 [('search', '打开搜索')], lambda _: self.open('ming-search', '--query', query))

    def show_history(self):
        entries = u.history(self.directory)
        dialog = Adw.AlertDialog(heading='更新记录',
                                   body='本机最近的检查与操作，各保留 12 条。' if entries else '这台电脑还没有更新记录。')
        if entries:
            scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_width=360,
                                        min_content_height=280)
            box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=['boxed-list'])
            for item in entries:
                kind, apps = item['kind'], item['apps']
                title = u.EVENTS[kind][item['status']]
                detail = [timestamp(item['at'])]
                if kind == 'check':
                    if item['status'] == 'ready':
                        count = len(apps)+bool(item['system'])
                        title = '检查完成，发现 %d 项更新' % count if count else '检查完成，等待重启'
                else:
                    detail.extend(a['label']+' '+a['candidate'] for a in apps)
                if item['system']:
                    detail.append('Ming OS '+item['system'])
                box.append(row(title, '\n'.join(detail)))
            scroll.set_child(box)
            dialog.set_extra_child(scroll)
        dialog.add_response('close', '关闭')
        dialog.set_close_response('close')
        dialog.present(self)

    def later(self):
        try:
            if u.defer(self.directory):
                self.message('已推迟四小时。')
                self.render()
            else:
                self.message('更新列表已变化，请重新检查。')
        except OSError:
            self.message('无法推迟提醒，请稍后再试。')

    def section(self, title, action=None):
        head = Gtk.Box(spacing=8, margin_top=6)
        head.append(label(title, 'group', hexpand=True))
        if action:
            head.append(action)
        self.body.append(head)
        box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=['card'])
        self.body.append(box)
        return box

    def render(self):
        now = int(time.time())
        data = u.read_summary(self.directory, now)
        prefs = u.preferences()
        state = u.condition(data, now, prefs['check_interval_hours'])
        free = u.disk_free()
        low = u.space_warning(free, data.get('apps', []))
        restart = u.restart_pending(self.directory, data.get('restart_required', False))
        if not restart and data.get('restart_required') and state == 'ready':
            state = 'stale'
        snoozed = data.get('snoozed_until', 0) > now
        rollback = u.ROLLBACK.exists()
        snapshot = (data, prefs, state, free//(1024**2) if low else None, restart, snoozed, rollback)
        if snapshot == self.snapshot:
            return
        self.snapshot = snapshot
        self.data, self.state, self.low = dict(data, restart_required=restart), state, low
        while self.body.get_first_child():
            self.body.remove(self.body.get_first_child())

        apps = data.get('apps', [])
        version = data.get('system_version')
        checked = data.get('checked_at')
        count = data.get('count', 0)
        hero = Gtk.Box(spacing=16, css_classes=['hero'])
        theme = Gtk.IconTheme.get_for_display(self.get_display())
        mark = 'ming-updates' if theme.has_icon('ming-updates') else 'software-update-available-symbolic'
        icon = Gtk.Image.new_from_icon_name('system-reboot-symbolic' if restart else mark)
        icon.set_pixel_size(32)
        icon.add_css_class('symbol')
        icon.set_valign(Gtk.Align.CENTER)
        hero.append(icon)
        copy = column(4)
        copy.set_hexpand(True)
        if rollback:
            title = '重启后返回上一版系统'
        elif restart:
            title = '重启后更新生效'
        elif state == 'ready':
            title = ('系统和 %d 个应用可更新' % len(apps) if version and apps else
                     '有系统更新' if version else '%d 个应用可更新' % len(apps))
        elif state == 'current':
            title = '上次检查未发现更新'
        elif state == 'unknown':
            title = '检查系统与应用更新'
        else:
            title = '上次记录有 %d 项更新' % count if count else '需要重新检查'
        copy.append(label(title, 'lead'))
        if rollback:
            copy.append(label('本次升级未通过启动检查。请先保存工作，再从电源菜单重启。', 'copy'))
        elif restart:
            copy.append(label('请保存工作，再从电源菜单重启电脑。', 'copy'))
        if state not in ('current', 'ready', 'unknown'):
            copy.append(label(u.reason(data, state), 'copy'))
        elif apps and not restart:
            copy.append(label('应用可单独更新，无需重启电脑。', 'copy'))
        elif version and not restart:
            copy.append(label('安装前请查看版本说明和重启要求。', 'copy'))
        copy.append(label('上次完整检查  '+timestamp(checked) if checked else '尚无完整检查记录', 'time'))
        hero.append(copy)
        actions = column(2)
        actions.set_valign(Gtk.Align.CENTER)
        actions.append(button('检查更新' if state in ('unknown', 'current', 'ready') else '重新检查',
                              self.check_now, True))
        if (count or restart) and prefs['notify'] and prefs['auto_check']:
            if snoozed:
                actions.append(label('提醒已推迟', 'time', halign=Gtk.Align.CENTER))
            else:
                later = button('稍后提醒', self.later)
                later.add_css_class('flat')
                later.set_tooltip_text('四小时后提醒')
                actions.append(later)
        hero.append(actions)
        self.body.append(hero)
        if low:
            self.body.append(label('剩余空间 %s。下载后需预留 512 MiB，请清理磁盘或减少所选应用。' %
                                   GLib.format_size(free), 'notice'))
        system = self.section('系统')
        system.append(row('Ming OS '+version if version else 'Ming OS',
                          '查看版本说明、离线更新和重启选项',
                          button('系统详情', lambda: self.open('ming-settings', '--page', 'update')),
                          'computer-symbolic'))
        self.beta.append(system)
        group = self.section('应用' + ('   ·   '+package_size(apps) if apps else ''),
                             button('全部更新', lambda: self.confirm(apps), True) if len(apps) > 1 else None)
        for a in apps:
            detail = '%s  →  %s    ·    %s' % (a['installed'], a['candidate'], package_size([a]))
            group.append(row(a['label'], detail, button('更新', lambda item=a: self.confirm([item])),
                             ICONS.get(a['name'], 'application-x-executable-symbolic')))
        if not apps:
            note = ('本地索引中未发现可更新的应用' if state in ('current', 'ready', 'local')
                    else '暂无可确认的应用更新结果')
            group.append(row(note, '可手动刷新索引，再检查可用版本。', icon='view-list-symbolic'))
        sources = self.section('软件源')
        sources.append(row('应用索引', '应用版本来自本地索引。铭荼通过自己的更新通道升级。',
                           button('刷新索引', self.refresh_index), 'folder-download-symbolic'))
        sources.append(row('下载与修复', '检测软件源连接，选择可用的镜像站。',
                           button('检查与修复', lambda: self.open('ming-mirrors')), 'network-server-symbolic'))
        sources.append(row('应用来源', '在商店的“软件源”中查看 Ming 应用源、星火和其他来源。',
                           button('打开商店', lambda: self.open('ming-store')), 'software-install-symbolic'))
        choices = self.section('偏好与提醒')
        for key, title, note in [
                ('auto_check', '自动检查', '联网时定期检查，不会自动安装或重启。'),
                ('metered_ok', '允许计费网络', '使用手机热点时也允许后台检查。'),
                ('notify', '桌面通知', '同一批更新只提示一次。')]:
            toggle = Gtk.Switch(active=prefs[key], valign=Gtk.Align.CENTER)

            def save(sw, _, k=key):
                values = u.preferences()
                values[k] = sw.get_active()
                try:
                    u.write(u.PREFS, values)
                except OSError:
                    self.message('无法保存偏好。')
                    self.snapshot = None
                self.on_change()

            toggle.connect('notify::active', save)
            choices.append(row(title, note, toggle))


def launch():
    app = Adw.Application(application_id='os.ming.UpdateCenter')

    def activate(app):
        window = app.get_active_window()
        if not window:
            window = Center(app)
        elif isinstance(window, Center) and not window.busy:
            window.render()
        window.present()

    app.connect('activate', activate)
    return app.run([])
