#!/usr/bin/env python3
"""Read-only-media stock installation to one disposable 4 GiB guest."""
import hashlib,json,os,re,select,shutil,subprocess,sys,time
from pathlib import Path
INSTALL_CAP=90*60
INSTALL_STALL=20*60
DISK_ID="stocklabdisk"
SHA="13ba69a727f28563a812f824f503ce0815cbd205523e9f488d4536e2d5d47a6e"
def norm(t):return re.sub(r"\s+","",t).casefold()
def anyof(t,*ss):return any(norm(x) in norm(t) for x in ss)
class VM:
 def __init__(self,w,d,v,iso=None,lab_network=None):
  assert not (iso and lab_network)
  argsnet=(["-netdev","user,id=lab,restrict=on,guestfwd=tcp:10.0.2.4:4444-cmd:nc 127.0.0.1 4444","-device","virtio-net-pci,netdev=lab,id=labnic,addr=0x8"] if lab_network else ["-nic","none"])
  w.mkdir();self.w=w;self.f=w/"current.ppm";self.b=b"";self.log=(w/"qemu.log").open("w")
  self.p=subprocess.Popen(["qemu-system-x86_64","-machine","q35","-accel","tcg,thread=multi","-cpu","max","-m","4096","-smp","4",*argsnet,"-nodefaults","-no-reboot","-display","none","-device","virtio-vga","-device","qemu-xhci","-device","usb-tablet","-qmp","stdio","-serial",f"file:{w/'serial.log'}","-drive","if=pflash,unit=0,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd","-drive",f"if=pflash,unit=1,format=raw,file={v}","-drive",f"file={d},format=qcow2,if=virtio,id={DISK_ID},discard=unmap,detect-zeroes=unmap","-boot","order="+("d" if iso else "c")]+(["-cdrom",str(iso)] if iso else []),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=self.log,bufsize=0)
  assert "QMP" in self.recv(time.monotonic()+45)
  self.q("qmp_capabilities");mem=self.q("query-memory-size-summary")
  assert mem["base-memory"]==4096*1024**2 and not mem.get("plugged-memory")
  (w/"hardware.json").write_text(json.dumps({"memory":mem,"guest_network":"restricted lab fixture" if lab_network else "none","disk":"sole lab 36 GiB","install_media":bool(iso),"qa_lab_network":bool(lab_network)})+"\n")
 def recv(self,until):
  while True:
   if b"\n" in self.b:
    line,self.b=self.b.split(b"\n",1);return json.loads(line)
   left=until-time.monotonic()
   if left<=0 or not select.select([self.p.stdout],[],[],left)[0]:raise RuntimeError("QMP timeout")
   buf=os.read(self.p.stdout.fileno(),8192)
   if not buf:raise RuntimeError(f"guest stopped: {self.p.poll()}; QEMU: {(self.w / 'qemu.log').read_text(errors='replace')[-600:]}")
   self.b+=buf
 def q(self,n,**args):
  self.p.stdin.write((json.dumps({"execute":n,"arguments":args})+"\n").encode())
  end=time.monotonic()+45
  while True:
   r=self.recv(end)
   if "error" in r:raise RuntimeError(r["error"])
   if "return" in r:return r["return"]
 def key(self,*keys):self.q("send-key",keys=[{"type":"qcode","data":k} for k in keys])
 def snap(self):self.q("screendump",filename=str(self.f))
 def ocr(self,crop=None,psm=7):
  raw=subprocess.check_output(["convert",str(self.f),"-crop",crop,"+repage","-resize","300%","png:-"]) if crop else None
  if not crop:
   colors=int(subprocess.check_output(["identify","-format","%k",str(self.f)],timeout=15))
   if colors<12:return ""
   raw=subprocess.check_output(["convert",str(self.f),"-resize","160%","png:-"],timeout=15)
  try:
   return subprocess.run(["tesseract","stdin","stdout","-l","chi_sim+eng","--dpi","96","--psm",str(psm if crop else 11)],input=raw,capture_output=True,timeout=40,check=True,env={**os.environ,"OMP_THREAD_LIMIT":"1","OMP_NUM_THREADS":"1"}).stdout.decode(errors="replace")
  except subprocess.TimeoutExpired:
   # A single slow frame is not proof of guest failure.
   return ""
 def expect(self,name,pred,seconds,wake=False,observer=None):
  until=time.monotonic()+seconds;last=0;prior=None;t=""
  while time.monotonic()<until:
   if wake and time.monotonic()-last>25:self.key("shift");last=time.monotonic()
   self.snap();now=hashlib.sha256(self.f.read_bytes()).digest()
   if now!=prior:
    t=self.ocr()
    if t:prior=now
    if anyof(t,"安装失败","创建分区失败","installation failed","kernel panic"):raise RuntimeError(name+": guest error recognized")
    if pred(t):
     shutil.copyfile(self.f,self.w/(name+".ppm"));(self.w/(name+".txt")).write_text(t)
     print("STOCK_OTA_PHASE "+name,flush=True);return
   if observer:observer(t)
   time.sleep(2)
  raise RuntimeError(name+": visible evidence missing" if observer else name+": visible evidence missing: "+t[:400])
 def click(self,x,y,crop,words,double=False,psm=7):
  self.snap()
  if subprocess.check_output(["identify","-format","%wx%h",str(self.f)]).decode()!="1280x800" or not anyof(self.ocr(crop,psm),*words):raise RuntimeError("control guard failed, no click")
  self.q("input-send-event",events=[{"type":"abs","data":{"axis":a,"value":round(32767*p/m)}} for a,p,m in (("x",x,1279),("y",y,799))]);time.sleep(.20)
  for _ in range(2 if double else 1):
   for down in (True,False):
    self.q("input-send-event",events=[{"type":"btn","data":{"button":"left","down":down}}]);time.sleep(.10)
 def close(self,orderly=False):
  try:
   if orderly and self.p.poll() is None:
    self.q("system_powerdown");self.p.wait(timeout=90)
  finally:
   if self.p.poll() is None:
    self.p.terminate()
    try:self.p.wait(timeout=15)
    except subprocess.TimeoutExpired:self.p.kill();self.p.wait()
   self.log.close()
def disk_counters(vm):
 rows=[x["stats"] for x in vm.q("query-blockstats") if x.get("device")==DISK_ID]
 if len(rows)!=1:raise RuntimeError("cannot identify sole QA install disk in QMP counters")
 return tuple(rows[0][k] for k in ("wr_bytes","wr_operations","rd_bytes"))

class InstallProgress:
 def __init__(self,vm,clock=time.monotonic):
  self.vm=vm; self.clock=clock
  self.base=self.last=disk_counters(vm)
  self.start=self.changed=clock(); self.next_sample=self.next_report=self.start
 def __call__(self,screen):
  now=self.clock()
  if now<self.next_sample:return
  self.next_sample=now+30
  values=disk_counters(self.vm)
  if values[:2]!=self.last[:2]:self.changed=now
  self.last=values
  stalled=now-self.changed>=INSTALL_STALL
  if stalled or now>=self.next_report:
   self.next_report=now+300
   print("STOCK_OTA_INSTALL_PROGRESS "+json.dumps({
      "elapsed_seconds":int(now-self.start),"seconds_without_writes":int(now-self.changed),
      "write_bytes_since_confirm":values[0]-self.base[0],"write_ops_since_confirm":values[1]-self.base[1],
      "read_bytes_since_confirm":values[2]-self.base[2],
      "installer_progress_text":anyof(screen,"正在安装","安装中","installation in progress"),
      "completion_detected":False,"stalled":stalled}),flush=True)
  if stalled:raise RuntimeError("stock install diagnostic stopped: 20 minutes without target disk writes; completion unverified")
def main():
 iso,out=map(lambda x:Path(x).resolve(),sys.argv[1:])
 with iso.open("rb") as f:assert hashlib.file_digest(f,"sha256").hexdigest()==SHA
 out.mkdir(mode=0o700);disk=out/"disposable.qcow2";nvram=out/"uefi-vars.fd"
 shutil.copyfile("/usr/share/OVMF/OVMF_VARS_4M.fd",nvram)
 subprocess.run(["qemu-img","create","-f","qcow2",str(disk),"36G"],check=True)
 g=VM(out/"install",disk,nvram,iso)
 foreign=r"/dev/(?:vd[b-z]|sd[a-z]|nvme[0-9])"
 blank=lambda t:"/dev/vda" in norm(t) and "36.00gib" in norm(t) and anyof(t,"尚未分区","分区表未知") and not re.search(foreign,norm(t))
 exact=lambda t:"erasedisk/dev/vda(vda)andinstallmingos26.4.0" in norm(t) and not re.search(foreign,norm(t))
 try:
  # Each view and button geometry was observed on this pinned stock ISO.
  g.expect("live-welcome",lambda t:anyof(t,"欢迎使用 Ming OS") and anyof(g.ocr("245x54+515+418"),"开始设置"),900)
  g.click(640,445,"245x54+515+418",("开始设置",))
  g.expect("live-network",lambda t:anyof(t,"连接到网络","接到网络") and anyof(g.ocr("260x52+510+449"),"跳过，稍后设置"),120)
  g.click(640,474,"260x52+510+449",("跳过，稍后设置",))
  g.expect("live-ready",lambda t:anyof(t,"一切就绪"),150)
  g.click(640,482,"235x42+521+460",("开始使用 Ming OS","开始使用"),psm=6)
  g.expect("live-desktop",lambda t:anyof(t,"Ming 设置","Ming 文件","文件管理器") and anyof(g.ocr("80x38+33+152",11),"安装 Ming"),160)
  g.click(76,127,"80x38+33+152",("安装 Ming",),double=True,psm=11)
  g.expect("stock-installer",lambda t:anyof(t,"欢迎使用 Ming OS 26.4.0 安装程序"),200)
  g.click(884,529,"73x20+847+519",("下一步",),psm=11)
  g.expect("target-sole-blank-disk",blank,160)
  g.snap()
  if not blank(g.ocr()):raise RuntimeError("disposable disk guard changed")
  g.click(210,98,"185x53+188+77",("抹除磁盘",),psm=6)
  time.sleep(2);g.click(884,529,"73x20+847+519",("下一步",),psm=11)
  g.expect("target-summary-directory-slot-baseline",exact,160)
  g.snap()
  if not exact(g.ocr()):raise RuntimeError("sole disposable disk summary changed")
  # This ISO has prompt-install:false; exact guard is checked immediately above.
  progress=InstallProgress(g) # exactly after the sole disk summary and before confirming
  g.key("alt","i")
  # Verified directly against the official installer success screenshot.
  completed=lambda: anyof(g.ocr("240x23+490+253"),"Ming OS 26.4.0 已安装在您的电脑上了") and anyof(g.ocr("42x20+961+519"),"完成")
  g.expect("complete",lambda t:completed(),INSTALL_CAP,True,observer=progress)
  g.snap()
  if not completed():raise RuntimeError("verified success view changed before restart")
  g.click(982,529,"42x20+961+519",("完成",))
  # The stock UI preselects reboot. -no-reboot makes this exit the ISO VM.
  if g.p.wait(timeout=150)!=0:raise RuntimeError("installer VM exited abnormally")
 finally:g.close()
 g=VM(out/"cold",disk,nvram)
 try:
  blocks=g.q("query-block")
  disk_blocks=[b for b in blocks if b.get("inserted",{}).get("drv")=="qcow2"]
  assert len(disk_blocks)==1 and Path(disk_blocks[0]["inserted"]["file"]).resolve()==disk.resolve()
  assert not any(b.get("removable") and b.get("inserted") for b in blocks)
  def installed(t):
   serial=(g.w/"serial.log").read_text(errors="replace")
   disk_boot=re.search(r'BdsDxe:\s+starting\s+Boot[0-9A-Fa-f]{4}\s+(?:"Ming OS[^"]*"|"UEFI Misc Device" from PciRoot\(0x0\)/Pci\(0x3,0x0\))',serial)
   return bool(disk_boot) and (anyof(t,"迎使用 Ming OS") and anyof(t,"开始设置","显示名称") or anyof(t,"Ming 设置") and anyof(t,"Ming 文件","开始设置"))
  g.expect("native-installed-ui",installed,900,True)
  print("MING_QA_INSTALL_PROOF "+json.dumps({"iso_sha256":SHA,"guest_mib":4096,"blank_disk_gib":36,"booted_from_installed_disk":True,"iso_attached_at_cold_boot":False}),flush=True)
 finally:g.close(True)
if __name__=="__main__":main()
