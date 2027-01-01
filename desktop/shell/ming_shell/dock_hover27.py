"""Pointer magnification for the middle row of the GTK4 taskbar.

Only the image has a transform. GTK owns the transition and stops its frame
clock when idle. No window resize, pointer polling or new icon textures.
"""
import os

from . import jade27


def profile(settings, *, env=None, memory_mib=None):
    env = os.environ if env is None else env
    config = settings.get("dock")
    config = config if isinstance(config, dict) else {}
    appearance = jade27.appearance(settings)
    care = settings.get("care")
    care_on = isinstance(care, dict) and care.get("enabled") is True
    if (config.get("zoom", True) is not True
            or care_on or settings.get("care.enabled") is True
            or appearance["animations"] is False or appearance["lightweight"] is True
            or any(env.get(k) == "1" for k in
                   ("MING_LOW_RESOURCE", "MING_LIGHTWEIGHT", "MING_REDUCED_MOTION"))):
        return "off"
    total = jade27._memory_mib() if memory_mib is None else memory_mib
    # Keep a single small transform even on the 2 GiB software desktop.
    # An explicit low-resource / reduced-motion request always wins above.
    if (total <= 2304 or appearance["software_ui"] is True
            or env.get("MING_UI_RENDER_MODE") in ("user", "boot", "no-render-node")):
        return "single"
    return "wave"


def growth(plan, mode):
    """Even growth keeps the final icon edges on whole logical pixels."""
    if plan.mode == "classic" or mode == "off":
        return 0, 0
    # Preserve both the slot width and the vertical clearance for the running
    # indicator. Large custom (up to 96 px) icons magnify less to stay inside.
    extra = min(plan.gap, plan.middle[3] - plan.icon - 8)
    main = min(extra // 2, round(plan.icon * (.10 if mode == "single" else .15))) * 2
    return main, min(4, main // 2) if mode == "wave" else 0


def stylesheet(plan, mode):
    main, near = growth(plan, mode)
    if not main:
        return ""
    duration = 120 if mode == "single" else 150
    selector = ".ming27 .glass .ming-dock-item"
    rules = [f"{selector} image.dock-art {{ transition: opacity 85ms ease-out, "
             f"transform {duration}ms cubic-bezier(.22,.65,.32,1); }}"]
    for role, extra in (("hover-main", main), ("hover-near", near)):
        if extra:
            zoom = (plan.icon + extra) / plan.icon
            lift = min(3, extra // 3)
            rules.append(f"{selector}.{role} image.dock-art {{ "
                         f"transform: translate(0px, -{lift}px) scale({zoom:.7f}); }}")
    return "\n" + "\n".join(rules)


def pointer_motion(controller, gdk):
    """Reject touch, pen and touch-emulated pointer events, including drags."""
    device = controller.get_current_event_device()
    if not device or device.get_source() not in (gdk.InputSource.MOUSE, gdk.InputSource.TOUCHPAD):
        return False
    if controller.get_current_event_state() & gdk.ModifierType.BUTTON1_MASK:
        return False
    try:
        event = controller.get_current_event()
    except TypeError:
        # GI releases unable to wrap GdkMotionEvent still expose the physical
        # input source and button mask on the controller.
        return True
    return bool(event and not event.get_pointer_emulated())


class Hover:
    def __init__(self, mode):
        self.mode = mode
        self.current = None
        self.neighbors = []
        self._listener = None

    def attach(self, row):
        from gi.repository import Gdk, Gtk

        def motion(controller, x, y):
            if self.mode == "off":
                return
            if not self.enabled or not pointer_motion(controller, Gdk):
                self.clear()
                return
            target = row.pick(x, y, Gtk.PickFlags.DEFAULT)
            while target and target != row and target.get_parent() != row:
                target = target.get_parent()
            self.select(target if target and target.has_css_class("ming-dock-item") else None)

        def animations(settings, *_):
            self.enabled = settings.get_property("gtk-enable-animations")
            if not self.enabled:
                self.clear()

        def mapped(widget):
            settings = widget.get_settings()
            animations(settings)
            self._listener = settings.connect("notify::gtk-enable-animations", animations)

        def unmapped(widget):
            self.clear()
            if self._listener is not None:
                widget.get_settings().disconnect(self._listener)
                self._listener = None

        self.enabled = False
        row.connect("map", mapped)
        row.connect("unmap", unmapped)
        controller = Gtk.EventControllerMotion()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("motion", motion)
        controller.connect("leave", self.clear)
        row.add_controller(controller)

    def configure(self, plan, mode):
        effective = "off" if plan.mode == "classic" else mode
        if self.mode != effective:
            self.clear()
            self.mode = effective

    def clear(self, *_):
        self.select(None)

    def select(self, target):
        if self.mode == "off" or target == self.current:
            return
        if self.current:
            self.current.remove_css_class("hover-main")
        for neighbor in self.neighbors:
            neighbor.remove_css_class("hover-near")
        self.current = target
        self.neighbors.clear()
        if target:
            target.add_css_class("hover-main")
            if self.mode == "wave":
                for neighbor in (target.get_prev_sibling(), target.get_next_sibling()):
                    if neighbor and neighbor.has_css_class("ming-dock-item"):
                        neighbor.add_css_class("hover-near")
                        self.neighbors.append(neighbor)
