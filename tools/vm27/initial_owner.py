"""Closed, disposable owner and image binding for the no-form installation flow."""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import time

FRESH = 'ming'
PRIOR = 'mingtester'
COMPONENTS = ('usr/libexec/ming-owner-install', 'usr/libexec/ming-owner-init',
              'usr/libexec/ming-owner-view', 'usr/lib/systemd/system/ming-owner-setup.service')


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def detect(iso):
    """Use only the verified source-matched release profile for the new path."""
    profile = iso.parent / 'profile.json'
    if not profile.exists():
        return False
    data = json.loads(profile.read_bytes())
    files = data.get('verified_installed', {})
    if not any(key in files for key in COMPONENTS):
        return False
    build = json.loads((iso.parent/'build.json').read_bytes())
    require(profile.is_file() and not profile.is_symlink() and iso.name=='ming-os-27.0.1-amd64.iso'
            and data.get('compressed_readback') is True and data.get('qa_hooks_installed') is False
            and data['embedded']=={k:v for k,v in build.items() if k not in ('iso_size','iso_sha256')}
            and build['source_commit']==os.environ.get('CANDIDATE_SHA')
            and all(re.fullmatch('[a-f0-9]{64}',files.get(k,'')) for k in COMPONENTS),
            'partial or mismatched first-owner image')
    return True


def fresh(vm):
    return getattr(vm, 'fresh_owner', False) is True


def username(vm):
    return FRESH if fresh(vm) else PRIOR


def path_for(vm, path):
    """Translate only the predeclared QA home prefix, not arbitrary paths."""
    old = Path('/home') / PRIOR
    p = Path(path)
    if not fresh(vm):
        return p
    if p != old and old not in p.parents:
        return p
    require('..' not in p.parts, 'unsafe QA path')
    return Path('/home')/FRESH/p.relative_to(old)


def bind_fixture(vm, payload):
    # QA code only. Both identities are literal, synthetic, unprivileged session
    # inputs. A fresh login must never rewrite the preserved upgrade user.
    require(isinstance(payload, bytes), 'fixture bytes')
    return payload.replace(PRIOR.encode(),FRESH.encode()) if fresh(vm) else payload


@contextmanager
def fixture_paths(vm, *groups):
    """Bind declared QA paths for one disposable guest; restore even on failure."""
    with ExitStack() as cleanup:
        for module, keys in groups:
            for field in keys:
                original = getattr(module, field)
                mapped = path_for(vm, original)
                cleanup.callback(setattr, module, field, original)
                setattr(module, field, str(mapped) if isinstance(original, str) else mapped)
        yield


def valid_setup(text):
    clean = re.sub(r'\s+','',text)
    return ('设置本机密码' in clean and
            any(m in clean for m in ('再次输入密码','再次输入','确认密码','重复密码')) and
            any(m in clean for m in ('完成设置','设备拥有者','设置密码并继续')))


def valid_greeter(text):
    clean = re.sub(r'\s+','',text)
    return ('设置本机密码' not in clean and '再次输入' not in clean and
            '设备拥有者' in clean and any(m in clean for m in ('欢迎回来','输入登录密码','登录帮助','登录密码')))


def inspect_screen(vm, setup, export_blank=False, timeout=130):
    from owner_probe import frame
    from update_gui import ocr
    check = valid_setup if setup else valid_greeter
    started=time.monotonic()
    deadline = started+timeout
    hits = 0
    while time.monotonic()<deadline:
        time.sleep(.7)
        image=frame(vm)
        if image.size!=(1280,800):
            continue
        text=ocr(image,(250,54,1030,744),'chi_sim+eng',11,2)
        if not check(text):
            text += ' '+ocr(image,(250,54,1030,744),'chi_sim',6,2)
        if not setup and valid_setup(text) and (not export_blank or time.monotonic()-started>14):
            raise RuntimeError('unexpected repeated initial credential screen')
        hits = hits+1 if check(text) else 0
        if hits>=2:
            if export_blank:
                image.save(vm.out/('owner-first-empty.png' if setup else 'greeter.png'))
            return
    raise RuntimeError('owner setup not proven' if setup else 'PAM login before input not proven')


def typed(vm, secret):
    require(re.fullmatch('[abcdefghjkmnpqrstuvwx23456789]{20}',secret),'unexpected credential fixture')
    for key in secret:
        vm.key(key)
    vm.key('ret')


def provision(vm, secret):
    require(fresh(vm) and vm.disk==vm.work/'disposable.qcow2' and vm.work.parent==Path('/tmp')
            and vm.proc.poll() is None and vm.firmware in ('uefi','bios'), 'isolated new installation only')
    require(not (vm.out/'account.png').exists() and not (vm.out/'account-name.png').exists(),
            'installer still prompted for an identity')
    inspect_screen(vm, True, export_blank=True)
    print('Observed empty first local password form after media removal',flush=True)
    typed(vm,secret)
    time.sleep(.5)
    typed(vm,secret)
    time.sleep(3)
    # A failed first password transition must not cause a blind retry or
    # a screenshot of credential input. Only a new PAM card permits login.
    inspect_screen(vm, False, export_blank=True)
    with (vm.out/'owner-handoff.json').open('x') as out:
        json.dump(dict(no_install_account_form=True,issued_on_clean_boot=True,offline=True,
                       assigned_username=FRESH,entered_twice=True,normal_login_card=True),out)
    print('Confirmed transition from first-owner setup to normal greeter',flush=True)
