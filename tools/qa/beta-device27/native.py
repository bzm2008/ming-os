"""Private D-Bus Secret Service and native update center. No upstream calls or staging."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from unittest.mock import patch

RUN, SOURCE, DIGEST, SIZE = Path("/lab/qa/request").read_text().split()

assert Path("/.dockerenv").is_file() and os.geteuid()!=0 and set(os.listdir("/sys/class/net"))=={"lo"}
assert Path.home()==Path("/home/betatest") and os.environ["DISPLAY"].startswith(":")
ROOT=Path("/lab")
OUT=Path.home()/"proof"
sys.path[:0]=[str(ROOT/"system/ming-ai"),str(ROOT/"apps/ming-updates")]
from ming_sca import SecretTool,BetaKeys
from ming_beta import BetaChannel
from ming_beta_manifest import ReleasePolicy
import beta


async def independent():
    # All credentials generated in this temporary, networkless test profile.
    general=SecretTool()
    device=BetaKeys()
    first={"token":secrets.token_hex(23)}
    restricted={"token":secrets.token_urlsafe(32),"uid":"12","until":int(time.time())+180}
    await general.store(first)
    await device.store(restricted)
    assert await general.lookup()==first and await device.lookup()==restricted
    chan=BetaChannel(None,device)
    folder=chan.folder(True)
    from ming_beta import put
    put(folder,"paired",b"1\n")
    put(folder,"image.part",b"partial")
    assert chan.enrolled() and beta.paired()
    await chan.disconnect(remote=False)
    assert not chan.enrolled() and not beta.paired() and not any(folder.iterdir())
    assert await general.lookup()==first and await device.lookup() is None
    await general.clear()
    assert await general.lookup() is None


def gui():
    # Controlled view state, never a session issuer or a release.
    from gi.repository import GLib
    import ui
    from gi.repository import Adw,Gtk
    Gtk.init()
    app=Adw.Application(application_id="os.ming.TestUpdateView")
    app.register()
    window=ui.Center(app)
    window.present()
    checks=[]

    def pump():
        end=time.monotonic()+.7
        while time.monotonic()<end:
            GLib.MainContext.default().iteration(False)
            time.sleep(.005)

    def snap(label):
        pump()
        assert 400<=window.get_width()<=1024 and window.get_height()<=768
        subprocess.run(["import","-window","root",str(OUT/(label+".png"))],check=True,timeout=5)
        checks.append(label)

    snap("unpaired")
    with patch.object(beta,"paired",return_value=True):
        window.beta.receive("check",{"status":"available","version":"27.0.0-rc.3","size":int(SIZE),
            "checksum":DIGEST,"ready":False,"downloaded":10737418})
        snap("simulated-ready")
        window.beta.download=True
        window.beta.refresh()
        snap("simulated-resume")
    window.beta.reset()
    assert window.beta.info is None
    window.close()
    return checks


if __name__=="__main__":
    OUT.mkdir(mode=0o700)
    asyncio.run(independent())
    cases=gui()
    report={"scope":"Debian 13 isolated session, real Secret Service, simulated GUI states",
            "separate_records":True,"clear_only_beta":True,"screens":cases,"external_requests":False,
            "installation":False,"ok":True,"simulation":True,
            "source_run":RUN,"source":SOURCE,"candidate_bytes":int(SIZE),"candidate_sha256":DIGEST}
    (OUT/"report.json").write_text(json.dumps(report,indent=2))
    print(json.dumps(report))
