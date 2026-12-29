"""Compose two read-only VM inputs on a fresh, network-isolated hosted runner.

The workflow authenticates both artifacts before invoking this program. Only
deploy/ is input to the subsequent VM packaging step. Never publish the lab.
"""
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile


RUNNER = Path('/home/runner/work/_temp')
LAB = RUNNER / 'boot-lab'
REPO = LAB / 'repo'
DEPLOY = LAB / 'deploy'
VERSIONS = {'alpha': '27.0.0-alpha.4', 'beta': '27.0.0-rc.3'}
# The two names used in the lab initramfs are internal deployment aliases.
# Keep the historical Alpha/Beta task and its pins independent.
RELEASE_PAIR = {'alpha': ('c04', '27.0.0-rc.3'), 'beta': ('candidate', '27.0.0')}
BUILD_KEYS = ('version', 'architecture', 'source_commit', 'profile', 'build_id',
              'release_eligible', 'xiahai_included')


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def progress(message):
    print(message, file=sys.stderr, flush=True)


def run(*args, payload=b'', combined=False):
    return subprocess.check_output(
        list(map(str, args)), input=payload, timeout=1200,
        stderr=subprocess.STDOUT if combined else None,
    ).decode('utf-8', 'surrogateescape').strip()


def ostree(*args):
    return run('ostree', '--repo=' + str(REPO), *args)


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_image(name, version, *, preservation=False):
    folder = RUNNER / (RELEASE_PAIR[name][0] if preservation else name)
    require(stat.S_ISDIR(folder.lstat().st_mode), 'Invalid input directory')
    receipt = folder / 'build.json'
    image = folder / f'ming-os-{version}-amd64.iso'
    require(list(folder.glob('*.iso')) == [image] and
            all(stat.S_ISREG(p.lstat().st_mode) and p.lstat().st_nlink == 1
                for p in (receipt, image)), 'Expected one regular ISO and build.json')
    data = json.loads(receipt.read_bytes())
    if preservation:
        # Bind both exact CI receipts, the public C04 build and the candidate
        # selected by the same four-field request used by the staging VM.
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'vm27'))
        import preservation_pin as gate
        pinned = gate.C04 if name == 'alpha' else gate.request()
        info = gate.identity(data, pinned)
        gate.provenance(folder, info)
        require(data['version'] == version == RELEASE_PAIR[name][1], 'Wrong release pair')
    else:
        require(data['version'] == version and data['architecture'] == 'amd64' and
            ((version == '27.0.0-alpha.4' and data['profile'] == 'vm-test' and data['release_eligible'] is False)
                 or (version == '27.0.0-rc.3' and data['profile'] == 'beta-candidate'
                     and data['release_eligible'] is True and data['xiahai_included'] is False)) and
            data['xiahai_included'] is False and re.fullmatch('[0-9a-f]{40}', data['source_commit']),
            'Unexpected build identity')
    label = 'release' if version == '27.0.0' else version.split('-')[1].replace('.', '')
    prefix = f"2700-{label}-{data['source_commit'][:12]}-"
    require(re.fullmatch(prefix + r'\d{8}T\d{6}Z', data['build_id']), 'Invalid build ID')
    require(image.stat().st_size == data['iso_size'] and sha256(image) == data['iso_sha256'],
            'ISO size or SHA-256 mismatch')
    report = run('xorriso', '-no_rc', '-indev', image, '-find', '/live/filesystem.squashfs',
                 '-exec', 'report_lba', '--', combined=True)
    extents = re.findall(r'File data lba:\s*(\d+)\s*,\s*(\d+)\s*,', report)
    require(len(extents) == 1 and extents[0][0] == '0', 'Expected one SquashFS extent')
    offset = 2048 * int(extents[0][1])
    require(0 < offset < data['iso_size'], 'Invalid SquashFS offset')
    unpack = ('unsquashfs', '-offset', offset, '-no-progress', '-strict-errors')
    embedded = json.loads(run(*unpack, '-cat', image, 'etc/ming-os-build.json'))
    require(embedded == {k: data[k] for k in BUILD_KEYS}, 'Embedded build identity mismatch')
    identity = dict(embedded, iso_sha256=data['iso_sha256'], iso_size=data['iso_size'],
                    squashfs_offset=offset)
    return image, unpack, identity


def extraction_plan(image, unpack, stage):
    # Exclude devices and sockets BEFORE extraction. Never open or create them.
    skipped, files, size = [], 0, 0
    for line in run(*unpack, '-lln', image).split('\n'):
        if line.startswith('-'):
            files += 1
            size += int(line.split(None, 3)[2])
        elif line.startswith(('b', 'c', 's', 'p')):
            match = re.fullmatch(r'([bcsp])\S{9}\s+.*?\s+squashfs-root/(.+)', line)
            require(match and match[1] != 'p', f'Unsupported SquashFS record: {line!r}')
            path = match[2]
            require(re.fullmatch(r'[a-zA-Z0-9_./+-]+', path) and
                    not {'', '.', '..'}.intersection(path.split('/')), 'Unsafe exclusion')
            skipped.append(path)
        elif not line.startswith(('d', 'l')):
            raise RuntimeError(f'Unrecognized SquashFS record: {line!r}')
    free = shutil.disk_usage(LAB).free
    progress(f'{files} regular files, {size} logical bytes, {free} free bytes, '
             f'{len(skipped)} device/socket exclusions')
    require(files and free >= size + 512 * 1024 ** 2, 'Insufficient space for unpacked root')
    options = []
    if skipped:
        exclusions = stage / 'exclude'
        exclusions.write_text(''.join(path + '\n' for path in skipped))
        options = ['-no-wildcards', '-exclude-file', exclusions]
    return options, files, skipped


def inventory(root, inodes=None):
    """Hash contents and Linux metadata without traversing symlinks, including the root."""
    digest = hashlib.sha256()
    counts = collections.Counter()
    total = 0

    def visit(path, name):
        nonlocal total
        info = path.lstat()
        mode = info.st_mode
        attrs = [(key, os.getxattr(path, key, follow_symlinks=False).hex())
                 for key in sorted(os.listxattr(path, follow_symlinks=False))]
        counts['xattrs'] += len(attrs)
        if stat.S_ISDIR(mode):
            counts['directories'] += 1
            value = None
        elif stat.S_ISLNK(mode):
            counts['symlinks'] += 1
            value = os.readlink(path)
        elif stat.S_ISREG(mode):
            counts['regular_files'] += 1
            total += info.st_size
            value = (info.st_size, sha256(path))
            if inodes is not None:
                inodes[name] = (info.st_dev, info.st_ino)
        else:
            raise RuntimeError(f'Unsupported file type at {name!r}')
        record = [name, mode, info.st_uid, info.st_gid, attrs, value]
        digest.update((json.dumps(record, separators=(',', ':')) + '\n').encode('ascii'))
        if stat.S_ISDIR(mode):
            for child in sorted(path.iterdir()):
                visit(child, child.name if not name else name + '/' + child.name)

    visit(root, '')
    return dict(counts, logical_bytes=total, manifest_sha256=digest.hexdigest())


def make_key(home):
    gpg = ('gpg', '--no-options', '--batch', '--homedir', home)
    run(*gpg, '--pinentry-mode', 'loopback', '--passphrase', '', '--quick-generate-key',
        'Ming OS disposable VM QA <boot@example.invalid>', 'ed25519', 'sign', '1d')
    keys = [line.split(':')[9] for line in run(*gpg, '--with-colons', '--list-keys').splitlines()
            if line.startswith('fpr:')]
    require(len(keys) == 1 and re.fullmatch('[0-9A-F]{40}', keys[0]), 'Unexpected CI key')
    run(*gpg, '--output', home / 'public.gpg', '--export', keys[0])
    return keys[0]


def verify_commit(commit, home, fingerprint):
    # Verify the exact OSTree commit bytes with only this job's exported public
    # key. Do not infer success from human-readable "ostree show" output.
    from gi.repository import GLib

    obj = REPO / 'objects' / commit[:2] / (commit[2:] + '.commit')
    require(sha256(obj) == commit, 'Commit checksum mismatch')
    raw = obj.with_suffix('.commitmeta').read_bytes()
    meta = GLib.Variant.new_from_bytes(GLib.VariantType.new('a{sv}'), GLib.Bytes.new(raw), False)
    # libostree _OSTREE_METADATA_GPGSIGS_NAME, encoded as aay.
    signatures = meta.unpack()['ostree.gpgsigs']
    require(len(signatures) == 1, 'Expected one detached OSTree signature')
    status = run('gpgv', '--keyring', home / 'public.gpg', '--status-fd=1', '-', obj,
                 payload=bytes(signatures[0]))
    valid = re.findall(r'^\[GNUPG:\] VALIDSIG ([0-9A-F]+) ', status, re.MULTILINE)
    require(valid == [fingerprint], 'Wrong or invalid CI signature')


def compose(name, source, home, key, parent, consume):
    image, unpack, identity = source
    progress('Extracting and signing ' + name)
    with tempfile.TemporaryDirectory(dir=LAB, prefix='extract-') as tmp:
        stage = Path(tmp)
        root = stage / 'root'
        options, files, skipped = extraction_plan(image, unpack, stage)
        run(*unpack, *options, '-dest', root, image)
        manifest = inventory(root)
        require(manifest['regular_files'] == files, 'Incomplete SquashFS extraction')
        # On supporting builds, move already-inspected content into the bare
        # repository. Only the disposable extracted copy may be consumed.
        args = ['--consume'] if consume else []
        if parent:
            args.append('--parent=' + parent)
        commit = ostree('commit', '--branch=' + name, '--subject=' + identity['build_id'],
                        '--tree=dir=' + str(root), '--gpg-homedir=' + str(home),
                        '--gpg-sign=' + key, *args)
        require(re.fullmatch('[a-f0-9]{64}', commit) and ostree('rev-parse', name) == commit,
                'Unexpected commit or ref')
    verify_commit(commit, home, key)
    return dict(identity=identity, commit=commit, parent=parent, signature_verified=True,
                skipped_devices_and_sockets=skipped, **manifest)


def checkout(name, info):
    progress('Checking out and verifying ' + name)
    root = DEPLOY / name
    ostree('checkout', info['commit'], root)
    inodes = {}
    actual = inventory(root, inodes)
    require(actual['manifest_sha256'] == info['manifest_sha256'],
            f'{name} checkout differs from extracted contents, uid/gid, modes, links or xattrs')
    for program in ('ming-shell', 'ming-wm', 'ming-session'):
        path = 'usr/bin/' + program
        require(path in inodes and (root / path).lstat().st_mode & 0o111,
                'Missing regular executable ' + path)
    build = 'etc/ming-os-build.json'
    require(build in inodes and json.loads((root / build).read_bytes()) ==
            {k: info['identity'][k] for k in BUILD_KEYS}, 'Checkout identity mismatch')
    info['checkout_verified'] = True
    return inodes


def allocated(*paths):
    # One GNU du invocation counts hard links only once across all arguments.
    return int(run('du', '-s', '-B1', '--total', *paths).splitlines()[-1].split()[0])


def evaluate(home, *, preservation=False):
    versions = {name: item[1] for name, item in RELEASE_PAIR.items()} if preservation else VERSIONS
    images = {name: inspect_image(name, version, preservation=preservation)
              for name, version in versions.items()}
    key = make_key(home)
    ostree('init', '--mode=bare')
    consume = '--consume' in ostree('commit', '--help')
    disk = dict(free_before_bytes=shutil.disk_usage(LAB).free)
    alpha = compose('alpha', images['alpha'], home, key, None, consume)
    disk['alpha_repo_bytes'] = allocated(REPO)
    beta = compose('beta', images['beta'], home, key, alpha['commit'], consume)
    require(alpha['manifest_sha256'] != beta['manifest_sha256'] and
            ostree('rev-parse', beta['commit'] + '^') == alpha['commit'], 'Wrong tree history')
    progress('Checking bare OSTree repository')
    ostree('fsck', '--quiet')
    DEPLOY.mkdir()
    a, b = checkout('alpha', alpha), checkout('beta', beta)
    shared = sum(a.get(path) == inode for path, inode in b.items())
    require(shared > 0, 'No regular files shared by hard link')
    disk.update(repo_bytes=allocated(REPO), alpha_bytes=allocated(DEPLOY / 'alpha'),
                beta_bytes=allocated(DEPLOY / 'beta'), deployments_bytes=allocated(DEPLOY),
                repo_and_deployments_bytes=allocated(REPO, DEPLOY),
                free_after_bytes=shutil.disk_usage(LAB).free)
    disk['beta_repo_extra_bytes'] = disk['repo_bytes'] - disk['alpha_repo_bytes']
    return dict(schema='ming27.ostree.boot-compose.v1', scope='full-root', boot_tested=False,
                ostree_version=run('ostree', '--version'), repo_mode='bare', consume=consume,
                ephemeral_key_fingerprint=key, alpha=alpha, beta=beta, shared_regular_paths=shared,
                verified=dict(signatures=True, fsck=True, parent=True, checkouts=True), disk=disk)


def main():
    require(sys.platform == 'linux' and os.geteuid() == 0 and len(sys.argv) == 1 and
            os.environ.get('GITHUB_ACTIONS') == 'true' and
            os.environ.get('MING_TREE_BOOT_QA') == '1' and
            os.environ.get('RUNNER_TEMP') == str(RUNNER) and
            RUNNER.resolve(strict=True) == RUNNER and RUNNER.is_dir(),
            'Only for a disposable GitHub-hosted Linux boot QA job')
    preservation = os.environ.get("MING_PRESERVATION_TREE") == "1"
    if preservation:
        require(os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
                and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-release"
                and os.stat("/proc/self/ns/net").st_ino != os.stat("/proc/1/ns/net").st_ino,
                "Detached release runner required")
    os.umask(0o077)
    LAB.mkdir(mode=0o700)  # Fail closed on reruns and pre-existing paths, including links.
    os.chdir(LAB)
    os.environ.clear()
    os.environ.update(PATH='/usr/bin:/bin', LC_ALL='C.UTF-8', HOME=str(LAB), TMPDIR=str(LAB),
                      XDG_RUNTIME_DIR=str(LAB), XDG_CACHE_HOME=str(LAB), XDG_CONFIG_HOME=str(LAB))
    with tempfile.TemporaryDirectory(dir=LAB, prefix='sign-') as tmp:
        os.environ['GNUPGHOME'] = tmp
        try:
            result = evaluate(Path(tmp), preservation=preservation)
            if preservation:
                result.update(aliases={"alpha": "public RC3 C04", "beta": "release candidate"},
                              production_ota=False, native_ostree_admin=False)
        finally:
            run('gpgconf', '--homedir', tmp, '--kill', 'gpg-agent')
    with (LAB / 'compose.json').open('x') as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write('\n')


if __name__ == '__main__':
    main()
