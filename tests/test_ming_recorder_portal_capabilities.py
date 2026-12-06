"""Debian portal compatibility must not silently override authorization."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

try:
    from gi.repository import Gio, GLib
except ImportError:
    GLib = None
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'apps/ming-recorder'))
    from lib.portal import PortalUnavailable, ScreenCast


@unittest.skipIf(GLib is None, 'requires PyGObject')
class PortalCapabilityTests(unittest.TestCase):
    def test_only_confirmed_absence_is_treated_as_unavailable(self):
        properties = '<interface name="org.freedesktop.DBus.Properties"/>'
        casts = '<interface name="org.freedesktop.portal.ScreenCast"/>'
        scenarios = [
            ('InvalidArgs', f'<node>{properties}</node>', True, True),
            ('InvalidArgs', f'<node>{properties}{casts}</node>', False, True),
            ('InvalidArgs', '<node/>', False, True),
            ('InvalidArgs', 'not xml', False, True),
            ('InvalidArgs', None, False, True),
            ('AccessDenied', None, False, False),
        ]
        for remote, description, missing, did_introspect in scenarios:
            with self.subTest(remote=remote, description=description):
                portal = object.__new__(ScreenCast)
                portal.connection = Mock()
                get_all_error = Gio.DBusError.new_for_dbus_error(
                    f'org.freedesktop.DBus.Error.{remote}', '无此接口',
                )
                introspect = (GLib.Variant('(s)', (description,)) if description is not None
                              else Gio.DBusError.new_for_dbus_error(
                                  'org.freedesktop.DBus.Error.AccessDenied', 'no introspection',
                              ))
                portal.connection.call_sync.side_effect = [get_all_error, introspect]
                with self.assertRaises(PortalUnavailable if missing else GLib.Error) as caught:
                    portal.properties()
                if not missing:
                    self.assertIs(caught.exception, get_all_error)
                self.assertEqual(
                    [call.args[3] for call in portal.connection.call_sync.call_args_list],
                    ['GetAll', 'Introspect'] if did_introspect else ['GetAll'],
                )
