"""Offline account-independent notification, version pinning and gesture tests."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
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
        with TemporaryDirectory() as tmp:
            d=Path(tmp)
            rows=[APP,dict(APP,name='ming-recorder',installed='27.0.0~alpha4',candidate='27.0.0~beta1')]
            u.write(d/'summary-v1.json',u.summary({},1770000000,'27.0.1',rows,'',False,True))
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
            with patch.object(w,'perform') as perform:
                w.confirm([APP])
                pump()
                dialog=next(v for v in ui.Gtk.Window.list_toplevels() if v.get_transient_for() is w)
                dialog.response('cancel')
                pump()
                perform.assert_not_called()
            w.destroy()
