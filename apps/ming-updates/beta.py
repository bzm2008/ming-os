"""Device-only private channel. Public discovery and app updates stay independent."""
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import threading
import time

PAIR = re.compile(r"https://sca-hub[.]cn/device/authorize[?]client=ming-os-beta&device=[a-f0-9]{32}")
HASH = re.compile("[0-9a-f]{64}")
SITE = "https://sca-hub.cn/ming-os"
CLIENT = Path("/usr/local/lib/ming-os/ming_sca_settings.py")
MARKER = Path.home()/".cache/ming-os-beta/paired"
HELPER = "/usr/local/sbin/ming-beta-stage"
ERRORS = {
    "auth":"请先在设置中登录 Scallion 账户。",
    "expired":"授权已过期，请重新配对。",
    "conflict":"版本或账户已改变，请重新检查。",
    "ineligible":"当前无内测权限。请在官网核对报名、GitHub 绑定和协议状态。",
    "identity":"官网与系统的 Scallion 账户不同，请使用同一账户重新配对。",
    "keyring":"请解锁系统密钥环后重试。",
    "unavailable":"内测服务暂未开放或该版本已撤回。",
    "offline_device":"本机尚未授权接收内测。",
    "device":"设备授权已失效，请重新配对。",
    "unverified":"内测清单未通过验证。已拒绝此版本。",
    "version":"此版本不适用于本机或版本过旧。",
    "range":"续传校验失败，请重新下载。",
    "limited":"操作太频繁，请稍后重试。",
    "busy":"另一个内测请求正在进行，请稍后再试。",
    "integrity":"下载文件不完整或已改变，请重新下载。",
    "space":"剩余空间不足。请先释放空间。",
    "storage":"无法安全访问内测缓存，请检查用户目录。",
    "unsupported":"此内测仅适用于受支持的 amd64 系统。",
    "offline":"暂时无法核验内测资格。请联网后再试。",
    "denied":"已取消或未通过本机授权。",
    "stage":"未能确认更新已准备完成。请在系统详情中查看状态，暂勿重复安装。",
    "paused":"已暂停。下次将重新核对资格并续传。",
}


class Problem(Exception):
    def __init__(self,reason):
        self.reason=reason
        super().__init__(ERRORS.get(reason,"无法完成内测请求，请稍后再试。"))


def paired():
    # Presence is only an optimization. The broker authenticates each request.
    return not MARKER.is_symlink() and MARKER.is_file()


def validate(item):
    if (not isinstance(item,dict) or item.get("status")!="available" or
            not isinstance(item.get("version"),str) or not re.fullmatch(r"[0-9]+(?:[.][0-9]+){1,3}-(?:beta|rc)[.][0-9]+",item["version"]) or
            not isinstance(item.get("checksum"),str) or not HASH.fullmatch(item["checksum"]) or
            type(item.get("ready")) is not bool or type(item.get("downloaded")) is not int or
            type(item.get("size")) is not int or not 0<=item["downloaded"]<=item["size"]<=12*1024**3 or
            item["size"]<32*1024**2 or (item["ready"] and item["downloaded"]!=item["size"])):
        raise Problem("unverified")
    return item


def request(action, checksum=None):
    if action not in ("start","poll","state","check","fetch","confirm","cancel","unlink"):
        raise Problem("unsupported")
    if checksum is not None and (not isinstance(checksum,str) or not HASH.fullmatch(checksum)):
        raise Problem("unverified")
    if not CLIENT.is_file():
        raise Problem("unsupported")
    spec=importlib.util.spec_from_file_location("os_ming_account",CLIENT)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        item=module._request("POST","/beta/"+action,{} if checksum is None else {"checksum":checksum},
                             timeout=128 if checksum else 26)
    except module.AccountError as exc:
        raise Problem(exc.code) from None
    if item.get("status")=="blocked":
        raise Problem(item.get("reason"))
    if item.get("status")=="available":
        validate(item)
    return item


def scheduled(notify):
    """Never expose an old beta offer, change the stable cache, or start a download."""
    if not paired():
        return
    try:
        item=request("check")
        if notify and item.get("status")=="available":
            subprocess.run(["/usr/bin/notify-send","--transient","--expire-time=15000",
                "-a","Ming 更新中心","-i","system-software-update",
                "有新的内测版本","请在更新中心查看并决定是否下载。"],timeout=5,check=False,
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    except (Problem,OSError,subprocess.SubprocessError):
        pass


def stage(offer, api=request, spawn=subprocess.Popen):
    """Explicit dialog only. Recheck eligibility both before and after polkit."""
    digest=validate(offer)["checksum"]
    if not offer["ready"]:
        raise Problem("integrity")
    def fresh():
        result=api("confirm",digest)
        if result.get("status")!="confirmed" or result.get("checksum")!=digest:
            raise Problem("conflict")
    fresh()
    with spawn(["/usr/bin/pkexec","--disable-internal-agent",HELPER,digest],
               stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as proc:
        try:
            if proc.stdout.readline(32)!=b"RECHECK\n":
                raise Problem("denied" if proc.wait() in (126,127) else "stage")
            fresh()
            proc.stdin.write((digest+"\n").encode("ascii"))
            proc.stdin.flush()
            proc.stdin.close()
            if proc.stdout.readline(32)!=b"STAGED\n" or proc.wait()!=0:
                raise Problem("stage")
        finally:
            if not proc.stdin.closed:
                proc.stdin.close()
    return {"status":"staged"}


class Panel:
    def __init__(self,owner,button,row):
        from gi.repository import GLib
        self.owner=owner
        self.button,self.row=button,row
        self.glib=GLib
        self.closed=False
        self.pending=False
        self.status="linked" if paired() else "offline_device"
        self.info=None
        self.generation=0
        self.handle=0
        self.until=0
        self.message=""
        self.built_at=0
        self.pair=None
        self.staging=False
        self.download=False
        self.watcher=GLib.timeout_add_seconds(2,self.watch)
        if paired():
            self.later(.35,"initial")

    def watch(self):
        if self.closed:
            return False
        if self.status in ("available","current","linked") and not paired() and not self.staging:
            self.reset()
        elif self.info and time.monotonic()-self.built_at>=60 and not self.pending:
            self.reset()
        if self.status=="offline_device" and paired():
            self.reset()
        if self.pair and self.until<time.monotonic():
            self.cancel()
        return True

    def close(self):
        self.closed=True
        self.generation+=1
        self.stop_timeout()
        if self.watcher:
            self.glib.source_remove(self.watcher)
            self.watcher=0
        if self.pair or self.download:
            threading.Thread(target=self.cancel_request,daemon=True).start()

    def stop_timeout(self):
        if self.handle:
            self.glib.source_remove(self.handle)
            self.handle=0

    def reset(self,message=""):
        self.generation+=1
        self.message=message
        self.stop_timeout()
        self.status="linked" if paired() else "offline_device"
        self.pending=self.download=self.staging=False
        self.pair=self.info=None
        self.refresh()

    def refresh(self):
        if self.closed:
            return
        self.owner.snapshot=None
        self.owner.render()

    @staticmethod
    def cancel_request():
        try:
            request("cancel")
        except (Problem,OSError):
            pass

    def cancel(self):
        if self.staging:
            return
        msg=ERRORS["paused"] if self.download else "已取消配对。"
        self.reset(msg)
        threading.Thread(target=self.cancel_request,daemon=True).start()

    def run(self,action,fn=None):
        if self.closed or self.pending:
            return
        if action=="stage":
            self.staging=True
        if action=="initial":
            def automatic():
                import updates
                prefs=updates.preferences()
                if not prefs["auto_check"]:
                    return {"status":"local"}
                connection=updates.network()
                if connection=="offline" or (connection=="metered" and not prefs["metered_ok"]):
                    return {"status":"local"}
                return request("check")
            fn=automatic
        self.pending=True
        self.message=""
        self.generation+=1
        current=self.generation
        info=self.info
        def done(result,problem):
            if self.closed or current!=self.generation:
                return False
            self.pending=self.staging=False
            if problem:
                self.reset(problem)
            else:
                self.receive(action,result)
            return False
        def worker():
            try:
                result=fn() if fn else request(action,(info or {}).get("checksum") if action=="fetch" else None)
                self.glib.idle_add(done,result,None)
            except Problem as exc:
                self.glib.idle_add(done,None,str(exc))
            except Exception:
                self.glib.idle_add(done,None,ERRORS["offline"])
        self.refresh()
        threading.Thread(target=worker,daemon=True).start()

    def later(self,seconds,action):
        self.stop_timeout()
        current=self.generation
        def again():
            self.handle=0
            if not self.closed and self.generation==current:
                self.run(action)
            return False
        self.handle=self.glib.timeout_add(int(seconds*1000),again)

    def receive(self,action,result):
        state=result.get("status")
        if action=="start":
            if (state!="pending" or not isinstance(result.get("verificationUrl"),str)
                    or not PAIR.fullmatch(result["verificationUrl"]) or not isinstance(result.get("userCode"),str)
                    or not re.fullmatch("[0-9A-F]{10}",result["userCode"]) or
                    type(result.get("expiresIn")) is not int or not 0<result["expiresIn"]<=600 or
                    type(result.get("interval")) is not int or not 3<=result["interval"]<=30):
                self.reset(ERRORS["device"])
                return
            self.pair=result
            self.until=time.monotonic()+result["expiresIn"]
            self.open_site(result["verificationUrl"])
        if state=="local":
            self.reset()
            return
        if state=="pending" and self.pair:
            self.later(self.pair["interval"],"poll")
        elif state=="linked":
            self.pair=None
            self.run("check")
            return
        elif state=="available":
            self.info=result
            self.built_at=time.monotonic()
            if self.download and not result["ready"]:
                self.later(.12,"fetch")
            else:
                self.download=False
        elif state=="current":
            self.info=None
            self.download=False
        elif state=="unlinked":
            self.reset("已断开本机。" if result.get("confirmed") else
                       "已停用本机访问。服务器未确认撤销，请到官网核对设备授权。")
            return
        elif state=="staged":
            self.reset("已写入备用系统槽。保存工作后，在电源菜单中自行重启。")
            return
        else:
            self.reset(ERRORS["expired"])
            return
        self.status=state
        self.refresh()

    def open_site(self,url):
        if url==SITE or PAIR.fullmatch(url):
            try:
                subprocess.Popen(["/usr/bin/xdg-open",url],stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                return
            except OSError:
                pass
        self.owner.message("请在官网的内测页面检查授权。")

    def consent(self,action):
        info=self.info
        if not info:
            return
        stage_now=action=="stage"
        def accepted(_):
            if self.info!=info or not paired():
                self.reset(ERRORS["conflict"])
                return
            if stage_now:
                self.run("stage",lambda:stage(info))
            else:
                self.download=True
                self.run("fetch")
        self.owner.ask("准备安装内测版本？" if stage_now else "下载内测版本？",
            "Ming OS "+info["version"]+"  ·  "+self.glib.format_size(info["size"])+"\n\n"+
            ("请先备份个人文件。验证本机身份后写入备用系统槽，不会自动重启。"
             if stage_now else "内测版本可能不稳定。建议在备用设备使用。下载后仍需单独确认安装。"),
            [("ok","备份完成，继续" if stage_now else "仅下载")],accepted)

    def append(self,group):
        add=lambda title,detail,label,fn:group.append(self.row(title,detail,self.button(label,fn) if label else None))
        if self.staging:
            add("内测 · 准备更新","正在验证身份、版本和个人数据兼容性，请勿关机。",None,None)
            return
        if self.pair:
            add("请在官网输入 "+self.pair["userCode"],"设备码十分钟内有效。请使用和本机相同的 Scallion 账户。",
                "取消配对",self.cancel)
            return
        if self.download and self.info:
            add("内测 · 正在下载",self.glib.format_size(self.info["downloaded"])+" / "+self.glib.format_size(self.info["size"]),
                "暂停",self.cancel)
            return
        if self.pending:
            add("内测 · 正在核对","等待账户和发布服务响应。",None,None)
            return
        if self.info:
            info=self.info
            tag="已校验" if info["ready"] else self.glib.format_size(info["size"])
            add("内测 · "+info["version"],tag+" · amd64 · 系统发行签名已验证",
                "准备安装" if info["ready"] else "续传" if info["downloaded"] else "下载",
                lambda:self.consent("stage" if info["ready"] else "fetch"))
        if paired():
            add("内测设备",self.message or ("没有可用的新内测版本。" if self.status=="current"
                    else "已连接本机。每次检查都会重新核对内测资格。"),"检查内测",lambda:self.run("check"))
            add("断开设备","停止接收内测并清除缓存。退出报名请前往官网。","断开…",
                lambda:self.owner.ask("断开这台设备？","将移除本机内测下载与独立授权。不会退出 Scallion 账户。",
                                      [("remove","断开")],lambda _:self.run("unlink")))
        else:
            add("内测计划",self.message or "仅限已报名并通过的账户。稳定版和公开预览版照常检查。",
                "配对设备",lambda:self.owner.ask("连接内测设备？","请先在设置登录同一 Scallion 账户，在官网完成 GitHub 绑定、报名和协议确认。",
                    [("pair","获取设备码")],lambda _:self.run("start")))
            add("官网报名","名额和开放时间以官网为准。","查看",lambda:self.open_site(SITE))
