"""Standalone tests for preview workflow contracts and embedded validators."""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/ming-os-preview-iso.yml'
INPUTS = Path('inputs/release-26.4.5-preview')
OTA_KEY = 'assets/trusted-keys/ota-release.minisign.pub'
VERSION = '26.4.5-preview.1'


class PreviewIsoWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text()
        sections = re.split(r'^      - name: (.+)\n', cls.text, flags=re.M)
        cls.steps = dict(zip(sections[1::2], sections[2::2]))

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inputs = self.root / INPUTS
        self.inputs.mkdir(parents=True)
        self.output = self.root / 'output'
        self.output.mkdir()
        self.environment = {
            'RELEASE_INPUTS': str(INPUTS), 'BUILD_PROFILE': 'release',
            'EXPECTED_VERSION': VERSION, 'EXPECTED_SHA': 'a' * 40,
            'OTA_PUBLIC_KEY_FILE': OTA_KEY,
            'OTA_PUBLIC_KEY_SHA256': hashlib.sha256(b'fixture OTA public key\n').hexdigest(),
            'GITHUB_WORKSPACE': str(self.root),
            'PREVIEW_ROOT': str(self.root),
        }
        key = b'fixture catalog public key\n'
        self.environment['OFFICIAL_PUBLIC_KEY_SHA256'] = hashlib.sha256(key).hexdigest()
        self.files = {
            'build_onion_os.sh': (
                f'readonly MING_OS_VERSION="{VERSION}"\n'
                'readonly MING_OS_BUILD_SUFFIX="preview1"\n'
                'readonly ISO_VOLUME_ID="MING_OS_2645_PREVIEW"\n'
            ).encode(),
            OTA_KEY: b'fixture OTA public key\n',
            str(INPUTS / 'ming-official.json'): b'{"applications": [{"app_id": "fixture"}]}\n',
            str(INPUTS / 'ming-official.json.minisig'): b'fixture signature\n',
            str(INPUTS / 'ming-official-catalog.minisign.pub'): key,
            str(INPUTS / 'ming-official-catalog.minisign.pub.sha256'):
                (hashlib.sha256(key).hexdigest() + '\n').encode(),
        }

    def script(self, step):
        block = self.steps[step].split('        run: |\n', 1)[1]
        return '\n'.join(line[10:] if line.startswith('          ') else line
                         for line in block.splitlines()) + '\n'

    def python_block(self, step):
        return self.script(step).split("python3 - <<'PY'\n", 1)[1].split('\nPY\n', 1)[0]

    def execute_python(self, step, directory):
        code = compile(self.python_block(step), str(WORKFLOW), 'exec')
        previous = Path.cwd()
        try:
            os.chdir(directory)
            with mock.patch.dict(os.environ, self.environment), contextlib.redirect_stdout(io.StringIO()):
                exec(code, {'__name__': '__main__'})
        finally:
            os.chdir(previous)

    def write_inputs(self):
        for relative, content in self.files.items():
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        manifest = ''.join(
            f'{hashlib.sha256(content).hexdigest()}  {relative}\n'
            for relative, content in sorted(self.files.items())
            if relative != 'build_onion_os.sh'
        )
        (self.inputs / 'SHA256SUMS').write_text(manifest)

    def validate_inputs(self):
        tracked = [*self.files, str(INPUTS / 'SHA256SUMS')]
        with mock.patch('subprocess.check_output', return_value='\0'.join(tracked).encode()):
            self.execute_python('Validate checkout and pinned public inputs', self.root)

    def prepare_iso(self, profile='release'):
        self.environment['BUILD_PROFILE'] = profile
        self.write_inputs()
        (self.root / 'logs').mkdir(exist_ok=True)
        suffix = '-fast-test' if profile == 'fast-test' else ''
        self.image = self.output / f'ming-os-{VERSION}-home-amd64-preview1{suffix}.iso'
        self.image.write_bytes(b'fixture image; this test does not build an ISO')
        self.receipt_path = self.image.with_suffix('.build.json')
        self.receipt = {
            'build_id': '2645-preview1-' + 'a' * 12 + '-20261219T120000Z',
            'source_commit': self.environment['EXPECTED_SHA'], 'version': VERSION,
            'profile': profile, 'release_eligible': profile == 'release',
            'xiahai_included': False, 'ota_release_key_present': True,
            'iso_size': self.image.stat().st_size,
            'iso_sha256': hashlib.sha256(self.image.read_bytes()).hexdigest(),
            'xiahai_sha256': 'missing',
        }
        self.iso_contents = {
            'etc/ming-update/ota-release.minisign.pub': self.files[OTA_KEY],
            'etc/ming-os-build.json': json.dumps({
                'build_id': self.receipt['build_id'],
                'source_commit': self.environment['EXPECTED_SHA'], 'version': VERSION,
            }).encode(),
        }
        for name, destination in {
            'ming-official-catalog.minisign.pub': 'etc/ming-os/store/',
            'ming-official-catalog.minisign.pub.sha256': 'etc/ming-os/store/',
            'ming-official.json': 'usr/share/ming-os/store/catalog/',
            'ming-official.json.minisig': 'usr/share/ming-os/store/catalog/',
        }.items():
            self.iso_contents[destination + name] = self.files[str(INPUTS / name)]

    def validate_iso(self):
        self.receipt_path.write_text(json.dumps(self.receipt))

        def read_iso(command):
            self.assertEqual(command[:3], ['unsquashfs', '-offset', '251904'])
            return self.iso_contents[command[-1]]

        report = subprocess.CompletedProcess([], 0, 'File data lba: 0 , 123 , 100 , 200 , file\n', '')
        with mock.patch('subprocess.run', return_value=report), \
                mock.patch('subprocess.check_output', side_effect=read_iso):
            self.execute_python('Verify receipt and ISO trust inputs', self.output)

    def test_triggers_and_default_profile(self):
        self.assertIn("branches: ['codex/ming-os-2645-preview-*']", self.text)
        self.assertIn("tags: ['v26.4.5-preview']", self.text)
        self.assertIn('workflow_dispatch:', self.text)
        self.assertIn('type: choice\n        required: true\n        default: release', self.text)
        self.assertIn('options: [fast-test, release]', self.text)
        self.assertIn("BUILD_PROFILE: ${{ inputs.profile || 'release' }}", self.text)
        self.assertIn('permissions:\n  contents: read\n', self.text)
        self.assertIn('    timeout-minutes: 180', self.text)

    def test_checkout_is_immutable_and_has_no_source_overlays(self):
        checkout = self.steps['Checkout exact event commit']
        self.assertIn('ref: ${{ github.sha }}', checkout)
        self.assertIn('persist-credentials: false', checkout)
        build = self.script('Build checkout HEAD in Debian 13')
        self.assertIn('source=$GITHUB_WORKSPACE,target=/source,readonly', build)
        self.assertIn('debian:13-slim', build)
        self.assertIn('bash build_onion_os.sh --profile "$BUILD_PROFILE" --fresh', build)
        self.assertIn('export MING_SKIP_XIAHAI=1', build)
        self.assertIn('export MING_OTA_RELEASE_PUBLIC_KEY_SOURCE=', build)
        for forbidden in ('git apply', 'git commit', 'git merge', 'sed -i', 'secrets.',
                          'gh release', 'gh workflow run', 'rm -rf', 'MING_XIAHAI_DEB_URL',
                          'MING_XIAHAI_DEB_SOURCE', 'MING_SKIP_XIAHAI=0'):
            self.assertNotIn(forbidden, self.text)

    def test_artifacts_logs_and_disk_budget(self):
        upload = self.steps['Upload verified internal preview ISO']
        self.assertIn('retention-days: 14', upload)
        self.assertIn('compression-level: 0', upload)
        for pattern in ('*.iso', '*.sha256', '/SHA256SUMS', '*.build.json'):
            self.assertIn(pattern, upload)
        logs = self.steps['Upload build logs on every outcome']
        self.assertIn('if: always()', logs)
        self.assertIn('retention-days: 14', logs)
        self.assertIn('internal-preview-non-stable-no-xiahai', upload)
        summary = self.steps['Summarize internal preview attempt']
        self.assertIn('if: always()', summary)
        self.assertIn('xiahai_included=false', summary)
        self.assertIn('logs/verified.txt', summary)
        self.assertIn('30 * 1024 * 1024 * 1024', self.script('Validate checkout and pinned public inputs'))
        self.assertIn('timeout-minutes: 150', self.steps['Build checkout HEAD in Debian 13'])

    def test_required_catalog_signature_verification(self):
        signature = self.script('Install verification tools and verify required catalog')
        self.assertIn('minisign -Vm "$RELEASE_INPUTS/ming-official.json"', signature)
        self.assertIn('-x "$RELEASE_INPUTS/ming-official.json.minisig"', signature)
        self.assertIn('-p "$RELEASE_INPUTS/ming-official-catalog.minisign.pub"', signature)
        self.assertNotIn('if [[', signature)
        self.assertIn('a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a', self.text)

    def test_runner_temp_is_resolved_at_step_runtime_not_job_env(self):
        self.assertNotIn('PREVIEW_ROOT: ${{ runner.temp }}', self.text)
        self.assertIn('PREVIEW_ROOT=$RUNNER_TEMP/ming-os-2645-preview', self.text)
        self.assertLess(self.text.index('- name: Initialize runner-local paths'),
                        self.text.index('- name: Validate checkout and pinned public inputs'))

    def test_runtime_preflight_uses_real_provider_and_default_verifier(self):
        code = self.python_block('Install verification tools and verify required catalog')
        self.assertIn('assets/ming-store-core.py', code)
        self.assertIn('core.MingOfficialProvider(', code)
        self.assertIn('public_key_sha256=', code)
        self.assertIn("provider.resolve(application['app_id'])", code)
        self.assertNotIn('verifier=', code)
        self.assertNotIn('except ', code)

    def run_real_provider_preflight(self, pretty=False):
        # Only the external minisign executable is simulated. The runtime provider,
        # canonicalization, key anchor checks and resolve logic are production code.
        self.write_inputs()
        catalog = {
            'schema': 'ming.store.catalog.v1',
            'source': {
                'id': 'ming-official', 'name': 'Ming', 'priority': 1,
                'trust': 'minisign-required', 'repository': 'bzm2008/ming-os',
                'release_tag': 'test-preview', 'public_key_fingerprint': 'A' * 40,
            },
            'applications': [{
                'app_id': package, 'name': package, 'package_name': package,
                'version': '26.4.5~preview1', 'architectures': ['amd64'],
                'install_method': 'deb', 'dependencies': [], 'license': 'GPL-3.0-or-later',
                'identity': {'type': 'minisign', 'signature': 'signed', 'sha256': 'b' * 64},
                'download_url': ('https://github.com/bzm2008/ming-os/releases/download/'
                                 f'test-preview/{package}_26.4.5~preview1_amd64.deb'),
                'sha256': 'b' * 64, 'release_tag': 'test-preview',
                'enabled': True, 'protected': False,
            } for package in ('ming-store', 'ming-settings', 'ming-diagnostic')],
        }
        raw = json.dumps(catalog, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':')).encode()
        if pretty:
            raw = json.dumps(catalog, indent=2).encode() + b'\n'
        (self.inputs / 'ming-official.json').write_bytes(raw)
        assets = self.root / 'assets'
        (assets / 'ming-store-core.py').write_bytes((ROOT / 'assets/ming-store-core.py').read_bytes())

        def minisign(command, **kwargs):
            self.assertEqual(command[:2], ['minisign', '-Vm'])
            payload = Path(command[2]).read_bytes()
            return subprocess.CompletedProcess(command, 0 if payload == raw else 1, '', '')

        with mock.patch('subprocess.run', side_effect=minisign) as verifier:
            self.execute_python('Install verification tools and verify required catalog', self.root)
        self.assertGreaterEqual(verifier.call_count, 1)

    def test_real_runtime_provider_resolves_all_three_canonical_entries(self):
        self.run_real_provider_preflight()

    def test_real_runtime_provider_rejects_raw_signed_noncanonical_catalog(self):
        with self.assertRaisesRegex(Exception, '未通过身份校验'):
            self.run_real_provider_preflight(pretty=True)

    def test_embedded_scripts_have_valid_syntax(self):
        for name, section in self.steps.items():
            if '        run: |\n' in section:
                result = subprocess.run(['bash', '-n'], input=self.script(name), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
                self.assertEqual(result.returncode, 0, f'{name}: {result.stderr}')
        for name in ('Validate checkout and pinned public inputs',
                     'Install verification tools and verify required catalog',
                     'Verify receipt and ISO trust inputs'):
            compile(self.python_block(name), name, 'exec')
        build = self.script('Build checkout HEAD in Debian 13')
        container_script = build.split("bash -Eeuo pipefail -c '\n", 1)[1].rsplit("' 2>&1", 1)[0]
        result = subprocess.run(['bash', '-n'], input=container_script, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_both_profiles_accept_complete_public_inputs_without_vendor(self):
        self.write_inputs()
        for profile in ('fast-test', 'release'):
            with self.subTest(profile=profile):
                self.environment['BUILD_PROFILE'] = profile
                self.validate_inputs()

    def test_both_profiles_require_complete_catalog(self):
        del self.files[str(INPUTS / 'ming-official.json.minisig')]
        self.write_inputs()
        for profile in ('fast-test', 'release'):
            with self.subTest(profile=profile):
                self.environment['BUILD_PROFILE'] = profile
                with self.assertRaisesRegex(SystemExit, 'Missing required SHA256SUMS entries'):
                    self.validate_inputs()

    def test_catalog_must_be_nonempty(self):
        self.files[str(INPUTS / 'ming-official.json')] = b'{"applications": []}'
        self.write_inputs()
        with self.assertRaisesRegex(SystemExit, 'must contain applications'):
            self.validate_inputs()

    def test_pinned_catalog_tampering_is_rejected(self):
        self.write_inputs()
        (self.inputs / 'ming-official.json').write_bytes(b'changed catalog')
        with self.assertRaisesRegex(SystemExit, 'SHA256 mismatch'):
            self.validate_inputs()

    def test_ota_key_is_bound_to_fixed_sha(self):
        self.files[OTA_KEY] = b'changed public key'
        self.write_inputs()
        with self.assertRaisesRegex(SystemExit, 'Repository OTA public key SHA256 mismatch'):
            self.validate_inputs()

    def test_manifest_traversal_is_rejected(self):
        self.write_inputs()
        with (self.inputs / 'SHA256SUMS').open('a') as stream:
            stream.write('0' * 64 + '  ' + str(INPUTS / '../outside') + '\n')
        with self.assertRaisesRegex(SystemExit, 'tracked repository-relative'):
            self.validate_inputs()

    def test_duplicate_manifest_path_is_rejected(self):
        self.write_inputs()
        manifest = self.inputs / 'SHA256SUMS'
        manifest.write_text(manifest.read_text() * 2)
        with self.assertRaisesRegex(SystemExit, 'Duplicate pinned input'):
            self.validate_inputs()

    def test_input_symlink_is_rejected(self):
        self.write_inputs()
        key = self.inputs / 'ming-official-catalog.minisign.pub'
        key.unlink()
        key.symlink_to(self.root / OTA_KEY)
        with self.assertRaisesRegex(SystemExit, 'must not traverse a symlink'):
            self.validate_inputs()

    def test_catalog_key_is_bound_to_independent_fixed_sha(self):
        self.assertIn(
            'OFFICIAL_PUBLIC_KEY_SHA256: 624b170440d8819398594b2eb83cdebe410aa4376bc6c2760f84c7769adc0976',
            self.text)
        rogue = b'rogue replacement catalog public key\n'
        self.files[str(INPUTS / 'ming-official-catalog.minisign.pub')] = rogue
        self.files[str(INPUTS / 'ming-official-catalog.minisign.pub.sha256')] = (
            hashlib.sha256(rogue).hexdigest() + '\n').encode()
        # Regenerate a fully self-consistent manifest and sidecar for the rogue key.
        self.write_inputs()
        for profile in ('fast-test', 'release'):
            with self.subTest(profile=profile):
                self.environment['BUILD_PROFILE'] = profile
                with self.assertRaisesRegex(SystemExit, 'pinned OFFICIAL_PUBLIC_KEY_SHA256'):
                    self.validate_inputs()

    def test_catalog_key_hash_anchor_is_required(self):
        self.files[str(INPUTS / 'ming-official-catalog.minisign.pub.sha256')] = b'0' * 64
        self.write_inputs()
        with self.assertRaisesRegex(SystemExit, 'hash anchor mismatch'):
            self.validate_inputs()

    def test_checkout_version_requires_upstream_preparation(self):
        self.files['build_onion_os.sh'] = self.files['build_onion_os.sh'].replace(VERSION.encode(), b'26.4.2')
        self.write_inputs()
        with self.assertRaisesRegex(SystemExit, 'MING_OS_VERSION'):
            self.validate_inputs()

    def test_both_profiles_verify_receipt_and_embedded_public_inputs(self):
        for profile in ('release', 'fast-test'):
            with self.subTest(profile=profile):
                self.prepare_iso(profile)
                self.validate_iso()
                self.image.unlink()
                self.receipt_path.unlink()

    def test_receipt_fields_are_checked(self):
        self.prepare_iso()
        for field, value in {
            'source_commit': 'b' * 40, 'version': '26.4.2', 'profile': 'fast-test',
            'release_eligible': False, 'xiahai_included': True, 'ota_release_key_present': False,
            'iso_size': 0,
        }.items():
            with self.subTest(field=field):
                original = self.receipt[field]
                self.receipt[field] = value
                with self.assertRaisesRegex(SystemExit, field):
                    self.validate_iso()
                self.receipt[field] = original

    def test_fast_test_cannot_claim_release_eligibility(self):
        self.prepare_iso('fast-test')
        self.receipt['release_eligible'] = True
        with self.assertRaisesRegex(SystemExit, 'release_eligible'):
            self.validate_iso()

    def test_receipt_booleans_must_have_boolean_types(self):
        self.prepare_iso()
        self.receipt['xiahai_included'] = 'false'
        with self.assertRaisesRegex(SystemExit, 'xiahai_included'):
            self.validate_iso()

    def test_omitted_xiahai_receipt_requires_missing_hash(self):
        self.prepare_iso()
        self.receipt['xiahai_sha256'] = '0' * 64
        with self.assertRaisesRegex(SystemExit, 'omitted Xiahai as missing'):
            self.validate_iso()

    def test_iso_digest_mismatch_is_rejected(self):
        self.prepare_iso()
        self.receipt['iso_sha256'] = '0' * 64
        with self.assertRaisesRegex(SystemExit, 'ISO SHA256'):
            self.validate_iso()

    def test_receipt_build_id_must_bind_version_and_checkout(self):
        self.prepare_iso()
        self.receipt['build_id'] = '2642-rc4-wrong'
        with self.assertRaisesRegex(SystemExit, 'receipt build_id mismatch'):
            self.validate_iso()

    def test_iso_embedded_build_id_must_match_receipt(self):
        self.prepare_iso()
        identity = json.loads(self.iso_contents['etc/ming-os-build.json'])
        identity['build_id'] = 'other-build'
        self.iso_contents['etc/ming-os-build.json'] = json.dumps(identity).encode()
        with self.assertRaisesRegex(SystemExit, 'embedded build_id mismatch'):
            self.validate_iso()

    def test_iso_trust_inputs_must_match_checkout(self):
        self.prepare_iso()
        for name in ('etc/ming-update/ota-release.minisign.pub',
                     'etc/ming-os/store/ming-official-catalog.minisign.pub',
                     'usr/share/ming-os/store/catalog/ming-official.json',
                     'usr/share/ming-os/store/catalog/ming-official.json.minisig'):
            with self.subTest(name=name):
                original = self.iso_contents[name]
                self.iso_contents[name] = b'changed'
                with self.assertRaisesRegex(SystemExit, 'ISO trust input mismatch'):
                    self.validate_iso()
                self.iso_contents[name] = original

    def test_iso_catalog_key_hash_anchor_must_match(self):
        self.prepare_iso()
        self.iso_contents['etc/ming-os/store/ming-official-catalog.minisign.pub.sha256'] = b'0' * 64
        with self.assertRaisesRegex(SystemExit, 'ISO catalog key hash anchor mismatch'):
            self.validate_iso()

    def test_iso_embedded_identity_must_match(self):
        self.prepare_iso()
        self.iso_contents['etc/ming-os-build.json'] = b'{"version":"wrong","source_commit":"wrong"}'
        with self.assertRaisesRegex(SystemExit, 'embedded build identity mismatch'):
            self.validate_iso()


if __name__ == '__main__':
    unittest.main()
