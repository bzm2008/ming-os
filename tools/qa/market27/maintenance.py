"""Measure the actual GTK confirmation and recovery controls, with synthetic transaction replies."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time

CODE = Path("/code")
TARGETS = {
    "confirm": ("版本 12.1.2.30327.AK.preread.sw", "取消", "检查后卸载", "卸载WPS Office？"),
    "succeeded": ("已卸载", "已保留原有目录", "检查软件包"),
    "readback_failed": ("WPS 卸载收尾脚本未完成", "检查软件包"),
    "downloads": ("WPS 卸载收尾脚本未完成", "检查软件包"),
    "refresh_warning": ("已卸载", "暂时无法确认原有目录", "桌面入口尚未刷新", "检查软件包", "重试刷新"),
}


def check(ok):
    if not ok:
        raise ValueError("invalid isolated GTK maintenance proof")


def main():
    mode = os.environ["CASE"]
    sizes = {"1366x768-%d" % step: (1366, 768, step) for step in (100, 125, 150, 200)}
    sizes["1920x1080-200"] = (1920, 1080, 200)
    width, height, scale = sizes[mode]
    root = Path("/proof") / mode
    check(sys.flags.isolated and sys.dont_write_bytecode and __debug__ and os.geteuid() != 0
          and Path("/.dockerenv").is_file() and set(os.listdir("/sys/class/net")) == {"lo"}
          and Path.cwd() == CODE and os.environ["GSETTINGS_BACKEND"] == "keyfile"
          and not Path("/opt/kingsoft").exists() and not os.path.lexists(root))
    root.mkdir(mode=0o700)
    suite = runpy.run_path(str(CODE / "tests/test_local_deb_ui27.py"))
    case = suite["LocalDebGtkReview"]
    descendants = suite["descendants"]
    case.setUpClass()
    from gi.repository import Gio, Pango
    Gtk = case.Gtk
    text = Gio.Settings.new("org.gnome.desktop.interface").get_double("text-scaling-factor")
    check(abs(text * 100 - scale) < .01)
    subprocess.run(["xdotool", "mousemove", str(width-4), str(height-4)], check=True, timeout=5)
    proof = dict(schema=2, real_widgets=True, transaction="synthetic", installed=False, launched=False,
                 network="none", scale=scale, window_system="xvfb", screen=[width,height],
                 files={file:hashlib.sha256((CODE / file).read_bytes()).hexdigest() for file in (
                     "assets/ming-store.py","assets/ming-store-core.py","assets/ming-store-catalog/vendor-official.json")},
                 cases={}, passed=False)

    def rect(widget, window):
        ok, bounds = widget.compute_bounds(window)
        check(ok)
        return [round(v) for v in (bounds.get_x(),bounds.get_y(),bounds.get_width(),bounds.get_height())]

    def observe(test,name,window,action):
        check(name in TARGETS and name not in proof["cases"] and window.get_mapped())
        def settle():
            until=time.monotonic()+.42
            test.wait(lambda: time.monotonic()>=until)
        settle()
        buttons=[w for w in descendants(window) if isinstance(w,Gtk.Button) and w.get_mapped() and w.get_label()==action]
        check(len(buttons)==1 and buttons[0].is_sensitive())
        button=buttons[0]
        # Leave the default focus on Cancel while saving the confirmation.
        if name != "confirm":
            check(button.grab_focus())
        settle()
        fields={}
        active = window.is_active()
        belongs = (subprocess.check_output(["xdotool","getactivewindow","getwindowpid"], timeout=3,
                                            stderr=subprocess.DEVNULL).decode().strip() == str(os.getpid()))
        bounds=rect(button,window)
        w,h=window.get_width(),window.get_height()
        for token in TARGETS[name]:
            matches=[x for x in descendants(window) if isinstance(x,Gtk.Label) and x.get_mapped()
                     and token in x.get_text()]
            check(matches)
            label=min(matches,key=lambda x:len(x.get_text()))
            layout=label.get_layout()
            _,logical=layout.get_pixel_extents()
            data=json.loads(layout.serialize(Pango.LayoutSerializeFlags.OUTPUT).get_data())
            fonts=sorted({run["font"]["description"] for line in data["output"]["lines"]
                          for run in line.get("runs",[]) if "font" in run})
            metrics=[]
            for font in fonts:
                description=Pango.FontDescription.from_string(font)
                multiplier=1 if description.get_size_is_absolute() else 96/72
                metrics.append(round(description.get_size()*multiplier/Pango.SCALE,3))
            minimum, natural, _, _ = label.measure(Gtk.Orientation.HORIZONTAL, -1)
            fields[token]=dict(minimum_width=minimum,natural_width=natural,
                               word_char=bool(label.get_wrap() and label.get_wrap_mode()==Pango.WrapMode.WORD_CHAR),
                               box=rect(label,window), text_box=[logical.width,logical.height],
                               font_px=metrics,
                               lines=layout.get_line_count(), fonts=fonts, ellipsized=layout.is_ellipsized(),
                               fits=logical.height<=label.get_height()+2 and logical.width<=label.get_width()+2)
        path=root/(name+".png")
        subprocess.run(["scrot",str(path)],timeout=6,check=True)
        from PIL import Image
        with Image.open(path) as image:
            check(image.format=="PNG" and image.size==(width,height))
        x,y,bw,bh=bounds
        # Include the default Cancel target, even when a destructive action
        # is shown above it. Both must fit the screen in the mapped window.
        cancel_ok = True
        if name == "confirm":
            check(window.get_body().startswith(TARGETS[name][0]) and fields[TARGETS[name][0]]["word_char"])
            check(window.get_heading() == TARGETS[name][-1] and fields[window.get_heading()]["word_char"])
            # Do not guess which type of label caused a constraint warning.
            # Report measurements and roles for the fixed synthetic review only.
            proof["long_text_metrics"] = []
            for role, root_widget in (("window",test.body),("confirm",window)):
                for label in descendants(root_widget):
                    if isinstance(label, Gtk.Label) and label.get_mapped():
                        minimum = label.measure(Gtk.Orientation.HORIZONTAL,-1)[0]
                        if minimum>=90 or "30327" in label.get_text():
                            proof["long_text_metrics"].append(dict(
                                role=role, minimum=minimum, actual=label.get_width(),
                                is_version="30327" in label.get_text(),wrapped=label.get_wrap(),
                                is_title=label.has_css_class("title"), is_subtitle=label.has_css_class("subtitle"),
                                allows_word_char=label.get_wrap_mode()==Pango.WrapMode.WORD_CHAR,
                                ellipsized=label.get_layout().is_ellipsized()))
            cancel, = [c for c in descendants(window) if isinstance(c,Gtk.Button)
                       and c.get_mapped() and c.get_label()=="取消" and c.is_sensitive()]
            cx,cy,cw,ch=rect(cancel,window)
            cancel_ok=(cx>=0 and cy>=0 and cx+cw<=w+1 and cy+ch<=h+1
                       and window.get_default_response()==window.get_close_response()=="cancel")
        proof["cases"][name]=dict(action=action,button=bounds,window=[w,h],fields=fields,cancel_visible=cancel_ok,
            target_in_window=0<=x and 0<=y and x+bw<=w+1 and y+bh<=h+1 and w<=width and h<=height,
            window_active=active, active_owner=belongs, current_focus=window.get_focus() is button,
            has_focus=button.has_focus(),sha256=hashlib.sha256(path.read_bytes()).hexdigest())

    try:
        for state in ("succeeded","readback_failed","refresh_warning"):
            sample=case()
            sample.setUp()
            try:
                sample.finish_removal_fixture(state, unavailable=state=="refresh_warning", observe=observe)
            finally:
                sample.doCleanups()
        check(set(proof["cases"])==set(TARGETS))
        proof["passed"]=all(row["target_in_window"] and row["cancel_visible"] and row["window_active"] and row["active_owner"]
            and (name=="confirm" or (row["has_focus"] and row["current_focus"]))
            and all(not x["ellipsized"] and x["fits"] and x["font_px"]
                    and min(x["font_px"]) >= 13*scale/100-.1 for x in row["fields"].values())
            for name,row in proof["cases"].items())
    finally:
        case.doClassCleanups()
        with (root/"proof.json").open("x") as out:
            json.dump(proof,out,indent=2,ensure_ascii=False)
    check(proof["passed"])


if __name__=="__main__":
    main()
