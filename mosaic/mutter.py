"""Capture one window straight from GNOME's screencast service (org.gnome.Mutter.ScreenCast),
by its window id from the shell extension: no portal, no picker. The PipeWire stream is
on the session's own PipeWire daemon, so pipewiresrc needs only the node id."""
from __future__ import annotations

from gi.repository import Gio, GLib

BUS = "org.gnome.Mutter.ScreenCast"
SESSION = "org.gnome.Mutter.ScreenCast.Session"


class WindowCast:
    def __init__(self, window_id: int, on_node, on_end) -> None:
        """on_node(node_id) once the stream is up; on_end(message) if it can't start or
        GNOME closes it (the window went away)."""
        self.window_id = window_id
        self.on_node, self.on_end = on_node, on_end
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.session = None
        self._subs: list[int] = []
        self._closed = False

    def start(self) -> None:
        self.bus.call(BUS, "/org/gnome/Mutter/ScreenCast", "org.gnome.Mutter.ScreenCast", "CreateSession",
                      GLib.Variant("(a{sv})", ({},)), GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE,
                      5000, None, self._created)

    def _finish(self, res):
        try:
            return self.bus.call_finish(res)
        except GLib.Error as e:
            self._fail(e.message)
            return None

    def _created(self, _bus, res) -> None:
        v = self._finish(res)
        if v is None:
            return
        self.session = v.unpack()[0]
        if self._closed:  # closed while starting
            return self.close()
        self._subs.append(self.bus.signal_subscribe(BUS, SESSION, "Closed", self.session, None,
                                                    Gio.DBusSignalFlags.NONE,
                                                    lambda *_: self._fail("window closed")))
        props = {"window-id": GLib.Variant("t", self.window_id),
                 "cursor-mode": GLib.Variant("u", 0)}  # hidden: the stage shows no pointer
        self.bus.call(BUS, self.session, SESSION, "RecordWindow", GLib.Variant("(a{sv})", (props,)),
                      GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE, 5000, None, self._recording)

    def _recording(self, _bus, res) -> None:
        v = self._finish(res)
        if v is None:
            return
        stream = v.unpack()[0]
        self._subs.append(self.bus.signal_subscribe(
            BUS, "org.gnome.Mutter.ScreenCast.Stream", "PipeWireStreamAdded", stream, None,
            Gio.DBusSignalFlags.NONE, lambda _c, _s, _p, _i, _n, params: self.on_node(params.unpack()[0])))
        self.bus.call(BUS, self.session, SESSION, "Start", None, None, Gio.DBusCallFlags.NONE, 5000, None,
                      lambda _b, r: self._finish(r))

    def _fail(self, msg: str) -> None:
        if not self._closed:
            self.close()
            self.on_end(msg)

    def close(self) -> None:
        self._closed = True
        for sub in self._subs:
            self.bus.signal_unsubscribe(sub)
        self._subs = []
        if self.session:
            self.bus.call(BUS, self.session, SESSION, "Stop", None, None, Gio.DBusCallFlags.NONE, 2000, None,
                          lambda b, r: _quiet(b, r))
            self.session = None


def _quiet(bus, res) -> None:
    try:
        bus.call_finish(res)
    except GLib.Error:
        pass  # already gone with its window
