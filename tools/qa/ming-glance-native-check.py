import gi, importlib.util, os, re, subprocess, time
from pathlib import Path

PROOF_DIR = Path(os.environ["MING_GLANCE_PROOF_DIR"])
gi.require_version("Gtk","3.0")
from gi.repository import Gtk, GLib, Gio
s=importlib.util.spec_from_file_location("phone", Path("assets/ming-phone-desktop.py").absolute())
m=importlib.util.module_from_spec(s)
s.loader.exec_module(m)
window=m.PhoneDesktop()
g=window.glance
w=m.Gdk.Screen.get_default().get_width()
calls=[]
def shot(name):
    subprocess.run(["import","-window","root",str(PROOF_DIR / (name + ".png"))],check=True)
def offline_fixture(point,city):
    calls.append((point,city))
    return {"version":1,"city":"北京","conditions":"晴","temperature_c":8,
            "source":"测试观测数据","observed_at":time.time()}
g.weather.fetch_observation=offline_fixture
def walk(w):
    yield w
    for c in getattr(w,"get_children",lambda:[])():
        yield from walk(c)
def answer_city():
    btns={x.get_accessible().get_name(): x for x in walk(g.dialog)
          if isinstance(x,Gtk.ComboBoxText)}
    btns["天气定位方式"].set_active_id("city")
    btns["固定城市"].set_active_id("北京")
    shot("fixed-city-settings")
    g.dialog.response(Gtk.ResponseType.OK)
    return False
def cancel_system_permission():
    modal=next(win for win in Gtk.Window.list_toplevels()
               if isinstance(win,Gtk.MessageDialog) and win.get_visible())
    shot("permission-cancel")
    modal.response(Gtk.ResponseType.CANCEL)
    return False
def check_defaults():
    assert g.weather_mode=="off" and not calls and not g.preferences.exists()
    assert g.get_mapped() and g.get_allocation().x>=w//2
    assert re.fullmatch(r"\d{2}:\d{2}", g.clock.get_text())
    assert "联网天气" in g.forecast.get_text()
    shot("default-desktop")
    schema=Gio.Settings.new("org.gnome.system.location")
    schema.set_boolean("enabled",False)
    GLib.timeout_add(100,guard(cancel_system_permission))
    assert g.request_system_location_opt_in(schema,window) is False
    assert not schema.get_boolean("enabled")
    GLib.timeout_add(120,guard(answer_city))
    g.weather_button.clicked()
    assert not schema.get_boolean("enabled")
    return False
def check_result():
    assert calls==[((40.0,116.5),"北京")] and g.weather_mode=="city"
    assert "8°C" in g.forecast.get_text() and "北京" in g.forecast.get_text()
    assert g.config.is_file() and g.config.stat().st_mode & 0o777==0o600
    shot("mock-fresh-observation")
    g.snapshot["observed_at"]-=4*3600
    g.finish_weather(g.generation,None,"天气暂时无法联网更新")
    assert "已过时" in g.forecast.get_text()
    shot("mock-offline-stale")
    print("GLANCE_NATIVE_DEFAULT_OFF_UI; PERMISSION_REAL_GTK_CANCEL_NO_WRITE; CITY_FIXTURE_CACHE_0600_STALE", flush=True)
    Gtk.main_quit()
    return False
def guard(f):
    def wrap():
        try:
            return f()
        except BaseException:
            import traceback, os
            traceback.print_exc()
            os._exit(1)
    return wrap
GLib.timeout_add(350,guard(check_defaults))
GLib.timeout_add(2400,guard(check_result))
Gtk.main()
