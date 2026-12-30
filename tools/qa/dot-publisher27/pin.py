"""One candidate from signed publisher history 52729719763. QA only."""
import hashlib
import json

SOURCE = '84ad76c9fafe1da13b44617e6963f26f17b89466'
APP = 'com.rustdesk.RustDesk'
CURRENT = '0107ce3c438aa0986aeda307558c2e449643359ed361a6cbfb5f627a63ca3fae'
OLD = ('28cc2be37723d5d015cc0efa05841416bc5a8d012964a9b6b5d3f1b43dd026c1',
       'd7f14087e0b250011a9050bc148e54178e40f2288729025d1cb865ce95a53df8')
POLICY = '3553ce55cca06e757eab865023f4182d60f4d6b82fca8e8a55c8ecf7b91c8c6f'
REF = f'app/{APP}/x86_64/stable'
ITEM = dict(app_id=APP, name='RustDesk 远程控制', category='远程控制',
            summary='仅隔离 QA：无真实网络远控、主机磁盘、账号或外接设备。',
            publisher='RustDesk', license='AGPL-3.0-only', homepage='https://rustdesk.com',
            verification_url='https://flathub.org/apps/com.rustdesk.RustDesk',
            verified_by='rustdesk.com', runtime='org.freedesktop.Platform/x86_64/25.08')
OLD_RUNTIME = 'runtime/org.freedesktop.Platform/x86_64/26.08'
ANCHOR = 'io.github.mihnea_radulescu.quickpdfjoin'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def parent(commit):
    require(commit in (CURRENT, OLD[0]), 'parent outside reviewed scope')
    return OLD[0] if commit == CURRENT else OLD[1]


def fixture_catalog(items):
    require(not any(r['app_id'] == APP for r in items), 'unexpected stock candidate')
    return list(items) + [dict(ITEM)]


def permission_hash(fields):
    sections = {}
    for section, key, value in fields:
        if (section in ('Context','Session Bus Policy','System Bus Policy','Environment')
                or section.startswith('Policy ')):
            row = sections.setdefault(section, {})
            require(key not in row, 'duplicate reviewed grant')
            row[key] = value
    return hashlib.sha256(json.dumps(sections, sort_keys=True).encode()).hexdigest()


def require_policy(fields):
    require(permission_hash(fields) == POLICY, 'signed permissions changed')


def require_review(plan):
    require(plan['app_id'] == APP, 'unreviewed application')
    if plan['action'] == 'source':
        return
    app = plan['app']
    require(app['ref'] == REF and app['commit'] == CURRENT
            and app['old'] in (None, CURRENT, *OLD), 'reviewed ref/commit changed')
    require_policy(app['metadata'])
    require(plan['runtime'] == 'runtime/' + ITEM['runtime'], 'current runtime changed')


def low_information(hist):
    """Reject the observed nearly-black error frames; still require visual review."""
    require(len(hist)==256 and all(type(n) is int and n>=0 for n in hist) and sum(hist)>0,
            'invalid luminance histogram')
    # Poor contrast alone isn't proof of a specific error. This only disallows
    # a measured near-blank pattern from satisfying an automatic UI check.
    return sum(hist[:32]) / sum(hist) >= .999 and not any(hist[48:])
