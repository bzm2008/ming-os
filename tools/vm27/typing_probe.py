"""RC3 typing and clipboard checks in freshly installed, disconnected KVM guests."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import time

import typing_guest as guest
from owner_probe import ci_only, login
from update_fixture import appliance, identity, require
from workspace_probe import candidate, read, screenshot, verify_oobe

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PIN = HERE / 'typing-candidate'
VERSION = '27.0.0-rc.3'
DMI = 'type=1,manufacturer=QEMU,product=' + guest.DMI
ENTRY = '/etc/xdg/autostart/ming-qa-typing.desktop'
UNIT = '/etc/systemd/system/ming-qa-typing-relay.service'
LINK = '/etc/systemd/system/multi-user.target.wants/ming-qa-typing-relay.service'
QA = ROOT / 'tools/qa/typing27'
SOURCES = {'typing_guest.py': HERE / 'typing_guest.py',
           **{name: QA / name for name in ('typing.py','gtk.py','electron.cjs','browser.html','panel.py')}}
PROOFS = {'gtk.png':('gtk_sha256','MINGTYPINGGTK'),
          'electron.png':('electron_sha256','MINGTYPINGELECTRON'),
          'browser.png':('browser_sha256','MINGTYPINGFIREFOX'),
          'clipboard.png':('clipboard_sha256','CEDARPATH'),
          'paste.png':('paste_sha256','CEDARPATH'),
          'clear.png':('clear_sha256','SUPERV'),
          'disabled.png':('disabled_sha256','SUPERV')}
PROOF_FLAGS = {
    'gtk.png':('gtk_pinyin','gtk_english','gtk_wubi'),
    'electron.png':('electron_pinyin','electron_english','electron_wubi','electron_sandbox'),
    'browser.png':('browser_pinyin','browser_english','browser_wubi'),
    'clipboard.png':('clipboard_text_captured','clipboard_search','clipboard_pin'),
    'paste.png':('clipboard_cross_app_paste',),
    'clear.png':('clipboard_clear',),
    'disabled.png':('clipboard_disable_ui','clipboard_reenable_empty','clipboard_final_disabled'),
}
FLAGS = ('offline','ordinary_before','ordinary_after','installed_engine','electron_sandbox',
         'engine_bus_owner','engine_remote_check','gtk_im_environment','x11_im_environment',
         *(app+'_'+method for app in ('gtk','electron','browser') for method in ('pinyin','wubi','english')),
         'clipboard_default_off','clipboard_consent','clipboard_first_transfer','clipboard_second_transfer',
         'clipboard_first_visible','clipboard_second_visible','clipboard_text_captured','clipboard_search',
         'clipboard_pin','clipboard_password_filtered','clipboard_sensitive_mime_filtered',
         'clipboard_cross_app_paste','clipboard_clear_before_visible','clipboard_clear','clipboard_clear_current_intact',
         'clipboard_disable_ui','clipboard_disabled_transfer','clipboard_reenable_empty','clipboard_final_disabled',
         'clipboard_disabled_no_capture')
PHASES = ('services','engine_service','gtk_context','electron_preflight','electron_sandbox',
          *(app+'_'+method for app in ('gtk','electron','browser')
            for method in ('start','launch','window','focus','pinyin_activate','pinyin','pinyin_commit',
                           'wubi_activate','wubi','wubi_commit','english_activate','english','proof')),
          'clipboard_consent','clipboard_enable','clipboard_copy_first','clipboard_copy_first_transfer',
          'clipboard_copy_second','clipboard_copy_second_transfer','clipboard_capture_overlay','clipboard_capture','clipboard_plain_control',
          'clipboard_search','clipboard_pin',
          'clipboard_privacy','clipboard_password_transfer','clipboard_password_filter','clipboard_mime_transfer',
          'clipboard_mime_filter','clipboard_paste','clipboard_clear','clipboard_disable',
          'clipboard_clear_overlay','clipboard_clear_before','clipboard_clear_button','clipboard_clear_readback',
          'clipboard_clear_current_paste','clipboard_disable_overlay','clipboard_disable_button','clipboard_disable_readback',
          'clipboard_disabled_copy','clipboard_disabled_overlay','clipboard_reenable_button','clipboard_reenable_readback',
          'clipboard_final_disable_button','clipboard_final_disable_readback','passed')
EMPTY_OBSERVATIONS = ('clipboard_clear_observation','clipboard_reopen_observation','clipboard_reenable_observation')
DISABLE_OBSERVATIONS = ('clipboard_disable_observation','clipboard_disabled_reopen_observation','clipboard_final_disable_observation')
LABEL_METHODS = ('ocr_target','accessibility','ocr_full','absent','unavailable')
BUTTON_METHOD_FIELDS = ('clipboard_clear_button_method','clipboard_disable_button_method',
                        'clipboard_reenable_button_method','clipboard_final_disable_button_method')
ENUMS = {
    'browser_completion': ('passed','failed'),
    'browser_failure_phase': tuple(phase for phase in PHASES if phase.startswith('browser_')),
    **{field:('ocr_exact','ocr_scaled') for field in (*BUTTON_METHOD_FIELDS,'clipboard_clear_retry_method')},
    'engine_state': ('no_context','closed','active','other','unavailable'),
    'engine_status_exit': ('zero','nonzero','unavailable'),
    'engine_before_context': ('no_context','closed','active','other','unavailable'),
    'engine_before_context_exit': ('zero','nonzero','unavailable'),
    'electron_page_stage': ('not_observed','invalid','script_entered','source_bound','runtime_loaded',
                            'waiting_ready','app_ready','window_created','page_loading','page_loaded',
                            'page_script_ready','window_shown','state_ready'),
    'electron_page_failure': ('not_observed','invalid','none','source_argument','source_mismatch',
                              'runtime_setup','unexpected_exception','unexpected_rejection','session_setup',
                              'window_creation','page_load','renderer_gone','page_script','page_state','ready_rejected'),
    'electron_runtime_error': ('none','sandbox','shared_library','app_entry','display','argument','gpu','other'),
    **{'electron_'+item+'_check': ('ready','missing','untrusted','unreadable')
       for item in ('runtime','script','default_app')},
    'engine_method': ('pinyin','wbx','keyboard_us','none','other','unavailable'),
    **{app+'_child_state': ('running','exit_zero','exit_nonzero','signalled')
       for app in ('gtk','electron','browser')},
}
FORMAT_FIELDS = ('clipboard_first_formats','clipboard_second_formats','clipboard_password_formats',
                 'clipboard_marked_formats','clipboard_control_formats')
FORMAT_STATES = ('no_owner','targets_timeout','malformed','owner_changed','query_failed',
                 'no_plain','extra_targets','eligible_plain')
PLAIN_FORMATS = ('targets','timestamp','multiple','save_targets','utf8_string','text','string',
                 'compound_text','plain','plain_utf8')
KNOWN_FORMATS = PLAIN_FORMATS + ('plain_iso8859_1','plain_ascii','plain_utf16','plain_utf16le','plain_utf16be',
                 'plain_latin1','html','rtf','app_rtf','gtk_rich_text','private_fixture','private_kde',
                 'private_kde_mime','gtk_buffer','gtk_rich_utf8')
ERRORS = ('RuntimeError','TimeoutError','ValueError','FileNotFoundError','PermissionError',
          'CalledProcessError','TimeoutExpired','AssertionError','KeyError','OSError',
          'AttributeError','ImportError','ModuleNotFoundError','TypeError','ChildProcessError')


def save(vm, stage):
    vm.report['stage'] = stage
    temp = vm.report_path.with_suffix('.tmp')
    temp.write_text(json.dumps(vm.report, indent=2) + '\n')
    temp.replace(vm.report_path)
    print('Typing acceptance:', stage, flush=True)


def bound(vm, phase):
    build = identity(vm)
    require(ci_only() and phase in ('installed','typing') and vm.typing_check is True
            and vm.memory == vm.report['memory_mib'] in (2048,4096) and vm.size == (1280,800)
            and vm.firmware == 'bios' and not any((vm.flags,vm.metrics,vm.extended,vm.observe_display))
            and not any(v for k,v in vars(vm).items() if k.endswith('_check') and k != 'typing_check')
            and build['build_id'] == vm.report['build_id'] and build['iso_sha256'] == vm.report['iso_sha256'],
            'incorrect guest')
    args = ['qemu-system-x86_64','-machine','q35,accel=kvm','-cpu','host','-m',str(vm.memory),
            '-smp','4','-vga','std','-display','none','-nic','none','-no-reboot',
            '-device','qemu-xhci','-device','usb-tablet','-qmp',f'unix:{vm.work}/qmp,server=on,wait=off',
            '-drive',f'file={vm.disk},if=virtio,format=qcow2','-serial',f'file:{vm.work}/{phase}.serial']
    if phase == 'typing':
        args.extend(['-smbios',DMI])
    record = json.loads((vm.out / f'{phase}-media.json').read_bytes())
    require(vm.proc.args == args + ['-boot','order=c'] and record == dict(
                phase=phase,firmware='bios',memory_mib=vm.memory,network='none',
                drives=[dict(name='disposable.qcow2',type='qcow2',readonly=False)])
            and json.loads((vm.out / 'live-media.json').read_bytes())['network'] == 'none'
            and json.loads((vm.out / 'wizard.json').read_bytes())['blank_disk_only'] is True,
            'unexpected guest arguments')
    vm.alive()


def prepare(vm):
    require(ci_only(), 'CI only')
    with appliance(vm, False) as (g,build):
        verify_oobe(g)
        paths = (str(guest.ROOT),ENTRY,UNIT,LINK,str(guest.CACHE / 'ming-typing-vm'))
        for path in paths:
            require(not g.exists(path) and not g.is_symlink(path)
                    and g.realpath(str(Path(path).parent)) == str(Path(path).parent), 'unexpected existing fixture')
        g.mkdir(str(guest.ROOT))
        g.chmod(0o755,str(guest.ROOT))
        for name,source in SOURCES.items():
            path = str(guest.ROOT / name)
            g.write(path,source.read_bytes())
            g.chmod(0o644,path)
        command = f'/usr/bin/python3 -IB {guest.PROGRAM} {build["source_commit"]}'
        g.write(ENTRY,('[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n'
                       'Name=Offline typing acceptance\nExec='+command+'\n').encode())
        g.write(UNIT,f'''[Unit]
Description=Disposable typing progress relay
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
Type=simple
User=mingtester
RuntimeDirectory=ming-qa-typing
RuntimeDirectoryMode=0700
ExecStart={command} relay
RuntimeMaxSec=540
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
'''.encode())
        for path in (ENTRY,UNIT):
            g.chmod(0o644,path)
        g.ln_s('../'+Path(UNIT).name,LINK)


def valid_event(index, value):
    ordered = ('session','typing-start',tuple('typing-'+name for name in guest.STATUS),'done')
    return 0 <= index < len(ordered) and value in (ordered[index] if isinstance(ordered[index],tuple) else (ordered[index],))


def observe(vm):
    deadlines = (90,25,guest.PROBES['typing']+25,20)
    path = vm.work / 'typing.serial'
    with path.open('rb') as stream:
        pending = b''
        for index,seconds in enumerate(deadlines):
            deadline = time.monotonic()+seconds
            while True:
                vm.alive()
                pending += stream.read(65536)
                match = re.search(rb'MING_TYPING:([a-z-]{1,32});',pending)
                if match:
                    pending = pending[match.end():]
                    value = match[1].decode('ascii')
                    require(valid_event(index,value),'unexpected progress sequence')
                    vm.report['events'].append(value)
                    save(vm,value)
                    break
                pending = pending[-100:]
                require(time.monotonic() < deadline,'typing progress timeout')
                time.sleep(.25)


def validated(raw, sha, memory):
    diagnostics = ('engine_before_context_bus','engine_before_context_check','clipboard_control_transfer','clipboard_control_visible','clipboard_panel_empty')
    common = ('schema','passed','source_commit','product','phase','exception_type','memory_kib','minimum_available_kib',
              'clipboard_control_error','browser_failure_type')
    hashes = tuple(field for field,_marker in PROOFS.values())
    optional_hashes = ('clipboard_failed_sha256',)
    require(type(raw) is dict and set(raw) <= set(common + hashes + optional_hashes + FLAGS + diagnostics + FORMAT_FIELDS + EMPTY_OBSERVATIONS + DISABLE_OBSERVATIONS) | set(ENUMS)
            and type(raw.get('schema')) is int and raw['schema'] == 1 and type(raw.get('passed')) is bool
            and raw.get('source_commit') == sha and raw.get('product') == guest.DMI
            and raw.get('phase') in PHASES, 'invalid guest report')
    for flag in FLAGS + diagnostics:
        require(flag not in raw or type(raw[flag]) is bool,'invalid result flag')
    for field,values in ENUMS.items():
        require(field not in raw or type(raw[field]) is str and raw[field] in values,'invalid diagnostic enum')
    for field in FORMAT_FIELDS:
        if field in raw:
            value = raw[field]
            require(type(value) is dict and set(value) == {'state','known','unknown'}
                    and type(value['state']) is str and value['state'] in FORMAT_STATES
                    and type(value['known']) is list and len(value['known']) <= len(KNOWN_FORMATS)
                    and all(type(name) is str and name in KNOWN_FORMATS for name in value['known'])
                    and value['known'] == sorted(set(value['known']))
                    and type(value['unknown']) is int and 0 <= value['unknown'] <= 128-len(value['known']),
                    'invalid clipboard format diagnostic')
            plain = bool(set(value['known']).intersection(('plain','plain_utf8')))
            extras = bool(value['unknown'] or set(value['known'])-set(PLAIN_FORMATS))
            if value['state'] == 'eligible_plain':
                require(plain and not extras,'invalid eligible format diagnostic')
            elif value['state'] == 'extra_targets':
                require(plain and extras,'invalid extra format diagnostic')
            elif value['state'] == 'no_plain':
                require(not plain,'invalid missing plain format diagnostic')
            else:
                require(not value['known'] and value['unknown'] == 0,'invalid format error diagnostic')
    for field in EMPTY_OBSERVATIONS:
        if field in raw:
            value = raw[field]
            require(type(value) is dict and set(value) == {'label_method','markers','markers_observed'}
                    and type(value['markers_observed']) is bool
                    and type(value['label_method']) is str and value['label_method'] in LABEL_METHODS
                    and type(value['markers']) is list and len(value['markers']) <= 4
                    and all(type(item) is str and item in ('cedar','frost','maple','after') for item in value['markers'])
                    and value['markers'] == sorted(set(value['markers'])),
                    'invalid empty history observation')
    for field in DISABLE_OBSERVATIONS:
        if field in raw:
            value = raw[field]
            require(type(value) is dict and set(value) == {'heading','enable'}
                    and all(type(item) is str and item in LABEL_METHODS for item in value.values()),
                    'invalid disabled history observation')
    for field in hashes + optional_hashes:
        require(field not in raw or (type(raw[field]) is str and re.fullmatch('[a-f0-9]{64}',raw[field])),
                'invalid evidence hash')
    for field in ('memory_kib','minimum_available_kib'):
        require(field not in raw or type(raw[field]) is int,'invalid memory measurement')
    if 'memory_kib' in raw:
        require(memory*1024*.8 <= raw['memory_kib'] <= memory*1024,'incorrect guest memory')
    if 'minimum_available_kib' in raw:
        require(0 < raw['minimum_available_kib'] <= raw.get('memory_kib',0),'invalid available memory')
    if 'exception_type' in raw:
        raw = dict(raw,exception_type=raw['exception_type'] if raw['exception_type'] in ERRORS else 'other')
    if 'clipboard_control_error' in raw:
        raw = dict(raw,clipboard_control_error=raw['clipboard_control_error'] if raw['clipboard_control_error'] in ERRORS else 'other')
    if 'browser_failure_type' in raw:
        raw = dict(raw,browser_failure_type=raw['browser_failure_type'] if raw['browser_failure_type'] in ERRORS else 'other')
    if raw['passed']:
        require(raw['phase'] == 'passed' and 'exception_type' not in raw
                and all(raw.get(flag) is True for flag in FLAGS)
                and all(field in raw for field in (*hashes,'memory_kib','minimum_available_kib'))
                and raw.get('browser_completion') == 'passed' and 'browser_failure_type' not in raw
                and 'browser_failure_phase' not in raw and all(field in raw for field in BUTTON_METHOD_FIELDS)
                and raw.get('electron_page_stage') == 'state_ready'
                and raw.get('electron_page_failure') == 'none'
                and raw.get('electron_runtime_check') == raw.get('electron_script_check') == 'ready'
                and all(field in raw for field in FORMAT_FIELDS[:-1])
                and all(raw[field]['state'] in ('eligible_plain','extra_targets') for field in FORMAT_FIELDS[:3])
                and raw['clipboard_password_formats'] in (raw['clipboard_first_formats'],raw['clipboard_second_formats'])
                and raw['clipboard_marked_formats']['state'] == 'extra_targets'
                and 'private_fixture' in raw['clipboard_marked_formats']['known']
                and all(field in raw and raw[field]['label_method'] not in ('absent','unavailable')
                        and raw[field]['markers_observed'] is True and raw[field]['markers'] == []
                        for field in EMPTY_OBSERVATIONS)
                and all(field in raw and all(value not in ('absent','unavailable') for value in raw[field].values())
                        for field in DISABLE_OBSERVATIONS)
                and 'clipboard_failed_sha256' not in raw,
                'incomplete successful report')
    return raw


def panel_screenshot(g,path,digest):
    from PIL import Image
    raw = read(g,path,8*1024**2)
    require(hashlib.sha256(raw).hexdigest() == digest,'clipboard screenshot hash mismatch')
    with Image.open(io.BytesIO(raw)) as im:
        require(im.format == 'PNG' and im.size == (540,800),'unexpected clipboard screenshot geometry')
        im.load()
        clean = im.convert('RGB')
    bounds = runpy.run_path(str(QA / 'panel.py'))['panel_bounds'](clean)
    # The validated card alone leaves the disposable guest; no wallpaper,
    # underlying application, metadata or full-screen failure image.
    result = io.BytesIO()
    clean.crop(bounds).save(result,format='PNG')
    return result.getvalue()


def inspect(vm):
    with appliance(vm, True) as (g,build):
        verify_oobe(g)
        status = vm.report['events'][-2] if vm.report['events'][-1:] == ['done'] else 'missing'
        state = vm.report['results']['typing'] = {'valid':False,'passed':False,'execution':status}
        if status in ('missing','typing-skipped'):
            return
        path = str(guest.CACHE / 'ming-typing-vm')
        try:
            raw = validated(json.loads(read(g,path+'/report.json',16384)),build['source_commit'],vm.memory)
            state.update(valid=True,report=raw)
            complete = status == 'typing-pass' and raw['passed']
            images = {}
            errors = {}
            # Independent successful portions retain their own screenshot
            # evidence even if a later portion failed. Nothing is graded as
            # a complete acceptance until every proof and flag has passed.
            with tempfile.TemporaryDirectory(dir=vm.work) as temp:
                for name,(field,marker) in PROOFS.items():
                    if field not in raw or not all(raw.get(flag) is True for flag in PROOF_FLAGS[name]):
                        continue
                    try:
                        if name in ('clear.png','disabled.png'):
                            image = panel_screenshot(g,path+'/'+name,raw[field])
                        else:
                            image = screenshot(g,path+'/'+name,raw[field],marker,Path(temp))
                        (vm.report_path.parent / name).write_bytes(image)
                        images[name] = hashlib.sha256(image).hexdigest()
                    except (OSError,ValueError,RuntimeError,KeyError,TypeError,subprocess.SubprocessError) as error:
                        errors[name] = type(error).__name__
                if 'clipboard_failed_sha256' in raw:
                    try:
                        image = panel_screenshot(g,path+'/clipboard_failed.png',raw['clipboard_failed_sha256'])
                        (vm.report_path.parent / 'clipboard-failure.png').write_bytes(image)
                        state['diagnostic_image'] = dict(sha256=hashlib.sha256(image).hexdigest(),
                                                         purpose='failed clipboard observation')
                    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
                        state['diagnostic_image_error'] = type(error).__name__
            state['passed'] = bool(complete and not errors and set(images) == set(PROOFS))
            state['synthetic_images' if state['passed'] else 'partial_verified_images'] = images
            if errors:
                state['image_errors'] = errors
        except (OSError,ValueError,RuntimeError,KeyError,TypeError,subprocess.SubprocessError) as error:
            state['readback_error'] = type(error).__name__
    vm.report['passed'] = state['passed']


def exercise_typing(vm, secret):
    import run
    bound(vm,'installed')
    save(vm,'installed_oobe_complete')
    run.normal_power(vm,'shutdown')
    save(vm,'first_shutdown')
    prepare(vm)
    save(vm,'test_programs_only')
    vm.boot('typing')
    bound(vm,'typing')
    login(vm,secret)
    save(vm,'ordinary_login')
    try:
        observe(vm)
    finally:
        if vm.proc.poll() is None:
            run.normal_power(vm,'shutdown')
            vm.report['guest_shutdown'] = True
        require(vm.report.get('guest_shutdown') is True,'guest shutdown not verified')
        save(vm,'disk_readback')
        inspect(vm)
        save(vm,'verified' if vm.report['passed'] else 'guest_failed')
    require(vm.report['passed'],'typing acceptance incomplete')


def main(folder, memory):
    import run
    require(ci_only(),'RC3 GitHub KVM isolated runner only')
    media,output = folder/'media',folder/'typing-report'
    require(media.resolve() == media and (media/'build.json').is_file() and not (media/'build.json').is_symlink()
            and not PIN.is_symlink() and output.resolve() == output and output.is_dir(),'invalid local input')
    report = candidate(PIN.read_text(),json.loads((media/'build.json').read_bytes()),
                       os.environ['CANDIDATE_SHA'],memory)
    iso = run.verified_iso(media)
    require(iso.name == f'ming-os-{VERSION}-amd64.iso','incorrect ISO filename')
    with tempfile.TemporaryDirectory(prefix='ming27-',dir='/tmp') as temp:
        work = Path(temp)
        private = work/'private'
        private.mkdir(mode=0o700)
        shutil.copyfile(media/'build.json',private/'build.json')
        vm = run.VM(work,private,'bios',memory)
        vm.typing_check = True
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.report,vm.report_path = report,output/'report.json'
        try:
            save(vm,'clean_install')
            run.exercise(vm,iso,1)
            require(report['passed'],'missing acceptance result')
        finally:
            vm.stop()


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 3,'expected folder and memory')
        main(Path(sys.argv[1]).resolve(),int(sys.argv[2]))
    except Exception as error:
        print('Typing probe stopped:',type(error).__name__,flush=True)
        raise SystemExit(1) from None
