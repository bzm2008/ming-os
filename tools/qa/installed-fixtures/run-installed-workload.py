#!/usr/bin/env python3
"""Exercise a disconnected, installed 4 GiB Ming OS QA guest, not a user machine."""
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path

HERE=Path(__file__).resolve().parent
PRODUCT="e02d4894f0d5d48fa35ba06fb2c19aeaa232fad2"
SCENARIO="office-browser-five-local-tabs"
BUILD=re.compile(r"2642-rc4-e02d4894f0d5-\d{8}T\d{6}Z")
BROWSER="/usr/bin/firefox-esr"
OFFICE="/usr/bin/libreoffice"

def cmd(*args, timeout=30):
    return subprocess.run(args, text=True, capture_output=True, check=True, timeout=timeout).stdout.strip()

def installed_build(prov=Path("/etc/ming-os-build.json")):
    if os.geteuid()==0 or not os.environ.get("DISPLAY"):
        raise RuntimeError("requires the stock installed non-root graphical session")
    r=json.loads(prov.read_text())
    if r.get("source_commit")!=PRODUCT or not BUILD.fullmatch(r.get("build_id","")):
        raise RuntimeError("unexpected installed build")
    root=Path(cmd("findmnt","-n","-o","SOURCE","/")).resolve(strict=True)
    if (not re.fullmatch(r"/dev/vda[0-9]+",str(root))
            or cmd("findmnt","-n","-o","FSTYPE","/")!="ext4"
            or cmd("lsblk","-dno","PARTLABEL",str(root))!="MING-ROOT-A"
            or "boot=live" in Path("/proc/cmdline").read_text().split()
            or any(p.name!="lo" for p in Path("/sys/class/net").iterdir())):
        raise RuntimeError("not the isolated stock VM with its installed A slot")
    return r["build_id"]

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()

def verify_manifest():
    wanted={"run-installed-workload.py","collect-guest-telemetry.py","post-install-smoke-e02d.py",
            "summarize-installed-telemetry.py",*(f"tab-{i}.html" for i in range(1,6))}
    rows={}
    for line in (HERE/"SHA256SUMS").read_text().splitlines():
        value,sep,name=line.partition("  ")
        if not sep or not re.fullmatch(r"[a-zA-Z0-9_.-]+",name) or name in {".",".."} or name in rows:
            raise RuntimeError("malformed fixture manifest")
        if not re.fullmatch(r"[0-9a-f]{64}",value):
            raise RuntimeError("invalid fixture digest")
        f=HERE/name
        if not stat.S_ISREG(f.lstat().st_mode) or digest(f)!=value:
            raise RuntimeError("fixture file integrity check failed")
        rows[name]=value
    if not wanted<=rows.keys():
        raise RuntimeError("required workload inputs missing from manifest")

def render_exports(out, source):
    renders=out/"rendered"
    renders.mkdir()
    result={}
    for extension in ("docx","xlsx","pptx"):
        rendered=renders/extension
        rendered.mkdir()
        cmd(OFFICE,f"-env:UserInstallation={(out/'lo-profile').as_uri()}",
            "--headless","--convert-to","pdf","--outdir",str(rendered),str(source/f"qa-document.{extension}"),timeout=80)
        pdf=rendered/"qa-document.pdf"
        if not pdf.is_file() or not pdf.read_bytes().startswith(b"%PDF-"):
            raise RuntimeError(f"installed Office did not render {extension}")
        result[extension]=digest(pdf)
    pdf=source/"qa-document.pdf"
    imported=renders/"pdf"
    imported.mkdir()
    cmd(OFFICE,f"-env:UserInstallation={(out/'lo-profile').as_uri()}",
        "--headless","--infilter=draw_pdf_import","--convert-to","odg","--outdir",str(imported),str(pdf),timeout=80)
    native=imported/"qa-document.odg"
    with zipfile.ZipFile(native) as package:
        if package.read("mimetype")!=b"application/vnd.oasis.opendocument.graphics" or package.testzip():
            raise RuntimeError("installed Draw did not re-open the generated PDF")
    result["pdf"]=digest(native)
    return result

def wait_for_browser(proc, seconds=90):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        if proc.poll() is not None:
            raise RuntimeError("browser exited before displaying a window")
        # One positively identified synthetic page proves a real GUI window.
        # Five URLs were passed at launch, which alone does not prove all tabs rendered.
        windows=cmd("wmctrl","-lp")
        if any(len(fields:=line.split(None,4))==5 and fields[2]==str(proc.pid)
               and re.search(r"\bQA [1-5]:",fields[4]) is not None
               for line in windows.splitlines()):
            return
        time.sleep(1)
    raise RuntimeError("did not see the expected browser test window")

def stop(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

def main(out):
    build=installed_build()
    verify_manifest()
    out.mkdir(mode=0o700,parents=False,exist_ok=False)
    profile=out/"browser-profile";profile.mkdir(mode=0o700)
    exported=out/"exports"
    spec=importlib.util.spec_from_file_location("qa_memory",HERE/"summarize-installed-telemetry.py")
    memory=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(memory)
    browser,telemetry=None,None
    try:
        with (out/"browser.log").open("w") as sink:
            browser=subprocess.Popen([BROWSER,"--no-remote","--profile",str(profile),
                                      *((HERE/f"tab-{i}.html").as_uri() for i in range(1,6))],
                                     stdout=sink,stderr=subprocess.STDOUT)
            wait_for_browser(browser)
            telemetry=subprocess.Popen([sys.executable,str(HERE/"collect-guest-telemetry.py"),
                                        "--scenario",SCENARIO,"--seconds","300","--interval","2",
                                        "--out",str(out/"telemetry.jsonl")])
            cmd(sys.executable,str(HERE/"post-install-smoke-e02d.py"),str(exported),build,timeout=160)
            renders=render_exports(out,exported)
            if telemetry.wait(timeout=330)!=0:
                raise RuntimeError("memory recording failed")
            if browser.poll() is not None:
                raise RuntimeError("browser stopped before the end of the workload")
        rows=[json.loads(line) for line in (out/"telemetry.jsonl").read_text().splitlines()]
        result={"product":PRODUCT,"build_id":build,"qa_scope":"offline, local browser window plus export/render",
                "browser_requested_local_tabs":5,"browser_window_seen":True,"reopened_artifact_sha256_by_input_format":renders,
                "memory":memory.summarize(rows,SCENARIO)}
        (out/"app-receipt.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
        print("MING QA APPS OK",flush=True)
        for key in ("minimum_available_kib","maximum_swap_used_kib","new_oom_kills"):
            print(f"MING QA {key} {result['memory'][key]}",flush=True)
    finally:
        stop(telemetry)
        stop(browser)

if __name__=="__main__":
    if len(sys.argv)!=2:
        raise SystemExit("Usage: run-installed-workload.py NEW_ABSOLUTE_RESULT_DIRECTORY")
    main(Path(sys.argv[1]).resolve())
