"""Read-only package inspection, compile only; no device, module load or sign."""
import hashlib
import json
import re
import subprocess
import tarfile
from pathlib import Path

KERNEL = "6.12.124+deb13-amd64"
PIN = "7c5aba2de97922719076e11e1ab63cb0125c2aa8c7e3297881237190830083a3"
PROOF = Path("/proof")
WORK = Path("/work")
NAMES = {"rtl8xxxu","rtl8192cu","rtw88_8821cu","rtw88_8822bu","rtw88_8822cu",
         "mt7601u","mt76x0u","mt76x2u","mt7921u","ath9k_htc","carl9170",
         "brcmfmac","mwifiex_usb","libertas_usb","usb8xxx","zd1211rw","rt2800usb"}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def field(path, name):
    return subprocess.check_output(["/usr/sbin/modinfo", "-F", name, str(path)], text=True).splitlines()


def firmware_exists(name):
    return any((Path("/usr/lib/firmware") / (name + suffix)).is_file()
               for suffix in ("",".xz",".zst"))


def inventory():
    package, = Path("/inventory").glob("linux-image-*.deb")
    observed = {name: {"module_present": False} for name in sorted(NAMES)}
    sources = WORK / "official-module-samples"
    sources.mkdir()
    proc = subprocess.Popen(["dpkg-deb", "--fsys-tarfile", str(package)], stdout=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            for member in tar:
                if not member.isfile() or "/kernel/drivers/net/wireless/" not in member.name:
                    continue
                basename = Path(member.name).name
                name = re.split(r"\.ko(?:\.|$)", basename)[0].replace("-", "_")
                if name not in NAMES:
                    continue
                path = sources / basename
                contents = tar.extractfile(member).read(4 * 1024**2)
                assert len(contents) == member.size and not path.exists()
                path.write_bytes(contents)
                requests = field(path, "firmware")
                observed[name] = dict(module_present=True, sha256=digest(path),
                    usb_aliases=[alias for alias in field(path,"alias") if alias.startswith("usb:")],
                    firmware_exact_paths_present={f: firmware_exists(f) for f in requests},
                    vermagic=field(path,"vermagic"), signer=field(path,"signer"))
                assert observed[name]["vermagic"][0].split()[0] == KERNEL
        assert proc.wait() == 0
    finally:
        if proc.poll() is None:
            proc.terminate()
    assert all(observed[name]["module_present"] for name in ("rtl8xxxu","mt7601u","mt76x2u"))
    (PROOF/"debian-usb-inventory.json").write_text(json.dumps(
        {"kernel":KERNEL,"kernel_deb_sha256":digest(package),
         "packages":Path("/inventory/versions.tsv").read_text().splitlines(),
         "modules":observed,"physical_wifi_tested":False},indent=2)+"\n")


def compile_driver():
    vendor = WORK/"vendor.deb"
    assert digest(vendor)==PIN
    root=WORK/"source"
    root.mkdir()
    subprocess.run(["dpkg-deb","-x",str(vendor),str(root)],check=True)
    source, = (root/"usr/src").glob("aic8800-usb-*")
    driver=source/"USB/driver_fw/drivers"
    wifi=driver/"aic8800"
    bt=driver/"aic_btusb"
    for where in (wifi,bt):
        assert not any(p.suffix in {".ko",".o",".a",".so"} for p in where.rglob("*") if p.is_file())
    kernel_dir=Path("/usr/src")/("linux-headers-"+KERNEL)
    for directory in (wifi,bt):
        subprocess.run(["make","-j2","-C",str(kernel_dir),"M="+str(directory),"modules"],check=True,timeout=240)
    result={}
    for relative in ("aic8800/aic_load_fw/aic_load_fw.ko","aic8800/aic8800_fdrv/aic8800_fdrv.ko","aic_btusb/aic_btusb.ko"):
        path=driver/relative
        magic=field(path,"vermagic")
        assert magic and magic[0].split()[0]==KERNEL
        aliases=[alias for alias in field(path,"alias") if alias.startswith("usb:")]
        result[path.stem]={"sha256":digest(path),"vermagic":magic,
                           "aliases":aliases,"signer":field(path,"signer"),"license":field(path,"license")}
    (PROOF/"result.json").write_text(json.dumps(dict(compiled=True,kernel=KERNEL,pinned_source_deb_sha256=PIN,
          modules=result,module_loaded=False,rf_hardware_tested=False,vendor_firmware_included=False,
          module_signed_for_release=False),indent=2)+"\n")


inventory()
compile_driver()
