"""Probe actual Debian package dialogue flags without entering a password."""
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import time


def verify(mode, flags):
    title = f"MING-QA-FIXTURE-{mode}"
    expected = "MING QA synthetic prompt 731"
    argv = ["zenity", *flags, f"--title={title}", f"--text={expected}", "--width=440", "--timeout=4"]
    proc = subprocess.Popen(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={k:v for k,v in os.environ.items() if k!="GTK_A11Y"})
    rendered = None
    try:
        end = time.monotonic()+3.65
        while time.monotonic()<end and proc.poll() is None:
            rows = subprocess.check_output(["wmctrl","-l"], text=True, timeout=4).splitlines()
            ids = [row.split()[0] for row in rows if row.endswith(" "+title)]
            if len(ids)>1:
                raise RuntimeError("ambiguous synthetic title")
            if ids:
                path = Path.home()/f"{mode}.png"
                subprocess.run(["import","-window",ids[0],str(path)], timeout=6, check=True)
                ocr = subprocess.check_output(["tesseract",str(path),"stdout","-l","eng","--psm","11"],
                                              text=True, timeout=6).casefold()
                cleaned = re.sub(r"[^a-z0-9]", "", ocr)
                hits = [x for x in ("synthetic", "prompt", "731") if x in cleaned]
                rendered = {"expected_body": len(hits) == 3, "markers": hits,
                            "frame_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                if rendered["expected_body"]:
                    break
            time.sleep(.09)
        out, err = proc.communicate(timeout=9)
        if out.strip():
            raise RuntimeError("prompt returned text although no input was sent")
        print("MING_QA_ZENITY_PRODUCT_PROMPT " + json.dumps({
            "mode": mode, "returncode": proc.returncode,
            "rendered": rendered, "stderr": " ".join(err.split())[:220], "password_typed": False,
        }), flush=True)
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


if __name__=="__main__":
    assert os.getuid()==65534 and os.environ.get("XDG_SESSION_TYPE")=="x11"
    verify("stock-password-and-text", ["--password"])
    verify("masked-entry-and-text", ["--entry","--hide-text"])
