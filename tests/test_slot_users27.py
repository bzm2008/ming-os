"""Only invented records under temporary test directories. No real account database."""
import runpy
from pathlib import Path
import pytest

module = runpy.run_path('assets/ming-slot-users.py')
prepare = module['prepare']
Refused = module['Refused']


@pytest.fixture()
def trees(tmp_path):
    old, fresh = tmp_path/'old', tmp_path/'target'
    for root in (old,fresh):
        root.mkdir()
        (root/'passwd').write_text('root:x:0:0:system:/root:/bin/sh\n')
        (root/'group').write_text('root:x:0:\nsudo:x:27:\nvideo:x:44:\n')
        (root/'shadow').write_text('root:!:123:0:1:7:::\n')
        (root/'gshadow').write_text('root:!::\nsudo:!::\nvideo:!::\n')
    (old/'passwd').write_text('root:x:0:0:old:/root:/bin/sh\nalice:x:1100:1100:Test:/home/alice:/bin/bash\n')
    (old/'shadow').write_text('root:!old:123:0:1:7:::\nalice:fixture:123:0:99999:7:::\n')
    (old/'group').write_text('root:x:0:\nsudo:x:27:alice\nvideo:x:44:alice\nalice:x:1100:\n')
    (old/'gshadow').write_text('root:!::\nsudo:!::alice\nvideo:!::alice\nalice:!::\n')
    return old,fresh,tmp_path/'home'


def test_plan_only_preserves_owner_and_authorized_groups(trees):
    old,target,_=trees
    before={p:p.read_bytes() for p in list(old.iterdir())+list(target.iterdir())}
    plan=prepare(*trees,lambda path,uid: path.name=='alice' and uid==1100)
    assert plan['passwd'].startswith('root:x:0:0:system:')
    assert plan['passwd'].endswith('alice:x:1100:1100:Test:/home/alice:/bin/bash\n')
    assert plan['group'].splitlines()==['root:x:0:','sudo:x:27:alice','video:x:44:alice','alice:x:1100:']
    assert 'root:!old:' not in plan['shadow']
    assert all(p.read_bytes()==data for p,data in before.items())


@pytest.mark.parametrize('case',['locked','external','wrong-owner','collision','group-collision','missing','wrong-shell','link'])
def test_unsupported_migrations_stop_before_writes(trees,case):
    old,target,_=trees
    def edit(file,a,b):
        file.write_text(file.read_text().replace(a,b))
    if case=='locked': edit(old/'shadow','fixture','!locked')
    if case=='external': edit(old/'passwd','/home/alice','/storage/alice')
    if case=='collision': edit(target/'passwd','root:x:0','root:x:1100')
    if case=='group-collision': edit(target/'group','video:x:44','video:x:1100')
    if case=='missing': edit(old/'group','alice:x:1100:','')
    if case=='wrong-shell': edit(old/'passwd','/bin/bash','/bin/unavailable')
    if case=='link':
        (old/'passwd').rename(old/'base')
        (old/'passwd').symlink_to('base')
    before={p:p.read_bytes() for p in target.iterdir()}
    with pytest.raises(Refused):
        prepare(*trees,lambda *_:case!='wrong-owner')
    assert all(p.read_bytes()==data for p,data in before.items())


def append(path, text):
    with path.open('a') as stream:
        stream.write(text + '\n')


def test_shared_primary_and_private_custom_groups_and_namespace_mappings(trees):
    old, target, _ = trees
    append(old/'passwd', 'bob:x:1101:1100:Test:/home/bob:/bin/sh')
    append(old/'shadow', 'bob:!:123:0:99999:7:::')
    append(old/'group', 'colleagues:x:1102:alice,bob\narchive:x:1103:')
    append(old/'gshadow', 'colleagues:!:alice:alice,bob\narchive:!::')
    append(target/'subuid', 'system:100000:65536')
    append(old/'subuid', 'alice:165536:65536')
    append(old/'subgid', 'bob:100000:65536')
    plan = prepare(*trees, lambda *_: True)
    assert 'bob:x:1101:1100:' in plan['passwd']
    assert 'bob:!:' in plan['shadow']
    assert 'colleagues:!:alice:alice,bob\narchive:!::\n' in plan['gshadow']
    assert 'sudo:x:27:alice\n' in plan['group']
    assert plan['subuid'] == 'system:100000:65536\nalice:165536:65536\n'
    assert plan['subgid'] == 'bob:100000:65536\n'


@pytest.mark.parametrize('case', ['unexpected-group', 'group-admin', 'group-drift', 'extra-access',
                                  'duplicate-uid', 'duplicate-gid', 'outside-range', 'expired',
                                  'autologin', 'lightdm', 'subuid-overlap', 'missing-gshadow'])
def test_cannot_drop_credentials_or_inherit_unexpected_access(trees, case):
    old, target, home = trees
    if case == 'unexpected-group':
        append(old/'group', 'docker:x:981:alice')
        append(old/'gshadow', 'docker:!::alice')
    if case == 'group-admin':
        append(old/'group', 'adm:x:4:')
        append(old/'gshadow', 'adm:!:alice:')
    if case == 'group-drift':
        (old/'gshadow').write_text((old/'gshadow').read_text().replace('sudo:!::alice', 'sudo:!::'))
    if case == 'extra-access':
        append(target/'group', 'stale:x:982:alice')
    if case == 'duplicate-uid':
        append(old/'passwd', 'bob:x:1100:1100:Test:/home/bob:/bin/sh')
        append(old/'shadow', 'bob:!:123:0:99999:7:::')
    if case == 'duplicate-gid':
        append(old/'group', 'extra:x:44:')
    if case == 'outside-range':
        append(old/'passwd', 'bob:x:61000:61000:Test:/home/bob:/bin/sh')
    if case == 'expired':
        (old/'shadow').write_text((old/'shadow').read_text().replace('99999', '1'))
    if case == 'autologin':
        append(old/'group', 'nopasswdlogin:x:987:alice')
        append(old/'gshadow', 'nopasswdlogin:!::alice')
    if case == 'lightdm':
        folder = old/'lightdm/lightdm.conf.d'
        folder.mkdir(parents=True)
        (folder/'60-ming-autologin.conf').write_text('[Seat:*]\nautologin-user=alice\n')
    if case == 'subuid-overlap':
        append(target/'subuid', 'daemon:100000:65536')
        append(old/'subuid', 'alice:110000:65536')
    if case == 'missing-gshadow':
        (old/'gshadow').write_text((old/'gshadow').read_text().replace('alice:!::\n', ''))
    before = {p: p.read_bytes() for p in target.iterdir()}
    with pytest.raises(Refused) as err:
        prepare(*trees, lambda *_: True)
    assert 'alice' not in str(err.value)
    assert before == {p: p.read_bytes() for p in target.iterdir()}


def test_equivalent_system_group_moves_only_when_permissions_are_unaffected(trees, monkeypatch):
    old, target, home = trees
    home.mkdir()
    (target/'group').write_text((target/'group').read_text().replace('video:x:44:', 'video:x:47:'))
    calls = []
    monkeypatch.setitem(prepare.__globals__, 'check_group_ownership',
                        lambda path, gids: calls.append((path, gids)))
    assert 'video:x:47:alice' in prepare(*trees, lambda *_: True)['group']
    assert calls == [(home, {44, 47})]


def test_autologin_generator_must_stay_disabled_on_old_slot_rollback(trees):
    old, _, _ = trees
    system = old / "systemd/system"
    system.mkdir(parents=True)
    generator = system / "ming-autologin-setup.service"
    generator.write_text("[Unit]\nConditionPathExists=/etc/lightdm\n[Service]\nExecStart=/usr/local/bin/ming-autologin-setup\n")
    with pytest.raises(Refused, match="自动登录"):
        module["check_login"](old)
    drop = system / (generator.name + ".d")
    drop.mkdir()
    (drop/"90-protect.conf").write_text("[Unit]\nConditionKernelCommandLine=boot=live\n")
    module["check_login"](old)
    (drop/"99-reset.conf").write_text("[Unit]\nConditionKernelCommandLine=\n")
    with pytest.raises(Refused, match="自动登录"):
        module["check_login"](old)
