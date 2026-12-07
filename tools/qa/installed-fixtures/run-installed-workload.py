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
BROWSER="/usr/local/bin/ming-firefox"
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

def browser_command(profile, fixture):
    urls=[(fixture/f"tab-{i}.html").as_uri() for i in range(1,6)]
    # Use the installed desktop launcher, local copied files and explicit Gecko
    # flag/URL pairs. The browser may have its own branded onboarding policy.
    # All changes are confined to the one-use QA profile.
    prefs={
        "browser.aboutwelcome.enabled":False,
        "browser.startup.homepage_override.mstone":"ignore",
        "browser.shell.checkDefaultBrowser":False,
    }
    (profile/"user.js").write_text("".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n"
                                          for k,v in prefs.items()))
    words=[BROWSER,"--profile",str(profile),"--new-window",urls[0]]
    for url in urls[1:]:
        words.extend(("--new-tab",url))
    return words


def process_ancestry(pid, root, parent_of=None):
    if parent_of is None:
        def parent_of(p):
            raw=(Path("/proc")/str(p)/"stat").read_text()
            return int(raw[raw.rindex(")")+1:].split()[1])
    visited=set()
    while pid>1 and pid not in visited:
        if pid==root:
            return True
        visited.add(pid)
        try:
            pid=parent_of(pid)
        except (OSError,ValueError,IndexError,KeyError):
            return False
    return False


def find_test_window(windows, root, belongs=process_ancestry):
    """Require both the synthetic page title and a browser-group GUI window."""
    for line in windows.splitlines():
        fields=line.split(None,4)
        if (len(fields)==5 and re.fullmatch(r"0x[0-9a-f]+",fields[0],re.I)
                and fields[2].isdigit()
                and re.match(r"QA [1-5]: .+",fields[4])
                and belongs(int(fields[2]),root)):
            return fields[4]
    return None


def wait_for_browser(proc, seconds=155):
    deadline=time.monotonic()+seconds
    windows=""
    while time.monotonic()<deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"browser launcher exited rc={proc.returncode}")
        windows=cmd("wmctrl","-lp")
        result=find_test_window(windows,proc.pid)
        if result:
            return result
        time.sleep(1)
    # These titles are from the disconnected disposable test VM, not any user session.
    titles=[row.split(None,4)[4] for row in windows.splitlines() if len(row.split(None,4))==5]
    raise RuntimeError(f"expected browser page not seen; titles: {' | '.join(titles)[-230:] or 'none'}")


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
    pages=out/"pages";pages.mkdir(mode=0o700)
    for n in range(1,6):
        name=f"tab-{n}.html"
        (pages/name).write_bytes((HERE/name).read_bytes())
    exported=out/"exports"
    spec=importlib.util.spec_from_file_location("qa_memory",HERE/"summarize-installed-telemetry.py")
    memory=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(memory)
    browser,telemetry=None,None
    browser_error=None
    try:
        with (out/"browser.log").open("w") as sink:
            try:
                browser=subprocess.Popen(browser_command(profile,pages),stdout=sink,stderr=subprocess.STDOUT)
                title=wait_for_browser(browser)
                print(f"MING QA PAGE SEEN: {title[:120]}",flush=True)
            except (OSError,RuntimeError,subprocess.SubprocessError) as exc:
                browser_error=str(exc)
                print(f"MING QA BROWSER FAIL: {browser_error[:250]}",flush=True)
            if browser_error is None:
                telemetry=subprocess.Popen([sys.executable,str(HERE/"collect-guest-telemetry.py"),
                                            "--scenario",SCENARIO,"--seconds","300","--interval","2",
                                            "--out",str(out/"telemetry.jsonl")])
            cmd(sys.executable,str(HERE/"post-install-smoke-e02d.py"),str(exported),build,timeout=160)
            renders=render_exports(out,exported)
            print("MING QA OFFICE FORMATS OK",flush=True)
            if browser_error is not None:
                raise RuntimeError(browser_error)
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
    try:
        main(Path(sys.argv[1]).resolve())
    except Exception as exc:
        # Put the bounded diagnostic at the END, where terminal OCR can read
        # it even if the original traceback lines would have scrolled away.
        extra=""
        if isinstance(exc,subprocess.CalledProcessError):
            extra=" "+(exc.stderr or exc.stdout or "")[-350:]
        error=" ".join((str(exc)+extra).split())[-430:]
        print(f"MING QA FIXTURE ERROR {type(exc).__name__}: {error}",flush=True)
        sys.exit(1)
