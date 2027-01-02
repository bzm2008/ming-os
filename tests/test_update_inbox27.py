"""Offline account-independent notification, version pinning and gesture tests."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

LIB = Path(__file__).resolve().parents[1]/'apps/ming-updates'
with patch.object(sys,'path',[str(LIB),*sys.path]):
    import updates as u
    import installer as i

APP=dict(name='ming-papyrus-workbench', label='Papyrus 文档工作台',
         installed='0.1.0~preview4',candidate='0.2.0~beta1-1',size=1310720)


class Inbox(unittest.TestCase):
    def test_shared_desktop_packages_have_one_update_owner(self):
        directory = LIB.parents[1]/'assets'/'ming-store-catalog'
        packages = json.loads((directory/'debian-apt.json').read_text())['applications']
        local = {app['package_name'] for app in packages if app.get('origin')=='ming-local'}
        supported = {key for key in u.APP_LABELS if key.startswith('ming-')}
        self.assertEqual(local - {'ming-updates'}, supported)
        self.assertNotIn('ming-tea', supported)
        self.assertNotIn('ming-updates', supported)
        self.assertIn('ming-music', supported)
        self.assertEqual(len(supported), 12)
        for app in packages:
            if app['package_name'] == 'ming-updates':
                self.assertTrue(app['protected'])

    def test_active_shared_entry_or_script_defers_one_package(self):
        with TemporaryDirectory() as tmp:
            proc = Path(tmp)
            task = proc/str(os.getpid()+20)
            task.mkdir()
            path = task/'cmdline'
            for app, alias in [('ming-care','/usr/local/bin/ming-monitor'),
                               ('ming-backup','/usr/local/bin/ming-backup'),
                               ('ming-tools','/usr/local/lib/ming-os/ming-tools/main.py'),
                               ('ming-media-assist','/usr/local/bin/ming-media-assist'),
                               ('ming-recorder','/usr/local/bin/ming-recorder')]:
                path.write_bytes(b'/usr/bin/python3\0-I\0' + alias.encode() + b'\0')
                self.assertTrue(u.busy(app, proc=proc))
                self.assertFalse(u.busy('ming-reader', proc=proc))
                path.write_bytes(b'/usr/bin/python3\0/tmp/something.py\0' + alias.encode() + b'\0')
                self.assertFalse(u.busy(app, proc=proc))

    def test_reject_inconsistent_or_future_summary(self):
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            file = d/'summary-v1.json'
            good = u.summary({}, 100, '', [], '', False, True)
            for changes in (dict(schema=True), dict(checked_at=101), dict(checked_at=0),
                            dict(status=[]), dict(count=True), dict(apps=[{}]),
                            dict(system_version='invalid value'), dict(restart_required=True),
                            dict(fingerprint='stale'), dict(status='ready')):
                with self.subTest(changes=changes):
                    u.write(file, dict(good, **changes))
                    self.assertEqual(u.read_summary(d, 100), {})
            file.write_text('{')
            self.assertEqual(u.read_summary(d, 100), {})
            u.write(file, good)
            self.assertEqual(u.condition(u.read_summary(d, 100), 100, 6), 'current')
            self.assertEqual(u.condition(good, 100+6*3600, 6), 'stale')
            self.assertEqual(u.condition({}, 100, 6), 'unknown')

    def test_stale_system_result_does_not_clear_a_previous_update(self):
        with TemporaryDirectory() as tmp, patch.object(u.time, 'time', return_value=125), \
                patch.object(u.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            d = Path(tmp)
            for epoch in (0, 124, 126, '125'):
                u.write(d/'check-result.json', dict(checked_at_epoch=epoch, available=False))
                self.assertIsNone(u.check_system(d, False))
            u.write(d/'check-result.json', dict(checked_at_epoch=125, available=False))
            self.assertEqual(u.check_system(d, False), '')

    def test_local_partial_offline_and_recovery(self):
        with TemporaryDirectory() as tmp, patch.object(u, 'network', return_value='online') as net, \
                patch.object(u, 'check_system', return_value='27.1') as system, \
                patch.object(u, 'available_apps', return_value=[APP]) as apps, \
                patch.object(u, 'restart_pending', return_value=False):
            d = Path(tmp)
            now = 1000

            def check(local=False):
                u.check(d, manual=not local, local_only=local, clock=lambda: now)
                return u.read_summary(d, now)

            self.assertEqual(check(True)['status'], 'local')
            net.assert_not_called()
            system.assert_not_called()
            self.assertEqual(check()['status'], 'ready')
            now += 100
            net.return_value = 'offline'
            apps.return_value = []
            result = check()
            self.assertEqual((result['status'], result['checked_at'], result['count']),
                             ('offline', 1000, 2))
            self.assertEqual(check(True)['status'], 'offline')
            net.return_value = 'online'
            system.return_value = None
            partial = check()
            self.assertEqual((partial['status'], partial['system_version'], partial['issue']),
                             ('partial', '27.1', 'system'))
            apps.side_effect = OSError
            system.return_value = ''
            self.assertEqual(check()['issue'], 'apps')
            apps.side_effect = None
            self.assertEqual(check()['status'], 'current')
            self.assertEqual([entry['status'] for entry in u.history(d)],
                             ['current', 'partial', 'partial', 'offline', 'ready'])

    def test_partial_apt_failure_keeps_settings_system_result(self):
        with TemporaryDirectory() as tmp, patch.object(u, 'network', return_value='online'), \
                patch.object(u, 'check_system', return_value='27.2'), \
                patch.object(u, 'available_apps', side_effect=OSError) as apps:
            d = Path(tmp)
            self.assertEqual(u.check(d, manual=True), 0)
            data = u.read_summary(d, int(time.time()))
            self.assertEqual((data['status'], data['issue'], data['system_version']),
                             ('partial', 'apps', '27.2'))
            apps.side_effect = None
            apps.return_value = []
            u.check(d, local_only=True)
            self.assertEqual(u.read_summary(d, int(time.time()))['status'], 'local')

    def test_restart_is_reconciled_without_a_new_check(self):
        with TemporaryDirectory() as tmp, patch.object(u, 'boot_id', return_value='first') as boot, \
                patch.object(u, 'available_apps', return_value=[]), \
                patch.object(u, 'preferences', return_value={'auto_check': False}), \
                patch.object(u, 'network') as net:
            d = Path(tmp)
            with patch.object(u, 'REBOOT', d/'reboot-required'):
                u.write(d/'check-result.json', {'update_type': 'major', 'version': '27.1'})
                u.conclude(d)
                self.assertTrue(u.read_summary(d, int(time.time()))['restart_required'])
                self.assertEqual(u.history(d)[0]['status'], 'pending')
                with patch.object(u, 'network', return_value='online'), \
                        patch.object(u, 'check_system', return_value='27.1'), \
                        patch.object(u, 'preferences', return_value={'check_interval_hours': 6}):
                    u.check(d, manual=True)
                    pending = u.read_summary(d, int(time.time()))
                    self.assertEqual((pending['restart_required'], pending['count']), (True, 0))
                boot.return_value = 'second'
                self.assertFalse(u.restart_pending(d, reported=True))
                u.check(d)
                self.assertFalse(u.read_summary(d, int(time.time()))['restart_required'])
                u.REBOOT.touch()
                u.check(d)
                self.assertTrue(u.read_summary(d, int(time.time()))['restart_required'])
            net.assert_not_called()

    def test_bounded_transaction_history_and_private_preview(self):
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            app = dict(APP, note='private.example', label='file:///home/private')
            u.remember(d, 'upgrade', 'ok', [app], at=99)
            for n in range(20):
                u.remember(d, 'check', 'ready', [app], at=100+n)
            records = u.history(d)
            self.assertEqual(len(records), 13)
            self.assertEqual(records[-1]['apps'], [APP])
            self.assertNotIn('private', (d/'history-v1.json').read_text())
            data = dict(apps=[app], system_version='27.999', restart_required=True,
                        notes='unsupported', source='private.example')
            query = u.explanation(data, 'offline', True)
            self.assertIn('重启', query)
            self.assertIn('空间', query)
            for token in ('private', '27.999', APP['candidate'], APP['name'], 'Papyrus', 'unsupported'):
                self.assertNotIn(token, query)
            self.assertTrue(u.space_warning(u.RESERVE + APP['size'] - 1, [APP]))
            self.assertFalse(u.space_warning(u.RESERVE + APP['size'], [APP]))
            self.assertFalse(u.space_warning(None, [APP]))

    def test_unchanged_results_keep_quiet_and_failure_cannot_erase_badge(self):
        first=u.summary({},1000,'27.0.1',[APP],'',False,True)
        first.update(notified=True,snoozed_until=2048)
        offline=u.summary(first,1340,None,None,'offline',False)
        self.assertEqual((offline['count'],offline['checked_at'],offline['status']),(2,1000,'offline'))
        self.assertTrue(offline['notified'])
        self.assertEqual(offline['snoozed_until'],2048)
        changed=u.summary(offline,1450,'27.0.2',[APP],'',False,True)
        self.assertFalse(changed['notified'])
        self.assertEqual(changed['snoozed_until'],0)
        cleared=u.summary(changed,1540,'',[],'',False,True)
        self.assertEqual(cleared['count'],0)
        self.assertEqual(cleared['status'],'current')

    def test_notification_only_once_per_batch_and_later(self):
        with TemporaryDirectory() as tmp, patch.object(u,'preferences',return_value={
                'auto_check':True,'metered_ok':False,'notify':True,'check_interval_hours':6}), \
             patch.object(u,'network',return_value='online') as net, \
             patch.object(u,'check_system',return_value='') as system, \
             patch.object(u,'available_apps',return_value=[APP]) as apps, \
             patch.object(u,'quiet',return_value=True) as quiet, \
             patch.object(u,'capture',return_value='') as notify:
            directory=Path(tmp)
            now=[100000]
            tick=lambda: u.check(directory,clock=lambda:now[0])
            tick()
            notify.assert_not_called()
            quiet.return_value=False
            tick()
            tick()
            self.assertEqual(notify.call_count,1)
            self.assertEqual(system.call_count,1)
            self.assertEqual(apps.call_count,1)
            self.assertEqual(net.call_count,1)
            u.defer(directory,lambda:now[0])
            now[0]+=100
            tick()
            self.assertEqual(notify.call_count,1)
            now[0]+=14400
            tick()
            self.assertEqual(notify.call_count,2)
            now[0]+=36000
            tick()
            self.assertEqual(notify.call_count,2)
            apps.return_value=[]
            u.check(directory,local_only=True)
            self.assertEqual(u.load(directory/'summary-v1.json')['count'],0)

    def test_new_local_index_advertises_before_system_network_reply(self):
        with TemporaryDirectory() as tmp, patch.object(u, 'preferences', return_value={
                'auto_check': True, 'metered_ok': False, 'notify': False, 'check_interval_hours': 6}), \
             patch.object(u, 'available_apps', return_value=[APP]) as packages, \
             patch.object(u, 'network', return_value='online'):
            d = Path(tmp)
            def inspect_cache(directory, background):
                self.assertEqual(u.read_summary(directory, 1234)['apps'], [APP])
                self.assertTrue(background)
                return None
            with patch.object(u, 'check_system', side_effect=inspect_cache):
                self.assertEqual(u.check(d, clock=lambda: 1234, index_changed=True), 0)
            packages.assert_called_once_with()
            self.assertEqual(u.read_summary(d, 1234)['status'], 'partial')

    def test_isolated_file_source_badge_does_not_require_network_or_poll_every_minute(self):
        with TemporaryDirectory() as tmp, patch.object(u, 'preferences', return_value={
                'auto_check': True, 'metered_ok': False, 'notify': False, 'check_interval_hours': 6}) as pref, \
             patch.object(u, 'available_apps', return_value=[APP]) as packages, \
             patch.object(u, 'network', return_value='offline'), patch.object(u, 'check_system') as system:
            d = Path(tmp)
            u.check(d, clock=lambda: 1000, index_changed=True)
            self.assertEqual(u.read_summary(d, 1000)['count'], 1)
            self.assertEqual(u.read_summary(d, 1000)['status'], 'offline')
            u.check(d, clock=lambda: 1080)
            pref.return_value['auto_check'] = False
            u.check(d, clock=lambda: 1100, index_changed=True)
            packages.assert_called_once_with()
            system.assert_not_called()

    def test_auto_check_off_metered_and_exclusive(self):
        with TemporaryDirectory() as tmp, patch.object(u,'preferences') as prefs, \
             patch.object(u,'network',return_value='metered') as network, \
             patch.object(u,'check_system') as system:
            prefs.return_value={'auto_check':False}
            u.check(Path(tmp))
            network.assert_not_called()
            prefs.return_value={'auto_check':True,'metered_ok':False}
            u.check(Path(tmp))
            system.assert_not_called()
            self.assertEqual(u.read_summary(Path(tmp), int(time.time()))['status'], 'metered')
            with u.exclusive(Path(tmp),'inbox.lock'):
                self.assertEqual(u.check(Path(tmp),manual=True),2)

    def test_no_unknown_packages_or_background_app_changes(self):
        name=APP['name']
        spec=name+'='+APP['candidate']
        self.assertEqual(i.plan([spec],[APP],lambda _:False),{name:APP['candidate']})
        for args in ([name],['other=1'],[name+'=0'],['ming-tea=1'],[spec,spec],['apt=1'],[]):
            with self.assertRaises(ValueError):
                i.plan(args,[APP],lambda _:False)
        with self.assertRaisesRegex(ValueError,'正在使用'):
            i.plan([spec],[APP],lambda _:True)
        self.assertEqual([],u.valid_apps([dict(APP,name='unknown'),{},dict(APP,candidate='bad input')]))
        self.assertEqual([APP],u.valid_apps([dict(APP,label='fake',source='untrusted')]))


@unittest.skipUnless(os.environ.get('DISPLAY') and os.environ.get('MING_DISPOSABLE_X11')=='1','isolated GTK')
class Display(unittest.TestCase):
    def test_inbox_summary_and_cancel(self):
        with patch.object(sys,'path',[str(LIB),*sys.path]):
            spec=importlib.util.spec_from_file_location('ming_update_ui',LIB/'ui.py')
            ui=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(ui)
        ui.Adw.init()
        app=ui.Adw.Application(application_id='os.ming.Tests.Updates',flags=ui.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register(None))
        with TemporaryDirectory() as tmp, patch.object(u, 'network') as network, \
                patch.object(u, 'disk_free', return_value=10*u.RESERVE) as space, \
                patch.object(u, 'REBOOT', Path(tmp)/'reboot-required'):
            d=Path(tmp)
            rows=[APP,dict(APP,name='ming-recorder',installed='27.0.0~alpha4',candidate='27.0.0~beta1')]
            now = int(time.time())
            data = u.summary({},now,'27.0.1',rows,'',False,True)
            u.write(d/'summary-v1.json',data)
            u.remember(d, 'check', 'ready', rows, '27.0.1')
            w=ui.Center(app,d)
            w.present()
            def pump():
                loop=ui.GLib.MainLoop()
                ui.GLib.timeout_add(350,loop.quit)
                loop.run()
            pump()
            self.assertLessEqual(w.get_width(),1024)
            self.assertLessEqual(w.get_height(),768)
            if 'MING_UI_EVIDENCE_DIR' in os.environ and shutil.which('import'):
                subprocess.run(['import','-window','root',os.path.join(os.environ['MING_UI_EVIDENCE_DIR'],'update-inbox.png')],check=True,timeout=12)
            # The application launcher is mocked during these actions. Keep
            # screenshot collection separate from the launcher's call count.
            capture_process = subprocess.Popen
            def respond(choice):
                pump()
                dialog = w.get_visible_dialog()
                self.assertIsInstance(dialog, ui.Adw.AlertDialog)
                self.assertTrue(dialog.has_response(choice))
                def visit(widget):
                    yield widget
                    child = widget.get_first_child()
                    while child:
                        yield from visit(child)
                        child = child.get_next_sibling()
                expected = dialog.get_response_label(choice)
                if (choice == 'cancel' and dialog.has_response('upgrade')
                        and 'MING_UI_EVIDENCE_DIR' in os.environ and shutil.which('import')):
                    with capture_process(['import', '-window', 'root', os.path.join(
                            os.environ['MING_UI_EVIDENCE_DIR'], 'update-consent.png')]) as process:
                        self.assertEqual(process.wait(timeout=12),0)
                target = next(widget for widget in visit(dialog) if isinstance(widget, ui.Gtk.Button)
                              and widget.get_mapped() and (widget.get_label() == expected or
                              any(isinstance(text, ui.Gtk.Label) and text.get_text() == expected
                                  for text in visit(widget))))
                target.emit('clicked')
                pump()
                self.assertIsNone(w.get_visible_dialog())

            with patch.object(w,'perform') as perform, patch.object(ui.subprocess, 'Popen') as opened:
                w.confirm([APP])
                respond('cancel')
                w.refresh_index()
                respond('cancel')
                w.show_history()
                respond('close')
                w.explain()
                respond('cancel')
                opened.assert_not_called()
                perform.assert_not_called()
                w.explain()
                respond('search')
                opened.assert_called_once_with(['/usr/local/bin/ming-search', '--query',
                                                u.explanation(data, 'ready')], start_new_session=True)
                space.return_value = 100
                w.confirm([APP])
                self.assertIn('空间不足', w.alert.get_text())
                perform.assert_not_called()
                u.write(d/'summary-v1.json', u.summary(data, now, None, None, 'offline', True))
                for _ in range(6):
                    pump()
                    if w.state == 'offline':
                        break
                self.assertEqual(w.state, 'offline')
                self.assertTrue(w.data['restart_required'])
                self.assertTrue(w.low)
                self.assertEqual(w.data['checked_at'], now)
                network.assert_not_called()
                space.return_value = 10*u.RESERVE
                perform.side_effect = lambda fn, progress: fn()
                with patch.object(ui.subprocess, 'run') as helper, patch.object(u, 'check', return_value=0) as check:
                    helper.return_value = subprocess.CompletedProcess([], 0, stdout='ok')
                    w.confirm([APP])
                    respond('upgrade')
                    self.assertEqual(helper.call_args.args[0], ['/usr/bin/pkexec', u.HELPER,
                                                               '--upgrade', APP['name']+'='+APP['candidate']])
                    check.assert_called_once_with(d, local_only=True)
                    self.assertEqual(u.history(d)[0]['kind'], 'upgrade')
                    self.assertEqual(u.history(d)[0]['status'], 'ok')
                    helper.return_value = subprocess.CompletedProcess([], 126, stdout='')
                    w.refresh_index()
                    respond('refresh')
                    self.assertEqual(helper.call_args.args[0], ['/usr/bin/pkexec', u.HELPER, '--refresh'])
                    self.assertEqual(u.history(d)[0]['status'], 'cancel')
                    self.assertEqual(check.call_count, 1)
            w.destroy()
