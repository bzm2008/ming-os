"""Local GIO activation test doubles. No application or network access."""
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


def load(file):
    spec = importlib.util.spec_from_file_location("test_web_context", file)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


helper = load(ROOT / "desktop/shell/ming_shell/web_launch27.py")
store = load(ROOT / "assets/ming-store.py")


class WebLaunch(unittest.TestCase):
    def test_pinned_gtk_desktop_and_store_have_the_same_per_launch_scope(self):
        pins = json.loads((ROOT/"tools/qa/desktop-store27/pins.json").read_bytes())
        self.assertEqual(helper.ENTRIES, {"/usr/share/applications/" + item["desktop"]:
                         Path(item["executable"]).name for item in pins.values()})
        self.assertEqual(Path(store._web_launch().__file__), Path(helper.__file__))
        with patch.dict(os.environ, {helper.DISABLE:"1",helper.FORCE:"0"}):
            for path, exe in helper.ENTRIES.items():
                for fn in (helper.open_desktop, store.launch_from_store):
                    entry, ctx = Mock(), Mock()
                    entry.get_filename.return_value=path
                    entry.get_executable.return_value=exe
                    entry.get_boolean.return_value=False
                    ctx.get_environment.return_value=[helper.FORCE+"=1", "UNRELATED=1"]
                    gio = SimpleNamespace(AppLaunchContext=SimpleNamespace(new=lambda:ctx))
                    files = [object()]
                    self.assertTrue(fn(entry,gio,files))
                    ctx.setenv.assert_called_once_with(helper.FORCE,"1")
                    ctx.unsetenv.assert_called_once_with(helper.DISABLE)
                    entry.launch.assert_called_once_with(files,ctx)
                    self.assertEqual((os.environ[helper.FORCE],os.environ[helper.DISABLE]),("0","1"))

    def test_unrelated_launch_does_not_get_a_global_override(self):
        for name in (None,"/usr/share/applications/other.desktop",
                     "/home/test/InkNote.desktop","/usr/share/applications/inknote.desktop"):
            info=Mock()
            info.get_filename.return_value=name
            info.launch.return_value=False
            self.assertFalse(helper.open_desktop(info,None,[]))
            info.launch.assert_called_once_with([],None)

    def test_changed_entry_or_invalid_context_does_not_fall_back(self):
        for executable, dbus, values in (
                ("inknote",True,[]),("/tmp/inknote",False,[]),("inknote",False,[]),
                ("inknote",False,[helper.FORCE+"=1",helper.DISABLE+"=1"])):
            entry,ctx=Mock(),Mock()
            entry.get_filename.return_value="/usr/share/applications/InkNote.desktop"
            entry.get_executable.return_value=executable
            entry.get_boolean.return_value=dbus
            ctx.get_environment.return_value=values
            with self.assertRaises(ValueError):
                helper.open_desktop(entry,SimpleNamespace(AppLaunchContext=SimpleNamespace(new=lambda:ctx)),[])
            entry.launch.assert_not_called()


if __name__=="__main__":
    unittest.main()
