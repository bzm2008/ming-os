"""Read-only fixture transport for the already-booted disposable QA guest."""
import hashlib
import re
import stat
import time
from pathlib import Path

VOLUME="MINGQAFIX"
NODE="ming_qa_fixture"
ID="ming-qa-fixture-usb"
LAUNCH=('dev=/dev/disk/by-label/MINGQAFIX; udisksctl mount -b "$dev" -o ro; '
        'm=$(findmnt -nr -o TARGET -S "$(readlink -f "$dev")"); '
        '[ -n "$m" ] && sh "$m/run.sh"')
PLAIN={" ":"spc","-":"minus","=":"equal","[":"bracket_left","]":"bracket_right",
       ";":"semicolon","'":"apostrophe",",":"comma",".":"dot","/":"slash",
       "\\":"backslash"}
SHIFT={'"':"apostrophe","$":"4","(":"9",")":"0","_":"minus",":":"semicolon","&":"7"}

def qcodes(text):
    """Prevalidate the entire command as US keyboard ASCII before any input."""
    units=[]
    for ch in text:
        if "a"<=ch<="z" or "0"<=ch<="9":
            units.append((ch,))
        elif "A"<=ch<="Z":
            units.append(("shift",ch.lower()))
        elif ch in PLAIN:
            units.append((PLAIN[ch],))
        elif ch in SHIFT:
            units.append(("shift",SHIFT[ch]))
        else:
            raise ValueError(f"unsupported QA key: {ch!r}")
    return units

def send_keys(qmp, codes):
    qmp.query("send-key",keys=[{"type":"qcode","data":x} for x in codes],**{"hold-time":36})
    time.sleep(0.075)

def launch_after_shell_prompt(qmp, screen, seen_prompt):
    if not seen_prompt(screen):
        raise RuntimeError("no trusted terminal prompt; no command entered")
    codes=qcodes(LAUNCH)
    for keys in codes:
        send_keys(qmp,keys)
    send_keys(qmp,("ret",))

def connect_after_native_proof(guest, image, sha256, native):
    """Fail closed unless the validated disk-only first boot already completed."""
    if (native.get("guest_mib")!=4096 or native.get("network")!="none"
          or native.get("native_disk_uefi") is not True or native.get("media_on_cold_boot") is not False
          or not re.fullmatch("[a-f0-9]{64}",str(native.get("installed_frame_sha256","")))):
        raise RuntimeError("valid disk-only native boot proof required before fixture attachment")
    image=Path(image)
    if (not image.is_absolute() or not stat.S_ISREG(image.lstat().st_mode)
            or not re.fullmatch("[a-f0-9]{64}",sha256)):
        raise RuntimeError("unexpected fixture media")
    with image.open("rb") as f:
        if hashlib.file_digest(f,"sha256").hexdigest()!=sha256:
            raise RuntimeError("fixture media integrity failure")
    guest.qmp.query("blockdev-add",driver="raw",file={"driver":"file","filename":str(image)},
                    **{"node-name":NODE,"read-only":True})
    guest.qmp.query("device_add",driver="usb-storage",bus="qa_usb.0",drive=NODE,id=ID)
    matches=[e["inserted"] for e in guest.qmp.query("query-block")
             if e.get("inserted",{}).get("node-name")==NODE]
    if len(matches)!=1 or matches[0].get("ro") is not True:
        raise RuntimeError("attached fixture is not unambiguously read-only")
