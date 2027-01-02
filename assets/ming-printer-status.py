#!/usr/bin/python3 -I
"""Unprivileged USB printer diagnostics; no writes, queues, jobs, or downloads."""
import argparse
import json
import re
import subprocess
import sys
import threading
import unicodedata
from pathlib import Path

USB_SYSFS = Path('/sys/bus/usb/devices')
CUPS_SOCKET = '/run/cups/cups.sock'
_INTERFACE = re.compile(r'(?P<device>[0-9]+-[0-9]+(?:\.[0-9]+)*):[0-9]+\.[0-9]+')
_HEX = re.compile(r'[0-9a-f]{4}')


def _read(path, size=256):
    try:
        with path.open('rb') as stream:
            raw=stream.read(size+1)
    except OSError:
        return ''
    if len(raw)>size:return ''
    return raw.decode('utf-8','replace').strip()


def _text(s):
    # Device strings are untrusted. No serial number, markup or control chars.
    return ' '.join(''.join(c if unicodedata.category(c)[0]!='C' else ' ' for c in s).split())[:96]


def scan_usb(root=USB_SYSFS):
    """Keep the simple device list for existing callers."""
    return _usb_snapshot(root)[0]


def _usb_snapshot(root=USB_SYSFS):
    """Identify printer interfaces and retain directory-read failures for the UI."""
    found={}
    try: entries=sorted(root.iterdir(),key=lambda path:path.name)
    except OSError: return [], False
    for interface in entries:
        match=_INTERFACE.fullmatch(interface.name)
        if not match or _read(interface/'bInterfaceClass').lower()!='07' or _read(interface/'bInterfaceSubClass').lower()!='01':
            continue
        name=match['device'];device=root/name
        vid=_read(device/'idVendor').lower();pid=_read(device/'idProduct').lower()
        protocol=_read(interface/'bInterfaceProtocol').lower()
        if not _HEX.fullmatch(vid) or not _HEX.fullmatch(pid) or not re.fullmatch('[0-9a-f]{2}',protocol):
            continue # disconnected, unreadable or inconsistent during hotplug
        model=_text(_read(device/'product'));maker=_text(_read(device/'manufacturer'))
        item=found.setdefault(name,{'id':vid+':'+pid,'manufacturer':maker,'product':model,'protocols':[]})
        if item['id']==vid+':'+pid and protocol not in item['protocols']:
            item['protocols'].append(protocol)
    for item in found.values():
        item['protocols'].sort();item['ipp_usb']='04' in item['protocols']
    return list(found.values()), True


def match_models(devices, ppds):
    """Use Debian's actual model matcher; do not turn close/generic into exact."""
    from cupshelpers.ppds import PPDs
    helper=PPDs(ppds)
    for item in devices:
        mfg,mdl=item['manufacturer'],item['product']
        if not mfg or not mdl:
            item['driver_match']='unknown';continue
        if mdl.casefold().startswith(mfg.casefold()+' '):mdl=mdl[len(mfg):].strip()
        results=helper.getPPDNamesFromDeviceID(mfg,mdl)
        item['driver_match']=('exact_candidate' if any(value in (helper.FIT_EXACT,helper.FIT_EXACT_CMD) for value in results.values())
                              else 'unmatched')


def collect(root=USB_SYSFS):
    usb, readable=_usb_snapshot(root)
    for item in usb:item['driver_match']='unknown'
    # The only CUPS endpoint is the packaged local Unix socket. Never follow
    # arbitrary client.conf destinations or do a LAN scan from this view.
    try:
        import cups
    except ImportError:
        return {'usb':usb,'cups':{'state':'unavailable'},'usb_readable':readable}
    try:
        cups.setPasswordCB2(lambda *args: None)
        conn=cups.Connection(host=CUPS_SOCKET)
        queues=conn.getPrinters()
        status={'state':'ready','queues':len(queues)}
    except (OSError, RuntimeError, cups.IPPError, cups.HTTPError):
        return {'usb':usb,'cups':{'state':'unavailable'},'usb_readable':readable}
    if usb:
        try:
            # Query only installed PPDs. No PackageKit or vendor installer.
            ppds=conn.getPPDs2()
            if isinstance(ppds,dict) and ppds:match_models(usb,ppds)
        except (ImportError,OSError,RuntimeError,ValueError,TypeError,AttributeError,cups.IPPError,cups.HTTPError):pass
    return {'usb':usb,'cups':status,'usb_readable':readable}


def describe(result):
    cups=result.get('cups',{})
    lines=['本机打印服务：'+(f"可读取，已配置 {cups.get('queues',0)} 个队列（含网络打印机）" if cups.get('state')=='ready' else '暂时无法读取，请打开打印机管理器检查服务。')]
    devices=result.get('usb',[])
    if not devices:
        lines += ['', '未发现 USB 打印类设备。' if result.get('usb_readable',True) else '暂时无法读取 USB 状态。',
                  '请确认打印机已开机、数据线可传数据，换 USB 端口后刷新。非标准打印接口可能只出现在系统 USB 设备列表（lsusb），不能据此认定设备未连接。无线网卡等非打印设备不显示在这里。']
    for item in devices:
        maker=item['manufacturer'];product=item['product']
        name=(product if maker and product.casefold().startswith(maker.casefold()+' ') else ' '.join(filter(None,(maker,product)))) or '未知型号'
        lines += ['',name+'  ·  '+item['id'],'已由 USB 总线枚举（不等于能够打印）。']
        if item['ipp_usb']:lines.append('检测到 IPP-over-USB 接口；可尝试免驱打印，是否建立队列以管理器为准。')
        else:lines.append('传统 USB 打印接口；需要与实际型号匹配的驱动。')
        state=item.get('driver_match')
        if state=='exact_candidate':lines.append('本地存在精确型号驱动候选；仍需在管理器确认并实际打印。')
        elif state=='unmatched':lines.append('未确认精确驱动。请不要盲选通用驱动；记录厂商和完整型号。')
        else:lines.append('暂未核实精确驱动匹配；请在打印机管理器中查看。')
        if maker.casefold()=='canon':lines.append('佳能：部分型号可用 IPP 或 Gutenprint，UFR II/CAPT 等型号需核对佳能官方 Linux 驱动。')
    lines+=['','USB 识别、本地驱动匹配与打印队列是不同环节。未匹配的型号请使用厂商官方支持页面提供的 Debian 兼容驱动；这里不会自动下载或安装第三方软件。']
    return '\n'.join(lines)


def gui():
    import gi
    gi.require_version('Gtk','4.0');gi.require_version('Adw','1')
    from gi.repository import Gtk,Adw,GLib
    app=Adw.Application(application_id='org.mingos.PrinterStatus')
    class Window(Adw.ApplicationWindow):
        def __init__(self):
            super().__init__(application=app,title='USB 打印机检测',default_width=630,default_height=500)
            self.busy=False;self.closed=False;self.previous=None;self.ticks=0
            outer=Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            outer.append(Adw.HeaderBar())
            box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=14,
                        margin_top=20,margin_bottom=20,margin_start=24,margin_end=24)
            title=Gtk.Label(label='USB 打印机与驱动',xalign=0);title.add_css_class('title-2');box.append(title)
            hint=Gtk.Label(label='本机只读检测，连接或拔出设备时自动刷新。',xalign=0,wrap=True);hint.add_css_class('dim-label');box.append(hint)
            sc=Gtk.ScrolledWindow(vexpand=True,hexpand=True)
            self.label=Gtk.Label(label='正在读取打印机状态…',xalign=0,yalign=0,wrap=True,selectable=True)
            sc.set_child(self.label);box.append(sc)
            buttons=Gtk.Box(spacing=8)
            self.refresh_button=Gtk.Button(label='刷新检测');self.refresh_button.connect('clicked',lambda _b:self.refresh(True));buttons.append(self.refresh_button)
            manage=Gtk.Button(label='打开打印机管理器');manage.add_css_class('suggested-action');manage.connect('clicked',self.manage);buttons.append(manage)
            box.append(buttons);outer.append(box);self.set_content(outer)
            self.connect('close-request',self.close_requested)
            self.timer=GLib.timeout_add_seconds(2,self.tick);self.refresh(True)
        def tick(self):
            if self.closed:return GLib.SOURCE_REMOVE
            self.ticks+=1
            current=_usb_snapshot()
            if current!=self.previous or self.ticks%8==0:self.refresh()
            return GLib.SOURCE_CONTINUE
        def close_requested(self,*_):
            self.closed=True;GLib.source_remove(self.timer);return False
        def manage(self,*_):
            try:subprocess.Popen(['/usr/bin/system-config-printer'])
            except OSError:self.label.set_text('未找到打印机管理器，请检查系统打印组件。')
        def refresh(self,force=False):
            if self.busy or self.closed:return
            self.busy=True;self.refresh_button.set_sensitive(False)
            self.previous=_usb_snapshot()
            def worker():
                try:
                    result=subprocess.run([sys.executable,str(Path(__file__).resolve()),'--json'],
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        universal_newlines=True, timeout=15, check=True)
                    value=json.loads(result.stdout);message=describe(value)
                except (OSError,ValueError,subprocess.SubprocessError):
                    message='检测暂时超时或不可用。请再次刷新或打开打印机管理器。'
                GLib.idle_add(self.complete,message)
            threading.Thread(target=worker,daemon=True).start()
        def complete(self,message):
            if not self.closed:self.label.set_text(message);self.refresh_button.set_sensitive(True)
            self.busy=False;return GLib.SOURCE_REMOVE
    def activate(_app):
        window=app.get_active_window() or Window();window.present()
    app.connect('activate',activate)
    return app.run([sys.argv[0]])


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--json',action='store_true');args=parser.parse_args()
    if args.json:print(json.dumps(collect(),ensure_ascii=False,sort_keys=True));return 0
    return gui()

if __name__=='__main__':raise SystemExit(main())
