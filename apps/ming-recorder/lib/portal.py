import os
import time
import uuid
from xml.etree import ElementTree

from gi.repository import Gio, GLib

BUS = 'org.freedesktop.portal.Desktop'
ROOT = '/org/freedesktop/portal/desktop'
SCREENCAST = 'org.freedesktop.portal.ScreenCast'
SCREENSHOT = 'org.freedesktop.portal.Screenshot'
REQUEST = 'org.freedesktop.portal.Request'
SESSION = 'org.freedesktop.portal.Session'
PROPERTIES = 'org.freedesktop.DBus.Properties'
INTROSPECTABLE = 'org.freedesktop.DBus.Introspectable'
UNAVAILABLE = {'ServiceUnknown', 'NameHasNoOwner', 'UnknownInterface', 'UnknownMethod', 'UnknownProperty'}


class CaptureCancelled(RuntimeError):
    pass


class PortalUnavailable(RuntimeError):
    pass


class CaptureDenied(RuntimeError):
    pass


def explicit_x11():
    """DISPLAY alone can be XWayland. Never use it to bypass a compositor."""
    return (os.environ.get('XDG_SESSION_TYPE', '').lower() == 'x11'
            and bool(os.environ.get('DISPLAY')) and not os.environ.get('WAYLAND_DISPLAY'))


class PortalRequest:
    interface = ''

    def __init__(self, context, cancelled):
        self.context = context
        self.cancelled = cancelled
        self.closed = False
        try:
            self.connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error as error:
            absent = (Gio.IOErrorEnum.NOT_SUPPORTED, Gio.IOErrorEnum.NOT_FOUND,
                      Gio.IOErrorEnum.CONNECTION_REFUSED)
            if any(error.matches(Gio.io_error_quark(), code) for code in absent):
                raise PortalUnavailable('The desktop session bus is unavailable.') from error
            raise
        self.sender = self.connection.get_unique_name().lstrip(':').replace('.', '_')

    def close(self, path, interface):
        try:
            self.connection.call(
                BUS, path, interface, 'Close', None, None,
                Gio.DBusCallFlags.NONE, 3000, None, None, None,
            )
        except GLib.Error:
            # The portal can disappear between cancellation and Close.
            pass

    def dispatch(self):
        for _ in range(16):
            if not self.context.pending():
                break
            self.context.iteration(False)

    def _interface_confirmed_missing(self):
        # Debian's portal can report InvalidArgs ("no such interface") for
        # GetAll rather than UnknownInterface. The message is localized; use
        # the same object's introspection to distinguish absence from bad args.
        try:
            xml, = self.connection.call_sync(
                BUS, ROOT, INTROSPECTABLE, 'Introspect', None,
                GLib.VariantType.new('(s)'), Gio.DBusCallFlags.NONE, 3000, None,
            ).unpack()
            node = ElementTree.fromstring(xml)
        except (GLib.Error, ElementTree.ParseError):
            return False
        interfaces = {element.get('name') for element in node.findall('interface')}
        return node.tag == 'node' and PROPERTIES in interfaces and self.interface not in interfaces

    def properties(self):
        try:
            properties, = self.connection.call_sync(
                BUS, ROOT, PROPERTIES, 'GetAll',
                GLib.Variant('(s)', (self.interface,)), GLib.VariantType.new('(a{sv})'),
                Gio.DBusCallFlags.NONE, 5000, None,
            ).unpack()
            # Some backends respond with an empty dictionary for an absent interface.
            if not properties:
                raise PortalUnavailable('The desktop portal does not provide this capture interface.')
            return properties
        except GLib.Error as error:
            remote = Gio.DBusError.get_remote_error(error)
            if remote in {f'org.freedesktop.DBus.Error.{name}' for name in UNAVAILABLE}:
                raise PortalUnavailable('The desktop capture portal is unavailable.') from error
            if (remote == 'org.freedesktop.DBus.Error.InvalidArgs'
                    and self._interface_confirmed_missing()):
                raise PortalUnavailable('The desktop portal does not provide this capture interface.') from error
            raise

    def request(self, method, signature, args, options):
        if self.cancelled():
            raise CaptureCancelled()
        token = 'ming_' + uuid.uuid4().hex
        expected = f'{ROOT}/request/{self.sender}/{token}'
        response = None
        path = expected

        def on_response(_connection, _sender, _path, _interface, _signal, parameters):
            nonlocal response
            if response is None:
                response = parameters.unpack()

        subscription = self.connection.signal_subscribe(
            BUS, REQUEST, 'Response', expected, None, Gio.DBusSignalFlags.NONE, on_response,
        )
        try:
            path, = self.connection.call_sync(
                BUS, ROOT, self.interface, method,
                GLib.Variant(signature, (*args, {**options, 'handle_token': GLib.Variant('s', token)})),
                GLib.VariantType.new('(o)'), Gio.DBusCallFlags.NONE, 10000, None,
            ).unpack()
            if path != expected:
                raise RuntimeError('The portal returned an unexpected capture request.')
            deadline = time.monotonic() + 180
            while True:
                self.dispatch()
                # Explicit cancellation wins even if approval arrived at the same time.
                if self.cancelled():
                    raise CaptureCancelled()
                if response is not None:
                    code, results = response
                    if code == 1:
                        raise CaptureCancelled()
                    if code:
                        raise CaptureDenied('The desktop portal did not approve capture.')
                    return results
                if self.closed or time.monotonic() >= deadline:
                    raise RuntimeError('Capture authorization ended or the portal timed out.')
                time.sleep(0.025)
        finally:
            try:
                if response is None or self.cancelled():
                    self.close(path, REQUEST)
            finally:
                self.connection.signal_unsubscribe(subscription)


class ScreenCast(PortalRequest):
    interface = SCREENCAST

    def __init__(self, context, cancelled):
        super().__init__(context, cancelled)
        self.session = None
        self.subscription = None
        self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            if self.subscription is not None:
                self.connection.signal_unsubscribe(self.subscription)
                self.subscription = None
            if self.session is not None:
                self.close(self.session, SESSION)
                self.session = None
        finally:
            if self.fd is not None:
                try:
                    os.close(self.fd)
                except OSError:
                    pass
                self.fd = None

    def open_stream(self):
        properties = self.properties()
        source_types = properties.get('AvailableSourceTypes', 0) & 3
        if not source_types:
            raise PortalUnavailable('The desktop portal offers no monitor or window capture.')
        session_token = 'ming_' + uuid.uuid4().hex
        # Close even if the user cancelled as CreateSession returned its handle.
        self.session = f'{ROOT}/session/{self.sender}/{session_token}'
        results = self.request('CreateSession', '(a{sv})', (), {
            'session_handle_token': GLib.Variant('s', session_token),
        })
        if results['session_handle'] != self.session:
            self.close(results['session_handle'], SESSION)
            raise RuntimeError('The portal returned an unexpected capture session.')
        self.subscription = self.connection.signal_subscribe(
            BUS, SESSION, 'Closed', self.session, None, Gio.DBusSignalFlags.NONE, self.session_closed,
        )
        options = {'types': GLib.Variant('u', source_types), 'multiple': GLib.Variant('b', False)}
        if properties.get('AvailableCursorModes', 0) & 2:
            options['cursor_mode'] = GLib.Variant('u', 2)
        self.request('SelectSources', '(oa{sv})', (self.session,), options)
        streams = self.request('Start', '(osa{sv})', (self.session, ''), {}).get('streams', [])
        if len(streams) != 1 or type(streams[0][0]) is not int or not 0 < streams[0][0] <= 0xffffffff:
            raise RuntimeError('The portal must authorize one monitor or window to record.')
        if self.cancelled() or self.closed:
            raise CaptureCancelled()
        reply, descriptors = self.connection.call_with_unix_fd_list_sync(
            BUS, ROOT, SCREENCAST, 'OpenPipeWireRemote',
            GLib.Variant('(oa{sv})', (self.session, {})), GLib.VariantType.new('(h)'),
            Gio.DBusCallFlags.NONE, 10000, None, None,
        )
        self.fd = descriptors.get(reply.unpack()[0])
        # The synchronous handoff can return after the session was revoked.
        # Dispatch queued Closed before allowing the recorder to start.
        self.dispatch()
        if self.cancelled() or self.closed:
            raise CaptureCancelled()
        return self.fd, streams[0][0]

    def session_closed(self, *_):
        self.closed = True


class ScreenshotPortal(PortalRequest):
    interface = SCREENSHOT

    def screenshot(self, mode):
        properties = self.properties()
        version = properties.get('version', 1)
        target = 4 if mode == 'area' else 1
        options = {}
        if mode == 'area' and version < 2:
            raise PortalUnavailable('The desktop screenshot portal has no interactive selection.')
        if version >= 2:
            options['interactive'] = GLib.Variant('b', mode == 'area')
        if version >= 3:
            if not properties.get('AvailableTargets', 0) & target:
                raise PortalUnavailable('The desktop screenshot portal does not support this capture target.')
            options['target'] = GLib.Variant('u', target)
        return self.request('Screenshot', '(sa{sv})', ('',), options)['uri']
