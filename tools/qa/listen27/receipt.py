"""Bounded receipt and Docker inspection gate. Never forward free-form server data."""
import json
from pathlib import Path
import re
import sys

IMAGE = 'docker.io/jellyfin/jellyfin@sha256:6c78d98d1a5d7a2516a4cc2cbfdbd7de7b14426437cad4fc899f319081f2c6d8'
CHECKS = (
    'loopback-only', 'server-10.11.5', 'empty-setup', 'wizard', 'admin-login',
    'local-library', 'ordinary-user', 'single-wav', 'tls', 'untrusted-rejected',
    'quick-connect', 'user-authorized', 'account-index', 'mixed-search',
    'index-only', 'mixed-queue', 'range-206', 'revoke-playback',
    'redirect-denied', 'transport-failure', 'manual-refresh', 'remove-device',
    'server-401', 'disconnected', 'reconnect', 'logout',
)


def require(ok):
    if not ok:
        raise ValueError('invalid receipt')


def inspect(rows):
    require(type(rows) is list and len(rows) == 1)
    c = rows[0]
    h = c['HostConfig']
    require(c['State']['Running'] is True and h['NetworkMode'] == 'none')
    require(c['Config']['User'] == '10001:10001' and h['ReadonlyRootfs'] is True)
    require(not h['Privileged'] and 'ALL' in h['CapDrop'])
    require(not h['Binds'] and not h['PortBindings'] and not h['PublishAllPorts'])
    require(not h.get('Devices') and not h.get('VolumesFrom'))
    require(h['LogConfig']['Type'] == 'none')
    require(set(h['Tmpfs']) == {'/cache', '/config', '/tones', '/tmp'})
    require(all(m['Type'] == 'tmpfs' for m in c['Mounts']))
    require(not any((c['NetworkSettings']['Ports'] or {}).values()))


def receipt(raw, image, commit):
    require(image == IMAGE and re.fullmatch('[0-9a-f]{40}', commit))
    require(type(raw) is dict and set(raw) == {'passed', 'checks', 'status', 'boot'})
    require(raw['boot'] in ('pending', 'connection-refused', 'startup-timeout', 'setup-pending',
                            'wrong-version', 'not-empty', 'startup-response', 'ready'))
    require(type(raw['checks']) is list)
    count, status = len(raw['checks']), raw['status']
    require(raw['checks'] == list(CHECKS[:count]))
    require((count >= 2) == (raw['boot'] == 'ready'))
    require(type(status) is int and status in {0, 200, 201, 204, 206, 302, 400, 401, 403,
                                              404, 405, 409, 415, 416, 429, 500, 502, 503})
    require(raw['passed'] is (count == len(CHECKS)))
    if raw['passed']:
        require(status == 204)
    return {'source': commit, 'image': IMAGE, 'expected_server': '10.11.5', 'passed': raw['passed'],
            'completed': list(CHECKS[:count]), 'failed_at': None if raw['passed'] else CHECKS[count],
            'startup': raw['boot'], 'last_http': status, 'synthetic_identity_and_wav': True, 'network': 'loopback-only',
            'injected_transport_cases': ['redirect-denied', 'transport-failure'],
            'client': 'production-node-adapter', 'electron_ui': False, 'public_music_platform': False}


def main():
    data = sys.stdin.buffer.read(65537)
    require(len(data) <= 65536)
    raw = json.loads(data)
    if sys.argv[1] == 'inspect':
        inspect(raw)
        return 0
    require(sys.argv[1] == 'accept' and len(sys.argv) == 5)
    safe = receipt(raw, sys.argv[2], sys.argv[3])
    dest = Path(sys.argv[4]) / 'listen27-validated'
    dest.mkdir(mode=0o700)
    with (dest / 'receipt.json').open('x', encoding='utf8') as f:
        json.dump(safe, f, indent=2)
        f.write('\n')
    print('Jellyfin lab:', safe['startup'], safe['failed_at'] or 'passed', 'HTTP', safe['last_http'])
    return int(not safe['passed'])


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        sys.exit('Jellyfin isolation or receipt check failed')
