"""Drive the real Ming Store backend in the isolated disposable Debian fixture.

Authorization transport is represented by the fixture UID after creating a real
user-owned opaque request. The installed OS's graphical polkit dialog is outside
this container test. No production accounts, credentials or paths are mounted.
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile

import apt

ROOT = Path('/opt/catalog')
UID = 10001
USER = 'catalogfixture'
HOME = Path('/home/catalogfixture')
CATALOG = Path('/usr/share/ming-os/store/catalog')
EVIDENCE = Path('/evidence/backend')
RUNTIME = Path('/run/user') / str(UID)
HISTORY_SOURCE = Path('/etc/apt/sources.list.d/qa-historical.sources')
HISTORY_PIN = Path('/etc/apt/preferences.d/ming-qa-history.pref')


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def guard():
    require(Path('/.dockerenv').is_file() and Path('/etc/ming-catalog-release27-disposable').is_file()
            and Path(__file__).resolve() == ROOT / 'backend.py', 'disposable fixture required')


def load_core():
    spec = importlib.util.spec_from_file_location('storecore', ROOT / 'ming-store-core.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def provider():
    return load_core().DebianAptProvider(CATALOG, appstream_paths=())


def entry(package):
    require(re.fullmatch(r'[a-z0-9][a-z0-9.+-]{0,127}', package), 'invalid package identity')
    item = provider().get(package)
    require(item.get('catalog_round') == '27-release' and item.get('origin') == 'debian-main'
            and item['package_name'] == package and len(item['desktop_ids']) == 1, 'not a new managed channel')
    return item


def command(args, timeout=30, check=True):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                          stdin=subprocess.DEVNULL, check=check, timeout=timeout,
                          env=dict(os.environ, LC_ALL='C.UTF-8', DEBIAN_FRONTEND='noninteractive'))


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def create_request(package, action, version, request_id):
    guard()
    require(os.getuid() == os.geteuid() == UID, 'request needs ordinary fixture user')
    entry(package)
    require(action in {'install', 'update', 'refresh', 'remove'} and
            re.fullmatch('[0-9a-f]{32}', request_id), 'invalid request')
    request = {
        'schema': 'ming.store.transaction.v1', 'uid': UID, 'request_id': request_id,
        'provider': 'debian-apt', 'app_id': package, 'action': action,
        'expected_version': version or None,
        'created_at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
    }
    target = RUNTIME / 'ming-os/store/requests'
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = target / (request_id + '.json')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(request, stream)


def transaction(package, action, version=None, timeout=480, pause=False):
    request_id = secrets.token_hex(16)
    command(['runuser', '-u', USER, '--', '/usr/bin/python3', str(ROOT / 'backend.py'),
             'request', package, action, version or '', request_id], timeout=20)
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as error:
        with subprocess.Popen(['/usr/bin/python3', str(ROOT / 'ming-store-control.py'), action, request_id],
                              stdin=subprocess.PIPE, stdout=output, stderr=error,
                              env=dict(os.environ, PKEXEC_UID=str(UID), LC_ALL='C.UTF-8',
                                       DEBIAN_FRONTEND='noninteractive')) as proc:
            # Match the Store UI's stream negotiation, keeping stdin open so
            # the download phase does not interpret EOF as a user pause.
            proc.stdin.write(b'1p' if pause else b'1')
            proc.stdin.flush()
            try:
                exit_code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                raise
        output.seek(0)
        messages = []
        for line in output:
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    messages.append(value)
            except (UnicodeError, ValueError):
                continue
    result = next((value for value in reversed(messages) if 'ok' in value), {})
    return {'exit_code': exit_code, 'ok': result.get('ok') is True,
            'state': result.get('state'), 'installed_state': result.get('installed_state'),
            'refresh_failed': result.get('refresh_failed', []),
            'phases': list(dict.fromkeys(value.get('state') for value in messages
                                        if value.get('event') == 'progress'))}


def candidate(package):
    resolved = provider().resolve(package)
    version = apt.Cache()[package].candidate
    require(version and version.version == resolved['resolved_version'], 'candidate changed')
    return {'version': version.version, 'architecture': version.architecture, 'source': version.source_name,
            'sha256': version.record['SHA256'], 'download_bytes': version.size,
            'installed_bytes': version.installed_size,
            'origins': [{'origin': source.origin, 'label': source.label, 'codename': source.codename,
                         'component': source.component, 'trusted': source.trusted}
                        for source in version.origins if source.archive != 'now']}


def archive_inventory():
    """Inspect archive identities once, not once per historical dependency."""
    result = {}
    for path in Path('/var/cache/apt/archives').glob('*.deb'):
        require(path.is_file() and not path.is_symlink(), 'unexpected APT archive type')
        fields = command(['dpkg-deb', '--showformat=${Package}\t${Architecture}\t${Version}',
                          '--show', str(path)], timeout=10, check=False).stdout.split('\t')
        if len(fields) == 3:
            result.setdefault(tuple(fields), []).append(path)
    return result


def archive(package, metadata, inventory=None):
    inventory = archive_inventory() if inventory is None else inventory
    paths = inventory.get((package, metadata['architecture'], metadata['version']), [])
    if len(paths) != 1:
        return {'matches_signed_index': False,
                'reason': 'archive-not-retained' if not paths else 'ambiguous-archive-identity'}
    path = paths[0]
    checksum = sha256(path)
    return {'bytes': path.stat().st_size, 'sha256': checksum, 'matches_signed_index': checksum == metadata['sha256']}


def owned_desktop(item):
    path = Path('/usr/share/applications') / item['desktop_ids'][0]
    paths = command(['dpkg-query', '-L', item['package_name']]).stdout.splitlines()
    require(str(path) in paths and path.is_file(), 'catalog desktop ID is not package-owned')
    return path


def check_readback(item, metadata, operation):
    state = provider().installed_state(item['package_name'])
    require(operation['ok'] and operation['exit_code'] == 0 and state['installed']
            and state['version'] == metadata['version'] and state['architecture'] == metadata['architecture'],
            'Store exact installation readback failed')
    require(operation['installed_state'] == state, 'Store readback differs from dpkg')
    return state


def dpkg_inventory():
    rows = command(['dpkg-query', '-W', '-f=${db:Status-Abbrev}\t${Package}\t${Architecture}\t${Version}\n']).stdout
    result = {}
    for line in rows.splitlines():
        fields = line.split('\t')
        if len(fields) == 4 and len(fields[0]) >= 2 and fields[0][1] == 'i':
            result[(fields[1], fields[2])] = fields[3]
    return result


def inventory_digest(inventory):
    rows = sorted((name, architecture, version) for (name, architecture), version in inventory.items())
    return hashlib.sha256(json.dumps(rows, separators=(',', ':')).encode()).hexdigest()


def verify_inventory(before, report, *, remove_package=None):
    after = dpkg_inventory()
    removed = sorted(key for key in before if key not in after)
    changed = [key for key in before if key in after and before[key] != after[key]]
    downgraded = [key for key in changed if command([
        'dpkg', '--compare-versions', after[key], 'lt', before[key],
    ], check=False).returncode == 0]
    report['dpkg_inventory'] = {'before_sha256': inventory_digest(before), 'after_sha256': inventory_digest(after),
                                'before_count': len(before), 'after_count': len(after),
                                'added_count': len(set(after) - set(before)),
                                'removed_packages': [name for name, _ in removed],
                                'downgraded_packages': [name for name, _ in downgraded],
                                'changed_versions': [{'package': name, 'architecture': arch,
                                                      'before': before[(name, arch)], 'after': after[(name, arch)]}
                                                     for name, arch in changed]}
    allowed = set() if remove_package is None else {key for key in before if key[0] == remove_package}
    require(not downgraded and set(removed) == allowed,
            'package operation changed installed package inventory through an unexpected removal or downgrade')


def history_preflight(target):
    """Read the real solver plan before the exact package's authorized install."""
    result = command(['apt-get', '-s', '--no-remove', '--no-install-recommends',
                      '-o', 'APT::Get::AllowDowngrades=false', 'install', target],
                     timeout=60, check=False)
    installs = []
    downgrades = []
    for line in result.stdout.splitlines():
        match = re.match(r'^Inst (\S+)(?: \[([^]]+)\])? \((\S+)', line)
        if not match:
            continue
        package, previous, version = match.groups()
        installs.append({'package': package, 'previous_version': previous, 'version': version})
        if previous and command(['dpkg', '--compare-versions', version, 'lt', previous],
                                check=False).returncode == 0:
            downgrades.append(package)
    removals = [line.split()[1] for line in result.stdout.splitlines() if line.startswith('Remv ')]
    message = result.stdout + '\n' + result.stderr
    dependencies = sorted(set(re.findall(r'(?:Depends|PreDepends|Pre-Depends):\s*([a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?)',
                                        message)))[:40]
    return {'exit_code': result.returncode, 'planned_installs': installs, 'planned_downgrades': downgrades,
            'planned_removals': removals, 'solver_dependency_names': dependencies}


def verified_history_plan(plan):
    """Inspect every actual solver target against the signed APT indices."""
    cache = apt.Cache()
    packages = []
    try:
        for row in plan['planned_installs']:
            name = row['package']
            package = cache[name] if name in cache else cache[name.split(':', 1)[0]]
            version = next((value for value in package.versions if value.version == row['version']), None)
            require(version is not None, 'planned historical dependency unavailable in APT indices')
            origins = [entry for entry in version.origins if entry.archive != 'now']
            require(origins and all(entry.trusted is True and entry.origin == 'Debian'
                    and entry.label in {'Debian', 'Debian-Security'} and entry.component == 'main'
                    and entry.codename in {'trixie', 'trixie-updates', 'trixie-security'} for entry in origins),
                    'historical dependency plan contains an unverified source')
            historical = all(entry.site == 'snapshot.debian.org' for entry in origins)
            require(not historical or not row['previous_version'],
                    'historical dependency would replace an already-installed package')
            checksum = version.record['SHA256']
            require(re.fullmatch('[0-9a-f]{64}', checksum), 'historical dependency lacks signed-index SHA256')
            packages.append(dict(row, sha256=checksum, source_package=version.source_name,
                                 architecture=version.architecture, historical_only=historical))
        return packages
    finally:
        cache.close()


def native_plan(item):
    """Choose one exact old target from the verified current-image candidate."""
    allowed = json.loads((ROOT / 'native-history-targets.json').read_text())
    package = item['package_name']
    require(package in allowed, 'native historical ABI target is not reviewed')
    current = candidate(package)
    discovery = json.loads((ROOT / 'snapshot-versions.json').read_text())
    rows = discovery['packages'][package]['historical_different_versions']
    stamp = allowed[package]['snapshot']
    old = next((row for row in rows if row['snapshot'] == stamp and command([
        'dpkg', '--compare-versions', row['version'], 'lt', current['version'],
    ], check=False).returncode == 0), None)
    require(old is not None, 'native historical pilot has no verified lower candidate')
    reference = discovery['snapshots'][old['snapshot']]
    return {'package': item['package_name'], 'current_signed_candidate': current,
            'older': old, 'reference': reference}


def native_verify(item, report):
    plan = json.loads((ROOT / 'native-plan.json').read_text())
    allowed = json.loads((ROOT / 'native-history-targets.json').read_text())
    package = item['package_name']
    require(plan['package'] == package and package in allowed, 'native fixture identity mismatch')
    old, reference = plan['older'], plan['reference']
    require(old['snapshot'] == allowed[package]['snapshot'], 'native package snapshot differs from reviewed group')
    stamp = old['snapshot']
    releases = [path for path in Path('/var/lib/apt/lists').glob('*snapshot.debian.org*InRelease')
                if stamp in path.name and path.is_file()]
    require(len(releases) == 1 and sha256(releases[0]) == reference['inrelease_sha256'],
            'native historical signed index digest differs from plan')
    history = candidate(item['package_name'])
    require(history['version'] == old['version'] and history['sha256'] == old['sha256']
            and history['source'] == item['source_package']
            and command(['dpkg', '--compare-versions', history['version'], 'lt',
                         plan['current_signed_candidate']['version']], check=False).returncode == 0,
            'native historical package is not the pinned older candidate')
    report.update(native_history_base=True, current_signed_candidate=plan['current_signed_candidate'],
                  historical_candidate=history, snapshot=stamp, verified_inrelease_sha256=reference['inrelease_sha256'],
                  built_rootfs_sha256=plan['built_rootfs_sha256'], history_status='verified-older-candidate')
    report['history_preflight'] = history_preflight(item['package_name'] + '=' + history['version'])
    preflight = report['history_preflight']
    require(preflight['exit_code'] == 0 and not preflight['planned_downgrades'] and not preflight['planned_removals'],
            'native historical APT plan requires an unsafe dependency change or is unavailable')
    report['history_signed_plan'] = verified_history_plan(preflight)


def history_prepare(item, report):
    """Select only a genuinely older version from a pinned official snapshot."""
    package = item['package_name']
    if (ROOT / 'native-plan.json').is_file():
        native_verify(item, report)
        return
    discovery = json.loads((ROOT / 'snapshot-versions.json').read_text())
    current = candidate(package)
    report['current_signed_candidate'] = current
    previous = discovery['packages'].get(package, {}).get('historical_different_versions', [])
    older = next((row for row in previous if command([
        'dpkg', '--compare-versions', row['version'], 'lt', current['version'],
    ], check=False).returncode == 0), None)
    if older is None:
        report['history_status'] = 'no-known-older-version'
        return
    stamp = older['snapshot']
    reference = discovery['snapshots'][stamp]
    require(re.fullmatch(r'[0-9]{8}T[0-9]{6}Z', stamp)
            and reference['origin'] == f'https://snapshot.debian.org/archive/debian/{stamp}/'
            and re.fullmatch('[0-9a-f]{64}', reference['inrelease_sha256'])
            and re.fullmatch('[0-9a-f]{64}', older['sha256']), 'invalid pinned snapshot reference')
    require(Path('/etc/apt/sources.list.d/qa.sources').is_file() and not HISTORY_SOURCE.exists()
            and not HISTORY_PIN.exists() and not provider().installed_state(package)['installed'],
            'historical fixture already initialized or target installed')
    companions = older.get('same_source_exact_companions', [])
    require(isinstance(companions, list) and len(companions) <= 10
            and sum(row['download_bytes'] for row in companions) <= 64*1024**2, 'oversized historical companion set')
    targets = [(package, older['version'])]
    for companion in companions:
        name, version = companion['package'], companion['version']
        require(companion['source_package'] == item['source_package']
                and companion['architecture'] in {'all', 'amd64'}
                and re.fullmatch('[0-9a-f]{64}', companion['sha256'])
                and 0 < companion['download_bytes'] <= 32*1024**2,
                'historical companion does not share reviewed source identity')
        fields = command(['dpkg-query', '-W', '-f=${db:Status-Abbrev}\t${Version}', name], check=False).stdout.split('\t')
        require(not fields[0].strip().startswith('ii') or (len(fields) == 2 and fields[1] == version),
                'would change an already-installed historical companion')
        targets.append((name, version))
    require(len({name for name, _ in targets}) == len(targets), 'duplicate historical pin target')
    for name, version in targets:
        require(re.fullmatch(r'[a-z0-9][a-z0-9+.-]{0,127}', name)
                and re.fullmatch(r'[0-9A-Za-z.+:~-]{1,128}', version), 'invalid historical exact pin')
    # Keep current signed trixie available for ordinary dependencies. Suppress
    # the whole historical origin except the exact reviewed package and any
    # same-source exact-version data companion; no dependency downgrade or
    # broad historical APT candidate priority is permitted.
    HISTORY_SOURCE.write_text(f'Types: deb\nURIs: {reference["origin"]}\nSuites: trixie\nComponents: main\n'
                              'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg\nCheck-Valid-Until: no\n')
    HISTORY_PIN.write_text('\n'.join(f'Package: {name}\nPin: version {version}\nPin-Priority: 1001\n'
                                     for name, version in targets) +
                           '\nPackage: *\nPin: origin "snapshot.debian.org"\nPin-Priority: -1\n')
    report['historical_pin_targets'] = [{'package': name, 'version': version} for name, version in targets]
    report['refresh'] = transaction(package, 'refresh', timeout=360)
    require(report['refresh']['ok'] and report['refresh']['exit_code'] == 0,
            'authenticated historical APT refresh failed')
    releases = [file for file in Path('/var/lib/apt/lists').glob('*snapshot.debian.org*InRelease')
                if stamp in file.name and file.is_file()]
    require(len(releases) == 1 and sha256(releases[0]) == reference['inrelease_sha256'],
            'historical signed InRelease digest does not match the chosen snapshot')
    report['verified_inrelease_sha256'] = reference['inrelease_sha256']
    historical = candidate(package)
    require(historical['version'] == older['version'] and historical['source'] == item['source_package']
            and historical['sha256'] == older['sha256'], 'historical signed package identity does not match the pin')
    report['historical_candidate'] = historical
    report['snapshot'] = stamp
    report['history_status'] = 'verified-older-candidate'
    if companions:
        cache = apt.Cache()
        try:
            for companion in companions:
                resolved = cache[companion['package']].candidate
                require(resolved and resolved.version == companion['version']
                        and resolved.source_name == companion['source_package']
                        and resolved.record['SHA256'] == companion['sha256'], 'companion signed package differs from pin')
        finally:
            cache.close()
    plan = history_preflight(package + '=' + historical['version'])
    report['history_preflight_strict'] = plan
    if (plan['exit_code'] != 0 and not plan['planned_downgrades'] and not plan['planned_removals']
            and plan['solver_dependency_names']):
        # A dependency absent from today's archive may have existed under a
        # different ABI package name in this very same authenticated snapshot.
        # Priority 1 permits only a solver-required older package that can
        # coexist with the current base; current trixie remains preferred.
        previous = HISTORY_PIN.read_text()
        require(previous.count('Pin-Priority: -1') == 1, 'unexpected historical source priority')
        HISTORY_PIN.write_text(previous.replace('Pin-Priority: -1', 'Pin-Priority: 1'))
        report['historical_dependency_policy'] = 'same-signed-snapshot-coexistence'
        plan = history_preflight(package + '=' + historical['version'])
    else:
        report['historical_dependency_policy'] = 'target-and-exact-companions-only'
    report['history_preflight'] = plan
    require(plan['exit_code'] == 0 and not plan['planned_downgrades'] and not plan['planned_removals'],
            'historical install dependency plan is unsafe or unavailable')
    report['history_signed_plan'] = verified_history_plan(plan)


def install(item, report):
    package = item['package_name']
    dynamic = json.loads((ROOT / 'dynamic.json').read_text())
    report['delta'] = {'new_to_current_signed_dep11': package not in dynamic['packages']
                       and item['source_package'] not in dynamic['source_packages'],
                       'dynamic_baseline_count': dynamic['count'], 'indices': dynamic['indices'],
                       'apt_candidate_benchmark': dynamic.get('apt_candidate_benchmark')}
    require(report['delta']['new_to_current_signed_dep11'], 'already available through Debian AppStream')
    before = provider().installed_state(package)
    require(not before['installed'], 'baseline package already installed')
    metadata = candidate(package)
    report['candidate'] = metadata
    history_path = EVIDENCE / 'history-prepare.json'
    if history_path.exists():
        history = json.loads(history_path.read_text())
        require(history.get('passed') and history['history_status'] == 'verified-older-candidate'
                and history['historical_candidate'] == metadata, 'historical candidate changed after review')
        report['historic_install'] = True
    initial_inventory = dpkg_inventory()
    report['dpkg_inventory_before_install_sha256'] = inventory_digest(initial_inventory)
    report['solver_preflight'] = history_preflight(package + '=' + metadata['version'])
    status_digest = sha256(Path('/var/lib/dpkg/status'))
    report['wrong_version_rejection'] = transaction(package, 'install', '0~ming-qa-invalid')
    report['preflight_preserved_dpkg'] = sha256(Path('/var/lib/dpkg/status')) == status_digest
    require(report['wrong_version_rejection']['state'] == 'candidate_changed'
            and report['preflight_preserved_dpkg'], 'wrong candidate must be rejected without a package mutation')
    report['paused_download'] = transaction(package, 'install', metadata['version'], timeout=40, pause=True)
    report['paused_download_preserved_dpkg'] = sha256(Path('/var/lib/dpkg/status')) == status_digest
    require(report['paused_download']['state'] == 'paused' and report['paused_download_preserved_dpkg'],
            'real Store download pause did not preserve the package database')
    report['transaction'] = transaction(package, 'install', metadata['version'])
    report['readback'] = check_readback(item, metadata, report['transaction'])
    verify_inventory(initial_inventory, report)
    archives = archive_inventory()
    report['download'] = archive(package, metadata, archives)
    require(report['download']['matches_signed_index'] and 'downloading' in report['transaction']['phases'],
            'the real Store download did not leave a matching signed-index archive and progress')
    if report.get('historic_install'):
        after = dpkg_inventory()
        evidence = []
        for row in history['history_signed_plan']:
            name = row['package'].split(':', 1)[0]
            require(after.get((name, row['architecture'])) == row['version'],
                    'actual historical package plan does not match installed dependency versions')
            if row['historical_only']:
                proof = archive(name, row, archives)
                require(proof['matches_signed_index'], 'historical dependency archive did not match signed index')
                evidence.append({'package': name, 'version': row['version'], 'sha256': proof['sha256']})
        report['historical_dependency_archives'] = evidence
    report['desktop'] = owned_desktop(item).name
    copyright_path = Path('/usr/share/doc') / package / 'copyright'
    require(copyright_path.is_file() and copyright_path.stat().st_size > 0, 'package copyright record missing')
    report['copyright_record_sha256'] = sha256(copyright_path)
    fixture = HOME / '.local/share/ming-catalog-qa-user-data'
    fixture.parent.mkdir(parents=True, exist_ok=True)
    for directory in (HOME / '.local', fixture.parent):
        os.chown(directory, UID, UID)
    fixture.write_bytes(b'Ming catalog isolated user data fixture\n')
    os.chown(fixture, UID, UID)
    report['user_data_sha256'] = sha256(fixture)


def update(item, report):
    package = item['package_name']
    before = provider().installed_state(package)
    require(before['installed'], 'update needs initial installed state')
    report['previous_version'] = before['version']
    initial_inventory = dpkg_inventory()
    native = (ROOT / 'native-plan.json').is_file()
    keyring = '/usr/share/keyrings/debian-archive-keyring.gpg'
    if native:
        keyring = '/usr/local/share/ming-qa-debian-keyring.gpg'
        old_source = Path('/etc/apt/sources.list.d/qa.sources')
        require(old_source.is_file() and 'snapshot.debian.org/archive/debian/' in old_source.read_text()
                and Path(keyring).is_file(), 'native history source identity missing')
        pending_source = old_source.with_suffix('.new')
        require(not pending_source.exists(), 'native source transition already pending')
        pending_source.write_text('Types: deb\nURIs: https://deb.debian.org/debian\nSuites: trixie\nComponents: main\n'
                                  f'Signed-By: {keyring}\n')
        os.replace(pending_source, old_source)
        report.update(historic_to_current_upgrade=True, native_history_base=True)
    elif HISTORY_SOURCE.exists() or HISTORY_PIN.exists():
        require(HISTORY_SOURCE.is_file() and HISTORY_PIN.is_file()
                and HISTORY_SOURCE.resolve() == HISTORY_SOURCE and HISTORY_PIN.resolve() == HISTORY_PIN,
                'historical fixture source or pin missing')
        HISTORY_PIN.unlink()
        HISTORY_SOURCE.unlink()
        report['historic_to_current_upgrade'] = True
    source = Path('/etc/apt/sources.list.d/qa-update.sources')
    source.write_text(
        'Types: deb\nURIs: https://deb.debian.org/debian\nSuites: trixie-updates\nComponents: main\n'
        f'Signed-By: {keyring}\n\n'
        'Types: deb\nURIs: https://security.debian.org/debian-security\nSuites: trixie-security\nComponents: main\n'
        f'Signed-By: {keyring}\n')
    report['refresh'] = transaction(package, 'refresh', timeout=360)
    require(report['refresh']['ok'] and report['refresh']['exit_code'] == 0, 'signed Store refresh failed')
    metadata = candidate(package)
    report['candidate'] = metadata
    if metadata['version'] == before['version']:
        report['update_status'] = 'no-new-version'
        report['readback'] = provider().installed_state(package)
        require(before == report['readback'] and not report.get('historic_to_current_upgrade'),
                'package changed during refresh alone or historical fixture has no current upgrade')
        report['same_version_rejection'] = transaction(package, 'update', metadata['version'])
        require(report['same_version_rejection']['state'] == 'candidate_not_newer'
                and before == provider().installed_state(package), 'same version update was not safely rejected')
        verify_inventory(initial_inventory, report)
        require(report['dpkg_inventory']['before_sha256'] == report['dpkg_inventory']['after_sha256'],
                'refresh and rejected same candidate unexpectedly changed package inventory')
        return
    require(command(['dpkg', '--compare-versions', metadata['version'], 'gt', before['version']],
                    check=False).returncode == 0, 'candidate would be a downgrade')
    report['transaction'] = transaction(package, 'update', metadata['version'])
    if native:
        # A genuine dependency update may replace Python itself. Re-exec a
        # fresh interpreter for the final signed candidate and package readback.
        pending = EVIDENCE / 'native-update-pending.json'
        pending.write_text(json.dumps({'report': report, 'before': before, 'metadata': metadata,
                                       'inventory': [[name, arch, version] for (name, arch), version
                                                     in initial_inventory.items()]}))
        os.execv('/usr/bin/python3', ['/usr/bin/python3', str(ROOT / 'backend.py'), 'native-update-readback', package])
    complete_update(item, report, metadata, before, initial_inventory)


def complete_update(item, report, metadata, before, initial_inventory):
    package = item['package_name']
    report['readback'] = check_readback(item, metadata, report['transaction'])
    verify_inventory(initial_inventory, report)
    report['download'] = archive(package, metadata)
    require(report['download']['matches_signed_index'], 'updated archive did not match signed package metadata')
    report['desktop'] = owned_desktop(item).name
    status_digest = sha256(Path('/var/lib/dpkg/status'))
    report['stale_old_version_rejection'] = transaction(package, 'update', before['version'])
    report['same_version_rejection'] = transaction(package, 'update', metadata['version'])
    report['rejected_requests_preserved_dpkg'] = sha256(Path('/var/lib/dpkg/status')) == status_digest
    require(report['stale_old_version_rejection']['state'] == 'candidate_changed'
            and report['same_version_rejection']['state'] == 'candidate_not_newer'
            and report['rejected_requests_preserved_dpkg'], 'old/same candidate update was not safely rejected')
    report['update_status'] = 'updated'


def remove(item, report):
    package = item['package_name']
    desktop = owned_desktop(item)
    fixture = HOME / '.local/share/ming-catalog-qa-user-data'
    expected = json.loads((EVIDENCE / 'install.json').read_text())['user_data_sha256']
    initial_inventory = dpkg_inventory()
    report['transaction'] = transaction(package, 'remove', timeout=180)
    report['readback'] = provider().installed_state(package)
    verify_inventory(initial_inventory, report, remove_package=package)
    report['desktop_removed'] = not desktop.exists()
    report['user_data_preserved'] = fixture.is_file() and sha256(fixture) == expected
    require(report['transaction']['ok'] and report['transaction']['exit_code'] == 0
            and not report['readback']['installed'] and report['desktop_removed'] and report['user_data_preserved'],
            'Store package removal/readback or user data preservation failed')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('stage', choices=['request', 'native-plan', 'native-update-readback', 'history-prepare', 'install', 'update', 'remove'])
    parser.add_argument('package')
    parser.add_argument('request_fields', nargs='*')
    args = parser.parse_args()
    guard()
    if args.stage == 'request':
        create_request(args.package, *args.request_fields)
        return 0
    require(os.getuid() == os.geteuid() == 0 and not args.request_fields,
            'operation requires disposable fixture backend')
    if args.stage == 'native-plan':
        print(json.dumps(native_plan(entry(args.package))))
        return 0
    native_readback = args.stage == 'native-update-readback'
    stage = 'update' if native_readback else args.stage
    report = {'package': args.package, 'stage': stage, 'passed': False,
              'real_ming_store_backend': True, 'graphical_polkit_tested': False}
    try:
        item = entry(args.package)
        if native_readback:
            pending = json.loads((EVIDENCE / 'native-update-pending.json').read_text())
            require((ROOT / 'native-plan.json').is_file() and pending['report']['package'] == args.package,
                    'native upgrade continuation identity mismatch')
            report = pending['report']
            current = candidate(args.package)
            require(current['version'] == pending['metadata']['version']
                    and current['sha256'] == pending['metadata']['sha256'],
                    'native update candidate changed before fresh-process readback')
            inventory = {(name, arch): version for name, arch, version in pending['inventory']}
            report['fresh_python_readback_version'] = sys.version.split()[0]
            complete_update(item, report, pending['metadata'], pending['before'], inventory)
        else:
            {'history-prepare': history_prepare, 'install': install, 'update': update, 'remove': remove}[stage](item, report)
        report['passed'] = True
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        report['failure'] = str(error) if type(error) is RuntimeError else type(error).__name__
    finally:
        if stage in {'install', 'update', 'remove'}:
            try:
                audit = command(['dpkg', '--audit'], timeout=30, check=False)
                report['dpkg_audit_clean'] = audit.returncode == 0 and not audit.stdout.strip() and not audit.stderr.strip()
                if not report['passed'] and report.get('dpkg_inventory_before_install_sha256'):
                    digest = inventory_digest(dpkg_inventory())
                    report['dpkg_inventory_after_failed_install_sha256'] = digest
                    report['failed_install_preserved_dpkg_inventory'] = digest == report['dpkg_inventory_before_install_sha256']
                if report['passed'] and not report['dpkg_audit_clean']:
                    report['passed'] = False
                    report['failure'] = 'package manager audit reported unfinished or inconsistent state'
            except (OSError, subprocess.SubprocessError):
                report['dpkg_audit_clean'] = False
                report['passed'] = False
        (EVIDENCE / (stage + '.json')).write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
