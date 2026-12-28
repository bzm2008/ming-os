"""Disposable Alpha 4 -> Beta 1 OSTree content experiment. See README.md."""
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
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

GIB = 1024 ** 3
APPS = (
    'usr/local', 'usr/bin/ming*', 'usr/sbin/ming*', 'usr/lib/ming*',
    'usr/share/ming*', 'usr/share/backgrounds/ming*', 'usr/share/applications/ming*',
    'usr/share/icons/hicolor/*/apps/ming*', 'usr/share/pixmaps/ming*',
    'usr/share/xgreeters/ming*', 'usr/share/xsessions/ming*',
    'usr/share/keyrings/ming*', 'usr/share/polkit-1/actions/*ming*',
    'usr/lib/*/calamares/modules/ming*', 'usr/lib/systemd/*/ming*',
    'usr/bin/papyrus*', 'usr/share/applications/papyrus*', 'usr/share/doc/ming*',
    'usr/share/dbus-1/services/*ming*', 'usr/share/dbus-1/system-services/*ming*',
)
LANDMARKS = (
    'usr/local/lib/ming-os', 'usr/lib/ming-os', 'usr/lib/ming-tea',
    'usr/share/ming-os', 'usr/share/ming-papyrus',
)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def progress(message):
    print(message, file=sys.stderr, flush=True)


def run(*args, combine=False):
    return subprocess.check_output([str(s) for s in args], timeout=1200,
                                   stderr=subprocess.STDOUT if combine else None,
                                   stdin=subprocess.DEVNULL).decode('utf-8', 'surrogateescape').strip()


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_image(folder, version):
    receipt = folder / 'build.json'
    images = list(folder.glob('*.iso'))
    require(len(images) == 1 and all(stat.S_ISREG(p.lstat().st_mode)
                                     for p in [receipt] + images), 'Expected one ISO and build.json')
    image = images[0]
    data = json.loads(receipt.read_text())
    require(data['version'] == version and data['architecture'] == 'amd64'
            and ((version == '27.0.0-alpha.4' and data['profile'] == 'vm-test' and data['release_eligible'] is False)
                 or (version == '27.0.0-rc.3' and data['profile'] == 'beta-candidate'
                     and data['release_eligible'] is True and data['xiahai_included'] is False))
            and re.fullmatch('[a-f0-9]{40}', data['source_commit']), 'Unexpected build identity')
    require(image.stat().st_size == data['iso_size'] and sha256(image) == data['iso_sha256'],
            'ISO does not match build.json')
    result = run('xorriso', '-no_rc', '-indev', image, '-find', '/live/filesystem.squashfs',
                 '-exec', 'report_lba', '--', combine=True)
    extents = re.findall(r'File data lba:\s*(\d+)\s*,\s*(\d+)\s*,', result)
    require(len(extents) == 1 and extents[0][0] == '0', 'Expected one SquashFS extent')
    offset = int(extents[0][1]) * 2048
    unpack = ('unsquashfs', '-offset', offset, '-no-progress', '-no-xattrs')
    embedded = json.loads(run(*unpack, '-cat', image, 'etc/ming-os-build.json'))
    keys = ('version', 'architecture', 'source_commit', 'profile', 'build_id',
            'release_eligible', 'xiahai_included')
    require(embedded == {k: data[k] for k in keys}, 'Embedded build identity mismatch')
    return image, unpack, dict(embedded, iso_sha256=data['iso_sha256'],
                               iso_size=data['iso_size'], squashfs_offset=offset)


def budget(tmp, images, paths):
    # Estimate one expanded tree and one deduplicated archive, plus filesystem
    # blocks for small objects, directories and a runner free-space reserve.
    totals = []
    for image, unpack, _ in images:
        listing = run(*unpack, '-lln', image, *paths).splitlines()
        sizes = [int(line.split(None, 3)[2]) for line in listing if line.startswith('-')]
        require(sizes, 'No regular files found in requested scope')
        totals.append(dict(regular_files=len(sizes), logical_bytes=sum(sizes), entries=len(listing)))
    entries = max(t['entries'] for t in totals)
    expanded = max(t['logical_bytes'] for t in totals)
    fs = shutil.disk_usage(str(tmp))
    reserve = max(GIB, fs.total // 32)
    need = expanded * 3 // 2 + entries * 8192 + reserve
    inode_need = entries * 2 + 50000
    inodes = os.statvfs(str(tmp)).f_favail
    return dict(paths=list(paths), images=totals, estimated_bytes=need, available_bytes=fs.free,
                reserve_bytes=reserve, estimated_inodes=inode_need, available_inodes=inodes,
                fits=fs.free >= need and inodes >= inode_need)


def inventory(root, normalize=False, with_inodes=False):
    """Capture normalized payload, never following links inside the tree."""
    records, inodes = {}, {}
    mask = 0o755 if normalize else 0o7777

    def visit(directory, prefix):
        with os.scandir(str(directory)) as items:
            for entry in items:
                name = prefix + entry.name
                info = entry.stat(follow_symlinks=False)
                mode = info.st_mode
                if stat.S_ISLNK(mode):
                    records[name] = ('link', os.readlink(entry.path))
                elif stat.S_ISDIR(mode):
                    records[name] = ('dir', mode & mask)
                    visit(entry.path, name + '/')
                elif stat.S_ISREG(mode):
                    records[name] = ('file', mode & mask, info.st_size, sha256(Path(entry.path)))
                    if with_inodes:
                        inodes[name] = (info.st_dev, info.st_ino)
                else:
                    raise RuntimeError('Unexpected special file in payload')

    visit(root, '')
    return records, inodes


def describe(records):
    digest = hashlib.sha256()
    counts = collections.Counter()
    size = 0
    for path, record in sorted(records.items()):
        line = json.dumps([path, record], separators=(',', ':'), ensure_ascii=True)
        digest.update((line + '\n').encode('ascii'))
        counts[record[0]] += 1
        if record[0] == 'file':
            size += record[2]
    return dict(entries_by_type=dict(counts), logical_bytes=size, manifest_sha256=digest.hexdigest())


def objects(repo):
    # archive-z2 object st_size, excluding block rounding, refs and summaries.
    return {p.relative_to(repo).as_posix(): p.stat().st_size for p in
            (repo / 'objects').glob('*/*') if stat.S_ISREG(p.lstat().st_mode)}


def summarize_objects(table):
    kinds = {}
    for name, size in table.items():
        item = kinds.setdefault(name.rsplit('.', 1)[-1], dict(count=0, bytes=0))
        item['count'] += 1
        item['bytes'] += size
    return dict(count=len(table), bytes=sum(table.values()), by_type=kinds)


def compose(tmp, origin, signing, image_info, paths, branch, expected_files, parent=None):
    image, unpack, identity = image_info
    progress('Extracting and signing ' + branch)
    start = time.monotonic()
    with tempfile.TemporaryDirectory(dir=str(tmp)) as stage:
        root = Path(stage) / 'tree'
        # Non-root unsquashfs inherits our umask. Preserve all canonical read
        # and execute bits under the private 0700 parent. No threads yet.
        previous = os.umask(0o022)
        try:
            run(*unpack, '-strict-errors', '-dest', root, image, *paths)
        finally:
            os.umask(previous)
        extracted = time.monotonic()
        records, _ = inventory(root, normalize=True)
        info = describe(records)
        require(info['entries_by_type']['file'] == expected_files, 'Incomplete extraction')
        require(all(records.get(name, ('',))[0] == 'dir' for name in LANDMARKS),
                'Missing Ming application roots')
        inspected = time.monotonic()
        options = ['--parent=' + parent] if parent else []
        commit = origin('commit', '--branch=' + branch, '--subject=' + identity['build_id'],
                        '--canonical-permissions', '--no-xattrs', '--tree=dir=' + str(root),
                        *signing, *options)
        require(re.fullmatch('[a-f0-9]{64}', commit), 'Unexpected commit ID')
        committed = time.monotonic()
    info.update(identity=identity, commit=commit, extract_seconds=round(extracted - start, 3),
                inventory_seconds=round(inspected - extracted, 3),
                compose_seconds=round(committed - inspected, 3))
    return info, records


class Loopback(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    request_queue_size = 32


class Handler(BaseHTTPRequestHandler):
    """Expose only regular archive objects and OSTree discovery files."""
    protocol_version = 'HTTP/1.1'
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def do_GET(self):
        name = self.path[1:]
        if name not in self.server.allowed or not self.path.startswith('/'):
            self.send_error(404)
            return
        source = self.server.origin / name
        with source.open('rb') as stream:
            size = os.fstat(stream.fileno()).st_size
            self.send_response(200)
            self.send_header('Content-Length', str(size))
            self.end_headers()
            shutil.copyfileobj(stream, self.wfile, length=128 * 1024)
        with self.server.lock:
            self.server.served[name] += size
            self.server.requests += 1


def allocated(directory):
    return int(run('du', '-s', '-B1', directory).split()[0])


def deploy(client, cache, remote, branch, info, expected):
    progress('Pulling and checking out ' + branch)
    start = time.monotonic()
    client('pull', '--untrusted', '--disable-static-deltas', remote, branch)
    pulled = time.monotonic()
    require(client('rev-parse', remote + ':' + branch) == info['commit'], 'Wrong remote commit')
    checkout = time.monotonic()
    client('checkout', '--user-mode', info['commit'], cache / branch)
    finished = time.monotonic()
    records, inodes = inventory(cache / branch, with_inodes=True)
    require(records == expected, 'Checkout differs from the ISO payload')
    info.update(pull_seconds=round(pulled - start, 3), checkout_seconds=round(finished - checkout, 3),
                prepare_seconds=round(finished - start, 3), client_allocated_bytes=allocated(cache))
    return inodes


def evaluate(tmp, images, signer):
    preflight = [budget(tmp, images, ('usr',))]
    if not preflight[0]['fits']:
        progress('Insufficient space or inodes for /usr. Checking Ming application scope.')
        preflight.append(budget(tmp, images, APPS))
    plan = preflight[-1]
    require(plan['fits'], 'Insufficient runner capacity: ' + json.dumps(preflight))
    progress('Space preflight: ' + json.dumps(preflight))
    paths = plan['paths']
    repo = tmp / 'origin'
    cache = tmp / 'client'
    cache.mkdir()

    def origin(*args):
        return run('ostree', '--repo=' + str(repo), *args)

    def client(*args):
        return run('ostree', '--repo=' + str(cache / 'repo'), *args)

    def add_remote(name, url):
        client('remote', 'add', '--set=gpg-verify=true', '--set=gpg-verify-summary=true',
               '--gpg-import=' + str(public), name, url)

    public = tmp / 'test.gpg'
    gpg = ('gpg', '--batch', '--homedir', signer)
    run(*gpg, '--pinentry-mode', 'loopback', '--passphrase', '', '--quick-generate-key',
        'Ming OS CI only <tree@example.invalid>', 'ed25519', 'sign', '1d')
    key = next(row.split(':')[9] for row in run(*gpg, '--with-colons', '--list-keys').splitlines()
               if row.startswith('fpr:'))
    run(*gpg, '--output', public, '--export', key)
    signing = ('--gpg-homedir=' + str(signer), '--gpg-sign=' + key)
    origin('init', '--mode=archive')
    client('init', '--mode=bare-user-only')
    a, before = compose(tmp, origin, signing, images[0], paths, 'alpha',
                        plan['images'][0]['regular_files'])
    baseline = objects(repo)
    b, after = compose(tmp, origin, signing, images[1], paths, 'beta',
                       plan['images'][1]['regular_files'], parent=a['commit'])
    require(before != after and origin('rev-parse', b['commit'] + '^') == a['commit'],
            'Missing changes or wrong parent')
    all_objects = objects(repo)
    new = {name: size for name, size in all_objects.items() if name not in baseline}
    origin('summary', '--update', *signing)
    origin('fsck', '--quiet')

    # Use a named file:// remote for the cold seed, avoiding one HTTP request
    # per Alpha object. Only Beta's transfer is an HTTP measurement.
    add_remote('seed', repo.as_uri())
    inodes_a = deploy(client, cache, 'seed', 'alpha', a, before)
    active = tmp / 'active'
    active.symlink_to('client/alpha')
    require(inventory(active)[0] == before, 'Initial Alpha activation failed')

    with Loopback(('127.0.0.1', 0), Handler) as server:
        server.origin = repo
        server.allowed = set(all_objects) | {'summary', 'summary.sig', 'config', 'refs/heads/beta'}
        server.served = collections.Counter()
        server.requests = 0
        server.lock = threading.Lock()
        add_remote('upgrade', 'http://127.0.0.1:%s' % server.server_port)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            inodes_b = deploy(client, cache, 'upgrade', 'beta', b, after)
        finally:
            server.shutdown()
            thread.join()
    received = {name: size for name, size in server.served.items() if name in all_objects}
    require(received and 'summary.sig' in server.served and 'summary' in server.served,
            'No signed HTTP upgrade observed')
    require(all(received.get(k, 0) >= v for k, v in new.items()), 'New archive objects missing')
    shared = sum(inodes_a.get(name) == inode for name, inode in inodes_b.items())
    require(shared > 0, 'Expected shared regular-file inodes')
    progress('Verifying client and switching A -> B -> A offline')
    client('fsck', '--quiet')
    switches = []
    for name, expected in [('beta', after), ('alpha', before)]:
        pending = tmp / 'pending'
        start = time.monotonic()
        pending.symlink_to('client/' + name)
        os.replace(str(pending), str(active))
        switched = time.monotonic()
        actual, _ = inventory(active)
        require(actual == expected, 'Offline activation failed for ' + name)
        switches.append(dict(target=name, manifest_sha256=describe(actual)['manifest_sha256'],
                             switch_seconds=round(switched - start, 6),
                             verify_seconds=round(time.monotonic() - switched, 3)))
    common = before.keys() & after.keys()
    return dict(schema='ming27.ostree.iso.v1',
                scope='usr' if len(preflight) == 1 else 'ming-apps',
                preflight=preflight, boot_tested=False, production_client=False,
                signatures='ephemeral CI GPG key only, signed commits and summary',
                ephemeral_key_fingerprint=key, ostree_version=run('ostree', '--version'),
                source_and_client_fsck=True, alpha=a, beta=b,
                alpha_seed_transport='file://', alpha_archive_objects=summarize_objects(baseline),
                beta_new_archive_objects=summarize_objects(new),
                beta_http=dict(successful_gets=server.requests, body_bytes=sum(server.served.values()),
                               archive_objects=summarize_objects(received),
                               discovery_bytes={k: v for k, v in server.served.items()
                                                if k not in all_objects}),
                client_extra_allocated_bytes=b['client_allocated_bytes'] - a['client_allocated_bytes'],
                shared_regular_paths=shared,
                changes=dict(added=len(after.keys() - before.keys()),
                             removed=len(before.keys() - after.keys()),
                             modified=sum(before[k] != after[k] for k in common)),
                offline_switches=switches, reverted_contents=True)


def main():
    require(sys.platform == 'linux' and os.geteuid() != 0
            and os.environ.get('GITHUB_ACTIONS') == 'true',
            'Only for non-root Linux GitHub Actions jobs')
    require(len(sys.argv) == 3, 'Usage: evaluate.py ALPHA4_DIRECTORY BETA1_DIRECTORY')
    runner = Path(os.environ['RUNNER_TEMP']).resolve(strict=True)
    require(runner.is_dir() and runner != Path('/'), 'Missing runner temp directory')
    folders = [Path(s).resolve(strict=True) for s in sys.argv[1:]]
    require(all(runner in p.parents and p.is_dir() for p in folders),
            'Input directories must be under RUNNER_TEMP')
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='tree27-', dir=str(runner)) as dirname:
        tmp = Path(dirname)
        signer = tmp / 'sign'
        verify = tmp / 'verify'
        for path in (signer, verify):
            path.mkdir(mode=0o700)
        os.environ.clear()
        os.environ.update(PATH='/usr/bin:/bin', LC_ALL='C.UTF-8', HOME=dirname, TMPDIR=dirname,
                          GNUPGHOME=str(verify), XDG_RUNTIME_DIR=dirname, XDG_CACHE_HOME=dirname)
        os.chdir(dirname)
        try:
            images = [inspect_image(folder, version) for folder, version in
                      zip(folders, ['27.0.0-alpha.4', '27.0.0-rc.3'])]
            result = evaluate(tmp, images, signer)
        finally:
            for home in (signer, verify):
                run('gpgconf', '--homedir', home, '--kill', 'gpg-agent')
            os.chdir(str(runner))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
