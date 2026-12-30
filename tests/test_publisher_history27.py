import runpy
from pathlib import Path
import unittest
from unittest.mock import patch

root=Path(__file__).resolve().parents[1]
lab=runpy.run_path(str(root/"tools/qa/publisher27/history_review.py"))


class History(unittest.TestCase):
    def test_publisher_must_match(self):
        for app,(name,domain,license_id,series) in lab["PINS"].items():
            ref="app/"+app+"/x86_64/stable"
            row=dict(id=app,type="desktop-application",is_eol=False,developer_name=name,
                     project_license=license_id,is_free_license=license_id=="AGPL-3.0-only",
                     metadata={"flathub::verification::verified":True,"flathub::verification::website":domain,
                               "flathub::verification::method":"website"},
                     bundle=dict(value=ref,type="flatpak",runtime="org.freedesktop.Platform/x86_64/"+series))
            self.assertEqual(lab["publisher"](app,row),ref)
            for delta in (dict(is_eol=True),dict(id="wrong"),dict(project_license="changed"),
                          dict(metadata=dict(row["metadata"],**{"flathub::verification::verified":1})),
                          dict(bundle=dict(row["bundle"],value="app/other/x86_64/stable"))):
                with self.assertRaises(ValueError):
                    lab["publisher"](app,dict(row,**delta))

    def test_policy_hash_and_no_raw_export(self):
        name="net.xmind.XMind"
        text="[Application]\nname="+name+"\nruntime=org.freedesktop.Platform/x86_64/25.08\n[Context]\nshared=network;\nfilesystems=home;/run/media;private-example;\nsockets=pulseaudio;\n"
        x=lab["permissions"](text,name)
        self.assertTrue(x["network"] and x["home"] and x["audio"] and x["external_media"])
        self.assertNotIn("private-example",str(x))
        y=lab["permissions"](text+"[Session Bus Policy]\norg.test=own\n",name)
        self.assertNotEqual(x["policy_sha256"],y["policy_sha256"])
        with self.assertRaises(ValueError):
            lab["permissions"](text,"other")

    def test_cli_options_and_redacted_failure(self):
        with patch.object(lab["subprocess"],"run") as proc:
            proc.return_value.returncode=1
            proc.return_value.stderr=b"Unknown option --PRIVATE_VALUE"
            with self.assertRaises(lab["FlatpakError"]) as exc:
                lab["run"]("remote-info","--show-parent","example")
            self.assertEqual(lab["stopped"](exc.exception),"remote-info-option")
            self.assertEqual(proc.call_args.args[0][:3],["/usr/bin/flatpak","remote-info","--user"])
        self.assertIn('run("remote-add","--no-use-for-deps"',(root/"tools/qa/publisher27/history_review.py").read_text())

    def test_never_install_or_run(self):
        with patch.object(lab["subprocess"],"run") as proc:
            for action in ("install","run","update","override","uninstall","remote-modify"):
                with self.assertRaises(ValueError):
                    lab["run"](action)
            proc.assert_not_called()
        with self.assertRaises(ValueError):
            lab["main"]()
