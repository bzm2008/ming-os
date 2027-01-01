"""Desk grid shortcut lifecycle, no application launches."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from ming_shell import install_layout27 as grid, install_shortcuts as shortcuts

class ShortcutTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home=Path(self.tmp.name)
        self.inbox=shortcuts.Inbox(home=self.home, config=self.home/'.config')
        self.layout=grid.Layout(('existing',),self.home/'layout.json')
        self.layout.before_manual=self.inbox.invalidate_manual
        self.catalog={'app': SimpleNamespace(app_id='app',desktop_file='/usr/share/applications/app.desktop'),
                      'new': SimpleNamespace(app_id='new',desktop_file='/usr/share/applications/new.desktop')}
        self.valid=lambda app, event: app.desktop_file.endswith('/'+event['desktop_id'])
    def consume(self):
        return self.inbox.consume(self.layout,self.catalog,validate=self.valid)
    def send(self,action='install',desktop_id='app.desktop',identity='deb:example'):
        self.inbox.enqueue(action,identity,desktop_id)
        self.consume()
    def test_install_default_duplicate_uninstall_only_owned(self):
        self.send();self.assertIsNotNone(self.layout.containing('app'))
        first=self.layout.tiles
        self.send();self.assertEqual(self.layout.tiles,first)
        self.send('remove','');self.assertIsNone(self.layout.containing('app'))
        self.assertIsNotNone(self.layout.containing('existing'))
    def test_manual_owned_entry_and_optout(self):
        self.layout.place('app')
        self.send();self.send('remove','')
        self.assertIsNotNone(self.layout.containing('app'))
        self.layout.unpin(('app',));self.inbox.set_enabled(False)
        self.send();self.assertIsNone(self.layout.containing('app'))
        self.inbox.set_enabled(True);self.assertIsNone(self.layout.containing('app'))
    def test_manual_removed_or_moved_not_overwritten_by_update(self):
        self.send();self.layout.unpin(('app',))
        self.send('update','new.desktop')
        self.assertIsNone(self.layout.containing('new'))
        self.send();self.layout.place('app',9)
        self.send('remove','');self.assertEqual(self.layout.containing('app').slot,9)
    def test_managed_rename_and_existing_destination(self):
        self.send();slot=self.layout.containing('app').slot
        self.send('update','new.desktop')
        self.assertIsNone(self.layout.containing('app'))
        self.assertEqual(self.layout.containing('new').slot,slot)
        self.send('remove','');self.assertIsNone(self.layout.containing('new'))
    def test_external_layout_edit_is_never_overwritten(self):
        self.send()
        path=self.layout.path
        changed=grid.Layout(path=path)
        changed.place("app",12)
        original=path.read_bytes()
        self.send("remove","")
        self.assertEqual(path.read_bytes(),original)
        self.layout=grid.Layout(path=path)
        self.layout.before_manual=self.inbox.invalidate_manual
        self.send("remove","")
        self.assertEqual(self.layout.containing("app").slot,12)
    def test_personal_event_cannot_choose_other_launcher(self):
        with self.assertRaises(ValueError):
            self.inbox.enqueue("install","wine:fixed","other.desktop")
        with self.assertRaises(ValueError):
            self.inbox.enqueue("install","flatpak:org.fixed.App","org.other.App.desktop")

    def test_missing_invalid_and_queue_symlink(self):
        self.send(desktop_id='missing.desktop')
        self.assertEqual(len(self.layout.tiles),1)
        with self.assertRaises(ValueError):
            self.inbox.enqueue('install','deb:example','../../evil.desktop')
        target=self.home/'untouched';target.write_text('original')
        self.inbox.ensure()
        (self.inbox.directory/'event-00000000000000000000-00000000000000000000000000000000.json').symlink_to(target)
        self.consume();self.assertEqual(target.read_text(),'original')
    def test_receipt_gate_checks_identity_version_action_and_newness(self):
        success={"ok":True,"state":"succeeded","action":"install","installed_state":
                 {"installed":True,"version":"1","architecture":"all"}}
        state=lambda _: (True,"1","all")
        find=lambda pkg,pref: "app.desktop"
        absent=(False,None,None)
        gate=lambda result,before=absent,read=state: shortcuts.complete_deb("example","install",before,
            result,state=read,desktop=find,inbox=self.inbox)
        self.assertFalse(gate(dict(success,ok=False)))
        self.assertFalse(gate(dict(success,action="update")))
        self.assertFalse(gate(success,None))
        self.assertFalse(gate(success,(True,"1","all")))
        self.assertFalse(gate(success,read=lambda _: (True,"2","all")))
        self.assertTrue(gate(success));self.consume();self.assertTrue(self.layout.containing("app"))

    def test_preinstalled_default_selection(self):
        ids=['os.ming.app.files','os.ming.app.browser','os.ming.app.store','os.ming.app.tea',
             'papyrus-workbench','os.ming.app.care','os.ming.app.music','os.ming.app.monitor',
             'papyrus-sca-account','os.ming.app.appimage-installer','unrelated']
        visible={k:SimpleNamespace(app_id=k) for k in ids}
        selected=shortcuts.default_ids(visible)
        self.assertEqual(selected[:6],tuple(ids[:6]))
        self.assertIn('os.ming.app.music',selected)
        self.assertNotIn('papyrus-sca-account',selected)
        self.assertNotIn('os.ming.app.appimage-installer',selected)
        self.assertNotIn('unrelated',selected)

if __name__=='__main__':unittest.main()
