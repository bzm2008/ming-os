"""Attach distinct synthetic filesystems on internal and removable virtual buses.

Only use the newly installed, powered-down, authenticated CI test disk as a
read-only source for the empty filesystem template. Never operate on a host
disk, a partition device, the actual inactive slot or an existing file.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

from run import normal_power, signin
import storage_media
import initial_owner
from update_fixture import appliance, identity, require


UNIT = '/etc/systemd/system/ming-storage-fixture.service'
WANT = '/etc/systemd/system/multi-user.target.wants/ming-storage-fixture.service'
CONFIG = '/usr/lib/ming-os/qa-fixture.json'
SERVICE = b"""[Unit]
Description=Ming test-only device topology probe
After=local-fs.target systemd-udev-trigger.service
Before=display-manager.service
ConditionVirtualization=vm
ConditionPathExists=/usr/lib/ming-os/qa-fixture.json
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -IB /usr/lib/ming-os/storage-guest.py
TimeoutStartSec=175
StandardOutput=null
StandardError=null
"""
PHASES = ('joined','cut','absent','returned')


def checked(vm, phase):
    build = identity(vm)
    if build["version"] == "27.0.2" or "MING_STORAGE_2702" in os.environ:
        from storage_files2702 import check_machine
        check_machine(vm, phase, build)
    elif build["version"] == "27.0.1":
        require(initial_owner.fresh(vm) and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-0-1"
                and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
                and os.environ.get("LIBGUESTFS_BACKEND") == "direct" and vm.disk_gib == 48
                and not getattr(vm, "storage_recovery_only", False), "unexpected patch storage context")
    else:
        require(not initial_owner.fresh(vm), "old media cannot adopt a new owner")
    firmware_ok = ((vm.firmware == 'bios' and not vm.flags) or
                   (vm.firmware == 'uefi' and vm.flags == [
                       '-drive', 'if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd',
                       '-drive', f"if=pflash,format=raw,unit=1,file={vm.work/'nvram.fd'}"]))
    require(os.environ.get('CI')=='true' and vm.storage_check and not vm.metrics and not vm.extended
            and phase in (*PHASES,'setup') and firmware_ok
            and not any([vm.online_check,vm.usb_check,vm.wifi_check,vm.update_check,vm.interaction_check])
            and vm.memory==4096, 'unexpected storage setup')
    return build


def windows_count(vm):
    checked(vm, 'setup')
    return len(storage_media.SIZES)


def verify_windows(vm, label):
    checked(vm, 'setup')
    require(re.fullmatch('[a-z0-9-]{1,48}', label), 'invalid media evidence name')
    now = storage_media.digests(vm.work)
    original = vm.original_windows
    (vm.out / ('storage-' + label + '-hashes.json')).write_text(json.dumps(
        dict(original=original, actual=now, unchanged=original == now), indent=2))
    require(now == original, 'synthetic read-only disk changed')
    return now


def windows_arguments(vm):
    checked(vm, 'setup')
    if not hasattr(vm, 'original_windows'):
        facts = {} if storage_media.extended_diagnostics(checked(vm, 'setup')) else None
        vm.original_windows = storage_media.create(vm.work, diagnostic=facts)
        if facts is not None:
            (vm.out/'storage-partition-fixtures.json').write_text(json.dumps(facts, indent=2))
        verify_windows(vm, 'before')
    require(vm.original_windows == storage_media.digests(vm.work), 'fixture was modified')
    return storage_media.devices(vm.work)


def extra_devices(vm, phase):
    checked(vm, phase)
    return {'joined': 2 + windows_count(vm), 'cut': 1 + windows_count(vm), 'absent': 0, 'returned': 1 + windows_count(vm)}[phase]


def image(vm, name):
    require(name in ('data','usb'), 'not a test image')
    path = vm.work/(name+'.raw')
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_uid==os.geteuid()
            and path.resolve()==path and 4*1024**3 <= info.st_size <= 24*1024**3, 'not a new private file')
    return path


def templates(vm, offset, size):
    require(type(offset) is int and type(size) is int and offset>0 and size>=4*1024**3
            and offset+size <= 48*1024**3, 'bad template extent')
    params = ('driver=raw,file.driver=qcow2,file.file.driver=file,file.file.filename='+
              str(vm.disk)+',offset='+str(offset)+',size='+str(size))
    labels = {}
    for name in ('data','usb'):
        dest=vm.work/(name+'.raw')
        require(not dest.exists() and not dest.is_symlink(), 'expected fresh scratch directory')
        subprocess.run(['qemu-img','convert','-O','raw','--image-opts',params,str(dest)],
                       check=True,timeout=95)
        path = image(vm,name)
        require(path.stat().st_size==size and path.stat().st_blocks*512<512*1024**2,'template not empty')
        # Only these private regular-file copies need new identities. No
        # filesystem creation, disk formatting or host mounting takes place.
        subprocess.run(['tune2fs','-U','random',str(path)],check=True,timeout=65,
                       stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL)
        if storage_media.files_lane():
            # Do not identify this private B filesystem copy as a system
            # volume merely because an old filesystem label was inherited.
            subprocess.run(["tune2fs", "-L", "DataFixture", str(path)], check=True, timeout=25,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        label=subprocess.check_output(['blkid','-p','-o','value','-s','UUID',str(path)],timeout=8)
        labels[name]=label.decode().strip()
    require(len(set(labels.values()))==2 and all(re.fullmatch('[a-f0-9-]{36}',v)
            for v in labels.values()), 'test filesystems must be distinct')
    return labels


def prepare(vm):
    build = checked(vm,'setup')
    with appliance(vm,True) as (g,orig):
        require(build==orig,'image changed')
        slots=json.loads(g.read_file('/etc/ming-update/slots.json'))
        device, = g.list_devices()
        partition, = [part for part in g.list_partitions() if g.vfs_type(part)=='ext4'
                      and g.vfs_uuid(part)==slots['slots']['B']['uuid']]
        part, = [p for p in g.part_list(device) if p['part_num']==g.part_to_partnum(partition)]
        start,size=part['part_start'],part['part_size']
    identities=templates(vm,start,size)
    originals={slots['slots'][key]['uuid'] for key in ('A','B')} | {slots['boot']['uuid'],slots['home']['uuid']}
    require(originals.isdisjoint(identities.values()), 'duplicate UUID')
    with appliance(vm,False) as (g,orig):
        require(build==orig, 'image changed')
        paths={UNIT:SERVICE,CONFIG:json.dumps(dict(identities,build=build['build_id'],extent=size,
                                              version=build['version'],commit=build['source_commit'])).encode()}
        paths['/etc/xdg/autostart/ming-qa-readonly.desktop'] = b'''[Desktop Entry]
Type=Application
Name=Ming storage QA
Exec=/usr/bin/python3 -IB /usr/lib/ming-os/storage-readonly.py
OnlyShowIn=Ming;
'''
        vm.storage_browser = storage_media.features(build['source_commit'],
            g.is_file('/usr/lib/firefox-esr/ming-storage.cfg'))
        (vm.out/'storage-coverage.json').write_text(json.dumps(dict(
            source=build['source_commit'], required=vm.storage_browser,
            browser_in_scope=vm.storage_browser and not getattr(vm, 'storage_recovery_only', False),
            checks=['firefox_portal', 'photo_export', 'scratch_encode', 'directory_binding',
                    'synthetic_hibr_header','two_ntfs_variants','bitlocker_signature','appimage_payload'], legacy_skipped=not vm.storage_browser), indent=2))
        if vm.storage_browser:
            from storage_app_probe import fixture_files
            require(g.is_file('/usr/local/lib/ming-os/ming_appimage_storage.py') and
                    g.is_file('/usr/local/bin/ming-appimage-installer'), 'missing installed AppImage service')
            paths.update(fixture_files(vm.work))
            if getattr(vm, 'storage_recovery_only', False):
                (vm.out/'storage-firefox.json').write_text(json.dumps(
                    dict(tested=False, reason='independent_recovery_only', acceptance=False)))
            else:
                paths['/usr/lib/ming-os/storage-browser.py'] = Path(__file__).with_name('storage_browser.py').read_bytes()
        else:
            (vm.out/'storage-firefox.json').write_text(json.dumps({'tested':False, 'reason':'older_image'}))
        for role in ('guest','user','readonly'):
            path='/usr/lib/ming-os/storage-'+role+'.py'
            paths[path]=Path(__file__).with_name('storage_'+role+'.py').read_bytes()
        for path,data in paths.items():
            require(not g.exists(path),'fixture already exists')
            if path.endswith(".py"):
                data = initial_owner.bind_fixture(vm, data)
            g.write(path,data)
            g.chmod(0o644,path)
        require(not g.exists(WANT),'service already present')
        g.ln_s(UNIT,WANT)


def arguments(vm, phase):
    checked(vm,phase)
    args=['-smbios','type=1,manufacturer=QEMU,product=MingQAStorage,serial='+phase]
    if phase!='absent':
        args+=['-drive','file='+str(image(vm,'data'))+',if=none,id=dataset,format=raw']
        if phase=='joined':
            args+=['-device','virtio-blk-pci,drive=dataset,serial=MingData',
                   '-drive','file='+str(image(vm,'usb'))+',if=none,id=portable,format=raw',
                   '-device','usb-storage,drive=portable,serial=MingPortable,removable=on']
        else:
            args+=['-device','ide-hd,drive=dataset,bus=ide.0,serial=MingData']
        windows = windows_arguments(vm)
        if storage_media.files_lane():
            require(phase == "returned" and initial_owner.fresh(vm), "unexpected GUI boot")
            selector = "usb-storage,drive=windows,serial=WinTest,removable=on"
            require(windows.count(selector) == 1, "ambiguous read-only USB fixture")
            windows[windows.index(selector)] = selector + ",id=qa-old"
        args += windows
    return args


def browser_download(vm):
    from performance_beta2 import frame
    from storage_browser import BUTTON
    from update_gui import color, center

    deadline = time.monotonic() + 95
    while time.monotonic() < deadline:
        time.sleep(1)
        im = frame(vm)
        box, count = color(im, (0, 140, 1280, 711), BUTTON, 3)
        if 11000 < count < 25000 and 238 <= box[2]-box[0] <= 303 and 62 <= box[3]-box[1] <= 83:
            break
    else:
        im.save(vm.out/'storage-browser-missing.png')
        raise RuntimeError('Firefox did not render the synthetic test page')
    time.sleep(1)
    im = frame(vm)
    im.save(vm.out/'storage-browser-page.png')
    require(color(im, box, BUTTON, 3)[1] > 11000, 'unstable browser link')
    vm.click(*center(box))
    # No key entry, directory navigation, profile or preference injection.
    # A preselected authorized directory is a required observation.
    text = vm.wait('storage-browser-picker', 'MingDownloads', 35, 1)
    # OCR can miss the selected filename and bottom button on a small screen.
    # Accept the native plain-text filter as another dialog marker. The parent
    # folder also lists Ming Downloads, so never submit its Windows data list.
    require(re.search('保存|Save|StorageCheck|Plaintextdocument|纯文本文档', text, re.I)
            and not re.search('MingQA|来自Windows|Ming录屏', text, re.I), 'not the target save picker')
    time.sleep(.5)
    vm.key('ret')
    # The QA receipt is the authoritative proof, and we still require the
    # synthetic GTK completion dialog. The full-screen bilingual OCR used
    # for the desktop can merge the line with the tab behind it. Read the
    # English label in its own small region too, without editing the capture.
    from io import BytesIO
    from PIL import Image
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        time.sleep(1)
        path = vm.capture("storage-browser-done")
        with Image.open(path) as image:
            if image.size != (1280,800):
                raise RuntimeError("unexpected storage desktop size")
            # The installer and the desktop can place a transient at center
            # or at the origin. Only a positive match is allowed to close it.
            for rect in ((0,0,300,150), (488,282,792,436), (0,0,1280,800)):
                crop = image.crop(rect).convert("L")
                if rect[2]-rect[0] < 400:
                    crop = crop.resize((crop.width*3,crop.height*3))
                stream = BytesIO()
                crop.save(stream,format="PNG")
                text = subprocess.check_output(
                    ["tesseract","stdin","stdout","-l","eng","--psm","11"],
                    input=stream.getvalue(),stderr=subprocess.DEVNULL,timeout=8)
                if b"browserstorageverified" in re.sub(rb"\s+",b"",text.lower()):
                    break
            else:
                continue
        print("Observed storage-browser-done",flush=True)
        break
    else:
        raise RuntimeError("missing local Firefox result dialog")
    vm.key('ret')
    time.sleep(1)
    vm.key('esc')
    vm.key('alt+f4')
    time.sleep(2)


def browser_diagnostics(vm, g):
    from storage_browser import DIAGNOSTIC, safe_json
    name = str(initial_owner.path_for(vm, DIAGNOSTIC))
    require(g.is_file(name) and not g.is_symlink(name) and g.realpath(name)==name
            and 0 < g.filesize(name) < 1024, 'missing isolated browser diagnostics')
    info = g.statns(name)
    user = g.statns(str(initial_owner.path_for(vm, '/home/mingtester')))
    require(info['st_nlink']==1 and info['st_uid']==user['st_uid'] and info['st_uid']>=1000
            and not info['st_mode'] & 0o077, 'invalid diagnostic ownership')
    report = json.loads(g.read_file(name))
    data = safe_json(report)
    (vm.out/'storage-browser-diagnostics.json').write_bytes(data)
    return report


def browser_evidence(vm, g):
    from storage_browser import CONTENT

    path = str(initial_owner.path_for(vm, '/home/mingtester/.qa-storage-browser.json'))
    require(g.is_file(path) and not g.is_symlink(path) and g.filesize(path) < 1024,
            'missing Firefox storage result')
    report = json.loads(g.read_file(path))
    require(report == dict(loopback=True, firefox_get=True, payload_sha256=hashlib.sha256(CONTENT).hexdigest(),
                           bytes=len(CONTENT), secondary_device=True, original_locations_untouched=True),
            'browser download did not arrive on authorized drive')
    (vm.out/'storage-firefox.json').write_text(json.dumps(dict(report, tested=True), indent=2))


def check_applications(phase, row):
    checks = {'joined': ('app_noexec_refused',), 'absent': ('app_offline_refused',),
              'returned': ('app_confirmed', 'app_no_home_copy', 'app_watermark_refused', 'app_upgraded',
                           'app_reconnected', 'app_rollback', 'app_uninstall', 'app_preferences_preserved')}
    require(all(row.get(key) is True for key in checks[phase]), 'incomplete application evidence')
    if phase == 'returned':
        require(all(re.fullmatch(r'[0-9a-f]{64}',row[key]) for key in (
                'app_uuid_sha256','app_source_sha256','app_v1_sha256','app_v2_sha256'))
                and row['app_v1_sha256'] != row['app_v2_sha256']
                and row['app_disk_dev'] != row['app_home_dev']
                and row['app_free_delta'] >= row['app_bytes_allocated'] > 0
                and row['app_bytes_released'] >= row['app_bytes_allocated'], 'unproven volume payload')


def verify_mounted_app(vm, row):
    """Export only validated synthetic data from the offline test owner."""
    with appliance(vm, True) as (g, build):
        require(build == identity(vm), 'media changed after reconnect')
        path = str(initial_owner.path_for(vm, '/home/mingtester/.ming-qa-storage/appimage-mount.json'))
        require(g.is_file(path) and g.realpath(path) == path and 0 < g.filesize(path) < 1200,
                'missing synthetic mount evidence')
        observed = json.loads(g.read_file(path))
        pinned = json.loads(g.read_file(CONFIG))
    require(re.fullmatch(r'/dev/sd[a-z]+', observed['source'])
            and hashlib.sha256(observed['source'].encode()).hexdigest() == row['app_source_sha256']
            and hashlib.sha256(pinned['data'].encode()).hexdigest() == row['app_uuid_sha256'],
            'application mount evidence mismatch')
    root = Path('/mnt/cut/Library/.ming-appimages') / row['app_v1_sha256']
    expected = dict(mount='/mnt/cut', source=observed['source'], uuid=pinned['data'], device=row['app_disk_dev'],
                    installed=str(root/(row['app_v1_sha256']+'.AppImage')),
                    upgraded=str(root/(row['app_v2_sha256']+'.AppImage')))
    require(observed == expected, 'application data was not bound to the permitted volume')
    (vm.out/'storage-application-mount.json').write_text(json.dumps(
        dict(expected, fixture_only=True, raw_external_storage=False, install_delta=row['app_free_delta'],
             uninstall_delta=row['app_bytes_released'], firmware=vm.firmware), indent=2))


def exercise(vm, secret):
    check = checked(vm,'setup')
    if storage_media.files_lane():
        from storage_gui_host import first_discovery
        first_discovery(vm)
    normal_power(vm,'shutdown')
    if hasattr(vm, 'original_windows'):
        verify_windows(vm, 'after-install')
    if storage_media.files_lane():
        from storage_gui_host import exercise_files
        exercise_files(vm, check, secret)
        return
    prepare(vm)
    results = {}
    saved_from_browser = False
    for phase in PHASES:
        vm.boot('storage-'+phase)
        drives = {Path(d['inserted']['file']).name: d['inserted']['ro']
                  for d in vm.call('query-block') if 'inserted' in d}
        require(all(drives.get(key + '.raw') is (None if phase == 'absent' else True)
                    for key in storage_media.SIZES), 'wrong read-only media')
        path = vm.work/('storage-'+phase+'.serial')
        deadline = time.monotonic()+195
        logged=set()
        while time.monotonic()<deadline:
            vm.alive()
            record = re.search(rb'MING_STORAGE:(\{[^\n]{1,3072}\})\r?\n',path.read_bytes())
            for marker in re.findall(rb'MING_DRIVE_STAGE=([a-z]{1,12})',path.read_bytes()):
                if marker not in logged:
                    print('Storage',phase,marker.decode(),flush=True)
                    logged.add(marker)
            if phase == 'cut' and b'midwrite' in logged:
                vm.stop()
                vm.stream.close()
                vm.sock.close()
                verify_windows(vm, phase)
                (vm.out/'storage-cut.json').write_text(json.dumps(dict(
                    phase=phase, midwrite=True, qemu_terminated=True, guest_shutdown=False)))
                break
            if record:
                break
            if time.monotonic()>deadline-130 and not logged:
                vm.capture('storage-boot-wait')
                logged.add(b'timeout')
            time.sleep(1)
        else:
            raise RuntimeError('missing storage result '+phase)
        if phase == 'cut':
            if record:
                error = json.loads(record[1])
                if error.get('passed') is False:
                    (vm.out/'storage-cut-failure.json').write_text(json.dumps(
                        {key: value for key,value in error.items() if type(value) is int}, indent=2))
            require(b'midwrite' in logged and vm.proc.poll() is not None, 'power loss not exercised')
            continue
        item = json.loads(record[1])
        (vm.out/('storage-'+phase+'.json')).write_text(json.dumps(item,indent=2))
        require(item['phase']==phase and item.get('passed') is True, 'guest storage test failed '+phase)
        if vm.storage_browser:
            check_applications(phase,item)
        print('Verified storage phase',phase,flush=True)
        results[phase]=item
        if phase == 'joined':
            if vm.storage_browser:
                require(item.get('scratch_bytes', 0) > 0 and item.get('directory_bound') is True
                        and re.fullmatch('[a-f0-9]{64}', item.get('photo_sha256', '')),
                        'missing managed media and directory identity evidence')
            signin(vm, secret, False)
            vm.wait('storage-active-user', 'Storagecheckcomplete', 110, 2)
            vm.key('ret')
            time.sleep(1)
            if vm.storage_browser and not getattr(vm, 'storage_recovery_only', False):
                try:
                    browser_download(vm)
                    saved_from_browser = True
                except (RuntimeError, TimeoutError):
                    # Never change a selected location just to pass. Cancel the
                    # disposable picker and collect strictly bounded diagnostics.
                    vm.capture('storage-browser-failed')
                    vm.key('esc')
                    time.sleep(.6)
                    vm.key('alt+f4')
                    time.sleep(2)
            normal_power(vm, 'shutdown')
            with appliance(vm, True) as (g, current):
                require(current == check, 'identity changed')
                evidence = str(initial_owner.path_for(vm, '/home/mingtester/.qa-storage-readonly.json'))
                require(g.is_file(evidence) and not g.is_symlink(evidence) and g.filesize(evidence) < 1024,
                        'missing active account result')
                result = json.loads(g.read_file(evidence))
                if vm.storage_browser and not getattr(vm, 'storage_recovery_only', False):
                    observation = browser_diagnostics(vm, g)
                    if saved_from_browser:
                        browser_evidence(vm, g)
                    else:
                        (vm.out/'storage-firefox.json').write_text(json.dumps(
                            dict(tested=True, passed=False, failure='save_did_not_complete')))
            require(set(result) <= {'passed', 'stage', 'ntfs_sha256', 'vfat_sha256', 'error',
                                    'synthetic_hibr_header', 'existing_directory', 'signature_locked',
                                    'nvme_ntfs_unmounted_unknown', 'nvme_ntfs_count'}
                    and all(type(value) is bool or
                            (key=='nvme_ntfs_count' and type(value) is int and value==2) or
                            (type(value) is str and re.fullmatch('[a-zA-Z0-9_-]{1,64}',value))
                            for key,value in result.items()), 'bad evidence')
            (vm.out/'storage-readonly.json').write_text(json.dumps(result, indent=2))
            digest = hashlib.sha256(storage_media.TEXT).hexdigest()
            wanted = dict(passed=True, stage='verified', ntfs_sha256=digest, vfat_sha256=digest,
                          existing_directory=True)
            if vm.storage_browser:
                wanted.update(synthetic_hibr_header=True, signature_locked=True,
                              nvme_ntfs_count=2, nvme_ntfs_unmounted_unknown=True)
                facts = json.loads((vm.out/'storage-partition-fixtures.json').read_bytes())
                require(facts['signature_only'] and not facts['real_encrypted_data']
                        and facts['signature_blkid'].lower() == 'bitlocker'
                        and facts['clean_blkid'] == facts['dirty_blkid'] == 'ntfs'
                        and all(not v & 1 for v in facts['clean_volume_flags'])
                        and all(v & 1 for v in facts['dirty_volume_flags'])
                        and facts['assembled_readback'], 'unverified synthetic volume signatures')
            require(result == wanted,
                    'active user could not verify synthetic Windows files read-only')
        else:
            vm.wait('storage-'+phase+'-ready','欢迎回来|设备拥有者|mingtester|切换用户|输入登录密码',95,2)
            vm.call('system_powerdown')
            require(vm.proc.wait(timeout=100)==0, 'guest did not shut down')
            vm.stream.close()
            vm.sock.close()
        if vm.storage_browser and phase == 'returned':
            verify_mounted_app(vm, item)
        verify_windows(vm, phase)
    require(len({r['source_sha256'] for r in results.values()})==1,'changed document')
    require(checked(vm,'setup')==check,'identity changed')
    if getattr(vm, 'storage_recovery_only', False):
        (vm.out/'storage-recovery-only.json').write_text(json.dumps(
            dict(recovery_passed=True, full_acceptance=False, browser_tested=False)))
        return
    if vm.storage_browser:
        require(saved_from_browser and observation['export_state']==12 and not observation['saved_home']
                and all(observation[key] for key in ('desktop_exec','esr_package','template','page_received',
                        'fixture_sent','target_verified','fuse_ready','old_fd_rejected','saved_secondary')),
                'browser did not complete the verified supplemental disk download')
    (vm.out/'passed.txt').write_text('Separate ext4 volumes, one USB disk, disconnect, reattach by UUID and restore\n')
