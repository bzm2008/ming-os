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
    (old/'shadow').write_text('root:!old:123:0:1:7:::\nalice:fixture:123:0:1:7:::\n')
    (old/'group').write_text('root:x:0:alice\nsudo:x:27:alice\nvideo:x:44:alice\nalice:x:1100:\n')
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
