"""Exact app QA admissions, no live customer data or package execution."""
from pathlib import Path
import json
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tools/vm27'), str(ROOT/'tools/qa/localbrands27'), str(ROOT/'tools/qa/office-guest27')]
import candidate_identity as identity
import domestic_probe
import office_host
import pair_host
import pair_contract

REF = 'dot/2702-app-exact-validation-20270101'


class ExactReview(unittest.TestCase):
    def test_final_record_fixed(self):
        self.assertEqual(pair_contract.EXACT_RELEASE, identity.ECOLOGY_RELEASE_PIN)
        self.assertIn(f'refs/heads/{REF}', identity.ECOLOGY_QA_REFS)
        motrix=domestic_probe.MEDIA['request'](domestic_probe.HERE/'domestic-request')
        self.assertEqual((motrix['image'],motrix['apps'],motrix['static_run']),
                         (identity.ECOLOGY_RELEASE_PIN,['motrix'],52522352495))
        original = pair_contract.request(pair_host.HERE/'guest-request')
        self.assertEqual(original['apps'], ['115life'])
        self.assertEqual(original['image'], identity.ECOLOGY_RELEASE_PIN)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp).resolve()/'request.json'
            for change in (dict(apps=['115life','wolai']), dict(apps=['wolai']),
                           dict(image=original['image'].replace(' 1860415488', ' 1860415489'))):
                p.write_text(json.dumps(dict(original, **change)))
                with self.assertRaises(ValueError):
                    pair_contract.request(p)
        p = pair_contract.plan('115life', pair_contract.EXACT_RELEASE)
        p.update(archive_aliases=dict(old='absolute',new='absolute'), dependencies=[
            dict(package='libwebkit2gtk-4.1-0',version='1',architecture='amd64',
                 file='libwebkit2gtk-4.1-0_1_amd64.deb',sha256='3'*64,size=96)])
        self.assertEqual(pair_contract.valid_plan(p), p)
        with self.assertRaises(ValueError):
            pair_contract.valid_plan(dict(p,iso_sha256='0'*64))

    def test_fresh_owner_reads_correct_synthetic_home_only(self):
        vm=SimpleNamespace(fresh_owner=True,report=dict(version='27.0.1'))
        with patch.object(office_host, 'exercise_bound') as run:
            def read(bound,secret):
                self.assertIs(bound, vm)
                self.assertEqual(secret, 'synthetic')
                self.assertEqual(office_host.HOME, '/home/ming')
                self.assertEqual(pair_host.HOME, '/home/ming')
                self.assertEqual(office_host.base.HOME, Path('/home/ming'))
                self.assertEqual(office_host.evidence.QA_HOME, Path('/home/ming'))
                self.assertIn('/home/ming/.config', pair_host.MIME_ROOTS)
                self.assertTrue(office_host.evidence.LOGS['journal'].startswith('/home/ming/'))
            run.side_effect = read
            vm.report['isolated_cycle_verified']=False
            pair_host.exercise(vm, 'synthetic')
            run.assert_called_once()
        self.assertEqual(office_host.HOME,'/home/mingtester')
        self.assertEqual(pair_host.HOME,'/home/mingtester')
        self.assertNotIn('/home/ming/.config',pair_host.MIME_ROOTS)

    def test_workflows_artifacts_are_only_bounded_evidence(self):
        for brand in ('115life','motrix'):
            text=(ROOT/f'.github/workflows/ming-2701-{brand}-exact-qa.yml').read_text()
            self.assertIn(f'branches: [{REF}]',text)
            self.assertIn(identity.ECOLOGY_RELEASE_PIN,text)
            self.assertIn('sha256sum --check --strict',text)
            self.assertIn('unshare --net -- env -i',text)
            self.assertIn('persist-credentials: false',text)
            if brand=='115life':
                self.assertIn('.release_hold and .release_approved==false',text)
            else:
                self.assertIn('.online_store_tested==false',text)
            exported=text.split('uses: actions/upload-artifact@')[1]
            for forbidden in ('.deb','.iso','.qcow','.serial','.log','plan.json','/packets'):
                self.assertNotIn(forbidden,exported)


class ExactLocalAuthorization(unittest.TestCase):
    def test_receipt_rejects_different_archive_action_or_network(self):
        import domestic_guest as guest
        target=dict(package='motrix',new=dict(version='2.7.2',size=35,sha256='a'*64),old=dict(version='2.7.1'))
        primary=dict(name='motrix',architecture='amd64',version='2.7.2',sha256='a'*64,
                     archive_bytes=35,previous_version='2.7.1')
        receipt=dict(ok=True,download_bytes=0,needs_network=False,dependencies=[],primary=primary,digest='b'*64)
        self.assertTrue(guest.exact_review_receipt(receipt,target,'new'))
        for change in (dict(download_bytes=1),dict(needs_network=True),dict(dependencies=[{'name':'new'}]),
                       dict(primary=dict(primary,sha256='c'*64)),dict(primary=dict(primary,previous_version=None))):
            self.assertFalse(guest.exact_review_receipt(dict(receipt,**change),target,'new'))
