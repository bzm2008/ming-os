"""Read-only fixture transport for the already-booted disposable QA guest."""
import hashlib
import re
import stat
import time
from pathlib import Path

VOLUME="MINGQAFIX"
NODE="ming_qa_fixture"
ID="ming-qa-fixture-usb"
READY='echo MINGQAREADY'
MOUNT='udisksctl mount -b /dev/disk/by-label/MINGQAFIX -o ro'
PROMPT=r'(?<![\w.@/-])(user|ming)\s*@\s*ming-os\s*:\s*~\s*\$'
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

def _type_fixed(qmp, command):
    codes=qcodes(command)
    for unit in [*codes,("ret",)]:
        qmp.query("send-key",keys=[{"type":"qcode","data":x} for x in unit],
                  **{"hold-time":60})
        time.sleep(.14)


def confirmed_ready(raw, user):
    match=re.search(r'ming\s*qa\s*ready\s*(?:[|>]\s*)?'+PROMPT,raw,re.I)
    return bool(match and match[1].lower()==user)


def confirmed_mount(raw, user):
    receipt=r'(?<![\w@])mounted\s+/dev/(?:sd[a-z]|sr[0-9]+)\s+at\s+/media/'
    volume=re.escape(user)+r'/mingqafix(?![\w/-])'
    return re.search(receipt+volume,raw,re.I) is not None


def launch_with_two_receipts(guest, observed, identity_of, *, focus):
    identity=identity_of(observed)
    if identity not in ("user@ming-os:~$", "ming@ming-os:~$"):
        raise RuntimeError("no trusted terminal prompt; no command entered")
    user=identity.split("@",1)[0]
    receipt=lambda raw,p: identity_of(raw)==identity and p(raw,user)
    ready=lambda raw: receipt(raw,confirmed_ready)
    mounted=lambda raw: receipt(raw,confirmed_mount)
    if ready(observed) or mounted(observed):
        raise RuntimeError("refusing a previously used fixture terminal")
    # Fingerprint an idle shell first; under soft emulation an apparent
    # prompt can be painted before the window has accepted all key events.
    focus(guest,identity)
    time.sleep(1.6)
    send_keys(guest.qmp,("ctrl","u"))
    _type_fixed(guest.qmp,READY)
    guest.wait_for("workload-shell-receipt",ready,35,prefer=ready)
    _type_fixed(guest.qmp,MOUNT)
    guest.wait_for("workload-media-receipt",mounted,65,prefer=mounted)
    _type_fixed(guest.qmp,f"sh /media/{user}/MINGQAFIX/run.sh")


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
