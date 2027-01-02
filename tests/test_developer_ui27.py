"""No real system bus, settings files, sessions or privileged actions."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


module = importlib.util.spec_from_file_location(
    "developer_ui", Path(__file__).resolve().parents[1]/"assets/ming_developer27.py")
ui = importlib.util.module_from_spec(module)
module.loader.exec_module(ui)


class Owner:
    def __init__(self):
        self.toasts = []
        self.writes = []

    def backend_get_async(self, key, default, callback):
        assert key == "appearance.developer_visible" and default is False
        self.loaded = callback

    def backend_set_async(self, key, value, on_complete):
        self.writes.append((key, value))
        self.saved = on_complete

    def toast(self, text, severity=None):
        self.toasts.append((text, severity))


class Link:
    def __init__(self):
        self.actions, self.closed = [], 0

    def open(self, done, lost):
        self.opened, self.lost = done, lost

    def run(self, action, done):
        self.actions.append(action)
        self.result = done

    def close(self):
        self.closed += 1


@pytest.fixture()
def panel():
    state = SimpleNamespace(owner=Owner(), links=[], now=0)

    def factory():
        state.links.append(Link())
        return state.links[-1]

    state.session = ui._Session(state.owner, lambda: None, factory, lambda: state.now)
    state.session.load()
    return state


@pytest.mark.parametrize("stored", [True, False, None, 1, "true", {"token": "unused"}])
def test_reading_preference_never_opens_the_bus(panel, stored):
    panel.owner.loaded(stored)
    model = panel.session
    assert model.visible is (stored is True)
    assert not model.remaining() and not model.link
    model.run(None, "restart-print", True)
    model.save(True)
    assert not panel.links and not panel.owner.writes


def test_only_explicit_choice_persists_and_backend_failure_does_not_unlock(panel):
    model, owner = panel.session, panel.owner
    owner.loaded(False)
    model.open()
    model.open()
    assert len(panel.links) == 1
    model.link.opened(900)
    assert not owner.writes
    model.save(True)
    model.save(True)
    assert owner.writes == [("appearance.developer_visible", True)]
    owner.saved(False, {"error": "private diagnostic"})
    assert not model.visible and not owner.toasts
    model.save(True)
    model.stop()
    owner.saved(True, {"value": True})
    assert model.visible and not model.remaining() and not model.link
    model.save(False)
    owner.saved(True, {"value": False})
    assert not model.visible and not model.link


@pytest.mark.parametrize("invalid", [True, 0, -1, None, 901, "900", 900.0])
def test_bad_or_rejected_open_never_unlocks(panel, invalid):
    model = panel.session
    model.open()
    link = model.link
    link.opened(invalid)
    assert not model.remaining() and model.link is None
    assert link.closed == 1 and model.notice == ui.DENIED


@pytest.mark.parametrize("action,status", [
    ("restart-print", "restarted"), ("restart-bluetooth", "restarted"),
    ("verify-firewall", "verified"), ("verify-firewall", "limited"),
])
def test_single_flight_confirmations_and_no_reuse_of_authentication(panel, action, status):
    model = panel.session
    model.open()
    link = model.link
    model.run(link, action, True)
    assert not link.actions
    link.opened(25)
    model.run(link, "unrecognised", True)
    if action != "verify-firewall":
        model.run(link, action)
    assert not link.actions
    model.run(link, action, True)
    model.run(link, action, True)
    assert link.actions == [action]
    panel.now += 4
    link.result(status)
    assert model.remaining() == 21 and len(panel.owner.toasts) == 1
    model.run(link, action, True)
    assert link.actions == [action, action]
    link.result("unexpected private error /home/fixture")
    assert not model.link and model.notice == ui.UNKNOWN
    assert "fixture" not in str(panel.owner.toasts)


def test_close_or_lock_discards_delayed_replies_and_old_confirmation(panel):
    model = panel.session
    model.open()
    first = model.link
    model.stop()
    model.open()
    second = model.link
    first.opened(900)
    assert model.pending == "open" and not model.remaining()
    second.opened(800)
    model.run(first, "restart-print", True)
    assert not second.actions
    model.run(second, "verify-firewall")
    first.lost()
    assert model.link is second
    second.lost()
    second.result("verified")
    assert not panel.owner.toasts and not model.remaining()
    assert first.closed == second.closed == 1
    assert model.notice == ui.UNAVAILABLE


@pytest.mark.parametrize("phase", ["open", "run", "idle"])
def test_deadline_closes_even_if_no_timer_tick_during_sleep(panel, phase):
    model = panel.session
    model.open()
    link = model.link
    if phase == "open":
        panel.now = 91
        link.opened(900)
    else:
        link.opened(90)
        if phase == "run":
            model.run(link, "restart-print", True)
            panel.now = 86
            link.result("restarted")
        else:
            panel.now = 90
            model.run(link, "verify-firewall")
            assert not link.actions
    assert link.closed == 1 and model.link is None and not panel.owner.toasts


def test_shutdown_is_idempotent_while_authorization_is_pending(panel):
    model = panel.session
    model.open()
    link = model.link
    model.shutdown()
    model.shutdown()
    link.opened(800)
    model.open()
    panel.owner.loaded(True)
    assert link.closed == 1 and len(panel.links) == 1 and not model.remaining() and not model.visible


class Endpoint:
    def __init__(self):
        self.handlers = {}
        self.calls = []
        self.owner = ":1.42"
        self.closed = False

    def connect(self, name, handler):
        self.handlers[name] = handler
        return name

    def disconnect(self, name):
        self.handlers.pop(name)

    def set_exit_on_close(self, value):
        assert value is False

    def get_name_owner(self):
        return self.owner

    def call(self, method, params, flags, timeout, cancel, done):
        self.calls.append((method, params, flags, timeout, cancel, done))

    def call_finish(self, result):
        if isinstance(result, Exception):
            raise result
        return result

    def is_closed(self):
        return self.closed

    def close(self, *_):
        self.closed = True


class Cancel:
    cancelled = False

    def cancel(self):
        self.cancelled = True

    def is_cancelled(self):
        return self.cancelled


def variant(signature, values):
    return SimpleNamespace(get_type_string=lambda: signature, unpack=lambda: values)


@pytest.fixture()
def bus(monkeypatch):
    endpoint = Endpoint()

    def connect(address, flags, observer, cancel, ready):
        assert address == "unix:path=/run/dbus/system_bus_socket" and flags == 3
        ready(None, endpoint)

    def proxy(bus, flags, info, service, path, interface, cancel, ready):
        assert bus is endpoint and service == interface == "org.mingos.Developer1"
        assert path == "/org/mingos/Developer1"
        ready(None, endpoint)

    gio = SimpleNamespace(
        Cancellable=Cancel,
        DBusConnectionFlags=SimpleNamespace(AUTHENTICATION_CLIENT=1, MESSAGE_BUS_CONNECTION=2),
        DBusProxyFlags=SimpleNamespace(DO_NOT_LOAD_PROPERTIES=1),
        DBusCallFlags=SimpleNamespace(ALLOW_INTERACTIVE_AUTHORIZATION=1, NO_AUTO_START=2),
        DBusConnection=SimpleNamespace(new_for_address=connect, new_for_address_finish=lambda result: result),
        DBusProxy=SimpleNamespace(new=proxy, new_finish=lambda result: result))
    glib = SimpleNamespace(Variant=variant, Error=RuntimeError)
    monkeypatch.setitem(sys.modules, "gi", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "gi.repository", SimpleNamespace(Gio=gio, GLib=glib))
    return endpoint


def test_gio_transport_contract_and_directed_signal(bus):
    model = ui._Session(Owner(), lambda: None)
    assert not bus.calls
    model.open()
    assert bus.calls[-1][:4] == ("Open", None, 1, 80000)
    bus.calls[-1][-1](bus, variant("(u)", (600,)))
    model.run(model.link, "verify-firewall")
    call = bus.calls[-1]
    assert call[0] == "Run" and call[1].unpack() == ("verify-firewall",) and call[2] == 1
    signal = bus.handlers["g-signal"]
    signal(bus, ":1.other", "Closed", variant("(s)", ("private error",)))
    assert model.link
    signal(bus, ":1.42", "Closed", variant("(s)", ("private error",)))
    assert not model.link and model.notice == ui.UNAVAILABLE
    assert bus.calls[-1][:5] == ("Close", None, 2, 2500, None)
    assert call[4].is_cancelled()
    call[-1](bus, variant("(s)", ("verified",)))
    assert not model.owner.toasts and not bus.handlers
    bus.calls[-1][-1](bus, None)
    assert bus.closed


def test_service_replacement_never_receives_an_old_intent(bus):
    model = ui._Session(Owner(), lambda: None)
    model.open()
    reply = bus.calls[-1][-1]
    bus.owner = ":1.99"
    bus.handlers["notify::g-name-owner"](bus, None)
    reply(bus, variant("(u)", (600,)))
    assert len(bus.calls) == 1 and bus.closed and not model.remaining()


def test_dbus_errors_never_appear_in_feedback(bus):
    model = ui._Session(Owner(), lambda: None)
    model.open()
    bus.calls[-1][-1](bus, RuntimeError("private name and address"))
    assert not model.owner.toasts and model.notice == ui.DENIED
    assert not model.link and bus.calls[-1][0] == "Close"
