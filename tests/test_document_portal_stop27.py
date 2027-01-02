"""Pure tests. No access to the local session bus or document portal."""
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
DROP_IN = '/etc/systemd/user/xdg-document-portal.service.d/50-ming-stop.conf'


def test_only_the_document_service_has_this_override():
    stage = ROOT/'tools/iso27'
    lines = (stage/'document-portal-stop.conf').read_text().splitlines()
    assert [s for s in lines if s and not s.startswith('#')] == ['[Service]', 'TimeoutStopSec=5s']
    install = (stage/'configure').read_text()
    assert DROP_IN in install and 'DefaultTimeoutStopSec=' not in install
    assert 'mpris-proxy.service.d/50-ming-stop.conf' in install
    assert DROP_IN in (stage/'package-check').read_text()


@pytest.mark.parametrize('change', [
    {}, {'TimeoutStopUSec': 90000000}, {'DropInPaths': []}, {'ActiveState': 'failed'},
    {'GetMountPoint': []},
])
def test_runtime_requires_the_real_portal_and_the_correct_loaded_policy(change):
    check = runpy.run_path(str(ROOT/'tools/vm27/visual_display_guest.py'))['portal_status']
    fields = dict(TimeoutStopUSec=5000000, DropInPaths=[DROP_IN], ActiveState='active',
                  GetUnit='/unit', GetMountPoint=[1, 2, 3])
    fields.update(change)

    def call(name, path, interface, method, args, reply_type, flags, timeout, cancellable):
        assert flags == 0 and 0 < timeout <= 6000 and cancellable is None
        if method == 'GetMountPoint':
            assert name == interface == 'org.freedesktop.portal.Documents'
            assert path == '/org/freedesktop/portal/documents' and args is None
        elif method == 'GetUnit':
            assert name == 'org.freedesktop.systemd1' and args == ('xdg-document-portal.service',)
        else:
            assert interface == 'org.freedesktop.DBus.Properties' and method == 'Get' and path == '/unit'
        key = args[1] if method == 'Get' else method
        return SimpleNamespace(unpack=lambda: (fields[key],))

    gio = SimpleNamespace(BusType=SimpleNamespace(SESSION=2), DBusCallFlags=SimpleNamespace(NONE=0),
                          bus_get_sync=lambda *_: SimpleNamespace(call_sync=call))
    glib = SimpleNamespace(Variant=lambda signature, args: args)
    if change:
        with pytest.raises(RuntimeError):
            check(gio, glib)
    else:
        assert check(gio, glib) == dict(responded=True, active=True, override=True, stop_usec=5000000)
