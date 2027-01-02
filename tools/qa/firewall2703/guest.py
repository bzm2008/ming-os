#!/usr/bin/env python3
import hashlib, importlib.machinery, importlib.util, json, os, pathlib, subprocess, sys
def run(*args, input=None, check=True):
    p=subprocess.run(args, input=input, text=True, capture_output=True, check=False)
    if check and p.returncode:
        raise RuntimeError(f"{args} returned {p.returncode}: {p.stderr}")
    return p
def nft(*args): return run('nft',*args).stdout
def cli(*args):
    p=run('/usr/local/sbin/ming-security-control',*args)
    s=json.loads(p.stdout)
    assert s['ok'],s
    return s
def policy():
    chain=next(i['chain'] for i in json.loads(nft('-j','list','chain','inet','ming_filter','input'))['nftables'] if 'chain' in i)
    return chain['policy']
def foreign(): return nft('list','table','inet','foreign_test')
assert pathlib.Path('/etc/ming-firewall-ci-guest').exists()
assert not pathlib.Path('/sys/class/net/eth0').exists(), 'guest must have no external NIC'
assert run('systemctl','is-enabled','ming-owned-firewall.service').stdout.strip()=='enabled'
assert run('systemctl','is-active','ming-owned-firewall.service').stdout.strip()=='active'
assert run('systemctl','is-active','nftables.service',check=False).returncode!=0
assert run('systemctl','is-enabled','nftables.service',check=False).returncode!=0
assert run('systemctl','is-active','ssh.service',check=False).returncode!=0
old_global=pathlib.Path('/etc/nftables.conf').read_bytes()
own_before=policy()
foreign_before=foreign()
assert 'tcp dport 42424' in foreign_before
status=cli('status')
assert status['firewall']['effective'] and status['firewall']['persistent'] and own_before=='drop'
assert not status['ssh']['installed'] and not status['ssh']['active'] and not status['ssh']['firewall_allowed']
phase=pathlib.Path('/var/lib/ming-firewall-ci-phase')
if phase.exists():
    assert status['profile']['effective']=='home'
    assert 'udp dport 5353' in nft('list','table','inet','ming_filter')
    assert hashlib.sha256(old_global).hexdigest()==phase.read_text().strip()
    print('MING_FW_REBOOT_PASS',flush=True)
    sys.exit(0)
assert status['profile']['effective']=='public'
# Both transitions through the actual root entry point.
assert cli('firewall','off')['firewall']['policy']=='accept' and policy()=='accept'
assert cli('firewall','on')['firewall']['effective'] and policy()=='drop'
assert foreign()==foreign_before
# Exercise failure rollback with real nft; inject readback failure only.
sys.path.insert(0,'/usr/local/sbin')
loader=importlib.machinery.SourceFileLoader('controller','/usr/local/sbin/ming-security-control')
spec=importlib.util.spec_from_loader(loader.name,loader); m=importlib.util.module_from_spec(spec); loader.exec_module(m)
def induced_readback(command,input_text=None):
    if command==['nft','-j','list','chain','inet','ming_filter','input']:
        return 1,'','CI injected readback failure'
    return m.run_command(command,input_text)
state_before=m.STATE_PATH.read_bytes(); rules_before=m.RULES_PATH.read_bytes()
assert not m.mutate('firewall','off',runner=induced_readback)['ok']
assert policy()=='drop' and foreign()==foreign_before
assert m.STATE_PATH.read_bytes()==state_before and m.RULES_PATH.read_bytes()==rules_before
# No own table at start: a failed mutation must return to exact known absence.
run('nft','delete','table','inet','ming_filter')
res=m.mutate('firewall','on',runner=induced_readback)
assert not res['ok'] and res['rolled_back'],res
assert run('nft','list','table','inet','ming_filter',check=False).returncode!=0
assert foreign()==foreign_before
assert m.STATE_PATH.read_bytes()==state_before and m.RULES_PATH.read_bytes()==rules_before
assert cli('firewall','on')['firewall']['effective'] and policy()=='drop'
# Ensure a deliberately invalid nft transaction does not modify either table.
own=nft('list','table','inet','ming_filter')
res=m.apply_firewall_atomic('table inet ming_filter { BAD }\n')
assert not res['ok'] and nft('list','table','inet','ming_filter')==own and foreign()==foreign_before
assert cli('profile','home')['profile']['effective']=='home'
assert foreign()==foreign_before and pathlib.Path('/etc/nftables.conf').read_bytes()==old_global
phase.write_text(hashlib.sha256(old_global).hexdigest())
print('MING_FW_FIRST_BOOT_PASS',flush=True)
