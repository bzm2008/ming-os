"""Synthetic archive and metadata fixtures. No acquisition or vendor execution."""
import hashlib
import io
import json
from pathlib import Path
import runpy
import struct
import sys
import tarfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/qa/feishu-compare27"
with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    for name in ("sources", "second_review", "tencentdocs_secondary", "kylin_snapshot"):
        sys.modules.pop(name, None)
    lab = runpy.run_path(str(TOOL / "audit.py"))


def packet(*members):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as archive:
        for name, body, mode, uid, kind in members:
            member = tarfile.TarInfo(name)
            member.mode = mode
            member.uid = uid
            member.type = kind
            if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                member.linkname = body.decode("ascii")
                archive.addfile(member)
            else:
                member.size = len(body)
                archive.addfile(member, io.BytesIO(body))
    out.seek(0)
    return out


def regular(name, body=b"synthetic", mode=0o755, uid=0):
    return (name, body, mode, uid, tarfile.REGTYPE)


def directory(name, mode=0o755, uid=0):
    return (name, b"", mode, uid, tarfile.DIRTYPE)


def link(name, target):
    return (name, target.encode(), 0o777, 0, tarfile.SYMTYPE)


def elf():
    """An ELF header with one load segment, never a runnable test program."""
    header = bytearray(128)
    header[:16] = b"\x7fELF\x02\x01\x01" + bytes(9)
    struct.pack_into("<HHIQQ", header, 16, 3, 62, 1, 64, 64)
    struct.pack_into("<HHH", header, 52, 64, 56, 1)
    struct.pack_into("<IIQQQQQQ", header, 64, 1, 5, 0, 0, 0, len(header), len(header), 4096)
    return bytes(header)


def desktop():
    return ("[Desktop Entry]\nType=Application\nName=Example\nExec=" + lab["ENTRY"] + " %U\n").encode()


class FeishuCompare(unittest.TestCase):
    def test_pins_and_local_guard(self):
        lab["lock"]()
        with patch.dict(lab["sources"].REVIEWED, {lab["OLD"]: "f" * 64}), self.assertRaises(ValueError):
            lab["lock"]()
        with patch.dict(lab["sources"].REVIEWED, {lab["NEW"]: "f" * 64}), self.assertRaises(ValueError):
            lab["lock"]()
        with patch.dict("os.environ", {}, clear=True), self.assertRaises(ValueError):
            lab["retrieve"]()
        if sys.platform != "linux":
            with self.assertRaises(ValueError):
                lab["offline"]()

    def test_real_selector_validation_on_synthetic_responses(self):
        src = lab["sources"]
        data = dict(code=0, data=dict(version_number="Linux-x64-deb@V8.4.23",
                    hash="4e52660e001fb4aaf1f6f53bce493342",
                    download_link=lab["OBJECT"].replace("lf26-", "lf3-") + "?fixture=synthetic"))
        url, expected, size, publisher_sha = src.release(lab["NEW"], read=lambda _: json.dumps(data))
        self.assertTrue(url.startswith(expected + "?"))
        self.assertIn("lf3-ug-sign.feishucdn.com", expected)
        self.assertEqual(size, 434777920)
        self.assertIsNone(publisher_sha)
        for bad in (lab["OBJECT"].replace("lf26-", "lf999-"), lab["OBJECT"].replace("8.4.23", "8.4.24")):
            data["data"]["download_link"] = bad
            with self.assertRaises(ValueError):
                src.release(lab["NEW"], read=lambda _: json.dumps(data))

    def test_source_provenance_rejects_claimed_signature_or_wrong_host(self):
        common = dict(download_verified=True, project_pin_checked=True, publisher_digest_checked=False,
                      primary_signature_verified=False, publisher_sha256=None)
        old = dict(common, host="archive2.kylinos.cn", **{k: lab["ARCHIVES"]["old"][k] for k in ("sha256", "bytes")},
                   source_index_sha256=lab["INDEX"], verification_run=lab["OLD_INDEX_RUN"],
                   source_kind="other-distribution-reference", independently_trusted=False,
                   store_direct_install=False, authorized_for_redistribution=False)
        new = dict(common, host="lf3-ug-sign.feishucdn.com",
                   **{k: lab["ARCHIVES"]["new"][k] for k in ("sha256", "bytes")})
        lab["check_source"]("old", old)
        lab["check_source"]("new", new)
        for label, report, changed in (
            ("old", old, dict(source_index_sha256="0" * 64)),
            ("old", old, dict(independently_trusted=True)),
            ("new", new, dict(host="example.invalid")),
            ("new", new, dict(primary_signature_verified=True)),
        ):
            with self.assertRaises(ValueError):
                lab["check_source"](label, dict(report, **changed))

    def test_static_script_categories_and_condition_lines_without_source(self):
        raw = b"""#!/bin/sh
# curl SHOULD_NOT_BE_EXPORTED
if [ "$1" = upgrade ]; then
  for u in $(getent passwd); do
    rm -rf "$HOME/PRIVATE_SAMPLE_DATA"
    killall feishu
    mktemp /tmp/PRIVATE_SAMPLE_TMP
    sudo sh /tmp/PRIVATE_SAMPLE_TMP
    curl https://example.invalid/PRIVATE_SAMPLE_URL
    /opt/bytedance/feishu/feishu --type=deploy
  done
fi
"""
        result = lab["line_evidence"](raw)
        for label, lines in (("home", [5]), ("multi_user_scope", [4]),
                             ("remove", [5]), ("process_stop", [6]), ("temporary_files", [7, 8]),
                             ("authorization", [8]), ("downloader", [9]), ("plugin", [10])):
            self.assertEqual(result["feishu_references"][label]["lines"], lines)
        self.assertEqual(result["condition_markers"]["dpkg_argument"]["lines"], [3])
        self.assertEqual(result["condition_markers"]["upgrade"]["lines"], [3])
        self.assertIn(4, result["condition_markers"]["loop"]["lines"])
        self.assertTrue(result["conditions_are_lexical_only"])
        serialized = json.dumps(result)
        for secret in ("PRIVATE_SAMPLE_DATA", "PRIVATE_SAMPLE_TMP", "PRIVATE_SAMPLE_URL", "SHOULD_NOT_BE_EXPORTED"):
            self.assertNotIn(secret, serialized)

    def test_branch_summary_retains_only_context_not_operands(self):
        module = runpy.run_path(str(TOOL/"branches.py"))
        raw = b'if [ "$1" = remove ]; then\nrm -rf "$HOME/PRIVATE"\nfi\n'
        def node(kind, start, end, line, **extra):
            return dict(Type=kind, Pos=dict(Line=line,Offset=start), End=dict(Offset=end),**extra)
        cmd = node("CallExpr",raw.index(b"rm -"),raw.index(b"\nfi"),2,
                   Args=[dict(Parts=[dict(Type="Lit",Value="rm")]),dict(Parts=[dict(Type="Lit",Value="PRIVATE")])])
        tree = node("IfClause",0,len(raw),1,Cond=[node("Stmt",3,raw.index(b";"),1)],Then=[cmd])
        result = module["branch_summary"](raw,tree)
        op, = result["operations"]
        self.assertEqual(op["guards"],[dict(line=1,arm="then",terms=["remove"],positional=True,existence=False)])
        self.assertTrue(op["recursive"] and op["variable_operand"])
        self.assertNotIn("PRIVATE",json.dumps(result))
        cmd["End"]["Offset"] = len(raw)+1
        with self.assertRaises(ValueError):
            module["branch_summary"](raw,tree)

    def test_control_records_and_safe_field_atoms(self):
        body = b"#!/bin/sh\nrm -f /tmp/EXAMPLE_VENDOR_LINE\n"
        ctrl = b"Package: EXAMPLE_VENDOR_CONTROL\n"
        pins = {"postinst": hashlib.sha256(body).hexdigest()}
        result = lab["control"](packet(regular("./control", ctrl, 0o644),
                                       regular("./postinst", body, 0o775, 1234),
                                       regular("./triggers", b"EXAMPLE_VENDOR_TRIGGER", 0o644)), pins)
        self.assertEqual(result["control_file"]["sha256"], hashlib.sha256(ctrl).hexdigest())
        self.assertEqual(result["scripts"]["postinst"]["uid"], 1234)
        self.assertTrue(result["scripts"]["postinst"]["group_writable"])
        self.assertEqual(result["scripts"]["postinst"]["evidence"]["feishu_references"]["remove"]["lines"], [2])
        self.assertNotIn("EXAMPLE_VENDOR", json.dumps(result))
        values = lab["field_metadata"]({"Depends": "libfoo (>= 1.2) | libbar:any, libbaz", "Installed-Size": "123",
                                        "Conflicts": "EXAMPLE_VENDOR_CONTROL"})
        self.assertEqual(values["Depends"]["groups"][0][0],
                         {"package": "libfoo", "operator": ">=", "version": "1.2"})
        self.assertEqual(values["Depends"]["groups"][0][1]["package"], "libbar:any")
        self.assertEqual(values["Installed-Size"]["kib"], 123)
        self.assertFalse(values["Conflicts"]["parsed"])
        self.assertNotIn("EXAMPLE_VENDOR", json.dumps(values))
        with self.assertRaises(ValueError):
            lab["control"](packet(regular("control", ctrl), regular("postinst", body)), {"postinst": "0"*64})

    def test_tree_links_ownership_and_optional_plugin_without_content(self):
        root = lab["ROOT"]
        secret = "PRIVATE_VENDOR_NAME"
        main = elf()
        wrapper = b"#!/bin/sh\nexec /opt/bytedance/feishu/feishu\n"
        result = lab["payload"](packet(
            directory(root[1:], mode=0o775), directory("opt/bytedance", uid=4321),
            regular(lab["DESKTOP"][1:], desktop(), mode=0o644),
            link(lab["ENTRY"][1:], lab["WRAPPER"]),
            regular(lab["WRAPPER"][1:], wrapper),
            regular(lab["MAIN"][1:], main),
            regular(lab["PLUGIN"][1:], main, mode=0o766),
            link(root[1:] + "/" + secret, "/etc/pam.d/" + secret),
            regular(root[1:] + "/example", b"PRIVATE_VENDOR_DATA", mode=0o666, uid=123),
        ))
        chosen = result["selected"]
        self.assertTrue(chosen["desktop"]["expected_entry"])
        self.assertEqual(chosen["entry"]["link"]["fixed_target"], "wrapper")
        self.assertEqual(chosen["wrapper"]["sha256"], hashlib.sha256(wrapper).hexdigest())
        self.assertTrue(chosen["main"]["elf"]["amd64"])
        self.assertEqual(chosen["main"]["sha256"], hashlib.sha256(main).hexdigest())
        self.assertTrue(chosen["deployment_plugin"]["world_writable"])
        self.assertIn(root, chosen["main"]["parent_mode_indicators"])
        self.assertEqual(result["counts"]["product_tree"]["group_writable_directories"], 1)
        self.assertEqual(result["counts"]["product_tree"]["root_group_writable_directories"], 1)
        self.assertEqual(result["counts"]["product_tree"]["nonroot_owner_writable_files"], 1)
        self.assertEqual(result["counts"]["product_tree"]["world_writable_files"], 2)
        self.assertEqual(result["counts"]["product_tree"]["links_outside_product"], 1)
        self.assertEqual(result["counts"]["product_tree"]["links_to_protected"], 1)
        self.assertIn("conference_sdk", result["fixed_targets_missing"])
        self.assertNotIn("PRIVATE_VENDOR", json.dumps(result))

    def test_metadata_comparison_reports_changes_and_not_vendor_values(self):
        def control_record(raw):
            return lab["control"](packet(regular("control", b"Private control body"),
                                  regular("postinst", raw)), {"postinst": hashlib.sha256(raw).hexdigest()})

        raw = b"#!/bin/sh\ntrue\n"
        old = dict(fields=lab["field_metadata"]({"Depends": "liba"}),
                   control=control_record(raw),
                   payload=lab["payload"](packet(regular(lab["WRAPPER"][1:], raw))))
        new = dict(fields=lab["field_metadata"]({"Depends": "libb"}),
                   control=control_record(raw + b"rm -f /tmp/EXAMPLE_PRIVATE\n"),
                   payload=lab["payload"](packet(regular(lab["WRAPPER"][1:], raw, mode=0o777))))
        delta = lab["differences"](old, new)
        self.assertEqual(delta["fields_changed"], ["Depends"])
        self.assertEqual(delta["scripts_changed"], ["postinst"])
        self.assertEqual(delta["selected_targets_changed"], ["wrapper"])
        self.assertTrue(delta["metadata_inventory_changed"])
        self.assertEqual(delta["count_delta"]["product_tree"]["world_writable_files"], 1)
        self.assertNotIn("EXAMPLE_PRIVATE", json.dumps(delta))

    def test_dpkg_control_fields_require_fixed_package_version_architecture(self):
        values = dict.fromkeys(lab["FIELDS"], "")
        values.update(Package=lab["PACKAGE"], Version=lab["ARCHIVES"]["new"]["version"], Architecture="amd64",
                      Depends="libsample", Section="PRIVATE_VENDOR_SECTION")
        out = lambda: "\t".join(values[key] for key in lab["FIELDS"]).encode()
        with patch.object(lab["subprocess"], "check_output", return_value=out()):
            report = lab["control_fields"]("new", Path("/synthetic.deb"))
            self.assertEqual(report["Depends"]["groups"][0][0]["package"], "libsample")
            self.assertNotIn("PRIVATE_VENDOR_SECTION", json.dumps(report))
        values["Version"] = "99"
        with patch.object(lab["subprocess"], "check_output", return_value=out()), self.assertRaises(ValueError):
            lab["control_fields"]("new", Path("/synthetic.deb"))

    def test_reject_unsafe_or_duplicate_archive_member_names(self):
        for data in (
            packet(regular("../example")),
            packet(regular("/example")),
            packet(regular("./example"), regular("example")),
            packet(("example", b"", 0o777, 0, tarfile.FIFOTYPE)),
        ):
            with self.assertRaises(ValueError):
                lab["payload"](data)

    def test_workflow_exports_only_report_and_has_no_manual_or_generic_trigger(self):
        text = (ROOT / ".github/workflows/ming-27-feishu-compare.yml").read_text()
        # The product branch's eventual request is the only trigger. Unit
        # tests do not require it, so they also work before that request.
        self.assertIn("paths: ['tools/qa/feishu-compare27/request']", text)
        self.assertNotIn("workflow_dispatch", text)
        self.assertNotIn("secrets.", text)
        self.assertNotIn("GH_TOKEN:", text)
        for guard in ("--network none", "--cap-drop ALL", "--read-only", "packet:/packet:ro",
                      "no-new-privileges", "persist-credentials: false", "timeout -k 10s"):
            self.assertIn(guard, text)
        self.assertIn("path: $" + "{{ runner.temp }}/feishu-static-comparison.json", text)
        self.assertNotIn("path: $" + "{{ runner.temp }}/packet", text)


if __name__ == "__main__":
    unittest.main()
