"""Exact release VM selection: separate test identity and closed app allowlist."""
import json
import os
from pathlib import Path
import re
import sys

CURATED_APPS = {
    'ukui-notebook': ('麒麟便签', 'ukui-notebook.desktop'),
    'dde-calendar': ('深度日历', 'dde-calendar.desktop'),
    'treesheets': ('TreeSheets', 'treesheets.desktop'),
}
# Blender is an existing Debian AppStream app, not a release promotion.
# It gets the same signed-cache VM lifecycle but must be resolved through the
# installed provider at runtime, not an invented static row.
DYNAMIC_APPS = {'blender': ('Blender', 'blender.desktop')}
APPS = dict(CURATED_APPS, **DYNAMIC_APPS)
PIN_LIMIT = re.compile(r'[1-9][0-9]{5,15} [0-9a-f]{40} [0-9a-f]{64} [1-9][0-9]{8,9}')


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def exact_package_status(package, exit_code, raw):
    """Decode dpkg's full status, including an explicit not-installed row."""
    if exit_code == 1 and raw == '':
        return {'installed': False}
    require(exit_code == 0 and 0 < len(raw) < 4096 and raw.endswith('\n') and raw.count('\n') == 1,
            'package-state')
    fields = raw[:-1].split('\t')
    require(len(fields) == 4 and fields[0] == package, 'package-state')
    _, status, version, arch = fields
    columns = status.split(' ')
    require(len(columns) == 3 and columns[0] in ('unknown', 'install', 'hold', 'deinstall', 'purge')
            and columns[1] == 'ok', 'package-state')
    if columns[2] in ('not-installed', 'config-files'):
        return {'installed': False}
    require(columns[2] == 'installed' and re.fullmatch(r'[A-Za-z0-9.+:~-]{1,140}', version)
            and arch in ('amd64', 'all'), 'package-state')
    return {'installed': True, 'version': version, 'architecture': arch}


def selection(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size < 2048, 'request')
    data = json.loads(path.read_bytes())
    require(type(data) is dict and set(data) == {'image', 'apps', 'attempt'}, 'request-fields')
    require(type(data['image']) is str and PIN_LIMIT.fullmatch(data['image']), 'image')
    apps = data['apps']
    require(type(apps) is list and 1 <= len(apps) <= len(APPS)
            and all(type(app) is str and app in APPS for app in apps)
            and len(set(apps)) == len(apps), 'apps')
    require(type(data['attempt']) is int and 1 <= data['attempt'] <= 9999, 'attempt')
    return data


def catalog_entry(catalog, package):
    name, desktop = APPS[package]
    entries = [row for row in catalog['applications'] if row['app_id'] == package]
    if package in DYNAMIC_APPS:
        require(not entries and not any(row.get('package_name') == package
                                        for row in catalog['applications']), 'dynamic-catalog-identity')
        return {'app': package, 'name': name, 'desktop': desktop,
                'remove_expected_version': None, 'dynamic_appstream': True}
    require(len(entries) == 1, 'catalog-identity')
    item = entries[0]
    require(item['name'] == name and item['package_name'] == package
            and item['desktop_ids'] == [desktop] and item['origin'] == 'debian-main'
            and item['catalog_round'] == '27-release' and item['install_method'] == 'apt'
            and item['version'] == 'candidate' and not item.get('resolved_version')
            and item['identity'] == {'type': 'apt-repository-signature', 'required': True}
            and 'amd64' in item['architectures'] and item.get('enabled') is True
            and not item.get('protected') and item.get('launch_mode') is None, 'catalog-fields')
    return {'app': package, 'name': name, 'desktop': desktop, 'remove_expected_version': None}


def admission_allowed(scope, package):
    if (type(scope) is not dict or type(scope.get('channels')) is not dict
            or type(scope.get('held')) is not list or package not in APPS):
        return False
    if package in DYNAMIC_APPS:
        return package not in scope['channels'] and package not in scope['held']
    return package in scope['channels'] and package not in scope['held']


def dynamic_candidate_matches(plan, item, resolved):
    # No test can make a dynamic row trusted merely by giving it a name. The
    # caller must obtain both rows from the installed product's actual provider
    # which independently checks Debian main apt-cache trusted origins.
    if (plan.get('app') != 'blender' or plan.get('dynamic_appstream') is not True
            or plan.get('architecture') != 'amd64' or not isinstance(plan.get('version'), str)
            or not re.fullmatch(r'[A-Za-z0-9.+:~-]{1,140}', plan['version'])
            or type(item) is not dict or type(resolved) is not dict):
        return False
    identity = dict(app_id='blender', package_name='blender', source_package='blender',
                    origin='debian-main', source_id='debian-apt', desktop_ids=['blender.desktop'],
                    architectures=['amd64'], identity={'type': 'apt-repository-signature', 'required': True},
                    version='candidate', install_method='apt')
    return (all(all(row.get(k) == v for k, v in identity.items())
                and row.get('enabled') is True and not row.get('protected')
                and row.get('catalog_round') is None and row.get('launch_mode') is None
                and 'download_url' not in row and 'vendor_homepage' not in row
                for row in (item, resolved))
            and resolved.get('resolved_version') == plan['version']
            and resolved.get('resolved_architecture') == 'amd64'
            and resolved.get('apt_target') == 'blender=' + plan['version'])


def steam_preflight(provider, foreign_architectures, unavailable_error):
    """Only the installed provider's signed-candidate and APT simulation paths."""
    before = tuple(foreign_architectures())
    require(len(before) == len(set(before))
            and all(re.fullmatch(r'[a-z0-9-]{1,32}', arch) for arch in before), 'architecture')
    identity = dict(app_id='steam-installer', package_name='steam-installer', source_package='steam-installer',
                    origin='debian-contrib', source_id='debian-apt', desktop_ids=['steam.desktop'],
                    architectures=['amd64'], version='candidate', install_method='apt',
                    identity={'type': 'apt-repository-signature', 'required': True})
    item = provider.get('steam-installer')
    require(all(item.get(key) == value for key, value in identity.items()), 'apt-origin')
    result = dict(candidate_version=None, reason='candidate-unavailable', plan_ok=False,
                  i386_enabled='i386' in before, architecture_unchanged=False,
                  installed=False, launched=False, game_tested=False, terms_accepted=False)
    try:
        resolved = provider.resolve('steam-installer')
    except unavailable_error:
        pass
    else:
        version = resolved.get('resolved_version')
        require(all(resolved.get(key) == value for key, value in identity.items())
                and resolved.get('resolved_architecture') == 'amd64'
                and type(version) is str and re.fullmatch(r'[A-Za-z0-9.+:~-]{1,140}', version)
                and resolved.get('apt_target') == 'steam-installer=' + version, 'apt-origin')
        ok, explanation = provider.install_plan('steam-installer')
        require(type(ok) is bool and type(explanation) is str, 'apt-plan')
        reason = ('plan-only' if ok else
                  'i386-required' if '32 位' in explanation and '不会自动添加' in explanation else
                  'plan-unavailable')
        result.update(candidate_version=version, reason=reason, plan_ok=ok)
    require(tuple(foreign_architectures()) == before, 'architecture')
    result['architecture_unchanged'] = True
    require(steam_preflight_valid(result), 'apt-plan')
    return result


def steam_preflight_valid(result):
    if (type(result) is not dict or set(result) != {'candidate_version', 'reason', 'plan_ok',
            'i386_enabled', 'architecture_unchanged', 'installed', 'launched', 'game_tested', 'terms_accepted'}
            or any(type(result[key]) is not bool for key in ('plan_ok', 'i386_enabled', 'architecture_unchanged',
                   'installed', 'launched', 'game_tested', 'terms_accepted'))
            or not result['architecture_unchanged'] or any(result[key] for key in
               ('installed', 'launched', 'game_tested', 'terms_accepted'))):
        return False
    reason, version = result['reason'], result['candidate_version']
    if reason == 'candidate-unavailable':
        return version is None and not result['plan_ok']
    return (isinstance(version, str) and bool(re.fullmatch(r'[A-Za-z0-9.+:~-]{1,140}', version))
            and reason in ('plan-only', 'i386-required', 'plan-unavailable')
            and result['plan_ok'] == (reason == 'plan-only'))


def exact_cached_preview(plan, preview):
    # The host checked each archive against the suite-specific signed index.
    # No other version, local file, network request or prior installation is eligible.
    if (preview.get('ok') is not True or preview.get('needs_network') is not False
            or preview.get('download_bytes') != 0 or preview.get('primary',{}).get('name') != plan['app']
            or not re.fullmatch(r'[0-9a-f]{64}', str(preview.get('digest', '')))):
        return False
    archives = {r['package']:(r['version'], r['architecture'], r['size'], r['sha256']) for r in plan['archives']}
    if len(archives) != len(plan['archives']) or type(preview.get('dependencies')) is not list:
        return False
    entries = [preview['primary']] + preview['dependencies']
    if len(entries) != len(archives):
        return False
    for item in entries:
        if (item.get('cached') is not True or item.get('previous_version') is not None
                or item.get('download_bytes') != 0 or not all(
                    origin in ('Debian trixie main','Debian trixie-updates main','Debian trixie-security main')
                    for origin in item.get('source','').split(' / '))
                or archives.pop(item.get('name'),None) != (
                    item.get('version'),item.get('architecture'),item.get('archive_bytes'),item.get('sha256'))):
            return False
    return not archives


def matching_transaction(payload, plan, action, uid, request_id):
    """Removal is identity-bound and package state is checked separately.

    The real Store's curated Debian get() returns candidate on remove and
    normalizes that version to explicit null. Install must remain version-bound.
    """
    if (type(payload) is not dict or set(payload) != {'schema', 'request_id', 'uid', 'action', 'provider',
                                                         'app_id', 'expected_version', 'created_at'}
            or action not in {'install', 'remove'} or payload['schema'] != 'ming.store.transaction.v1'
            or type(payload['created_at']) is not str
            or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', payload['created_at'])):
        return False
    expected = plan['version'] if action == 'install' else plan['remove_expected_version']
    return (payload['uid'], payload['action'], payload['provider'], payload['app_id'], payload['request_id'],
            payload['expected_version']) == (uid, action, 'debian-apt', plan['app'], request_id, expected)


def selected_request():
    from_ref = os.environ.get('GITHUB_REF')
    if from_ref not in ('refs/heads/dot/2702-apps-20261231', 'refs/heads/dot/2702-apps-accept-20270101'):
        return selection(Path(__file__).with_name('request.json'))
    selected = selection(Path(__file__).with_name('ecology-blender-request.json'))
    require(selected['apps'] == ['blender'] and selected['image'] == (
        '52952548523 5669ed59e2f33d0004cc076e3dfb1892e824be9c '
        '74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a 1860415488'), 'exact ecology Blender scope')
    return selected


if __name__ == '__main__':
    data = selected_request()
    print('apps=' + json.dumps(data['apps']))
    print('image=' + data['image'])
