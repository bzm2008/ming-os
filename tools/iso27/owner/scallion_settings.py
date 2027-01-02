#!/usr/bin/python3 -IB
"""Active-seat GTK enrollment UI; the process is never root."""
import io
import json
import os
from pathlib import Path
import re
import subprocess
import threading

import gi
gi.require_version("Gtk","4.0")
from gi.repository import Gtk, GLib, Gdk
import qrcode

HELPER="/usr/libexec/ming-scallion-recovery-root"


class RecoverySetup(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="systems.ming.ScallionRecoverySetup")
        self.busy=False

    def do_activate(self):
        self.window=Gtk.ApplicationWindow(application=self,title="铭 OS · 账户恢复")
        self.window.set_default_size(400,500)
        self.box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=12)
        self.box.set_margin_start(22);self.box.set_margin_end(22)
        self.box.set_margin_top(22);self.box.set_margin_bottom(22)
        self.window.set_child(self.box)
        self.status_page()
        self.window.present()

    def clear(self):
        while self.box.get_first_child():
            self.box.remove(self.box.get_first_child())

    def label(self,text):
        row=Gtk.Label(label=text,wrap=True,xalign=0,max_width_chars=36)
        self.box.append(row);return row

    def button(self,label,callback):
        b=Gtk.Button(label=label);b.connect("clicked",callback)
        self.box.append(b);return b

    def invoke(self,action,body,callback,note):
        if self.busy:return
        self.busy=True
        note.set_text("正在验证本机身份，请稍候…")
        def work():
            try:
                p=subprocess.run(["/usr/bin/pkexec",HELPER,action],
                    input=json.dumps(body,ensure_ascii=True).encode("ascii") if body is not None else b"",
                    stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=95)
                if p.returncode or len(p.stdout)>16384:raise ValueError()
                data=json.loads(p.stdout)
            except Exception:
                data=None
            finally:
                if body:body.clear()
            def finish():
                self.busy=False
                if data is None:
                    note.set_text("操作未完成。请核对本机密码、账户批准及网络，或取消后重新开始。")
                else:callback(data)
                return False
            GLib.idle_add(finish)
        threading.Thread(target=work,daemon=True).start()

    def status_page(self):
        self.clear()
        self.label("提前绑定 Scallion 账户，忘记本机密码后可在另一台设备确认恢复。")
        self.label("仅已设置 Scallion 密码的账号可使用，微信-only 账号暂不支持。本机离线恢复码保持独立。")
        note=self.label("绑定状态尚未验证。")
        self.button("查看绑定状态",lambda *_:self.invoke("status",None,self.show_status,note))

    def show_status(self,data):
        self.clear()
        bound=data.get("state")=="bound"
        self.label("已绑定恢复设备 · "+data.get("device_suffix","") if bound else "尚未绑定恢复设备")
        if bound:
            self.label("解绑本机同时使该设备密钥失效。请在另一台设备完成站点端撤销。")
            self.button("解除绑定",lambda *_:self.password_page("revoke-local"))
        else:
            self.button("绑定已有 Scallion 密码账户",lambda *_:self.password_page("begin-binding"))
        self.button("返回",lambda *_:self.status_page())

    def password_page(self,action):
        self.clear()
        self.label("输入当前电脑密码，仅在本机验证，不会上传。")
        username=Gtk.Entry(placeholder_text="需要绑定的 Scallion 用户名",max_length=100)
        if action=="begin-binding":
            self.label("请输入该账户显示的准确用户名；另一台设备确认时必须是相同账户。")
            self.box.append(username)
        pw=Gtk.PasswordEntry();pw.set_property("placeholder-text","当前本机密码");pw.set_show_peek_icon(True)
        self.box.append(pw)
        confirm=Gtk.CheckButton(label="我明确同意"+("绑定账户恢复设备" if action=="begin-binding" else "解除恢复设备绑定"))
        self.box.append(confirm)
        note=self.label("")
        def start(*_):
            if not confirm.get_active():note.set_text("请先确认本次操作。");return
            value=pw.get_text();pw.set_text("")
            body={"password":value,"confirm":True}
            if action=="begin-binding":
                body["username"]=username.get_text()
            self.invoke(action,body,self.show_qr,note)
        self.button("验证并继续",start);self.button("取消",lambda *_:self.status_page())

    def show_qr(self,data):
        url=data.get("url") or data.get("revocation_url") or ""
        if not re.fullmatch(r"https://sca-hub\.cn/ming-recovery#[a-f0-9]{64}\.(?:[a-f0-9]{64}|revoke)",url):
            self.status_page();return
        revoking="revocation_url" in data
        self.clear()
        self.label("请使用另一台可信设备扫描下方二维码，在官方 Scallion 页面输入站点密码并明确确认。")
        self.label("解绑本机已完成；请继续撤销站点绑定。" if revoking else "设备 "+data.get("device_suffix","")+"，本次挑战 90 秒有效。")
        image=io.BytesIO();qrcode.make(url).save(image,format="PNG")
        texture=Gdk.Texture.new_from_bytes(GLib.Bytes.new(image.getvalue()))
        picture=Gtk.Picture.new_for_paintable(texture);picture.set_size_request(220,220)
        self.box.append(picture)
        note=self.label("")
        if not revoking:
            self.button("已在另一台设备批准，完成绑定",
                        lambda *_:self.invoke("complete-binding",None,self.show_status,note))
            self.button("取消本次绑定",lambda *_:self.invoke("cancel",None,lambda _r:self.status_page(),note))
        else:self.button("已撤销，返回",lambda *_:self.status_page())


if __name__=="__main__":
    if os.geteuid()==0 or not Path("/etc/ming-update/scallion-recovery-pin.json").is_file():
        raise SystemExit(1)
    raise SystemExit(RecoverySetup().run(None))
