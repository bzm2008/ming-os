"""Synthetic archives, policy and redaction tests. No installer or external calls."""
import hashlib
import io
import json
from pathlib import Path
import runpy
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
qa = SimpleNamespace(**runpy.run_path(str(ROOT / "tools/qa/localbrands27/review.py")))


def archive(files):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for path, data, mode in files:
            item = tarfile.TarInfo(path)
            item.mode = mode
            if data is None:
                item.type = tarfile.DIRTYPE
                tar.addfile(item)
            else:
                item.size = len(data)
                tar.addfile(item, io.BytesIO(data))
    stream.seek(0)
    return stream


class LocalPairs(unittest.TestCase):
    def test_bounded_pairs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "request"
            for item in ({"brands": [], "attempt": 1}, {"brands":["wolai"], "attempt":True},
                         {"brands":["wolai","wolai"], "attempt":1}, {"brands":["wps"], "attempt":1},
                         {"brands":["115life-previous"],"attempt":1}, {"brands":["wolai"],"attempt":1,"url":""}):
                path.write_text(json.dumps(item))
                with self.assertRaises(ValueError):
                    qa.request(path)
            path.write_text(json.dumps(dict(brands=list(qa.BRANDS), attempt=1)))
            self.assertEqual(qa.request(path), list(qa.PINS))

    def test_fixed_https_and_crosscheck_scope(self):
        for app,pin in qa.PINS.items():
            self.assertTrue(qa.origin(app).startswith("https://"))
            self.assertNotIn("?",qa.origin(app))
            self.assertRegex(pin["sha256"],r"^[0-9a-f]{64}$")
            self.assertRegex(pin["report_sha256"],r"^[0-9a-f]{64}$")
            self.assertEqual(qa.sources.STATIC[app][3] is not None,app.startswith("brave"))
            if app.endswith("-previous"):
                self.assertNotEqual(pin["sha256"],qa.PINS[app.split("-")[0]]["sha256"])
        with patch.dict(qa.sources.STATIC, {"wolai":("","https://invalid.test",33,None)}):
            with self.assertRaises(ValueError):
                qa.origin("wolai")

    def test_tampered_prior_or_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp).resolve() / "sample"
            f.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "prior-digest"):
                qa.prior("115life",f)
            with self.assertRaisesRegex(ValueError, "archive-pin"):
                qa.shared.verified_bytes(f,dict(bytes=2,sha256="0"*64))

    def test_lines_not_text(self):
        data = (b"# wget ignored\ndpkg --compare-versions 1 lt 2\nif test purge = foo\n"
                b"rm -rf /home/fixture/.config/autostart/synthetic\nwget https://invalid.test/?SECRET\n"
                b"chmod 4755 chrome-sandbox\napt-get install sample\n")
        digest = hashlib.sha256(data).hexdigest()
        tar = archive([("postrm",data,0o755)])
        report = qa.shared.scripts(tar,dict(maintainers={"postrm":digest}))
        signals = report["scripts"]["postrm"]["signals"]
        for key, line in (("package_query",2),("purge_reference",3),("autostart_cleanup",4),
                          ("network_tool",5),("setid_change",6),("package_mutation",7)):
            self.assertEqual(signals[key]["lines"],[line])
        for text in ("SECRET","fixture","https:","synthetic"):
            self.assertNotIn(text,json.dumps(report))
        with self.assertRaisesRegex(ValueError,"maintainer-digest"):
            qa.shared.scripts(archive([("postrm",data,0o755)]),dict(maintainers={"postrm":"0"*64}))

    def test_quoted_launcher_parent_chain_and_redaction(self):
        data = b'[Desktop Entry]\nType=Application\nName=synthetic\nExec="/opt/Example" %U\n'
        desktop = "usr/share/applications/sample.desktop"
        digest = hashlib.sha256(data).hexdigest()
        pin = dict(command='"/opt/Example" %U',program="/opt/Example",trust="project-only",
                   desktop_sha256=digest,desktops={"/"+desktop:digest})
        files = [("usr",None,0o755), ("usr/share",None,0o777), (desktop,data,0o644),
                 ("opt/NOTICE.txt",b"PRIVATE",0o644),("etc/xdg/autostart/hidden.desktop",
                  b"Exec=synthetic --no-sandbox\n",0o644)]
        report = qa.supplemental(archive(files),pin)
        primary = report["entries"]["primary"]
        self.assertEqual(primary["unsafe_parents"],1)
        self.assertGreater(primary["parents_unlisted"],0)
        self.assertTrue(primary["exact_quoted_entry"])
        self.assertIn("sandbox_disable",report["extra_startup"][0]["signals"])
        self.assertEqual(len(report["license_samples"]),1)
        for text in ("PRIVATE","synthetic","/opt/","hidden.desktop"):
            self.assertNotIn(text,json.dumps(report))
        other = qa.launcher(data+b"[Desktop Action test]\nExec=synthetic\n",pin)
        self.assertEqual(other["other_commands"],1)
        self.assertFalse(other["exact_quoted_entry"])
        with self.assertRaisesRegex(ValueError,"archive-bounds"):
            qa.supplemental(archive([("../bad",b"",0o777)]),pin)
        with self.assertRaisesRegex(ValueError,"duplicate-entry"):
            qa.supplemental(archive(files+[files[2]]),pin)

    def test_only_one_literal_exec_is_strict(self):
        command=b'exec "/opt/115life/Life115" "$@"'
        good=b"#!/bin/sh\n# sample\n\n"+command+b"\n"
        result=qa.life_script(good)
        self.assertTrue(result["strict_exec_only"])
        self.assertEqual(result["exact_exec_lines"],[4])
        self.assertEqual(result["references"]["quoted_argv"]["lines"],[4])
        for raw in (good.replace(b"exec ",b""),good.replace(b'"$@"',b"$@"),
                    good.replace(b'"$@"',b'"$*"'),good.replace(b"/bin/sh",b"/usr/bin/env sh"),
                    good.replace(b"Life115",b"other"),good.replace(b"# sample",b"cd /opt/115life"),
                    good+b"exit 0\n",good+b"# \\\n",good+b"\x00",good.replace(b"\n",b"\r\n"),
                    good.replace(b"exec ",b"LD_PRELOAD=x exec "),good.replace(b"exec ",b"Exec "),
                    good.replace(b'"$@"',b'--no-sandbox "$@"')):
            self.assertFalse(qa.life_script(raw)["strict_exec_only"])
        raw=b'#!/bin/bash\nexport LD_LIBRARY_PATH=/tmp/SECRET\ncd /opt/115life\n./Life115 "$@"\n'
        info=qa.life_script(raw)
        self.assertFalse(info["strict_exec_only"])
        self.assertTrue({"loader_env","fixed_directory","relative_program","env_assignment"}<=info["references"].keys())
        self.assertNotIn("SECRET",json.dumps(info))
        self.assertNotIn("/opt/",json.dumps(info))

    def test_auxiliary_type_parent_chain_and_redaction(self):
        desktop=b'[Desktop Entry]\nType=Application\nName=Synthetic\nExec="/opt/115life/Life115" %U\n'
        name="/usr/share/applications/life115.desktop"
        sha=hashlib.sha256(desktop).hexdigest()
        pin=dict(command='"/opt/115life/Life115" %U',program="/opt/115life/Life115",trust="project-only",
                 desktop_sha256=sha,desktops={name:sha})
        files=[(".",None,0o755),("usr",None,0o755),("usr/bin",None,0o755),(name[1:],desktop,0o644)]
        wrapper=b'#!/bin/sh\nexec /opt/115life/Life115 "$@"\n'
        def scan(items):
            return qa.supplemental(archive(items),pin)["entries"]["life_auxiliary"]
        for raw,kind in ((wrapper,"script"),(b"\x7fELFSECRET","elf"),(b"SECRET\0","other-binary"),
                         (b"x"*(qa.LIFE_LIMIT+1),"large-other"),(b"","empty"),(b"SECRET","text")):
            item=("usr/bin/115life",raw,0o755)
            info=scan(files+[item])
            self.assertEqual(info["kind"],kind)
            self.assertEqual(info["strict_exec_only"],raw==wrapper)
            self.assertEqual(info["sha256"],hashlib.sha256(raw).hexdigest())
            self.assertTrue(info["parent_chain_safe"])
            self.assertEqual(set(info["parents"]),{"root","usr","bin"})
            self.assertNotIn("SECRET",json.dumps(info))
            self.assertFalse(scan(files[1:]+[item])["parent_chain_safe"])
            self.assertFalse(scan(files[:2]+[("usr/bin",None,0o777),files[-1],item])["parent_chain_safe"])
        self.assertEqual(scan(files)["kind"],"absent")
        with self.assertRaisesRegex(ValueError,"duplicate-entry"):
            scan(files+[item,item])

    def test_auxiliary_links_are_never_followed(self):
        for flag,kind in ((tarfile.SYMTYPE,"symlink"),(tarfile.LNKTYPE,"hardlink")):
            member=tarfile.TarInfo("usr/bin/115life")
            member.type=flag
            member.linkname="/private/SECRET"
            info=qa.life_auxiliary(None,member)
            self.assertEqual(info["kind"],kind)
            self.assertEqual(info["link_target"],"other")
            self.assertFalse(info["strict_exec_only"])
            self.assertNotIn("SECRET",json.dumps(info))
            self.assertNotIn("sha256",info)
            member.linkname="/opt/115life/Life115"
            self.assertEqual(qa.life_auxiliary(None,member)["link_target"],"absolute")

    def test_offline_and_ci_guards(self):
        with patch.object(qa.os, "geteuid", return_value=0):
            with self.assertRaisesRegex(ValueError, "offline-only"):
                qa.inspect("brave")
            with self.assertRaisesRegex(ValueError, "environment"):
                qa.retrieve("wolai", ROOT)
        text = (ROOT/".github/workflows/ming-27-localbrands.yml").read_text()
        for term in ("paths: ['tools/qa/localbrands27/request']", "branches: [codex/ming-os-27-release]",
                     "env -i", "--network none --read-only", "--cap-drop=ALL", "--user ", "/packet:ro",
                     "no-new-privileges", "/prior:ro", "persist-credentials: false"):
            self.assertIn(term,text)
        for term in ("workflow_dispatch","pull_request","self-hosted","--privileged","dpkg -i"):
            self.assertNotIn(term,text)


if __name__ == "__main__":
    unittest.main()
