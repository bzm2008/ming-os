#!/usr/bin/env python3
"""Run isolated stock-guest OTA scenarios; publish no disk, trust material, or raw logs."""
import http.server, importlib.util, json, os, pathlib, re, shutil, socket, ssl
import subprocess as sp
import sys, threading, time

HERE=pathlib.Path(__file__).resolve().parent
S=importlib.util.spec_from_file_location("stock_installer",HERE/"stock-install-runner.py")
stock=importlib.util.module_from_spec(S)
S.loader.exec_module(stock)
out=pathlib.Path(sys.argv[1]).resolve()
work=out/"matrix"
work.mkdir(mode=0o700)
base=(out/"disposable.qcow2").resolve(strict=True)
firmware=(out/"uefi-vars.fd").resolve(strict=True)
fixture=pathlib.Path(sys.argv[2]).resolve(strict=True)
assert fixture.name=="ota-verified-fixture"
routes=json.loads((fixture/"fault-routes.json").read_text())
tls_key=pathlib.Path("/dev/shm")/("ming-ota-tls-"+str(os.getpid()))
tls_key.mkdir(mode=0o700)
results={}

def run(*args,**kw):
    return sp.run(args, check=True, **kw)
def lines(file):
    if not file.exists(): return []
    return [json.loads(t.split("MING_OTA_QA ",1)[1]) for t in file.read_text(errors="ignore").split("\n")[:-1]
            if "MING_OTA_QA {" in t and t.strip().endswith("}")]
def wait(vm, predicate, seconds):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        found=lines(vm.w/"serial.log")
        for obj in found:
            if obj["event"]=="PROBE_ERROR": raise RuntimeError(str(obj))
        if predicate(found): return found
        if vm.p.poll() is not None: raise RuntimeError(f"VM exited before required evidence ({vm.p.returncode})")
        time.sleep(1)
    raise RuntimeError(f"timed out waiting for evidence ({vm.w.name})")

class Relay(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        if self.path.startswith("/check?"):
            data=(fixture/"discovery.json").read_bytes()
        elif re.fullmatch("/objects/[0-9a-f]{64}",self.path):
            name=self.path.rsplit("/",1)[1]
            f=fixture/"objects"/name
            if not f.is_file():
                self.send_error(404)
                return
            data=f.read_bytes()
            if self.server.mode=="bad_signature" and name==routes["manifest_sig"]:
                data=bytes([data[0]^1])+data[1:]
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        if (self.server.mode=="network_loss" and
                self.path=="/objects/"+routes["payload"]):
            self.wfile.write(data[:len(data)//2])
            self.wfile.flush()
            self.server.half.set()
            self.server.cut.wait(30)
            try: self.connection.shutdown(socket.SHUT_RDWR)
            except OSError: pass
        else:
            self.wfile.write(data)

def prepare_disk(folder,case):
    disk=folder/"disposable-overlay.qcow2"
    run("qemu-img","create","-f","qcow2","-F","qcow2","-b",str(base),str(disk),stdout=sp.DEVNULL)
    unit=folder/"ming-ota-qa.service"
    unit.write_text("""[Unit]
Description=Disposable Ming OTA QA probe
After=network.target
[Service]
Type=oneshot
ExecStartPre=/bin/sh -c 'echo MING_OTA_SERVICE_ENTER >/dev/ttyS0'
ExecStart=/usr/bin/python3 /opt/ming-ota-qa.py
TimeoutStartSec=50min
[Install]
WantedBy=multi-user.target
""")
    kind=folder/"test-case"
    kind.write_text(case+"\n")
    canary=folder/"canary"
    canary.write_bytes(b"non-personal synthetic Ming OTA preserved /home canary\n")
    inputs=[("upload",str(HERE/"guest-probe.py"),"/opt/ming-ota-qa.py"),
      ("upload",str(unit),"/etc/systemd/system/ming-ota-qa.service"),
      ("upload",str(kind),"/etc/ming-ota-qa-case"),
      ("upload",str(canary),"/home/.ming-ota-qa-preserved"),
      ("ln-s","/etc/systemd/system/ming-ota-qa.service","/etc/systemd/system/multi-user.target.wants/ming-ota-qa.service")]
    dest="/opt/ming-ota-qa-fixture"
    inputs.append(("mkdir-p",dest))
    for name in ("qa-keyring.gpg","key-policy.json","discovery.json","tls.pem"):
        inputs.append(("upload",str(fixture/name),dest+"/"+name))
    args=[]
    for command in inputs: args.extend([":",*command])
    run("sudo","env","LIBGUESTFS_BACKEND=direct","guestfish","-a",str(disk),"-i",*args[1:],timeout=240)
    return disk

def single(mode):
    folder=work/mode
    folder.mkdir(mode=0o700)
    disk=prepare_disk(folder,mode)
    nvram=folder/"nvram.fd"
    shutil.copyfile(firmware,nvram)
    server=http.server.ThreadingHTTPServer(("127.0.0.1",4444),Relay)
    server.mode=mode
    server.half=threading.Event()
    server.cut=threading.Event()
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(fixture/"tls.pem",tls_key/"key.pem")
    server.socket=ctx.wrap_socket(server.socket,server_side=True)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    vm=None
    try:
        vm=stock.VM(folder/"boot-1",disk,nvram,lab_network=True)
        pci=vm.q("query-pci")[0]["devices"]
        assert any(x["slot"]==3 and x["id"]["vendor"]==0x1af4 and x["id"]["device"] in {0x1001,0x1042} for x in pci), "disk moved from firmware PCI path"
        assert any(x["slot"]==8 and x["qdev_id"]=="labnic" for x in pci)
        assert not any(x.get("removable") and x.get("inserted") for x in vm.q("query-block"))
        print("MING_OTA_HOST_PCI",mode,"disk=0x3 labnic=0x8 no_cdrom=true",flush=True)
        before=next(x for x in wait(vm,lambda o:any(x["event"]=="BASELINE" for x in o),240) if x["event"]=="BASELINE")
        if mode=="boot_probe":
            records=wait(vm,lambda o:any(x["event"]=="BOOT_PROBE_READY" for x in o),180)
            proof=next(x for x in records if x["event"]=="BOOT_PROBE_READY")
            assert proof["version"]=="26.4.0.1" and not proof["states"]
            vm.q("system_powerdown")
            if vm.p.wait(timeout=90)!=0: raise RuntimeError("boot probe shutdown failed")
            print("MING_OTA_COMMON_BOOT_PROBE", "disk_boot=true service=true https_discovery=true ota_applied=false",flush=True)
            return
        if mode=="network_loss":
            if not server.half.wait(300): raise RuntimeError("test HTTPS payload was never requested")
            vm.q("set_link",name="labnic",up=False)
            server.cut.set()
            results[mode]["link_down_after_partial_download"]=True
        if mode=="power_loss":
            wait(vm,lambda o:any(x["event"]=="AFTER_FIRST_MUTATION" for x in o),2250)
            vm.p.kill()
            assert vm.p.wait(timeout=30)==-9
            results[mode]["hard_power_cut_after_mutation"]=True
        else:
            records=wait(vm,lambda o:any(x["event"]=="APPLY_RETURN" for x in o),2250)
            apply=next(x for x in records if x["event"]=="APPLY_RETURN")
            results[mode]["apply"]={k:apply[k] for k in ("ok","state","error","requires_reboot")}
            if vm.p.wait(timeout=180)!=0: raise RuntimeError("unexpected guest reset status")
        vm.close()
        vm=stock.VM(folder/"boot-2",disk,nvram,lab_network=True)
        records=wait(vm,lambda o:any(x["event"]=="AFTER_REBOOT" for x in o),720)
        after=next(x for x in records if x["event"]=="AFTER_REBOOT")
        results[mode]["readback"]={k:after[k] for k in ("version","root","grub","marker","states")}
        results[mode]["boot_changed"]=before["boot"]!=after["boot"]
        results[mode]["canary_preserved"]=before["canary"]==after["canary"]
        assert results[mode]["boot_changed"] and results[mode]["canary_preserved"]
        if mode=="normal":
            assert apply["ok"] and apply["state"]=="armed" and apply["requires_reboot"]
            assert after["version"]=="26.4.0.2-qa" and "committed" in after["states"]
            assert after["marker"]==routes["marker_sha"] and "saved_entry=ming-slot-b" in after["grub"]
        else:
            assert after["version"]==before["version"] and after["marker"]==before["marker"] is None
            assert "saved_entry=ming-legacy" in after["grub"] and not re.search(r"^next_entry=.+",after["grub"],re.M)
            if mode=="power_loss":
                assert set(after["states"]) & {"aborted","rolled_back","failed"}
                assert not set(after["states"]) & {"staging","staged","armed","pending_health","booting"}
            else:
                assert not apply["ok"] and not apply["requires_reboot"] and not after["states"]
                assert apply["error"] in ({"E_ARTIFACT_SIGNATURE"} if mode=="bad_signature" else {"E_NETWORK","E_ARTIFACT_HASH","E_DOWNLOAD"})
        results[mode]["pass"]=True
    finally:
        if vm is not None:
            serial=vm.w/"serial.log"
            raw=serial.read_text(errors="replace") if serial.exists() else ""
            firmware_path=bool(re.search(r'BdsDxe:.*starting.*Pci\(0x3,0x0\)',raw))
            evidence={"firmware_disk_slot3":firmware_path, "service_entry":"MING_OTA_SERVICE_ENTER" in raw,
                      "guest_events":[x["event"] for x in lines(serial)]}
            if vm.p.poll() is None and "BASELINE" not in evidence["guest_events"]:
                try:
                    vm.snap()
                    screen=vm.ocr()
                    evidence["graphical_oobe"]=stock.anyof(screen,"迎使用 Ming OS","开始设置","Ming 设置")
                    evidence["firmware_shell"]=stock.anyof(screen,"UEFI Shell","Boot Manager","No bootable option")
                except (OSError, RuntimeError, sp.SubprocessError):
                    evidence["frame_unavailable"]=True
            print("MING_OTA_COMMON_BOOT_DIAG",mode,json.dumps(evidence,sort_keys=True),flush=True)
            vm.close()
        server.cut.set()
        server.shutdown()
        server.server_close()
        disk.unlink(missing_ok=True)

try:
    run("openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
        "-subj","/CN=Ming ephemeral VM QA","-addext","subjectAltName=IP:10.0.2.4",
        "-keyout",str(tls_key/"key.pem"),"-out",str(fixture/"tls.pem"),capture_output=True)
    single("boot_probe")
    for mode in ("normal","bad_signature","network_loss","power_loss"):
        results[mode]={"pass":False}
        try:
            single(mode)
        except (AssertionError, RuntimeError, sp.SubprocessError, OSError, ValueError) as exc:
            results[mode]["failure_type"]=type(exc).__name__
            print("MING_OTA_QA_CASE_ERROR",mode,type(exc).__name__,str(exc)[:180],flush=True)
        # Record only fixed evidence fields; do not upload any raw serial/disk or keys.
        print("MING_OTA_QA_CASE",mode,json.dumps(results[mode],sort_keys=True),flush=True)
        (work/"proof.json").write_text(json.dumps(results,indent=2,sort_keys=True)+"\n")
    if not all(v["pass"] for v in results.values()): raise SystemExit(1)
finally:
    shutil.rmtree(tls_key)
