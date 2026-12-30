"""Offline checks for the RC2 AMD laboratory; no VM or host device is started."""
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools/vm27'))
try:
    import run as vm_run
    import update_gui
    import compat_guest as guest
    import compat_probe as probe
    import playback_proof
    import isolated_display
    import compat_login_failure
    import compat_signals
    import compat_recorder_guest as recorder_guest
finally:
    sys.path.pop(0)


SHA='1'*40
DIGEST='2'*64
SIZE=1234567890
ENV=dict(CI='true', GITHUB_ACTIONS='true', GITHUB_REPOSITORY='bzm2008/ming-os',
         GITHUB_REF='refs/heads/codex/ming-os-27-rc2', CANDIDATE_SHA=SHA,
         CANDIDATE_DIGEST=DIGEST, CANDIDATE_BYTES=str(SIZE))
BUILD=dict(version='27.0.0-rc.2', architecture='amd64', profile='vm-test',
           release_eligible=False, source_commit=SHA, iso_sha256=DIGEST, iso_size=SIZE,
           build_id='2700-rc2-'+SHA[:12]+'-20261227T141000Z')


def cpu_record(number, flags, family=16, vendor='AuthenticAMD'):
    return ('processor\t: %d\nvendor_id\t: %s\ncpu family\t: %d\nflags\t: %s\n' %
            (number, vendor, family, ' '.join(flags)))


def observed(profile, memory=2048, firmware='bios'):
    flags=dict(zip(probe.AMD_FLAGS, profile.features))
    return dict(flags, amd_vendor=True, cpu_family=profile.family, long_mode=True,
                xsave=flags['avx'],xsaveopt='xsaveopt=on' in profile.cpu,
                nx=True, pni=True, cx16=True, lahf_lm=True, fma4=False, xop=False, tbm=False,
                cores=2, sse2=True, efi=firmware=='uefi', memory_kib=memory*1024-131072,
                cairo=True, mesa_software=True, drm=True, radeon_module_available=True,
                amdgpu_module_available=True, radeon_firmware_present=True, amdgpu_firmware_present=True)


class AmdChecks(unittest.TestCase):
    def test_relogin_requires_two_consecutive_empty_card_observations(self):
        steps = iter([False, True, False, True, True])
        seconds = [0]
        def advance(value):
            seconds[0] += value
        vm_run.await_empty_card(lambda: next(steps), lambda: seconds[0], advance)
        self.assertEqual(seconds[0], 4)
        with self.assertRaisesRegex(RuntimeError,"stable empty card"):
            vm_run.await_empty_card(lambda: bool(seconds[0] % 2), lambda: seconds[0], advance)
        self.assertEqual(seconds[0], 32)

    def test_test_account_must_have_an_empty_ready_field(self):
        im=SimpleNamespace(size=(1280,800))
        for row in range(4):
            counts=[1000,200,2160,65]
            counts[row]=0
            with patch.object(update_gui,'color',side_effect=[(None,c) for c in counts]), \
                    patch.object(update_gui,'ocr') as ocr:
                self.assertFalse(probe.empty_test_card(im))
                ocr.assert_not_called()
        for name,expected in [('mingtester',True),('mingtesterX',False),('',False)]:
            with patch.object(update_gui,'color',return_value=(None,2222)), \
                    patch.object(update_gui,'ocr',return_value=name):
                self.assertEqual(probe.empty_test_card(im),expected)
        self.assertFalse(probe.empty_test_card(SimpleNamespace(size=(720,420))))

    def test_xga_uses_only_the_measured_center_offset_and_the_identical_thresholds(self):
        im = SimpleNamespace(size=(1024,768))
        with patch.object(update_gui,"color",side_effect=[(None,n) for n in (1034,136,2160,64)]) as color, \
                patch.object(update_gui,"ocr",return_value="mingtester") as ocr:
            self.assertTrue(probe.empty_test_card(im))
            self.assertEqual([c.args[1] for c in color.call_args_list], [
                (619,439,676,488),(397,452,500,479),(512,452,592,479),(596,440,626,487)])
            ocr.assert_called_once_with(im,(326,334,697,384),"eng",7,3)
        for i, threshold in enumerate((900,120,2080,35)):
            counts=[1034,136,2160,64]
            counts[i]=threshold
            with patch.object(update_gui,"color",side_effect=[(None,n) for n in counts]), \
                    patch.object(update_gui,"ocr") as ocr:
                self.assertFalse(probe.empty_test_card(im))
                ocr.assert_not_called()
        for name in ("other", "mingtester2", ""):
            with patch.object(update_gui,"color",return_value=(None,2222)), \
                    patch.object(update_gui,"ocr",return_value=name):
                self.assertFalse(probe.empty_test_card(im))
        with patch.object(update_gui,"color") as color:
            self.assertFalse(probe.empty_test_card(SimpleNamespace(size=(1024,770))))
            color.assert_not_called()

    def test_mode_change_invalidates_the_preceding_empty_frame(self):
        frames=iter([(1280,800),(1024,768),False,(1024,768),(1024,768)])
        clock=[0]
        def pause(n):
            clock[0]+=n
        self.assertEqual(vm_run.await_empty_card(lambda: next(frames),lambda:clock[0],pause),(1024,768))
        self.assertEqual(clock[0],4)

    def test_relogin_timeout_uses_only_fixed_categories(self):
        for text, category in [("输入登录密码", "greeter"), ("mingtester密码错误", "login-rejected"),
                               ("欢迎使用MingOS", "first-run"), ("", "unreadable"), ("other sample", "other")]:
            self.assertEqual(vm_run.relogin_state(text), category)

    def test_pinyin_settings_must_settle_before_single_shutdown_path(self):
        events=[]
        with tempfile.TemporaryDirectory() as tmp:
            vm=SimpleNamespace(compat_check="amd-piledriver",out=Path(tmp))
            file=vm.out/"compat-after-input.json"
            with patch.object(probe,"ready_after_close",side_effect=RuntimeError("unstable")), \
                    patch.object(probe,"gui_shutdown_evidence") as shutdown, self.assertRaises(RuntimeError):
                probe.shutdown_after_input(vm)
            self.assertFalse(file.exists())
            shutdown.assert_not_called()
            with patch.object(probe,"ready_after_close",side_effect=lambda v,s:events.append((v,s))), \
                    patch.object(probe,"gui_shutdown_evidence",side_effect=lambda v,s:events.append((v,s))):
                probe.shutdown_after_input(vm)
            self.assertEqual(events,[(vm,"input-settings"),(vm,"installed")])
            self.assertTrue(json.loads(file.read_bytes())["before_start_click"])
            with patch.object(probe,"ready_after_close"),patch.object(probe,"gui_shutdown_evidence") as shutdown, \
                    self.assertRaises(FileExistsError):
                probe.shutdown_after_input(vm)
            shutdown.assert_not_called()

    def test_exact_candidate_binding(self):
        probe.check_rc2(BUILD, ENV)
        for key, value in (('GITHUB_REPOSITORY','other/ming-os'),
                           ('GITHUB_REF','refs/heads/codex/ming-os-27-dev'),
                           ('CANDIDATE_SHA','0'*40), ('CANDIDATE_DIGEST','1'*64),
                           ('CANDIDATE_BYTES','1234567891'), ('CI','false')):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                probe.check_rc2(BUILD,dict(ENV,**{key:value}))
        for key, value in (('version','27.0.0-rc.1'), ('architecture','arm64'),
                           ('release_eligible',0), ('profile','production'),
                           ('source_commit','0'*40), ('iso_sha256','0'*64),
                           ('iso_size',str(SIZE)), ('build_id','2700-rc1-broken')):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                probe.check_rc2(dict(BUILD,**{key:value}),ENV)

    def test_matrix_short_and_full_profiles(self):
        matrix=runpy.run_path(str(ROOT/'tools/qa/amd27/matrix.py'))['matrix']
        short=matrix('short')['include']
        full=matrix('full')['include']
        self.assertEqual(len(short),2)
        self.assertEqual(len(full),15)
        family=matrix('family21')['include']
        baseline=matrix('baseline')['include']
        self.assertEqual(len(family),5)
        self.assertEqual(len(baseline),10)
        self.assertEqual(set(entry['id'] for entry in family+baseline),set(entry['id'] for entry in full))
        self.assertEqual({(entry['profile'],entry['display']) for entry in family},
                         {('amd-fx','matrix'),('amd-fx','std'),('amd-fx','virgl'),
                          ('amd-piledriver','matrix'),('amd-piledriver','virgl')})
        for entry in full:
            self.assertEqual(matrix(entry['id'])['include'],[entry])
        self.assertTrue(all(row in full for row in short))
        self.assertEqual({row['profile'] for row in full if row['accelerator']=='tcg'},set(probe.AMD_MODELS))
        self.assertEqual({row['profile'] for row in full if row['accelerator']=='kvm'},set(probe.MODELS))
        self.assertEqual({(row['firmware'],row['memory']) for row in full if row['accelerator']=='tcg'},
                         {(firmware,memory) for firmware in ('bios','uefi') for memory in (2048,4096)})
        with self.assertRaises(ValueError):
            matrix('unexpected')

    def test_exact_rc3_binding_requires_beta_profile(self):
        build=dict(BUILD,version='27.0.0-rc.3',profile='beta-candidate',release_eligible=True,
                   xiahai_included=False,build_id='2700-rc3-'+SHA[:12]+'-20261228T120000Z')
        env=dict(ENV,GITHUB_REF='refs/heads/codex/ming-os-27-rc3')
        probe.check_rc3(build,env)
        for key,value in (('profile','vm-test'),('release_eligible',False),('release_eligible',1),
                          ('xiahai_included',True),('xiahai_included',0),('iso_size',str(SIZE)),
                          ('source_commit','f'*40),('iso_sha256','f'*64),('version','27.0.0-rc.2')):
            with self.subTest(key=key,value=value),self.assertRaises(RuntimeError):
                probe.check_rc3(dict(build,**{key:value}),env)
        with self.assertRaises(RuntimeError):
            probe.check_rc3(build,ENV)

    def test_rc3_family21_requires_all_media_checks_and_default_boot(self):
        build=dict(BUILD,version='27.0.0-rc.3',profile='beta-candidate',release_eligible=True,
                   xiahai_included=False,build_id='2700-rc3-'+SHA[:12]+'-20261228T120000Z')
        env={'MING_CPU_BOOT':'normal','MING_CPU_SCHEDULER':'default','MING_CPU_LIVE_DISPLAY':'std',
             'MING_CPU_GUEST_DISPLAY':'std','MING_CPU_CAPTURE':'1','MING_CPU_VIDEO':'reference'}
        args=['-machine','q35,accel=kvm','-cpu','host','-smp','4','-vga','std','-display','none','-nic','none']
        with tempfile.TemporaryDirectory() as tmp,patch.object(probe,'lab_identity',return_value=build), \
                patch.object(probe,'host_vendor',return_value='GenuineIntel'),patch.dict(os.environ,env):
            vm=SimpleNamespace(compat_check='amd-fx',memory=4096,firmware='bios',flags=[],
                               extended=False,metrics=False,out=Path(tmp))
            for phase in ('live','installed','compat-hardware'):
                argv=args[:]
                probe.configure(vm,phase,argv)
                self.assertEqual(argv[argv.index('-vga')+1],'std')
                self.assertEqual(argv[argv.index('-cpu')+1],probe.AMD_MODELS['amd-fx'].cpu)
            for key,value in (('MING_CPU_BOOT','legacy-fpu'),('MING_CPU_SCHEDULER','single'),
                              ('MING_CPU_CAPTURE','0'),('MING_CPU_VIDEO','normal')):
                with self.subTest(key=key),patch.dict(os.environ,{key:value}),self.assertRaises(RuntimeError):
                    probe.configure(vm,'live',args[:])

    def test_sigill_observation_is_concrete(self):
        for entry in ({'MESSAGE':'traps: ffmpeg invalid opcode ip:123'},
                      {'MESSAGE':'Process 123 terminated by SIGILL'},
                      {'MESSAGE':'child exited status=4/ILL'},
                      {'COREDUMP_SIGNAL':'4'}, {'EXIT_STATUS':'4','EXIT_CODE':'dumped'},
                      {'MESSAGE':list(b'Illegal instruction')}):
            self.assertTrue(compat_signals.signal_count(entry))
        for entry in ({'MESSAGE':'Capture completed'}, {'COREDUMP_SIGNAL':'11'},
                      {'EXIT_STATUS':'4','EXIT_CODE':'exited'}, {'MESSAGE':'instruction dispatch'}):
            self.assertFalse(compat_signals.signal_count(entry))

    def test_actual_profile_command_and_restricted_network(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(probe,'lab_identity',return_value=BUILD), \
                patch.object(probe,'host_vendor',return_value='GenuineIntel'):
            vm=SimpleNamespace(compat_check='amd-zen', memory=4096, firmware='uefi',
                               flags=['pflash'], extended=False, metrics=False, out=Path(tmp))
            def args():
                return ['-machine','q35,accel=kvm','-cpu','host','-smp','4',
                        '-vga','std','-nic','none']
            for phase in ('live','installed','compat-hardware'):
                argv=args()
                probe.configure(vm,phase,argv)
                self.assertIn('q35,accel=tcg',argv)
                self.assertIn(probe.AMD_MODELS['amd-zen'].cpu,argv)
                self.assertEqual(argv[argv.index('-smp')+1],'2')
                self.assertEqual(argv[argv.index('-nic')+1], 'user,restrict=yes,model=virtio-net-pci,ipv6=off'
                                 if phase=='compat-hardware' else 'none')
                self.assertEqual(argv[argv.index('-vga')+1],'virtio' if phase=='compat-hardware' else 'std')
                proof=json.loads((Path(tmp)/f'compat-{phase}-machine.json').read_text())
                self.assertEqual(proof['runner_cpu_vendor'],'GenuineIntel')
                self.assertEqual(proof['source_commit'],SHA)
            vm.memory=1024
            with self.assertRaises(RuntimeError):
                probe.configure(vm,'live',args())
            vm.memory=4096
            invalid=args()
            invalid[-1]='user'
            with self.assertRaises(RuntimeError):
                probe.configure(vm,'installed',invalid)
            vm.compat_check='core2'; vm.memory=2048; vm.firmware='bios'; vm.flags=[]
            legacy=args()
            probe.configure(vm,'compat-hardware',legacy)
            self.assertIn('q35,accel=kvm',legacy)
            self.assertIn('core2duo',legacy)

    def test_tcg_single_thread_keeps_dual_guest_identity(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(probe,'lab_identity',return_value=BUILD), \
                patch.object(probe,'host_vendor',return_value='GenuineIntel'), \
                patch.dict(os.environ,{'MING_CPU_SCHEDULER':'single'}):
            base=['-machine','q35,accel=kvm','-cpu','host','-smp','4','-vga','std','-nic','none']
            for name in ('amd-fx','amd-piledriver','amd-zen','core2'):
                vm=SimpleNamespace(compat_check=name,memory=2048,firmware='bios',flags=[],
                                   extended=False,metrics=False,out=Path(tmp))
                if name not in ('amd-fx','amd-piledriver'):
                    with self.assertRaises(RuntimeError):
                        probe.configure(vm,'live',base[:])
                    continue
                for phase in ('live','installed','compat-hardware'):
                    args=base[:]
                    probe.configure(vm,phase,args)
                    self.assertEqual(args[args.index('-machine')+1],'q35')
                    self.assertEqual(args[args.index('-accel')+1],'tcg,thread=single')
                    self.assertEqual(args[args.index('-cpu')+1],probe.AMD_MODELS[name].cpu)
                    self.assertEqual(args[args.index('-smp')+1],'2')
                    self.assertIn('tcg_scheduler',json.loads((Path(tmp)/('compat-'+phase+'-machine.json')).read_bytes()))

    def test_offline_virgl_is_live_only_and_not_a_host_device(self):
        base=['-machine','q35,accel=kvm','-cpu','host','-smp','4','-vga','std','-display','none','-nic','none']
        with tempfile.TemporaryDirectory() as tmp, patch.object(probe,'lab_identity',return_value=BUILD), \
                patch.object(probe,'host_vendor',return_value='GenuineIntel'), \
                patch.dict(os.environ,{'MING_CPU_LIVE_DISPLAY':'virtio-vga-gl','DISPLAY':':99'}), \
                patch.object(os,'geteuid',return_value=1001):
            for name in ('amd-fx','amd-piledriver','amd-zen','core2'):
                vm=SimpleNamespace(compat_check=name,memory=2048,firmware='bios',flags=[],
                                   extended=False,metrics=False,out=Path(tmp))
                if name not in ('amd-fx','amd-piledriver'):
                    with self.assertRaises(RuntimeError):
                        probe.configure(vm,'live',base[:])
                    continue
                for phase in ('live','installed','compat-hardware'):
                    args=base[:]
                    probe.configure(vm,phase,args)
                    self.assertEqual(args[args.index('-cpu')+1],probe.AMD_MODELS[name].cpu)
                    self.assertEqual(args[args.index('-smp')+1],'2')
                    self.assertEqual(args[args.index('-machine')+1],'q35,accel=tcg')
                    if phase=='live':
                        self.assertIn('virtio-vga-gl,id=minglivegpu,xres=1280,yres=800',args)
                        self.assertEqual(args[args.index('-nic')+1],'none')
                    else:
                        self.assertNotIn('virtio-vga-gl',' '.join(args))
                        self.assertEqual(args[args.index('-vga')+1],'std' if phase=='installed' else probe.AMD_MODELS[name].adapter)
                for bad in ('','host:12'):
                    with patch.dict(os.environ,{'DISPLAY':bad}),self.assertRaises(RuntimeError):
                        probe.configure(vm,'live',base[:])
                with patch.object(os,'geteuid',return_value=0),self.assertRaises(RuntimeError):
                    probe.configure(vm,'live',base[:])

    def test_virtual_gpu_on_all_boots_is_never_standard_vga(self):
        from dataclasses import replace
        env={'MING_CPU_LIVE_DISPLAY':'virtio-vga-gl','MING_CPU_GUEST_DISPLAY':'virgl','DISPLAY':':99'}
        with tempfile.TemporaryDirectory() as tmp, patch.object(probe,'lab_identity',return_value=BUILD), \
                patch.object(probe,'host_vendor',return_value='GenuineIntel'), patch.dict(os.environ,env), \
                patch.object(os,'geteuid',return_value=1001):
            for name in ('amd-fx','amd-piledriver'):
                vm=SimpleNamespace(compat_check=name,memory=2048,firmware='bios',flags=[],
                                   extended=False,metrics=False,out=Path(tmp))
                base=['-machine','q35,accel=kvm','-cpu','host','-smp','4','-vga','std','-display','none','-nic','none']
                for phase in ('live','installed','compat-hardware'):
                    args=base[:]
                    probe.configure(vm,phase,args)
                    self.assertEqual(vm.virgl_phase,phase)
                    self.assertEqual(args[args.index('-cpu')+1],probe.AMD_MODELS[name].cpu)
                    self.assertIn('virtio-vga-gl,id=minglivegpu,xres=1280,yres=800',args)
                    self.assertEqual(args[args.index('-vga')+1],'none')
                    self.assertEqual(args[args.index('-nic')+1], 'user,restrict=yes,model=virtio-net-pci,ipv6=off'
                                     if phase=='compat-hardware' else 'none')
                    report=json.loads((Path(tmp)/('compat-'+phase+'-machine.json')).read_text())
                    self.assertEqual(report['adapter'],'virtio-vga-gl')
                with patch.dict(os.environ,{'MING_CPU_BOOT':'legacy-fpu'}),self.assertRaises(RuntimeError):
                    probe.configure(vm,'installed',base[:])
                profile=replace(probe.AMD_MODELS[name],adapter='virtio-vga-gl')
                row=dict(observed(profile),adapter='virtio-vga-gl',first_boot_std=False,live_boot='default',
                         installed_boot='default',first_boot_adapter='virtio-vga-gl',live_adapter='virtio-vga-gl',
                         virgl_renderer=True,render_node=True,virtual_graphics_driver=True,native_1280x800=True,
                         virtio_gpu_bound=True)
                probe.validate_amd(row,profile,2048,'bios')
                for key,value in [('virtio_gpu_bound',False),('native_1280x800',False),('virgl_renderer',False),('first_boot_std',True),('live_boot','legacy-fpu'),
                                   ('avx',False),('render_node',False),('drm',False),('installed_boot','legacy-fpu')]:
                    with self.subTest(key=key),self.assertRaises(RuntimeError):
                        probe.validate_amd({**row,key:value},profile,2048,'bios')

    def test_physical_client_size_must_be_stable_before_input(self):
        exact=SimpleNamespace(size=(1280,800))
        small=SimpleNamespace(size=(810,326))
        with patch.object(isolated_display,'read_window',side_effect=[small,None,exact,None,exact,exact]) as screen, \
                patch.object(isolated_display.time,'sleep'):
            isolated_display.ready_window(object())
            self.assertEqual(screen.call_count,6)
        with patch.object(isolated_display,'read_window',return_value=small), \
                patch.object(isolated_display.time,'sleep'), \
                patch.object(isolated_display.time,'monotonic',side_effect=[0,1,3,6,14]):
            with self.assertRaises(RuntimeError):
                isolated_display.ready_window(object())

    def test_gl_scanout_rejects_arbitrary_destinations(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp).resolve()
            for name in ('frame.ppm','performance.ppm','check.ppm','interaction.ppm','observed.ppm'):
                self.assertEqual(isolated_display.permitted_output(base,base/name),base/name)
            (base/'observed.ppm').write_bytes(b'owned')
            self.assertEqual(isolated_display.permitted_output(base,base/'observed.ppm'),base/'observed.ppm')
            os.link(base/'observed.ppm',base/'another-name')
            with self.assertRaises(RuntimeError):
                isolated_display.permitted_output(base,base/'observed.ppm')
            for f in ('other.png','../frame.ppm','/proc/1/fd/0','/tmp/test.ppm'):
                with self.assertRaises(RuntimeError):
                    isolated_display.permitted_output(base,base/f)
            (base/'check.ppm').symlink_to(base/'frame.ppm')
            with self.assertRaises(RuntimeError):
                isolated_display.permitted_output(base,base/'check.ppm')

    def test_virgl_empty_owner_check_uses_fresh_private_volatile_output(self):
        fd = 523
        path = Path('/proc', str(os.getpid()), 'fd', str(fd))
        base = Path('/tmp/private-gl-test')
        info = SimpleNamespace(st_nlink=0, st_mode=0o100600, st_size=0, st_uid=os.geteuid())
        with patch.object(os, 'readlink', return_value='/memfd:owner-preinput (deleted)') as target, \
                patch.object(os, 'fstat', return_value=info), patch.object(os, 'get_inheritable', return_value=False) as passed:
            for phase in ('installed', 'compat-hardware'):
                self.assertEqual(isolated_display.permitted_output(base, path, phase), path)
            for phase in (None, 'live', 'other'):
                with self.assertRaises(RuntimeError):
                    isolated_display.permitted_output(base, path, phase)
            for name in ('st_nlink', 'st_size', 'st_mode', 'st_uid'):
                with patch.object(info, name, getattr(info, name) + 1 if name != 'st_mode' else 0o040700):
                    with self.assertRaises(RuntimeError):
                        isolated_display.permitted_output(base, path, 'installed')
            passed.return_value = True
            with self.assertRaises(RuntimeError):
                isolated_display.permitted_output(base, path, 'installed')
            passed.return_value = False
            target.return_value = '/memfd:owner-preinput-copy (deleted)'
            with self.assertRaises(RuntimeError):
                isolated_display.permitted_output(base, path, 'installed')

    @unittest.skipUnless(hasattr(os, 'memfd_create'), 'Linux volatile image')
    def test_virgl_reads_real_memfd_once_without_persisting_a_login(self):
        with os.fdopen(os.memfd_create('owner-preinput', os.MFD_CLOEXEC), 'w+b') as frame:
            path = Path('/proc', str(os.getpid()), 'fd', str(frame.fileno()))
            base = Path('/tmp/ignored-vol')
            self.assertEqual(isolated_display.permitted_output(base, path, 'installed'), path)
            path.write_bytes(b'preinput')
            frame.seek(0)
            self.assertEqual(frame.read(), b'preinput')
            with self.assertRaises(RuntimeError):
                isolated_display.permitted_output(base, path, 'installed')

    def test_login_failure_exports_enum_labels_only(self):
        labels=compat_login_failure.classify('A synthetic field /placeholder, lightdm greeter exited with signal 11 in libgallium.so')
        self.assertEqual(labels,['graphics','greeter_exit','login_service','signal'])
        self.assertEqual(compat_login_failure.classify('placeholder path /home/example or any inserted text'),[])
        with patch.dict(os.environ,{'MING_PRELOGIN_EVIDENCE':'0'}),self.assertRaises(RuntimeError):
            compat_login_failure.before_first_input(object())

    def test_gpu_requires_matching_driver_under_this_card(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for item in ('card0','card1','pci','other','drivers/virtio-pci','drivers/virtio_gpu','drivers/virtio_blk'):
                (root/item).mkdir(parents=True)
            for name,card in (('pci','card0'),('other','card1')):
                parent=root/name
                (root/card/'device').symlink_to(parent)
                (parent/'driver').symlink_to(root/'drivers/virtio-pci')
            self.assertFalse(guest.virtio_gpu_bound(root/'card0'))
            gpu=root/'pci/virtio12'
            gpu.mkdir()
            (gpu/'device').write_text('0x0010\n')
            self.assertFalse(guest.virtio_gpu_bound(root/'card0'))
            (gpu/'driver').symlink_to(root/'drivers/virtio_blk')
            self.assertFalse(guest.virtio_gpu_bound(root/'card0'))
            (gpu/'driver').unlink()
            (gpu/'driver').symlink_to(root/'drivers/virtio_gpu')
            self.assertTrue(guest.virtio_gpu_bound(root/'card0'))
            self.assertFalse(guest.virtio_gpu_bound(root/'card1'))
            (root/'other/virtio12').symlink_to(gpu)
            self.assertFalse(guest.virtio_gpu_bound(root/'card1'))
            (root/'card1/device').unlink()
            (root/'card1/device').symlink_to(gpu)
            self.assertTrue(guest.virtio_gpu_bound(root/'card1'))
            (gpu/'device').write_text('0x0002\n')
            self.assertFalse(guest.virtio_gpu_bound(root/'card0'))
            self.assertFalse(guest.virtio_gpu_bound(root/'card1'))

    def test_cadence_ranges_cover_odd_and_even_exactly(self):
        for length in range(180,800):
            first,second,duration=recorder_guest.cadence_ranges(length)
            self.assertEqual(first%2,1)
            self.assertEqual(second%2,0)
            self.assertEqual(duration,45)
            self.assertLess(first+duration,second)
            self.assertLessEqual(second+duration,length)

    def test_export_failure_callback_exits_and_records_only_fixed_labels(self):
        import itertools
        import logging
        with tempfile.TemporaryDirectory() as directory:
            fixture=Path(directory)
            destination=fixture/'export.mp4'
            app=Mock()
            app.exporting=False
            app.get_windows.return_value=[]
            app.message.get_text.return_value='准备导出'
            def fail(_):
                app.exporting=False
                app.message.get_text.return_value='视频导出失败。请检查输出位置与源文件。'
                logging.warning('%s %s',app.message.get_text.return_value,
                                '导出视频的帧数与时间线不一致。 /synthetic/private-label')
            app.export_to.side_effect=fail
            report={}
            with patch.object(recorder_guest,'FIXTURE',fixture), \
                    patch.object(recorder_guest,'EXPORT_FAILED',fixture/'failed'), \
                    patch.object(recorder_guest.time,'monotonic',side_effect=itertools.count()):
                with self.assertRaises(RuntimeError):
                    recorder_guest.observe_export(app,destination,lambda:None,report)
            self.assertEqual(report['export_outcome'],'product-error')
            self.assertEqual(report['export_error_code'],'frame-count-mismatch')
            self.assertLess(report['export_elapsed_ms'],315000)
            trace_path=fixture/recorder_guest.EXPORT_DIAGNOSTICS
            raw=trace_path.read_bytes()
            self.assertNotIn(b'/synthetic/private-label',raw)
            diagnostic=json.loads(raw)
            self.assertEqual(diagnostic['warning_codes'],['frame-count-mismatch'])
            self.assertEqual(diagnostic['samples'][-1]['files']['destination']['state'],'missing')
            g=Mock()
            g.is_file.return_value=True
            g.is_symlink.return_value=False
            g.filesize.return_value=len(raw)
            g.read_file.return_value=raw
            vm=SimpleNamespace(out=fixture)
            host=playback_proof.export_diagnostic(vm,g)
            self.assertEqual(host['outcome'],'product-error')
            self.assertEqual(host['warning_codes'],['frame-count-mismatch'])
            self.assertTrue((fixture/'failed').exists())

    def test_recorder_child_stage_is_classified_without_command_export(self):
        stage=recorder_guest.process_stage
        self.assertEqual(stage('ffmpeg',['ffmpeg','-i','/private/input','/tmp/x/clip-0000.mkv']),'segment-0')
        self.assertEqual(stage('ffmpeg',['ffmpeg','-i','/private/input','/tmp/x/clip-0001.mkv']),'segment-1')
        self.assertEqual(stage('ffmpeg',['ffmpeg','-f','concat','/private/output']),'concat')
        self.assertEqual(stage('ffprobe',['ffprobe','-count_packets','/private/output']),'output-packet-count')
        self.assertEqual(recorder_guest.error_label('导出视频的帧数与时间线不一致。'),'frame-count-mismatch')

    def test_continuous_video_clock_cannot_be_replaced_by_fixed_seek(self):
        measured=guest.warmup_observation(('75','12000','5000','130','1'))
        self.assertEqual(measured['callbacks'],75)
        self.assertEqual(measured['media_clock_advance_ms'],5000)
        for values in (('69','12000','5000','130','1'),('75','12000','0','130','1'),
                       ('75','12000','5000','5','1')):
            with self.assertRaises(ValueError): guest.warmup_observation(values)

    def test_fixed_video_host_capture_advances_exactly_once_per_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            vm=Mock()
            vm.out=Path(directory)
            def capture(name):
                path=vm.out/(name+'.png')
                path.write_bytes(name.encode())
                return path
            vm.capture.side_effect=capture
            markers=[b'MING_CPU_VIDEO_PLAYING']+[f'MING_CPU_VIDEO_SAMPLE_{i}'.encode() for i in range(3)]
            with patch.object(probe,'observe_marker',side_effect=markers):
                passed,_=probe.capture_fixed_video_samples(vm,1)
            self.assertTrue(passed)
            self.assertEqual([args.args[0] for args in vm.capture.call_args_list],
                             ['compat-playing','compat-video','compat-motion-a','compat-motion-b'])
            self.assertEqual([args.args for args in vm.key.call_args_list],[('n',)]*4)
            receipt=json.loads((vm.out/'compat-video-observation.json').read_text())
            self.assertEqual([sample['requested_ms'] for sample in receipt['samples']],[320,1520,2680])
            self.assertEqual(receipt['continuous']['marker'],'MING_CPU_VIDEO_PLAYING')
            vm.capture.reset_mock(side_effect=False)
            vm.key.reset_mock()
            with patch.object(probe,'observe_marker',side_effect=[markers[0],markers[1],b'MING_CPU_OBSERVED']):
                passed,_=probe.capture_fixed_video_samples(vm,1)
            self.assertFalse(passed)
            self.assertEqual(vm.key.call_count,2)

    def test_canvas_bands_reject_recorder_preview_occlusion(self):
        from PIL import Image, ImageDraw
        picture=Image.new('RGB',(1280,800))
        draw=ImageDraw.Draw(picture)
        for index,color in enumerate(playback_proof.CANVAS_COLORS):
            draw.rectangle((index*1280//6,0,(index+1)*1280//6-1,799),fill=color)
        self.assertTrue(playback_proof.canvas_bands(picture)['passed'])
        draw.rectangle((170,55,1110,670),fill='white')
        self.assertFalse(playback_proof.canvas_bands(picture)['passed'])

    def test_decoded_frames_must_be_colorful_and_change_on_screen(self):
        from PIL import Image, ImageDraw
        frames=[]
        for offset in (16,70,119):
            picture=Image.new('RGB',(180,96))
            draw=ImageDraw.Draw(picture)
            for col,color in enumerate(('red','lime','yellow','blue','magenta','cyan')):
                draw.rectangle((col*30,0,col*30+29,95),fill=color)
            draw.rectangle((offset,20,offset+12,44),fill='black')
            frames.append(picture)
        gray=Image.new('RGB',(180,96),(130,130,130))
        self.assertTrue(playback_proof.sequence(frames)['passed'])
        self.assertFalse(playback_proof.sequence([frames[0]]*3)['passed'])
        self.assertFalse(playback_proof.sequence([gray,frames[1],frames[2]])['passed'])
        self.assertFalse(playback_proof.signature(Image.new('RGB',(180,96),'red'))['colorful'])
        with self.assertRaises(RuntimeError):
            playback_proof.sequence(frames[:2])

    def test_cpu_observations_require_each_online_core(self):
        flags=['lm','nx','sse2','pni','sse4a','ssse3','cx16','lahf_lm']
        first=cpu_record(0,flags)
        second=cpu_record(1,[f for f in flags if f!='ssse3'])
        result=guest.cpu_observations(first+'\n'+second)
        self.assertEqual(result['cores'],2)
        self.assertTrue(result['amd_vendor'] and result['long_mode'] and result['sse4a'])
        self.assertFalse(result['ssse3'])
        self.assertFalse(result['avx'])
        self.assertFalse(guest.cpu_observations(first+'\n'+cpu_record(1,flags,vendor='GenuineIntel'))['amd_vendor'])
        self.assertEqual(guest.cpu_observations(first+'\n'+cpu_record(1,flags,family=15))['cpu_family'],-1)
        with self.assertRaises(ValueError):
            guest.cpu_observations('processor: 0\ncpu family: 15\n')

    def test_amd_feature_firmware_and_inventory_gates(self):
        for profile in probe.AMD_MODELS.values():
            good=observed(profile)
            probe.validate_amd(good,profile,2048,'bios')
            with self.assertRaises(RuntimeError):
                probe.validate_amd(good,profile,4096,'bios')
            with self.assertRaises(RuntimeError):
                probe.validate_amd(good,profile,2048,'uefi')
            for field in ('amd_vendor','avx','avx2','sse4a','fma4','radeon_firmware_present'):
                with self.subTest(profile=profile.cpu,field=field), self.assertRaises(RuntimeError):
                    probe.validate_amd(dict(good,**{field:not good[field]}),profile,2048,'bios')
            if profile.adapter=='std':
                with self.assertRaises(RuntimeError):
                    probe.validate_amd(dict(good,mesa_software=False),profile,2048,'bios')

    def test_only_two_emulated_models_require_the_extra_state_instruction(self):
        models = {name for name,p in probe.AMD_MODELS.items() if 'xsaveopt=on' in p.cpu}
        self.assertEqual(models,{'amd-fx','amd-piledriver'})
        for model in models:
            profile=probe.AMD_MODELS[model]
            for flag in ('xsave','xsaveopt'):
                with self.subTest(model=model,flag=flag), self.assertRaises(RuntimeError):
                    probe.validate_amd(dict(observed(profile),**{flag:False}),profile,2048,'bios')

    def test_recording_requires_two_owned_previews_before_input(self):
        child=Mock(pid=91)
        child.poll.return_value=None
        miss=guest.subprocess.CalledProcessError(1, 'xdotool', output='')
        match=['123\n', '91', 'MING720P-84-LIVE-']
        suffix=['WM_DELETE_WINDOW','123','123','91']
        with patch.object(guest.time, 'sleep'), patch.object(guest,'output',side_effect=[
                miss, *match, '', *match, *match, *suffix]) as calls:
            self.assertEqual(guest.owned_sample_window(child),'123')
            self.assertEqual(sum(c.args[1]=='search' for c in calls.call_args_list),5)
            self.assertFalse(any('windowactivate' in c.args for c in calls.call_args_list))
        with patch.object(guest.time, 'sleep'), patch.object(guest,'output',side_effect=[
                *match, *match, 'WM_DELETE_WINDOW','25','','123','91']) as calls:
            self.assertEqual(guest.owned_sample_window(child),'123')
            self.assertEqual(sum('windowactivate' in c.args for c in calls.call_args_list),1)

    def test_recording_rejects_foreign_windows_no_ack_on_failure(self):
        child=Mock(pid=91)
        child.poll.return_value=None
        match=['123', '91', 'MING720P-70-OK']
        for reads in (['123\n666'],['123', '22'],['123', '91', 'Other'],
                      [*match,'456','91','MING720P-85-LIVE-'],[*match,*match,'UNKNOWN'],
                      [*match,*match,'WM_DELETE_WINDOW','123','123','45'],
                      [guest.subprocess.CalledProcessError(2, 'xdotool')]):
            with self.subTest(results=len(reads)), patch.object(guest.time,'sleep'), \
                    patch.object(guest,'output',side_effect=reads) as calls, \
                    self.assertRaises((ValueError,guest.subprocess.CalledProcessError)):
                guest.owned_sample_window(child)
            self.assertFalse(any('windowactivate' in c.args for c in calls.call_args_list))
        with patch.object(guest.time,'sleep'), patch.object(guest.time,'monotonic',side_effect=[0,1,2,16]), \
                patch.object(guest, 'output', return_value=''), self.assertRaises(RuntimeError):
            guest.owned_sample_window(child)

    def test_normal_browser_close_is_scoped_to_owned_window(self):
        child=Mock(pid=91)
        child.wait.return_value=0
        with tempfile.TemporaryDirectory() as tmp, patch.object(guest,'READY',Path(tmp)/'ready'), \
                patch.object(guest.time,'sleep'), patch.object(guest.subprocess,'run',return_value=SimpleNamespace(returncode=1)):
            with patch.object(guest,'output',side_effect=['123\n','WM_DELETE_WINDOW','']) as execute:
                result={}
                guest.close_video_window(child,result)
                self.assertEqual(result,dict(browser_exit_code=0,browser_window_closed=True))
                self.assertIn('91',execute.call_args_list[0].args)
                self.assertEqual(execute.call_args_list[2].args,('wmctrl','-ic','0x7b'))
                self.assertTrue(guest.READY.exists())
            with patch.object(guest,'output',return_value='123\n456\n'), self.assertRaises(ValueError):
                guest.close_video_window(child,{})


if __name__=='__main__':
    unittest.main()
