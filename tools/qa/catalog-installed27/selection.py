"""Exact release VM selection: separate test identity and closed app allowlist."""
import json
from pathlib import Path
import re
import sys

APPS = {
    'ukui-notebook': ('麒麟便签', 'ukui-notebook.desktop'),
    'dde-calendar': ('深度日历', 'dde-calendar.desktop'),
    'treesheets': ('TreeSheets', 'treesheets.desktop'),
}
PIN_LIMIT = re.compile(r'[1-9][0-9]{5,15} [0-9a-f]{40} [0-9a-f]{64} [1-9][0-9]{8,9}')


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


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


if __name__ == '__main__':
    data = selection(Path(__file__).with_name('request.json'))
    print('apps=' + json.dumps(data['apps']))
    print('image=' + data['image'])
