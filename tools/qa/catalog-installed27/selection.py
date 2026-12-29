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
            and item['identity'] == {'type': 'apt-repository-signature', 'required': True}
            and 'amd64' in item['architectures'] and item.get('enabled') is True
            and not item.get('protected') and item.get('launch_mode') is None, 'catalog-fields')
    return {'app': package, 'name': name, 'desktop': desktop}


if __name__ == '__main__':
    data = selection(Path(__file__).with_name('request.json'))
    print('apps=' + json.dumps(data['apps']))
    print('image=' + data['image'])
