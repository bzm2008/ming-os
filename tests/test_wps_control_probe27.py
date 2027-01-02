"""No vendor bytes, browser, network, guest mount or command execution."""
import ast
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tools/qa/wps27/control_probe.py"
SPEC = importlib.util.spec_from_file_location("wps_control", SOURCE)
p = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(p)


def image():
    dirs = ["/usr", "/usr/bin", "/usr/sbin", "/etc", "/etc/alternatives", "/usr/lib",
            "/usr/local", "/usr/local/bin"]
    files = ["/usr/bin/mawk", "/usr/bin/python3.13", "/usr/lib/cache", "/usr/bin/file"]
    links = ["/bin -> usr/bin", "/sbin -> usr/sbin", "/usr/bin/python3 -> python3.13",
             "/usr/bin/awk -> /etc/alternatives/awk", "/etc/alternatives/awk -> ../../usr/bin/mawk",
             "/usr/bin/gtk-update-icon-cache -> ../lib/cache"]
    rows = []
    for mode, names in (("drwxr-xr-x", dirs), ("-rwxr-xr-x", files), ("lrwxrwxrwx", links)):
        for name in names:
            rows.append(mode + " 0/0    111 2026-12-30 10:08 squashfs-root" + name)
    return p.listing("\n".join(rows).encode())


def word(value, line):
    return {"Pos": {"Line": line}, "Parts": [dict(Type="Lit", Value=value) if isinstance(value, str) else value]}


def call(line, *args):
    return {"Type": "CallExpr", "Pos": {"Line": line}, "Args": [word(arg, line) for arg in args]}


def function(name, line, *body):
    return {"Type": "FuncDecl", "Pos": {"Line": line}, "Name": {"Value": name}, "Body": list(body)}


class ControlProbe(unittest.TestCase):
    def test_merged_usr_alternatives_relative_and_absolute(self):
        nodes = image()
        self.assertEqual(p.resolve(nodes, "/bin/awk"), ("present", "/usr/bin/mawk", 3))
        self.assertEqual(p.resolve(nodes, "/usr/bin/python3"), ("present", "/usr/bin/python3.13", 1))
        self.assertEqual(p.resolve(nodes, "/bin/gtk-update-icon-cache"), ("present", "/usr/lib/cache", 2))
        self.assertEqual(p.lookup(nodes, {"/usr/bin/mawk": {"mawk"}}, "awk")["owner"], ["mawk"])
        nodes["/usr/local"] = ("drwxrwsr-x", False, "")
        self.assertEqual(p.lookup(nodes, {}, "file")["state"], "present")
        self.assertEqual(p.lookup(nodes, {}, "FILE")["area"], "case-variant")
        self.assertEqual(p.lookup(nodes, {}, "FILE")["state"], "missing")

    def test_invalid_links_and_unsafe_precedence(self):
        nodes = image()
        nodes["/usr/bin/awk"] = ("lrwxrwxrwx", True, "awk")
        self.assertEqual(p.lookup(nodes, {}, "awk")["state"], "unresolved")
        nodes["/usr/local/bin/file"] = ("-rwxrwxrwx", True, "")
        self.assertEqual(p.lookup(nodes, {}, "file")["state"], "unsafe")
        self.assertEqual(p.lookup(nodes, {}, "/bin/file")["state"], "present")
        nodes["/usr/bin/mawk"] = ("-rw-r--r--", True, "")
        self.assertEqual(p.lookup(nodes, {}, "mawk")["state"], "non-executable")

    def test_command_position_only_and_private_data_not_exported(self):
        secret = "privateName"
        nested = {"Type": "CmdSubst", "Stmts": [call(1436, "gawk", "/home/" + secret)]}
        tree = [function(secret, 81, call(103, "printf", "file", "ignored", nested)),
                function("Second", 1440, call(1441, secret)), call(1481, "Second"),
                call(1482, "file", "--private-argument"), call(1483, "second"),
                call(1484, "/opt/" + secret), call(1487, {"Type": "ParamExp", "Param": {"Value": secret}})]
        result = p.inventory(tree, image(), {})
        first = result["external"][0]
        self.assertEqual(first["line"], 1436)
        self.assertTrue(first["substitution"])
        self.assertEqual(first["called_at"], [1441, 1481])
        self.assertEqual(first["region"], "configuration-tail")
        self.assertEqual(first["missing_tool"], "gawk")
        self.assertEqual(first["apt_hint"], "gawk")
        self.assertEqual([r["line"] for r in result["function_calls"]], [1441, 1481])
        self.assertEqual(result["unresolved"][0]["reason"], "dynamic")
        for item in (secret, "Second", "second", "/home/", "/opt/", "private-argument", "ignored"):
            self.assertNotIn(item, json.dumps(result))

    def test_wrappers_and_shell_probes(self):
        tree = [call(5, "command", "-v", "unzip"), call(7, "env", "VALUE=x", "python3"),
                call(30, "find", ".", "-exec", "uuidgen", "{}"),
                call(51, "sudo", "-u", "private", "dconf"),
                call(68, "sh", "-c", "private")]
        with patch.object(p, "parse", return_value=[call(1, "which")]) as parse:
            rows = p.inventory(tree, image(), {})["external"]
        parse.assert_called_once_with(b"private")
        self.assertFalse(any(r["line"] == 5 for r in rows))
        self.assertEqual([r.get("missing_tool") for r in rows if r["wrapped"]],
                         [None, "uuidgen", "dconf", "which"])
        self.assertNotIn("private", json.dumps(rows))

    def test_static_assignment_and_ambiguous_expansions(self):
        def assignment(value):
            return dict(call(2), Assigns=[dict(Name={"Value": "PRIVATE"}, Value=word(value, 2))])
        cmd = call(4, {"Type": "ParamExp", "Param": {"Value": "PRIVATE"}})
        result = p.inventory([assignment("gawk"), cmd], image(), {})
        self.assertTrue(result["external"][0]["assignment_hint"])
        result = p.inventory([assignment("gawk"), assignment("awk"), cmd, call(7, "awk")], image(), {})
        self.assertEqual(result["unresolved"][0]["line"], 4)

    def test_archive_exact_digest_and_single_regular_script(self):
        def archive(count, kind=tarfile.REGTYPE):
            b = io.BytesIO()
            with tarfile.open(fileobj=b, mode="w") as t:
                for _ in range(count):
                    item = tarfile.TarInfo("./postinst")
                    item.type, item.mode, item.size = kind, 0o755, len(data)
                    t.addfile(item, io.BytesIO(data))
            return b.getvalue()
        data = b"# synthetic only"
        with self.assertRaises(ValueError):
            p.control(archive(1))
        with patch.object(p, "POST_SHA", p.sha(data)):
            self.assertEqual(p.control(archive(1)), data)
            for packet in (archive(0), archive(2), archive(1, tarfile.SYMTYPE)):
                with self.assertRaises(ValueError):
                    p.control(packet)

    def test_installed_package_lists_not_host_path(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            db = root / "var/lib/dpkg"
            info = db / "info"
            info.mkdir(parents=True)
            (db / "status").write_text("".join("Package: " + name + "\nStatus: install ok installed\n\n"
                                      for name in ("coreutils", "dpkg", "bash", "file", "mawk", "python3-minimal")))
            (info / "coreutils.list").write_text("\n".join("/usr/bin/f%d" % i for i in range(120)))
            (info / "mawk:amd64.list").write_text("/bin/mawk\n")
            (info / "other.list").write_text("/bin/mawk\n")
            self.assertEqual(p.lookup(image(), p.dpkg_owners(root), "awk")["owner"], ["mawk"])

    def test_static_trigger_and_exact_artifacts(self):
        wf = (ROOT / ".github/workflows/ming-27-wps-control.yml").read_text()
        for text in (p.ISO_SHA, p.DEB_SHA, str(p.ISO_SIZE), str(p.DEB_SIZE), "52659077655",
                     "official.cjs", "branches: [codex/ming-os-27-release]",
                     "paths: ['tools/qa/wps27/control-request']", "--cap-drop=ALL", "--network none",
                     "--read-only", "--security-opt=no-new-privileges"):
            self.assertIn(text, wf)
        for text in ("workflow_dispatch", "--privileged", "pull_request", "dpkg -i", "sudo ", "--no-sandbox"):
            self.assertNotIn(text, wf)
        source = SOURCE.read_text()
        self.assertNotIn(":=", source)
        self.assertNotIn("shell=True", source)
        ast.parse(source)
