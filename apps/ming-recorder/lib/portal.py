import os
import time
import uuid

from gi.repository import Gio, GLib

BUS = 'org.freedesktop.portal.Desktop'
ROOT = '/org/freedesktop/portal/desktop'
SCREENCAST = 'org.freedesktop.portal.ScreenCast'
REQUEST = 'org.freedesktop.portal.Request'
SESSION = 'org.freedesktop.portal.Session'


class CaptureCancelled(RuntimeError):
    pass


class PortalUnavailable(RuntimeError):
    pass


class ScreenCast:
    def __init__(self, context, cancelled):
        self.context = context
        self.cancelled = cancelled
        self.connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.session = None
        self.subscription = None
        self.closed = False
        self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.subscription is not None:
            self.connection.signal_unsubscribe(self.subscription)
        if self.session is not None:
            self.close(self.session, SESSION)
        if self.fd is not None:
            os.close(self.fd)

    def close(self, path, interface):
        self.connection.call(
            BUS, path, interface, 'Close', None, None,
            Gio.DBusCallFlags.NONE, 5000, None, None, None,
        )

    def dispatch(self):
        while self.context.pending():
            self.context.iteration(False)

    def request(self, method, signature, args, options):
        if self.cancelled():
            raise CaptureCancelled()
        responses = {}

        def on_response(_connection, _sender, path, _interface, _signal, parameters):
            responses[path] = parameters.unpack()

        subscription = self.connection.signal_subscribe(
            BUS, REQUEST, 'Response', None, None, Gio.DBusSignalFlags.NONE,
            on_response,
        )
        try:
            options['handle_token'] = GLib.Variant('s', 'ming_' + uuid.uuid4().hex)
            path, = self.connection.call_sync(
                BUS, ROOT, SCREENCAST, method,
                GLib.Variant(signature, (*args, options)), GLib.VariantType.new('(o)'),
                Gio.DBusCallFlags.NONE, 10000, None,
            ).unpack()
            deadline = time.monotonic() + 180
            while True:
                self.dispatch()
                if path in responses:
                    code, results = responses[path]
                    if code == 1:
                        raise CaptureCancelled()
                    if code:
                        raise RuntimeError('Screen sharing was denied.')
                    return results
                if self.cancelled() or self.closed or time.monotonic() >= deadline:
                    self.close(path, REQUEST)
                    if self.cancelled():
                        raise CaptureCancelled()
                    raise RuntimeError('Screen sharing ended or the portal timed out.')
                time.sleep(0.025)
        finally:
            self.connection.signal_unsubscribe(subscription)

    def open_stream(self):
        try:
            properties, = self.connection.call_sync(
                BUS, ROOT, 'org.freedesktop.DBus.Properties', 'GetAll',
                GLib.Variant('(s)', (SCREENCAST,)), GLib.VariantType.new('(a{sv})'),
                Gio.DBusCallFlags.NONE, 5000, None,
            ).unpack()
        except GLib.Error as error:
            unavailable = ('ServiceUnknown', 'NameHasNoOwner', 'UnknownInterface', 'UnknownMethod', 'UnknownProperty')
            if Gio.DBusError.get_remote_error(error) in {f'org.freedesktop.DBus.Error.{name}' for name in unavailable}:
                raise PortalUnavailable('The desktop ScreenCast portal is unavailable.') from error
            raise
        source_types = properties.get('AvailableSourceTypes', 0) & 3
        if not source_types:
            raise PortalUnavailable('The desktop portal offers no monitor or window capture.')
        results = self.request('CreateSession', '(a{sv})', (), {
            'session_handle_token': GLib.Variant('s', 'ming_' + uuid.uuid4().hex),
        })
        self.session = results['session_handle']
        self.subscription = self.connection.signal_subscribe(
            BUS, SESSION, 'Closed', self.session, None, Gio.DBusSignalFlags.NONE,
            self.session_closed,
        )
        options = {'types': GLib.Variant('u', source_types), 'multiple': GLib.Variant('b', False)}
        if properties.get('AvailableCursorModes', 0) & 2:
            options['cursor_mode'] = GLib.Variant('u', 2)
        self.request('SelectSources', '(oa{sv})', (self.session,), options)
        streams = self.request('Start', '(osa{sv})', (self.session, ''), {}).get('streams', [])
        if len(streams) != 1:
            raise RuntimeError('Select one screen or window to record.')
        reply, descriptors = self.connection.call_with_unix_fd_list_sync(
            BUS, ROOT, SCREENCAST, 'OpenPipeWireRemote',
            GLib.Variant('(oa{sv})', (self.session, {})), GLib.VariantType.new('(h)'),
            Gio.DBusCallFlags.NONE, 10000, None, None,
        )
        self.fd = descriptors.get(reply.unpack()[0])
        return self.fd, streams[0][0]

    def session_closed(self, *_):
        self.closed = True
