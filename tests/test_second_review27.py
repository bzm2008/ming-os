"""Synthetic archive bytes only. No vendor request, install, playback or login."""
import hashlib
import io
import json
from pathlib import Path
import runpy
import struct
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tools/qa/brands27"
qa = runpy.run_path(str(HERE / "second_review.py"))


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def archive(rows):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as out:
        for name, mode, body in rows:
            member = tarfile.TarInfo(name)
            member.mode = mode
            if body is None:
                member.type = tarfile.DIRTYPE
                out.addfile(member)
            elif type(body) is str:
                member.type = tarfile.SYMTYPE
                member.linkname = body
                out.addfile(member)
            else:
                member.size = len(body)
                out.addfile(member, io.BytesIO(body))
    stream.seek(0)
    return stream


def executable(machine=62, kind=3, entry=0x400200, flags=5, stack=6, loader=b"/lib64/ld-linux-x86-64.so.2\0"):
    raw = bytearray(1024)
    raw[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HHIQQ", raw, 16, kind, machine, 1, entry, 64)
    struct.pack_into("<HHH", raw, 52, 64, 56, 3)
    struct.pack_into("<IIQQQQQQ",raw,64,1,flags,0,0x400000,0,1024,1024,4096)
    struct.pack_into("<IIQQQQQQ",raw,120,3,4,270,0,0,len(loader),len(loader),1)
    struct.pack_into("<IIQQQQQQ",raw,176,0x6474e551,stack,0,0,0,0,0,8)
    raw[270:270+len(loader)] = loader
    return bytes(raw)


def fixture(mode=0o644, binary=None):
    command="/opt/example/client --ozone-platform=x11 %U"
    desktop=("[Desktop Entry]\nName=Example\nType=Application\nExec="+command+"\n").encode()
    data = binary or executable()
    pin = dict(program="/opt/example/client", command=command, desktop="sample.desktop",
               desktop_sha256=sha(desktop), desktop_write_flag=bool(mode&0o022),
               program_bytes=len(data),program_mode="0o755")
    files = [("./",0o755,None),("./usr",0o755,None),("./usr/share",0o755,None),
             ("./usr/share/applications",0o755,None),("./opt",0o755,None),("./opt/example",0o755,None),
             ("./usr/share/applications/sample.desktop",mode,desktop),("./opt/example/client",0o755,data)]
    return pin, files


def classify(data):
    return qa["findings"]({"scripts":{},"extra_review_items":0},data)


class SecondReview(unittest.TestCase):
    def test_only_two_static_selections(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp).resolve() / "scope"
            valid = dict(brands=["qqmusic","qwenwork"], attempt=1)
            file.write_text(json.dumps(valid))
            self.assertEqual(qa["request"](file),valid)
            for bad in (dict(brands=[]),dict(brands=["qqmusic","qqmusic"]),dict(brands=["uuyc"]),
                        dict(attempt=True),dict(vm=True),dict(selector="other"),dict(mode="install")):
                file.write_text(json.dumps(dict(valid,**bad)))
                with self.assertRaises(ValueError):
                    qa["request"](file)

    def test_history_and_source_pins(self):
        source = runpy.run_path(str(HERE/"sources.py"))
        targets={"qwenwork":(52536611558,"qwen-work-cn","2.9.0-26122501",373091976,
                             "e23750c4b55018d7693baf40f979cb58a7fc27817f25ca4aa8cb6cf3e9ea2226"),
                 "qqmusic":(52556787128,"qqmusic","1.1.8",75662164,
                            "42d18d6a8c3c17414e5b6dbc0c3ac893bb2540c1c5c09ce90d241843cc593788")}
        self.assertEqual(set(qa["PINS"]),set(targets))
        for name, expected in targets.items():
            pin=qa["PINS"][name]
            self.assertEqual((pin["run"],pin["fields"]["Package"],pin["fields"]["Version"],
                              pin["bytes"],pin["sha256"]),expected)
            self.assertEqual(pin["fields"]["Architecture"],"amd64")
            self.assertEqual(pin["command"].split()[0],pin["program"])
            self.assertNotIn("?",pin["public_object"])
            qa["verify_source"](name,source)
            with self.assertRaises(ValueError):
                qa["verify_source"](name,{"STATIC":{name:(None,"https://example.invalid/",1,None)}})
        self.assertTrue(qa["PINS"]["qqmusic"]["desktop_write_flag"])
        self.assertFalse(qa["PINS"]["qwenwork"]["desktop_write_flag"])

    def test_block_before_parsing_wrong_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            file=Path(tmp).resolve()/"sample"
            file.write_bytes(b"DEMO")
            pin=dict(bytes=4,sha256=sha(b"DEMO"))
            qa["verified_bytes"](file,pin)
            file.write_bytes(b"BAD!")
            with self.assertRaises(ValueError):
                qa["verified_bytes"](file,pin)
            with self.assertRaises(ValueError):
                qa["verify_prior"]("qwenwork",file)

    def test_elf_program_headers(self):
        valid=qa["elf"](executable(),1024)
        self.assertTrue(valid["executable"])
        self.assertEqual(valid["interpreter"],"standard")
        self.assertFalse(valid["executable_stack"])
        for bad in (executable(machine=183),executable(kind=1),executable(entry=4),executable(flags=4),
                    executable(loader=b"/unexpected\0"),b"malformed",executable()[:64]):
            self.assertFalse(qa["elf"](bad,len(bad))["executable"])
        unsafe=qa["elf"](executable(flags=7,stack=7),1024)
        self.assertTrue(unsafe["executable_stack"])
        self.assertEqual(unsafe["writable_executable_segments"],1)

    def test_desktop_visibility_and_commands(self):
        pin,files=fixture()
        desktop=files[-2][2]
        self.assertTrue(qa["visible"](desktop,pin))
        for raw in (desktop+b"NoDisplay=true\n",desktop+b"Exec=/other\n",desktop+b"Path=/tmp\n",
                    desktop+b"[Desktop Action test]\nExec=other\n",desktop+b"DBusActivatable=true\n",
                    desktop.replace(b"--ozone-platform=x11",b"--no-sandbox")):
            self.assertFalse(qa["visible"](raw,pin))

    def test_group_and_world_write_are_distinct(self):
        for mode in (0o644,0o664,0o666,0o646):
            pin,files=fixture(mode)
            tree=qa["payload"](archive(files),pin)
            desktop=tree["selected"]["desktop"]
            self.assertEqual(desktop["group_writable"],bool(mode&0o020))
            self.assertEqual(desktop["world_writable"],bool(mode&0o002))
            self.assertEqual("desktop-writable" in classify(tree),bool(mode&0o022))
            self.assertEqual(tree["selected"]["program"]["parents_unlisted"],0)
            self.assertTrue(tree["selected"]["program"]["elf"]["executable"])

    def test_special_modes_parent_writable_and_fixed_risk_counts(self):
        pin,files=fixture()
        files[5]=("./opt/example",0o777,None)
        files.extend([("./opt/example/chrome-sandbox",0o4755,executable()),
                      ("./etc/apt/sources.list.d/PRIVATE.list",0o644,b"SECRET"),
                      ("./etc/cron.d/PRIVATE",0o644,b"SECRET"),
                      ("./opt/example/symlink",0o777,"/etc/sudoers")])
        tree=qa["payload"](archive(files),pin)
        self.assertEqual(tree["protected_entries"],{"sources":1,"autostart":1})
        self.assertEqual(tree["counts"]["protected_links"],1)
        self.assertEqual(tree["selected"]["program"]["unsafe_parents"],1)
        self.assertIn("special-privileges",classify(tree))
        self.assertIn("system-files",classify(tree))
        self.assertNotIn("SECRET",json.dumps(tree))
        self.assertNotIn("PRIVATE",json.dumps(tree))

    def test_refuse_ambiguous_executable_and_archive_traversal(self):
        pin,files=fixture()
        for rows in (files+[files[-1]],files+[files[1]],files+[("../tmp/other",0o644,b"")],
                     files[:-1]+[("./opt/example/client",0o755,"/other")],files[:-1]):
            with self.assertRaises(ValueError):
                qa["payload"](archive(rows),pin)

    def test_scripts_are_signals_never_source_export(self):
        raw=(b"# apt-key comment\n"
             b"chmod 4755 /opt/example/chrome-sandbox\n"
             b"systemctl enable PRIVATE.service\n"
             b"useradd PRIVATE\n"
             b"echo PRIVATE > /etc/apt/sources.list.d/PRIVATE.list\n"
             b"rm -rf \"$HOME/.config/PRIVATE\"\n"
             b"sed -i 's/example/--no-sandbox/' PRIVATE.desktop\n")
        item=qa["scripts"](archive([("postrm",0o755,raw)]),{"maintainers":{"postrm":sha(raw)}})
        signals=item["scripts"]["postrm"]["signals"]
        for key,n in (("setid_change",2),("service",3),("accounts",4),("repository",5),
                      ("state_remove",6),("sandbox_disable",7)):
            self.assertEqual(signals[key]["lines"],[n])
        self.assertNotIn("PRIVATE",json.dumps(item))
        self.assertNotIn("trust_keys",signals)
        pin,files=fixture()
        out=qa["findings"](item,qa["payload"](archive(files),pin))
        self.assertIn("uninstall-cleanup",out)
        self.assertIn("sandbox-change-reference",out)
        self.assertIn("account-or-profile-reference",out)
        self.assertIn("apt-or-key-reference",out)
        with self.assertRaises(ValueError):
            qa["scripts"](archive([("postrm",0o755,raw+b"X")]),{"maintainers":{"postrm":sha(raw)}})

    def test_execution_and_export_boundary(self):
        workflow=(ROOT/".github/workflows/ming-27-second-review.yml").read_text()
        self.assertIn("branches: [codex/ming-os-27-release]",workflow)
        self.assertIn("paths: ['tools/qa/brands27/second-request']",workflow)
        self.assertIn("--network none --read-only",workflow)
        self.assertIn("--security-opt=no-new-privileges --cap-drop=ALL",workflow)
        self.assertIn(":/packet:ro",workflow)
        self.assertIn(".vm_admitted==false",workflow)
        self.assertIn(".manual_review_required==true",workflow)
        self.assertEqual(workflow.count("GH_TOKEN:"),1)
        self.assertEqual(workflow.count("persist-credentials: false"),2)
        export=workflow.split("uses: actions/upload-artifact@")[1]
        self.assertIn("path: ${{ runner.temp }}/second-review.json",export)
        for forbidden in ("workflow_dispatch","sudo ","qemu-system","dpkg -i"," --install ","eval("):
            self.assertNotIn(forbidden,workflow)
        for forbidden in ("/packet","official.deb","static-output",".tar","/prior"):
            self.assertNotIn(forbidden,export)
        with self.assertRaises(ValueError):
            qa["inspect"]("qqmusic")


if __name__=="__main__":
    unittest.main()
