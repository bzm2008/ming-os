"""Synthetic readelf output, no package acquisition or execution."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/qa/portable-abi27"))
import abi
sys.path.pop(0)


ELF = """ELF Header:
Dynamic section at offset 0x300 contains 3 entries:
 0x0000000000000001 (NEEDED)             Shared library: [libc.so.6]
 0x0000000000000001 (NEEDED)             Shared library: [libstdc++.so.6]
 0x000000000000000e (SONAME)             Library soname: [libtest.so.2]
 0x000000000000001d (RUNPATH)            Library runpath: [$ORIGIN/../lib:/home/redacted]
Version symbols section '.gnu.version' contains 4 entries:
  004:   3 (GLIBC_9.99)  4 (CXXABI_8.88)
Version definition section '.gnu.version_d' contains 1 entry:
  0x001c: Rev: 1  Flags: none  Index: 2  Cnt: 1  Name: GLIBCXX_3.4.88
Version needs section '.gnu.version_r' contains 2 entries:
  000000: Version: 1  File: libstdc++.so.6  Cnt: 3
  0x0010:   Name: GLIBCXX_3.4.9  Flags: none  Version: 5
  0x0020:   Name: GLIBCXX_3.4.10  Flags: none  Version: 4
  0x0030:   Name: CXXABI_1.3.8  Flags: none  Version: 3
  0x0040: Version: 1  File: libc.so.6  Cnt: 3
  0x0050:   Name: GLIBC_2.3  Flags: none  Version: 7
  0x0060:   Name: GLIBC_2.20  Flags: none  Version: 6
  0x0070:   Name: GLIBC_2.98  Flags: WEAK  Version: 2
"""


class StaticABI(unittest.TestCase):
    def test_pin_only_and_no_host_fetch(self):
        req = {"app": "saber", "iso_run": 52569625288, "attempt": 1}
        abi.select(req)
        for bad in (dict(app="other"), dict(url="https://elsewhere.invalid/"), dict(iso_run=7), dict(attempt=True)):
            with self.assertRaises(abi.scope.static.Refused):
                abi.select(dict(req, **bad))
        with patch.dict(abi.os.environ, {}, clear=True), self.assertRaises(abi.scope.static.Refused):
            abi.retrieve(ROOT)
        self.assertEqual(abi.scope.plan("fuse", abi.COMMIT)["old"]["tag"], "v1.37.2")

    def test_local_release_and_external_link_targets_never_followed(self):
        abi.select({"app":"localsend","iso_run":52569625288,"attempt":1})
        release = abi.pinned_plan("localsend")
        self.assertEqual(release["repository"],"localsend/localsend")
        self.assertEqual(release["new"]["main_path"],"localsend_app")
        self.assertNotEqual(release["old"]["executable_sha256"],release["new"]["executable_sha256"])
        link = lambda to:NS(mode="lrwxrwxrwx",link=to)
        rows=abi.external_links({"app/data":link("../internal"),"share/static":link("/usr/share/doc"),
                                 "lib/alias":link("../../host"),"AppRun":NS(mode="-rwxr-xr-x")})
        self.assertEqual(rows,[dict(path="lib/alias",target="../../host",absolute=False),
                              dict(path="share/static",target="/usr/share/doc",absolute=True)])
        with self.assertRaises(abi.scope.static.Refused):
            abi.external_links({"link":link("/path?private=x")})

    def test_ghost_plan_binds_static_proof_and_release_08_only(self):
        req = {"app": "ghost-downloader", "iso_run": 52569625288, "attempt": 1}
        abi.select(req)
        with self.assertRaises(abi.scope.static.Refused):
            abi.select(dict(req, iso_run=52700667508))
        plan = abi.pinned_plan("ghost-downloader")
        self.assertEqual(plan["repository"], "XiaoYouChR/Ghost-Downloader-3")
        self.assertEqual(abi.GHOST_STATIC_RUN, 52703949012)
        self.assertEqual(plan["old"]["tag"], "v4.7.1")
        self.assertEqual(plan["new"]["tag"], "v4.7.3")
        self.assertEqual(plan["old"]["executable_sha256"], "2b796fb75f8f30baad011a10c72c28db2fef5ca03278d3ed30bdc5294aba3844")
        self.assertEqual(plan["new"]["executable_sha256"], "b42490b7ded1db209bd845aebe9afc5513e9e5961c14e8f4dfc253b50a2e8e86")
        for stage in ("old", "new"):
            pin = plan[stage]
            self.assertEqual(pin["main_path"], abi.GHOST_MAIN)
            self.assertEqual(pin["static_signals"], abi.GHOST_SIGNALS[stage])
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "ghost-downloader-audit.json").write_bytes(b"{}")
            with patch.object(abi, "HERE", folder), self.assertRaisesRegex(abi.scope.static.Refused, "ghost-static-identity"):
                abi.pinned_plan("ghost-downloader")

    def test_ghost_direct_entry_and_exact_elf_identity(self):
        image = b"\x7fELF" + b"x" * 60
        files = {abi.GHOST_MAIN: image, "usr/lib/no-extension": image}
        entries = {k: NS(mode="-rwxr-xr-x", size=len(v)) for k, v in files.items()}
        entries["AppRun"] = NS(mode="lrwxrwxrwx", link=abi.GHOST_MAIN)
        fake = NS(lstat=lambda: NS(st_mode=0o100400, st_uid=abi.os.getuid(), st_nlink=1, st_size=50))
        pin = dict(size=50, sha256="pinned", main_path=abi.GHOST_MAIN, executable_sha256="expected")

        def record(name, data):
            self.assertEqual(data, image)
            return dict(path=name, machine=62, bits=64, requires_max={}, sha256="expected")

        with patch.object(abi, "digest", return_value="pinned"), patch.object(abi, "elf", record), \
                patch.object(abi.pair, "image_offset", return_value=(64, image)), \
                patch.object(abi, "listing", return_value=(entries, files.__getitem__)):
            row = abi.scan_image(fake, pin, None, None)
            self.assertEqual(row["main"], abi.GHOST_MAIN)
            self.assertEqual(row["regular_members_checked"], 2)
            self.assertEqual(row["elf_count"], 3)
            with self.assertRaisesRegex(abi.scope.static.Refused, "app-run"):
                abi.scan_image(fake, dict(pin, executable_sha256="unexpected"), None, None)
            entries["AppRun"].link = "usr/lib/no-extension"
            with self.assertRaisesRegex(abi.scope.static.Refused, "entry"):
                abi.scan_image(fake, pin, None, None)

    def test_needs_defines_weak_and_search_paths_are_separate(self):
        row = abi.parse_readelf(ELF)
        self.assertEqual(row["needed"], ["libc.so.6", "libstdc++.so.6"])
        self.assertEqual(row["soname"], "libtest.so.2")
        self.assertEqual(row["requires_max"], {"GLIBCXX": "GLIBCXX_3.4.10", "GLIBC": "GLIBC_2.20",
                                               "CXXABI": "CXXABI_1.3.8"})
        self.assertEqual(row["provides_max"], {"GLIBCXX": "GLIBCXX_3.4.88"})
        self.assertEqual(row["weak"], {"libc.so.6": ["GLIBC_2.98"]})
        self.assertEqual(row["search"], [["RUNPATH", "$ORIGIN/../lib"], ["RUNPATH", "other"]])
        self.assertNotIn("redacted", str(row))
        for bad in (ELF.replace("[libc.so.6]", "[../x]"), "Version needs section\nName: GLIBC_9.99"):
            with self.assertRaises(abi.scope.static.Refused):
                abi.parse_readelf(bad)

    def test_exact_version_set_and_ambiguous_provider(self):
        source = dict(abi.parse_readelf(ELF), path="usr/bin/app", machine=62, bits=64)
        empty = dict(providers=[])
        image = dict(objects=[source])
        gaps = abi.compare(image, empty)
        self.assertEqual(len(gaps), 2)
        self.assertTrue(all(g["issue"] == "no-provider-in-checked-paths" for g in gaps))
        # Numerically newer exports cannot stand in for a missing version node.
        location = "usr/lib/libc.so.6"
        system = dict(providers=[dict(path=location, aliases=["libc.so.6"], exports=["GLIBC_2.3", "GLIBC_2.30"])])
        first = abi.compare(image, system)[0]
        self.assertEqual(first["issue"], "versions-not-provided")
        self.assertEqual(first["missing_from_os"][location], ["GLIBC_2.20"])
        bundle = dict(abi.parse_readelf(""), path=location, machine=62, bits=64, soname="libc.so.6",
                      exports=["GLIBC_2.3", "GLIBC_2.20"])
        image["objects"].append(bundle)
        self.assertEqual(abi.compare(image, system)[0]["issue"], "provider-choice")
        system["providers"][0]["exports"].append("GLIBC_2.20")
        self.assertEqual([g["library"] for g in abi.compare(image, system)], ["libstdc++.so.6"])

    def test_canonical_system_symlinks_do_not_touch_host(self):
        entries = {"usr/lib64/ld.so": NS(mode="lrwxrwxrwx", link="/lib/x86_64-linux-gnu/ld.so"),
                   "usr/lib/x86_64-linux-gnu/ld.so": NS(mode="-rwxr-xr-x")}
        self.assertEqual(abi.root_path(entries, "usr/lib64/ld.so"), "usr/lib/x86_64-linux-gnu/ld.so")
        entries["usr/lib64/ld.so"].link = "../lib64/ld.so"
        with self.assertRaises(abi.scope.static.Refused):
            abi.root_path(entries, "usr/lib64/ld.so")

    def test_all_members_even_no_suffix_and_runtime_are_checked(self):
        image = b"\x7fELF" + b"x" * 60
        files = {"usr/bin/saber": image, "usr/lib/no-extension": image, "icon.so": b"not an ELF"}
        entries = {k: NS(mode="-rwxr-xr-x", size=len(v)) for k, v in files.items()}
        entries["AppRun"] = NS(mode="lrwxrwxrwx", link="usr/bin/saber")
        fake = NS(lstat=lambda: NS(st_mode=0o100400, st_uid=abi.os.getuid(), st_nlink=1, st_size=50))
        inspected = []
        def record(name, data):
            inspected.append(name)
            self.assertEqual(data, image)
            return dict(path=name, machine=62, requires_max={}, sha256="expected")
        with patch.object(abi, "digest", return_value="pinned"), patch.object(abi, "elf", record), \
                patch.object(abi.pair, "image_offset", return_value=(64, image)), \
                patch.object(abi, "listing", return_value=(entries, files.__getitem__)):
            row = abi.scan_image(fake, dict(size=50, sha256="pinned", executable_sha256="expected"), None, None)
        self.assertEqual(inspected, ["@runtime", "usr/bin/saber", "usr/lib/no-extension"])
        self.assertEqual(row["regular_members_checked"], 3)

    def test_offline_noexec_and_no_dynamic_loading(self):
        flow = (ROOT / ".github/workflows/ming-27-portable-abi.yml").read_text()
        for flag in ("tools/qa/portable-abi27/request.json", "--user", "--network=none", "--read-only",
                     "--cap-drop=ALL", "noexec", "persist-credentials: false", "saber-abi.json", "ghost-downloader-abi.json"):
            self.assertIn(flag, flow)
        self.assertEqual(flow.count("github.token"), 1)
        self.assertNotIn("workflow_dispatch", flow)
        source = Path(abi.__file__).read_text()
        self.assertNotIn("ldd", source)
        self.assertIn("/usr/bin/readelf", source)
