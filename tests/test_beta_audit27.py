"""Host-side synthetic inventory checks. No ISO, private key, VM or network."""
import hashlib
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT/"tools/qa/beta-audit27"
sys.path.insert(0,str(TOOLS))
import audit
sys.path.pop(0)


def receipt():
    return dict(build_id="2700-release-"+"a"*12+"-20261228T053314Z",version="27.0.0",
                source_commit="a"*40,profile="release-candidate",release_eligible=True,architecture="amd64",
                xiahai_included=False,iso_sha256="b"*64,iso_size=1858846720)


def test_pin_requires_candidate_and_exact_artifact_identity():
    build=receipt()
    args=("52232460235","a"*40,"b"*64,"1858846720")
    audit.pin_receipt(build,*args)
    for change in (dict(release_eligible=1),dict(release_eligible=False),dict(profile="vm-test"),
                   dict(xiahai_included=True),dict(version="27.0.0-rc.2"),dict(architecture="arm64"),
                   dict(source_commit="c"*40),dict(iso_sha256="c"*64),dict(iso_size=1),
                   dict(build_id=build["build_id"].replace("release","rc3"))):
        with pytest.raises(audit.AuditError):
            audit.pin_receipt(dict(build,**change),*args)
    with pytest.raises(audit.AuditError):
        audit.pin_receipt(build,*args[:-1],"01858846720")


def test_listing_keeps_virtual_absolute_and_relative_symlinks():
    listing = b"""drwxr-xr-x 0/0 52 2026-12-28 05:51 squashfs-root
drwxr-xr-x 0/0 40 2026-12-28 05:51 squashfs-root/usr
-rwxr-xr-x 0/0 42 2026-12-28 05:51 squashfs-root/usr/bin/ming-app
lrwxrwxrwx 0/0 15 2026-12-28 05:51 squashfs-root/usr/bin/start -> ./ming-app
lrwxrwxrwx 0/0 20 2026-12-28 05:51 squashfs-root/usr/local/bin/start -> /usr/bin/ming-app
-rwsr-xr-x 0/0 55 2026-12-28 05:51 squashfs-root/usr/bin/chrome-sandbox
crw-rw-rw- 0/0 1, 3 2026-12-28 05:51 squashfs-root/dev/null
-rw-r--r-- 0/0 7 2026-12-28 05:51 squashfs-root/usr/share/file with spaces
"""
    entries=audit.parse_listing(listing)
    fs=audit.Squash.__new__(audit.Squash)
    fs.entries=entries
    assert fs.regular("usr/bin/start")[0]=="usr/bin/ming-app"
    assert fs.regular("usr/local/bin/start")[0]=="usr/bin/ming-app"
    assert fs.regular("usr/bin/chrome-sandbox")[1].mode=="-rwsr-xr-x"
    assert entries["usr/share/file with spaces"].size==7
    with pytest.raises(audit.AuditError):
        fs.regular("dev/null")
    fs.entries["usr/bin/escape"]=audit.Entry("lrwxrwxrwx",0,0,1,"../../../tmp/escape")
    with pytest.raises(audit.AuditError):
        fs.regular("usr/bin/escape")
    with pytest.raises(audit.AuditError):
        audit.parse_listing(listing + listing)
    with pytest.raises(audit.AuditError):
        audit.parse_listing(listing.replace(b"/usr/bin/ming-app\n",b"/../host\n",1))


def test_dpkg_and_signed_metadata_parsers():
    row,=audit.paragraphs(b"Package: ming-music\nVersion: 0.1.8+ming1-1\nArchitecture: all\nDescription: Local\n More\n")
    assert audit.package_identity(row)==("ming-music","0.1.8+ming1-1","all")
    with pytest.raises(audit.AuditError):
        audit.paragraphs(b"Package: a\nPackage: b\n")
    digest="b"*64
    release=("Origin: Ming OS Image\nSHA256:\n "+digest+" 123 ./Packages\nSHA512:\n ignored\n").encode()
    assert audit.release_sha256(release)=={"Packages":(digest,123)}
    signed=(b"-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n"+release+
            b"-----BEGIN PGP SIGNATURE-----\nsynthetic parser fixture\n-----END PGP SIGNATURE-----\n")
    assert audit.clearsigned_payload(signed)==release
    with pytest.raises(audit.AuditError):
        audit.release_sha256(release.replace(b"./Packages",b"../Packages"))


def test_npm_metadata_filters_non_license_free_text_and_paths():
    raw=json.dumps({"name":"@example/utility","version":"1.2.3","license":"(MIT OR Apache-2.0)",
                    "author":{"email":"synthetic@example.invalid"},"homepage":"https://example.invalid"}).encode()
    record=audit.npm_record(raw,True)
    assert record==dict(name="@example/utility",version="1.2.3",license="(MIT OR Apache-2.0)",
                        license_declared=True,notice_present=True)
    raw=json.dumps({"name":"example","version":"1.0.0","license":"SEE LICENSE IN /home/private/key"}).encode()
    assert audit.npm_record(raw,False)["license"]=="unrecognized-or-absent"
    with pytest.raises(audit.AuditError):
        audit.npm_record(b'{"name":"../../private","version":"1.0.0"}',False)


def test_security_summary_never_includes_account_or_private_key_material(tmp_path):
    source=tmp_path.resolve()
    keys=source/"assets/trusted-keys"
    keys.mkdir(parents=True)
    for key in ("ota-release.minisign.pub","ming-tea-update-public.pem"):
        (keys/key).write_bytes((ROOT/"assets/trusted-keys"/key).read_bytes())
    tea_hash=hashlib.sha256((keys/"ming-tea-update-public.pem").read_bytes()).hexdigest()
    data={"etc/passwd":b"root:x:0:0:root:/root:/bin/bash\n"+b"\n".join(
              ("service%d:x:%d:1::/var/empty:/usr/sbin/nologin"%(i,i+1)).encode() for i in range(8))+b"\n",
          "etc/shadow":b"root:!:1:0:99999:7:::\n","etc/machine-id":b"",
          "etc/ssl/private/ssl-cert-snakeoil.key":b"synthetic-key-sentinel",
          "etc/ssl/certs/ssl-cert-snakeoil.pem":b"synthetic-cert-sentinel",
          "usr/share/keyrings/debian-archive-keyring.gpg":b"synthetic-public-keyring"}
    class FS:
        entries={p:audit.Entry("-rw-r--r--",0,0,len(v)) for p,v in data.items()}
        def cat(self,p,*args):
            return data[p]
        def digest(self,p):
            if p.startswith("etc/ming-update/"):
                return audit.KEY
            if p.endswith("release-public.pem"):
                return tea_hash
            return "49dfc2d391822e0e50ac9d79b94ff2b5a4ebebff9939cea056733fef01b9baa4"
        def regular(self,p):
            return p,self.entries[p]
    result, errors=audit.inspect_security(FS(),source)
    assert result["snakeoil_private_key_present"] and result["unexpected_private_key_files"]==1
    assert errors==["unexpected-private-key"]
    text=json.dumps(result)
    assert "sentinel" not in text and "service0" not in text and "root:!:1" not in text
    assert hashlib.sha256(data["etc/ssl/private/ssl-cert-snakeoil.key"]).hexdigest() not in text


def test_workflow_only_exports_fixed_filtered_reports():
    workflow=(ROOT/".github/workflows/ming-27-beta-audit.yml").read_text()
    assert "tools/qa/beta-audit27/request" in workflow and "workflow_dispatch" not in workflow
    assert "ming27-release-$SOURCE_SHA" in workflow and "--no-new-privs" in workflow
    assert "sudo unshare --net -- setpriv" in workflow and "persist-credentials: false" in workflow
    assert "MING_ORIGINAL_NETNS" in workflow and "stat -Lc" in workflow
    export=workflow.split("actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",1)[1]
    assert all("beta-audit-report/"+name in export for name in
               ("audit.json","installed-packages.json","local-packages.json","npm-components.json"))
    assert all(word not in export for word in (".iso","beta-audit-private","beta-audit-media","/*.json","*.pem"))
