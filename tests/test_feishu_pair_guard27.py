"""No network, third party files, or software execution."""
from pathlib import Path
from copy import deepcopy
from unittest.mock import patch
import importlib.util
import unittest

SOURCE = Path(__file__).resolve().parents[1]/'tools/qa/feishu-compare27/pair_guard.py'
spec = importlib.util.spec_from_file_location("pair_verification",SOURCE)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class PairCheck(unittest.TestCase):
    def setUp(self):
        static = {}
        for key,version in (('old','7.72.23-0'),('new','8.4.23-0')):
            static[key] = dict(package='bytedance-feishu-stable',version=version,architecture='amd64',
                               control=dict(scripts={s:dict(sha256="a"*64) for s in gate.SCRIPTS}))
        parsed = deepcopy(static)
        for row in parsed.values():
            for item in row["control"]["scripts"].values():
                item["branch_context"]=dict(static_only=True,parser="shfmt",control_flow_proven=False,
                                            operations=[dict(line=9,command="exit")])
        self.static=static
        self.receipt=dict(records=parsed,pair_sha256=gate.digest(parsed),static_only=True,archive_inspection_only=True,
            release_hold=True,project_pins_verified=True,vm_admitted=False,installed=False,executed=False,
            launched=False,release_approved=False,authorized_for_redistribution=False,store_direct_install=False,
            update_verified=False,primary_signature_verified=False,old_index_independently_trusted=False,
            new_application_count=0)

    def test_only_remove_verified_syntax_information(self):
        r=self.receipt
        prior=deepcopy(r)
        with patch.object(gate,'PARSED',r['pair_sha256']),patch.object(gate,'STATIC',gate.digest(self.static)):
            self.assertEqual(gate.verified(r),self.static)
            self.assertEqual(r,prior)
            for name, value in (("update_verified",True),("release_hold",False),("vm_admitted",True),
                                ("new_application_count",False),("new_application_count",1)):
                with self.assertRaises(ValueError):
                    gate.verified(dict(r,**{name:value}))
            r["records"]["old"]["control"]["scripts"]["prerm"]["branch_context"]["operations"].clear()
            r["pair_sha256"]=gate.digest(r["records"])
            with self.assertRaises(ValueError):
                gate.verified(r)

    def test_secondary_pin_cannot_change_the_baseline(self):
        r=self.receipt
        for name in ('postinst','postrm','prerm'):
            x=deepcopy(r)
            x["records"]["new"]["control"]["scripts"][name]["sha256"]="b"*64
            x["pair_sha256"]=gate.digest(x["records"])
            with patch.object(gate,'PARSED',x["pair_sha256"]),patch.object(gate,'STATIC',gate.digest(self.static)), \
                    self.assertRaises(ValueError):
                gate.verified(x)
        with self.assertRaises(ValueError):
            gate.unique([('stage','a'),('stage','b')])
