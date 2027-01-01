"""Native GTK-only and late header registrations; no real display needed."""
import importlib.util
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("csd27_extended",ROOT/"assets/ming-cursors27/window_controls.py")
csd=importlib.util.module_from_spec(spec);spec.loader.exec_module(csd)

class Signals:
    def __init__(self):
        self.listeners={}
    def connect(self,signal,fn):
        assert signal not in self.listeners,signal
        self.listeners[signal]=fn
        return signal
    def disconnect(self,signal):
        del self.listeners[signal]
    def emit(self,signal):
        self.listeners[signal](self,*([None] if signal.startswith("notify::") else []))

class Header:
    def __init__(self):self.classes=set()
    def add_css_class(self,key):self.classes.add(key)
    def remove_css_class(self,key):self.classes.discard(key)

class Controls(unittest.TestCase):
    def test_gtk_only_late_headers_no_adw_import_no_second_provider(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ",{"XDG_CONFIG_HOME":tmp,"GTK_THEME":""}):
            (Path(tmp)/"ming").mkdir()
            settings=Signals()
            props={"gtk-theme-name":"Adwaita","gtk-application-prefer-dark-theme":False}
            settings.get_property=lambda key:props[key]
            gtk=Mock(STYLE_PROVIDER_PRIORITY_APPLICATION=600)
            gtk.Settings.get_default.return_value=settings
            window=Signals();window.get_display=lambda:"display"
            window.is_active=lambda:True
            window.get_realized=lambda:False
            first,second=Header(),Header()
            with patch.dict(sys.modules,{"gi.repository":SimpleNamespace(Gtk=gtk)}),patch.object(csd,"SHELL",csd.CSS):
                csd.attach(window,first,gtk_only=True)
                window.emit("realize")
                self.assertEqual(first.classes,{"ming-jade-controls"})
                window.get_realized=lambda:True
                csd.attach(window,second,gtk_only=True)
                self.assertEqual(second.classes,{"ming-jade-controls"})
                gtk.StyleContext.add_provider_for_display.assert_called_once()
                props["gtk-application-prefer-dark-theme"]=True
                settings.emit("notify::gtk-application-prefer-dark-theme")
                self.assertIn("ming-jade-dark",second.classes)
                props["gtk-theme-name"]="HighContrast"
                settings.emit("notify::gtk-theme-name")
                self.assertEqual(first.classes,set())
                self.assertEqual(second.classes,set())
                csd.detach(window,second)
                settings.get_property=lambda k: "Adwaita" if k=="gtk-theme-name" else False
                settings.emit("notify::gtk-theme-name")
                self.assertEqual(second.classes,set())
                self.assertEqual(first.classes,{"ming-jade-controls"})
                window.emit("unrealize")
                gtk.StyleContext.remove_provider_for_display.assert_called_once()
                self.assertEqual(settings.listeners,{})
                self.assertEqual(set(window.listeners),{"realize"})
    def test_native_header_hooks_are_explicit(self):
        # The release had these self-drawn main headers, but no opt-in helper.
        for name in ("apps/ming-calculator/main.py","apps/ming-recorder/main.py",
                     "apps/ming-care/ui.py","apps/ming-backup/backup_ui.py",
                     "apps/ming-tools/ui.py","apps/ming-reader/main.py","apps/ming-share/ui.py"):
            self.assertIn("window_controls.py",(ROOT/name).read_text(),name)

if __name__=="__main__":unittest.main()
