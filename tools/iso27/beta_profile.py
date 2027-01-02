"""Issue only an embedded *format* receipt for a fresh, reviewed candidate build.

This is never a publication grant. No private key is an input, and a device
still needs an authenticated, approved, independently signed manifest.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

VERSION = '27.0.0-rc.3'
PROFILE = 'beta-candidate'
# Bind each profile to the intended source branch and embedded identity.
CANDIDATES = {
    (PROFILE, 'refs/heads/codex/ming-os-27-rc3'): (VERSION, '2700-rc3'),
    ('release-candidate', 'refs/heads/codex/ming-os-27-release'): ('27.0.0', '2700-release'),
    ('release-candidate', 'refs/heads/codex/ming-os-27-0-1'): ('27.0.1', '2701-release'),
    ('release-candidate', 'refs/heads/codex/ming-os-27-0-2'): ('27.0.2', '2702-release'),
    ('release-candidate', 'refs/heads/codex/ming-os-27-0-3'): ('27.0.3', '2703-release'),
}
BASE = 'debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f'
OTA = 'a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a'
FORBIDDEN = (
    'var/lib/ming-update/ab-staging/ming-beta-transfer-v1.inflight.iso',
    'etc/ssl/certs/ssl-cert-snakeoil.pem', 'etc/ssl/private/ssl-cert-snakeoil.key',
    'usr/lib/ming-os/metrics27', 'etc/xdg/autostart/ming-qa-metrics.desktop',
    'etc/lightdm/lightdm.conf.d/99-ming-live.conf', 'etc/polkit-1/rules.d/47-ming-live.rules',
    'usr/bin/agent-focus-fixture', 'usr/local/sbin/ming-qa', 'home/minglive',
    'home/ming', 'etc/ming-update/owner-pending.json', 'etc/ming-update/owner-claimed.json',
    'home/mingtester', 'root/.ssh', 'etc/xdg/autostart/ming-install.desktop',
    'var/lib/systemd/random-seed', 'tmp/ming-build', 'usr/sbin/policy-rc.d',
)
MUST_MATCH = {
    'usr/lib/ming-os/lightdm27/touch27.py': 'desktop/greeter/lightdm27/touch27.py',
    'usr/lib/ming-os/ming_shell/dock_hover27.py': 'desktop/shell/ming_shell/dock_hover27.py',
    'usr/lib/ming-os/ming_shell/notify_center27.py': 'desktop/shell/ming_shell/notify_center27.py',
    'usr/lib/ming-os/ming_shell/notifications.py': 'desktop/shell/ming_shell/notifications.py',
    'usr/lib/ming-os/ming_shell/notify_model.py': 'desktop/shell/ming_shell/notify_model.py',
    'usr/lib/ming-os/ming_shell/taskbar27.py': 'desktop/shell/ming_shell/taskbar27.py',
    'usr/lib/ming-os/ming_shell/sounds27.py': 'desktop/shell/ming_shell/sounds27.py',
    'usr/lib/ming-os/ming_shell/sound_events27.py': 'desktop/shell/ming_shell/sound_events27.py',
    'usr/local/bin/ming-settings': 'assets/ming-settings.py',
    'usr/local/bin/ming-files': 'assets/ming-files.py',
    'usr/local/bin/ming-store': 'assets/ming-store.py',
    'usr/local/lib/ming-os/ming-recorder/main.py': 'apps/ming-recorder/main.py',
    'usr/share/doc/ming-os/software-feedback-validation.json': 'tools/iso27/feedback-apps2702.json',
    'usr/share/doc/ming-os/sound-assets.md': 'assets/sounds27/README.md',
    'usr/share/sounds/ming/login.wav': 'assets/sounds27/login.wav',
    'usr/share/sounds/ming/notify.wav': 'assets/sounds27/notify.wav',
    'usr/share/sounds/ming/warning.wav': 'assets/sounds27/warning.wav',
    'usr/share/sounds/ming/volume.wav': 'assets/sounds27/volume.wav',
    'usr/share/sounds/ming/test.wav': 'assets/sounds27/test.wav',
    'usr/share/sounds/ming/screenshot.wav': 'assets/sounds27/screenshot.wav',
    'usr/share/sounds/ming/storage-ready.wav': 'assets/sounds27/storage-ready.wav',
    'usr/share/sounds/ming/storage-ejected.wav': 'assets/sounds27/storage-ejected.wav',
    'usr/share/sounds/ming/task-complete.wav': 'assets/sounds27/task-complete.wav',
    'usr/libexec/ming-owner-install': 'tools/iso27/owner/install',
    'usr/libexec/ming-owner-init': 'tools/iso27/owner/owner.py',
    'usr/libexec/ming-owner-view': 'tools/iso27/owner/view.py',
    'usr/lib/systemd/system/ming-owner-setup.service': 'tools/iso27/owner/ming-owner-setup.service',
    'usr/lib/systemd/system/ming-local-certificate.service': 'tools/iso27/ming-local-certificate.service',
    'usr/lib/tmpfiles.d/ming-beta-scratch.conf': 'tools/iso27/ming-beta-scratch.conf',
    'usr/local/sbin/ming-beta-stage': 'system/ming-ai/ming-beta-stage',
    'usr/local/sbin/ming-live-install': 'tools/iso27/ming-live-install',
    'usr/libexec/ming-lightdm-greeter': 'desktop/greeter/lightdm27/ming-lightdm-greeter',
    'usr/lib/ming-os/lightdm27/software_display.py': 'desktop/greeter/lightdm27/software_display.py',
    'usr/local/lib/ming-os/ming-recorder/lib/encoder.py': 'apps/ming-recorder/lib/encoder.py',
    'usr/local/lib/ming-os/ming-recorder/lib/timeline.py': 'apps/ming-recorder/lib/timeline.py',
    'usr/share/doc/ming-os/copyright': 'LICENSE',
    'usr/share/doc/ming-tea/supplemental-notices.json': 'tools/iso27-apps/third-party/manifest.json',
    'usr/share/doc/ming-tea/supplemental-notices.md': 'tools/iso27-apps/third-party/README.md',
}
DOCS = (
    'ming-music/copyright', 'ming-music/NOTICE', 'ming-music/source.tar.xz',
    'ming-tea/copyright', 'ming-tea/LICENSE.node', 'ming-tea/LICENSE.monaco',
    'ming-tea/ThirdPartyNotices.monaco.txt', 'ming-tea/LICENSE.esbuild',
    'ming-recorder/copyright', 'ming-papyrus-workbench/copyright', 'ming-checksum/copyright',
)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(path):
    with path.open('rb') as src:
        return hashlib.file_digest(src, 'sha256').hexdigest()


def receipt(env):
    commit = env['SOURCE_COMMIT']
    profile = env['MING_ISO_PROFILE']
    identity = (profile, env['MING_BUILD_REF'])
    require(identity in CANDIDATES, 'unsupported candidate profile or branch')
    version, stage = CANDIDATES[identity]
    require(re.fullmatch('[a-f0-9]{40}', commit)
            and env['MING_BUILD_BASE'] == BASE
            and env['MING_BUILD_REPOSITORY'] == 'bzm2008/ming-os'
            and re.fullmatch('[1-9][0-9]{5,16}', env['MING_BUILD_RUN'])
            and re.fullmatch('[1-9][0-9]*', env['MING_BUILD_ATTEMPT']),
            'unbound candidate build')
    epoch = int(env['SOURCE_DATE_EPOCH'])
    require(1700000000 <= epoch <= time.time() + 600, 'invalid commit time')
    date = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(epoch))
    return dict(build_id=f'{stage}-{commit[:12]}-{date}', version=version, source_commit=commit,
                profile=profile, release_eligible=True, architecture='amd64', xiahai_included=False)


def validate(root, src, build, mapping):
    require((root / 'etc/ming-version').read_text().strip() == build['version']
            and (src / 'tools/iso27/version').read_text().strip() == build['version'], 'wrong version')
    require((root / 'etc/machine-id').read_bytes() == b'', 'persistent machine identity')
    for name in FORBIDDEN:
        require(not os.path.lexists(root / name), 'unexpected runtime path: ' + name)
    for folder in ['etc/xdg/autostart', 'etc/systemd/system', 'usr/local/lib', 'usr/local/sbin', 'var/lib']:
        require(not any((root / folder).glob('ming-qa*')), 'unexpected QA hook')
    private = root / 'etc/ssl/private'
    require(private.resolve() == private and not any(private.iterdir()), 'image must contain no SSL private keys')
    require(not any(link.is_symlink() and os.readlink(link).endswith('ssl-cert-snakeoil.pem')
                    for link in (root / 'etc/ssl/certs').iterdir()), 'dangling generated certificate link')
    require((root / 'etc/systemd/system/multi-user.target.wants/ming-local-certificate.service').is_symlink(),
            'missing first-boot certificate provisioning')
    users = [line.split(':') for line in (root / 'etc/passwd').read_text().splitlines()]
    require(not any(row[0] in ('minglive', 'mingtester') or 1000 <= int(row[2]) < 60000
                    or (row[0] != 'root' and int(row[2]) == 0) for row in users),
            'pre-existing login account')
    root_hash, = [row.split(':')[1] for row in (root / 'etc/shadow').read_text().splitlines()
                  if row.startswith('root:')]
    require(root_hash.startswith(('!', '*')), 'expected locked root')
    require(not any((root / 'etc/ssh').glob('ssh_host_*_key')), 'shared host identity')
    components = dict(MUST_MATCH)
    if build["version"] == "27.0.3":
        components.update({
            "usr/lib/ming-os/ming_ota_torrent.py": "assets/ming_ota_torrent.py",
            "usr/lib/ming-os/ming_ota_import.py": "assets/ming_ota_import.py",
            "usr/lib/ming-os/ming-ota-bundle.py": "assets/ming-ota-bundle.py",
            "usr/local/sbin/ming-ota-ab": "assets/ming-ota-ab.py",
            "usr/local/sbin/ming-ota-ab-stage": "assets/ming-ota-ab-stage.sh",
            "usr/local/sbin/ming-security-control": "assets/ming-security-control.py",
            "usr/local/bin/ming-feedback": "assets/ming-feedback27.py",
            "usr/local/bin/ming-device-control": "assets/ming-device-control.py",
            "usr/lib/ming-os/ming_shell/install_layout27.py": "desktop/shell/ming_shell/install_layout27.py",
            "usr/lib/ming-os/ming_shell/install_shortcuts.py": "desktop/shell/ming_shell/install_shortcuts.py",
            "usr/libexec/ming-scallion-recovery-root": "tools/iso27/owner/scallion_root.py",
            "etc/ming-update/scallion-recovery-pin.json": "tools/iso27/owner/scallion-recovery-pin.json",
        })
        cli = (src/"modules/06_ota_update.sh").read_bytes().split(b"<< 'OTACLI'\n",1)[1].split(b"\nOTACLI\n",1)[0]+b"\n"
        require((root/"usr/local/bin/ming-update").read_bytes()==cli, "unmatched generated OTA client")
    for after, before in components.items():
        path = root / after
        require(path.is_file() and not path.is_symlink() and sha(path) == sha(src / before),
                'unmatched installed component: ' + after)
    key = root / 'etc/ming-update/ota-release.minisign.pub'
    require(not key.is_symlink() and sha(key) == OTA, 'unapproved updater key')
    for path in DOCS:
        require((root / 'usr/share/doc' / path).stat().st_size > 0, 'missing notices')
    for name in ('LICENSE', 'LICENSES.chromium.html'):
        require((root / 'usr/lib/ming-tea/app-editor/node_modules/electron/dist' / name).stat().st_size > 0,
                'missing Electron notice')
    require(mapping['commit'] == build['source_commit'] and len(mapping['sources']) >= 500
            and not mapping['missing_notices'] and not mapping['missing_sources']
            and not mapping['summary']['public_release_authorized'], 'unbound source inventory')
    packages = {row['binary']:row for row in mapping['installed']}
    expected = {
        'ming-recorder': '27.0.0-1',
        'ming-share': '27.0.0-1',
        'ming-music': '0.1.8+ming3-1',
        'ming-papyrus-workbench': '0.2.0-1',
        'ming-checksum': '0.1.0-1',
    }
    require(all(packages[name]['version'] == version for name, version in expected.items())
            and packages['ming-tea']['version'].startswith('26.4.7~ming27release.')
            and all(row['copyright_sha256'] for name, row in packages.items() if name.startswith('ming-')),
            'native version or notice missing')
    require(not set(packages).intersection({'cocomusic','linuxqq','wemeet','wechat','weixin',
                                           'onlyoffice-desktopeditors','xfce4','xfce4-session','xfwm4'}),
            'unexpected preinstalled package')
    verified = {path: sha(root / path) for path in components}
    if build["version"] == "27.0.3":
        verified["usr/local/bin/ming-update"] = sha(root/"usr/local/bin/ming-update")
    return verified


def main(mode):
    require(Path('/.dockerenv').is_file() and Path.cwd() == Path('/src') and
            mode in ('issue', 'readback'), 'CI container required')
    out = Path('/out')
    root = Path('/target' if mode == 'issue' else '/package-check')
    media = root / 'etc/ming-os-build.json'
    inventory = out / 'sources/manifest.json'
    build = receipt(os.environ)
    files = validate(root, Path('/src'), build, json.loads(inventory.read_bytes()))
    if mode == 'issue':
        with media.open('x') as target:
            json.dump(build, target, indent=2)
            target.write('\n')
        return
    require(json.loads(media.read_bytes()) == build, 'embedded build differs from locked input')
    audit = json.loads((out / 'audit.json').read_bytes())
    require(audit['ok'] and not audit['rootfs']['errors'], 'desktop validation failed')
    notices = json.loads((root/'usr/share/doc/ming-tea/supplemental-notices.json').read_bytes())
    review = sorted(entry['name']+'@'+entry['version'] for entry in notices['packages']
                    if entry['requires_review'])
    require(len(review) == notices['counts']['requires_review'], 'unreported license review')
    provenance = dict(schema=1, embedded=build, legal_review_complete=False, notice_review=review, run=int(os.environ['MING_BUILD_RUN']),
                      run_attempt=int(os.environ['MING_BUILD_ATTEMPT']), source_ref=os.environ['MING_BUILD_REF'],
                      source_date_epoch=int(os.environ['SOURCE_DATE_EPOCH']), base=BASE,
                      base_archive_sha256=sha(Path('/cache/base.tar.zst')),
                      source_inventory_sha256=sha(inventory), verified_installed=files,
                      notice_archive_sha256=sha(out / 'sources/notices.tar.gz'),
                      ota_public_key_sha256=OTA, qa_hooks_installed=False,
                      compressed_readback=True, ship_authorized=False, production_signed=False,
                      default_tls_pair_embedded=False, machine_identity='first-installed-boot',
                      byte_identical_rebuild_proven=False)
    if build['profile'] == 'release-candidate':
        provenance['boot_payloads_sha256'] = sha(out / 'sources/boot-payloads.json')
        provenance['live_efi_sha256'] = sha(out / 'live-efi.json')
    with (out / 'profile.json').open('x') as stream:
        json.dump(provenance, stream, sort_keys=True, indent=2)


if __name__ == '__main__':
    main(sys.argv[1])
