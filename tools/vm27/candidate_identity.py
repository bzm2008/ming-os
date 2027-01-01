"""Separate test, beta and release candidate identities used by isolated VM runners."""
from pathlib import Path
import hashlib
import json
import re

BETA = '27.0.0-rc.3'
RELEASE = '27.0.0'
PATCH = '27.0.1'
PATCH_REF = 'refs/heads/codex/ming-os-27-0-1'
# App QA on just the previously released media; not a release or build ref.
ECOLOGY_QA_REF = 'refs/heads/dot/2702-apps-20261231'
ECOLOGY_QA_REFS = frozenset((ECOLOGY_QA_REF, 'refs/heads/dot/2702-apps-accept-20270101',
                            'refs/heads/dot/2702-app-exact-validation-20270101'))
ECOLOGY_RELEASE_PIN = '52952548523 5669ed59e2f33d0004cc076e3dfb1892e824be9c 74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a 1860415488'
ECOLOGY_RELEASE_BUILD = '2701-release-5669ed59e2f3-20261231T110035Z'
PROFILES = {BETA: 'beta-candidate', RELEASE: 'release-candidate', PATCH: 'release-candidate'}
OLDER = ('27.0.0-beta.1', '27.0.0-beta.2', '27.0.0-beta.3', '27.0.0-rc.1', '27.0.0-rc.2')
INSTALLER_ISOS = frozenset(f'ming-os-{version}-amd64.iso'
                           for version in (*OLDER, *PROFILES) if version != '27.0.0-beta.1')
KEY = 'a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a'


def match(build, commit):
    if not (isinstance(build, dict) and isinstance(commit, str) and re.fullmatch('[a-f0-9]{40}', commit)
            and build.get('source_commit') == commit and build.get('architecture') == 'amd64'):
        return False
    version = build.get('version')
    if not isinstance(version, str):
        return False
    if version in PROFILES:
        if (build.get('profile') != PROFILES[version] or build.get('release_eligible') is not True
                or build.get('xiahai_included') is not False):
            return False
    elif version not in OLDER or build.get('profile') != 'vm-test' or build.get('release_eligible') is not False:
        return False
    numeric, _, stage = version.partition('-')
    prefix = numeric.replace('.', '') + '-' + (stage.replace('.', '') or 'release')
    return bool(re.fullmatch(prefix + '-' + commit[:12] + r'-[0-9]{8}T[0-9]{6}Z',
                             str(build.get('build_id', ''))))


def verify_profile(folder, receipt):
    if receipt.get('version') not in PROFILES:
        return
    folder = Path(folder)
    audit = json.loads((folder/'profile.json').read_bytes())
    inventory = (folder/'sources/manifest.json').read_bytes()
    if receipt['version'] == PATCH:
        if not (audit.get('source_ref') == PATCH_REF and audit.get('legal_review_complete') is False
                and audit.get('live_efi_sha256') == hashlib.sha256((folder/'live-efi.json').read_bytes()).hexdigest()
                and audit.get('boot_payloads_sha256') ==
                hashlib.sha256((folder/'sources/boot-payloads.json').read_bytes()).hexdigest()):
            raise ValueError('unbound patch candidate provenance')
    if not (audit.get('default_tls_pair_embedded') is False
            and audit.get('machine_identity') == 'first-installed-boot'
            and audit['embedded'] == {k: v for k, v in receipt.items() if k not in ('iso_sha256','iso_size')}
            and audit['compressed_readback'] is True and audit['qa_hooks_installed'] is False
            and audit['ship_authorized'] is False and audit['production_signed'] is False
            and audit['ota_public_key_sha256'] == KEY
            and audit['source_inventory_sha256'] == hashlib.sha256(inventory).hexdigest()
            and audit['notice_archive_sha256'] == hashlib.sha256((folder/'sources/notices.tar.gz').read_bytes()).hexdigest()
            and json.loads(inventory)['commit'] == receipt['source_commit']
            and json.loads((folder/'index-check.json').read_bytes())['security_candidates'] == 0):
        raise ValueError('media audit does not match the candidate')
