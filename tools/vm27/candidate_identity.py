"""Separate test, beta and release candidate identities used by isolated VM runners."""
from pathlib import Path
import hashlib
import json
import re

BETA = '27.0.0-rc.3'
RELEASE = '27.0.0'
PROFILES = {BETA: 'beta-candidate', RELEASE: 'release-candidate'}
OLDER = ('27.0.0-beta.1', '27.0.0-beta.2', '27.0.0-beta.3', '27.0.0-rc.1', '27.0.0-rc.2')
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
    tag = 'release' if version == RELEASE else version.split('-')[1].replace('.', '')
    return bool(re.fullmatch('2700-' + tag + '-' + commit[:12] + r'-[0-9]{8}T[0-9]{6}Z',
                             str(build.get('build_id', ''))))


def verify_profile(folder, receipt):
    if receipt.get('version') not in PROFILES:
        return
    folder = Path(folder)
    audit = json.loads((folder/'profile.json').read_bytes())
    inventory = (folder/'sources/manifest.json').read_bytes()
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
