"""mosaic: tile live app windows onto one 1920x1080 stage and share that.

Two windows:
  control  - pool of captured windows, layouts, editable live preview
  output   - the clean stage; park it on another workspace (F11) and share it
"""
from __future__ import annotations

import json
import os
import sys
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gtk, Pango  # noqa: E402

from . import model  # noqa: E402
from .canvas import Canvas, render_stage  # noqa: E402
from .ink import STREAM_FPS, STREAM_SIDE, Ink, Streamer  # noqa: E402
from .live import LivePaintable, Stream  # noqa: E402
from .mutter import WindowCast  # noqa: E402

APP_ID = "io.github.iamzainrizwan.mosaic"
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def open_windows() -> list[dict] | None:
    """Open windows from the mosaic-windows shell extension (None if it isn't running)."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        v = bus.call_sync("org.gnome.Shell", "/io/github/iamzainrizwan/Mosaic",
                          "io.github.iamzainrizwan.Mosaic", "GetWindows", None,
                          GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 3000, None)
        return json.loads(v.unpack()[0])
    except (GLib.Error, ValueError):
        return None


POLL_SECONDS = 2
SETTLE_SECONDS = 3  # a new window must stay open this long before it's captured
LINGER_SECONDS = 10  # a capture no tile uses any more stops after this long
THUMB_SECONDS = 5   # pool thumbnails refresh this often while the editor is open
RETRY_SECONDS = (2, 10, 60)  # waits after a capture fails; then it waits for the window to change
OWN_TITLES = ("mosaic", "mosaic output")

CSS = """
/* built on the theme's named colours (accent_color, destructive_color, ...) and
   alpha(currentColor), so mosaic looks put together with any GTK theme */
.mosaic .brand { font-weight: 800; letter-spacing: 0.02em; }
.livepill { padding: 3px 11px 3px 9px; border-radius: 999px;
            background: alpha(@destructive_color, 0.14); color: @destructive_color; }
.livepill .tag { font-weight: 800; font-size: 0.78em; letter-spacing: 0.08em; }
.livepill .name { color: @window_fg_color; font-weight: 600; }
.livepill .dot { min-width: 8px; min-height: 8px; border-radius: 99px; background: @destructive_color; }

.side { background: @sidebar_bg_color; border-right: 1px solid alpha(currentColor, 0.08); }
.sectiontitle { font-size: 0.78em; font-weight: 800; letter-spacing: 0.1em; opacity: 0.55; }
.layoutlist { background: transparent; }
.layoutlist > row { padding: 8px; margin: 2px 10px; border-radius: 14px; background: transparent; }
.layoutlist > row:hover { background: alpha(currentColor, 0.04); }
.layoutlist > row:selected { background: alpha(currentColor, 0.07);
                             box-shadow: inset 0 0 0 1px alpha(@accent_color, 0.85); }
.layoutthumb { border-radius: 9px; background: black; }
.layoutname { font-weight: 600; }
.meta { opacity: 0.5; font-size: 0.85em; font-variant-numeric: tabular-nums; }
.badge-live { background: @destructive_bg_color; color: @destructive_fg_color; font-size: 0.68em;
              font-weight: 800; letter-spacing: 0.08em; padding: 2px 7px; border-radius: 6px; margin: 7px; }
.golive { min-width: 30px; min-height: 30px; padding: 0; margin: 7px; border-radius: 99px;
          background: alpha(black, 0.7); color: white; opacity: 0; transition: opacity 120ms; }
.layoutlist > row:hover .golive { opacity: 1; }
.golive:hover { background: @destructive_bg_color; color: @destructive_fg_color; }

.editbar { padding: 8px 14px; border-bottom: 1px solid alpha(currentColor, 0.08); }
.crumb { font-weight: 700; }
.crumbsep, .crumbdim { opacity: 0.5; }
.pillbtn { border-radius: 999px; padding: 2px 12px; min-height: 30px; background: alpha(currentColor, 0.06); }
.pillbtn:hover { background: alpha(currentColor, 0.12); }
.pillbtn:checked { background: alpha(@accent_color, 0.22); color: @accent_color; }
.pillbtn:disabled { opacity: 0.35; }
.pillbtn.danger:hover { background: alpha(@destructive_color, 0.18); color: @destructive_color; }

.poolhead { padding: 10px 16px 0 16px; }
.count { background: alpha(currentColor, 0.1); border-radius: 99px; padding: 1px 8px;
         font-size: 0.8em; font-weight: 700; }
.poolstrip { border-top: 1px solid alpha(currentColor, 0.08); background: alpha(black, 0.18); }
.poolcard { border-radius: 12px; background: alpha(currentColor, 0.04);
            box-shadow: inset 0 0 0 1px alpha(currentColor, 0.07); }
.poolcard:hover { background: alpha(currentColor, 0.08); }
.poolcard.onstage { box-shadow: inset 0 0 0 2px @accent_color; }
.poolcard .cardpic { border-radius: 11px 11px 0 0; }
.cardname { padding: 7px 11px 9px 11px; font-size: 0.9em; }
.cardactions { margin: 7px; opacity: 0; transition: opacity 120ms; }
.poolcard:hover .cardactions { opacity: 1; }
.cardactions button { min-width: 28px; min-height: 28px; padding: 0; border-radius: 99px;
                      background: alpha(black, 0.72); color: white; }
.cardactions button:hover { background: @accent_bg_color; color: @accent_fg_color; }
.recdot { min-width: 8px; min-height: 8px; margin: 10px; border-radius: 99px;
          background: @destructive_color; box-shadow: 0 0 0 2px alpha(black, 0.55); }
.onbadge { margin: 7px; padding: 1px 7px; border-radius: 6px; font-size: 0.7em; font-weight: 800;
           letter-spacing: 0.06em; background: @accent_bg_color; color: @accent_fg_color; }
.hint { opacity: 0.55; }
.ipadbtn.streaming { color: @destructive_color; }
"""


class Ctx:
    """Shared app state the widgets read from and report changes to."""

    def __init__(self) -> None:
        self.state = model.State.load()
        self.streams: dict[str, Stream] = {}
        self.casts: dict[str, WindowCast] = {}
        self.paintables: dict[str, LivePaintable] = {}  # per window: live frames or a thumbnail
        self.open: dict[str, dict] = {}   # settled open windows from the extension, by src
        self._fails: dict[str, tuple[int, float, tuple]] = {}  # src -> (count, retry at, window sig)
        self._unwanted: dict[str, float] = {}  # captured src no tile uses -> since when
        self._thumbs_busy = False
        self._thumbs_missing = False
        self.thumbs_wanted = lambda: True  # the control window: only while it's on screen
        self.selected = -1
        self.canvases: list[Canvas] = []
        self.on_select = []   # callbacks()
        self.on_pool = []     # callbacks()
        self.on_layouts = []  # callbacks()
        self.on_stage = []    # callbacks(), after a saved change that may reshape the stage
        self.on_names = []    # callbacks(), when window titles change
        self._warned = False
        self._seen: dict[int, float] = {}  # window id -> when it first showed up with a real size
        self._first_poll = True
        self.toast = lambda msg: print(msg, file=sys.stderr)
        GLib.timeout_add_seconds(THUMB_SECONDS, self._refresh_thumbs)
        self.ink = Ink(on_change=lambda: [c.queue_draw() for c in self.canvases])  # not a stage change
        self.ink.start(self.state.inkpad)
        self.seq = 0  # bumps whenever the stage may look different (for the ipad stream)

    def paintable(self, src: str) -> LivePaintable:
        p = self.paintables.get(src)
        if p is None:
            p = self.paintables[src] = LivePaintable()
        return p

    def showing(self) -> set[str]:
        """Windows on the live or the edited layout: these capture at full rate."""
        return {t.src for l in (self.state.layout(), self.state.edited()) for t in l.tiles}

    def update_activity(self) -> None:
        """Windows on the live or edited layout capture at full rate; the rest pause."""
        on = self.showing()
        for src, st in self.streams.items():
            st.set_active(src in on)
        self._reconcile()

    def _refresh_thumbs(self) -> bool:
        """Ask the shell extension for thumbnails of the pool's windows that aren't
        capturing right now (no screencast session for them at all)."""
        if self._thumbs_busy or self._thumbs_missing or not self.thumbs_wanted():
            return GLib.SOURCE_CONTINUE
        ids = [w["id"] for src, w in self.open.items()
               if not w.get("minimized") and not (src in self.streams and self.streams[src].active)]
        if not ids:
            return GLib.SOURCE_CONTINUE
        self._thumbs_busy = True
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call("org.gnome.Shell", "/io/github/iamzainrizwan/Mosaic", "io.github.iamzainrizwan.Mosaic",
                 "GetThumbs", GLib.Variant("(at)", (ids,)), GLib.VariantType("(s)"),
                 Gio.DBusCallFlags.NONE, 5000, None, self._got_thumbs)
        return GLib.SOURCE_CONTINUE

    def _got_thumbs(self, bus, res) -> None:
        self._thumbs_busy = False
        try:
            paths = json.loads(bus.call_finish(res).unpack()[0])
        except GLib.Error as e:
            if "UnknownMethod" in e.message or "No such method" in e.message:
                self._thumbs_missing = True  # the old extension is still loaded
                self.toast("log out and back in to load the updated shell extension (pool thumbnails)")
            return
        except ValueError:
            return
        for wid, path in paths.items():
            src = model.src_of(int(wid))
            st = self.streams.get(src)
            if not path or (st and st.active) or src not in self.open:
                continue
            try:
                tex = Gdk.Texture.new_from_filename(path)
            except GLib.Error:
                continue
            p = self.paintable(src)
            if p.fed is not None:  # a paused stream's frame: let go of its buffer first
                p.fed._keep_last_frame()
            p.set_texture(tex)
        self.redraw()

    def redraw(self) -> None:
        self.seq += 1
        for c in self.canvases:
            c.queue_draw()

    def changed(self, save: bool = True) -> None:
        self.update_activity()
        self.redraw()
        if save:
            self.state.save()
            for cb in self.on_stage:
                cb()

    def select(self, i: int) -> None:
        self.selected = i
        self.redraw()
        for cb in self.on_select:
            cb()

    def layouts_changed(self) -> None:
        self.selected = -1
        self.update_activity()
        self.state.save()
        self.redraw()
        for cb in self.on_layouts + self.on_select + self.on_stage:
            cb()

    def pool_changed(self) -> None:
        self.update_activity()
        self.redraw()
        for cb in self.on_pool:
            cb()

    # ---- capture: every open window, straight from GNOME ----
    def start_polling(self) -> None:
        self.poll()
        GLib.timeout_add_seconds(POLL_SECONDS, self.poll)

    def poll(self) -> bool:
        """Pick up windows that opened, drop ones that closed, follow title changes."""
        wins = open_windows()
        if wins is None:
            if not self._warned:
                self._warned = True
                self.toast("can't see your windows: enable the mosaic shell extension "
                           "(./install.sh, then log out and back in)")
            return GLib.SOURCE_CONTINUE
        self._warned = False
        wins = [w for w in wins if w.get("app_id") != f"{APP_ID}.desktop"  # not our own windows,
                and w.get("title") not in OWN_TITLES                        # even when not installed
                and w.get("normal", True)]  # no dialogs, pickers or popups
        wins = self._settled(wins)
        before = {w.src for w in self.state.windows}
        old_open = set(self.open)
        self.open = {model.src_of(w["id"]): w for w in wins}
        if self.state.sync(wins):
            if {w.src for w in self.state.windows} != before:
                self.state.save()
            else:
                self.redraw()
                for cb in self.on_names:
                    cb()
        for src in list(self.paintables):
            if src not in self.open:
                del self.paintables[src]  # closed (a reopened window comes back under a new src)
        for src, w in self.open.items():
            st, size = self.streams.get(src), w.get("frame")
            if st and size and all(size):
                st.size = tuple(size)  # for spotting GNOME's padding (it's 0x0 while a window maps)
        self._reconcile()
        if set(self.open) != old_open:
            self.pool_changed()
            self._refresh_thumbs()
        return GLib.SOURCE_CONTINUE

    def _settled(self, wins: list[dict]) -> list[dict]:
        """Only windows that have been open, with a real size, for SETTLE_SECONDS. Short-lived
        windows (a screenshare picker, a sharing bar) never get captured: recording one that
        vanishes or is still mapping can crash GNOME 46's shell. Windows already open when
        mosaic starts count as settled."""
        now, out = time.monotonic(), []
        seen = {}
        for w in wins:
            if model.src_of(w["id"]) in self.casts:  # already captured: keep it
                seen[w["id"]] = self._seen.get(w["id"], 0.0)
                out.append(w)
                continue
            size = w.get("frame")
            if not (size and all(size)):
                continue  # 0x0 while it maps
            first = self._seen.get(w["id"], 0.0 if self._first_poll else now)
            seen[w["id"]] = first
            if now - first >= SETTLE_SECONDS:
                out.append(w)
        self._seen, self._first_poll = seen, False
        return out

    def _reconcile(self) -> None:
        """Capture exactly the open windows some layout uses. Pool-only windows get no
        screencast session, just the extension's thumbnails; a capture no tile uses stops
        after LINGER_SECONDS, so a quick remove-and-re-add doesn't restart it."""
        now, used = time.monotonic(), self.state.on_tiles()
        for src in list(self.casts):
            if src not in self.open:
                self._drop(src)
            elif src in used:
                self._unwanted.pop(src, None)
            elif now - self._unwanted.setdefault(src, now) >= LINGER_SECONDS:
                self._unwanted.pop(src, None)
                self._drop(src)
        for src, w in self.open.items():
            if (src in used and src not in self.casts and not w.get("minimized")
                    and not self.state.window(src).hidden and self._may_retry(src, w)):
                self._capture(src, w)

    @staticmethod
    def _sig(w: dict) -> tuple:
        return tuple(w.get("frame") or ()), w.get("title") or ""

    def _may_retry(self, src: str, w: dict) -> bool:
        """After a failed capture wait 2s, 10s, then 60s; after that only try again once the
        window changes (size or title), so a window GNOME can't record isn't asked over and over."""
        f = self._fails.get(src)
        if f is None:
            return True
        count, at, sig = f
        if count > len(RETRY_SECONDS):
            if self._sig(w) == sig:
                return False
            del self._fails[src]
            return True
        return time.monotonic() >= at

    def _failed(self, src: str) -> None:
        count = self._fails.get(src, (0, 0.0, ()))[0] + 1
        wait = RETRY_SECONDS[min(count, len(RETRY_SECONDS)) - 1]
        w = self.open.get(src, {})
        self._fails[src] = (count, time.monotonic() + wait, self._sig(w))
        if count > len(RETRY_SECONDS):
            print(f"{src}: capture keeps failing, waiting for the window to change", file=sys.stderr)
            self.toast(f"can't capture “{self.state.name_of(src)}”: mosaic tries again when the window changes")

    def _capture(self, src: str, w: dict) -> None:
        def on_node(node: int) -> None:
            if src in self.streams or src not in self.casts:
                return
            size = w.get("frame")
            st = Stream(src, node, size if size and all(size) else None,
                        paintable=self.paintable(src), active=src in self.showing())
            rec = self.state.window(src)
            st.set_trim(bool(rec and rec.trim))
            st.connect("frame", self._on_frame)
            st.connect("ended", self._on_ended)
            self.streams[src] = st
            self.redraw()

        def on_end(msg: str) -> None:
            if src in self.casts:
                print(f"{src}: capture ended ({msg})", file=sys.stderr)
                self._drop(src)
                if src in self.open:  # still open, so it wasn't just the window closing
                    self._failed(src)

        self.casts[src] = cast = WindowCast(w["id"], on_node, on_end)
        cast.start()

    def _drop(self, src: str) -> None:
        # our pipeline first, then GNOME's session: never the other way round, or mutter
        # tears the stream down while we still hold its buffers
        st = self.streams.pop(src, None)
        if st:
            st.stop()
        cast = self.casts.pop(src, None)
        if cast:
            cast.close()
        if st:
            self.redraw()

    def hide(self, src: str) -> None:
        """Take a window out of the pool (until it closes, or it's brought back)."""
        rec = self.state.window(src)
        if rec:
            rec.hidden = True
            self.state.save()
        self._drop(src)
        self.pool_changed()

    def unhide(self, src: str) -> None:
        rec = self.state.window(src)
        if rec:
            rec.hidden = False
            self.state.save()
        self.poll()
        self.pool_changed()

    def shutdown(self) -> None:
        for src in list(self.casts):
            self._drop(src)

    def trimmed(self, src: str) -> bool:
        rec = self.state.window(src)
        return bool(rec and rec.trim)

    def set_trim(self, src: str, on: bool) -> None:
        """Turn black-bar trimming on or off for one window (remembered across restarts)."""
        rec = self.state.window(src)
        if not rec or rec.trim == on:
            return
        rec.trim = on
        st = self.streams.get(src)
        if st:
            st.set_trim(on)
        self.state.save()

    def aspect_of(self, t: model.Tile) -> float:
        p = self.paintables.get(t.src)
        return p.aspect() if p and p.tex is not None else t.w / t.h

    def _on_frame(self, st: Stream) -> None:
        lays = {id(l): l for l in (self.state.layout(), self.state.edited())}.values()
        tiles = [t for l in lays for t in l.tiles if t.src == st.src_id]
        if not tiles:
            return
        a = st.paintable.aspect()
        dragging = any(c._drag for c in self.canvases if c.editable)
        off = [t for t in tiles if abs(t.w / t.h - a) > a * 0.01]
        if off and not dragging:
            # the window changed shape (resized, cropped, bars trimmed): the tile follows,
            # keeping its width, so the stage never has black bars of mosaic's own
            for t in off:
                t.h = t.w / a
            self.changed()
        else:
            self.redraw()

    def _on_ended(self, st: Stream) -> None:
        print(f"{st.src_id}: stream ended", file=sys.stderr)
        self._drop(st.src_id)  # the next poll starts it again if the window is still open
        if st.src_id in self.open:
            if time.monotonic() - st.started > 60:
                self._fails.pop(st.src_id, None)  # it worked for a while: start the waits over
            self._failed(st.src_id)


# ---------------------------------------------------------------- output window

OUTPUT_SIZES = {"1080": (1920, 1080), "720": (1280, 720)}
OUTPUT_LABELS = [("1080", "1080p"), ("720", "720p"), ("full", "full")]


class OutputWindow(Gtk.Window):
    """The clean stage you share. No title bar, so the share is only the stage.

    Drag anywhere to move it (or Super+drag), double-click or F11 for fullscreen.
    It takes the stage's shape, as big as fits in 1920x1080 / 1280x720 real screen pixels."""

    def __init__(self, app: Adw.Application, ctx: Ctx) -> None:
        super().__init__(application=app, title="mosaic output", decorated=False)
        self.ctx = ctx
        self.set_hide_on_close(True)
        canvas = Canvas(ctx, editable=False)
        ctx.canvases.append(canvas)
        self.set_child(canvas)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)
        dbl = Gtk.GestureClick()
        dbl.connect("pressed", lambda _g, n, *_: n == 2 and self.toggle_fs())
        canvas.add_controller(dbl)
        move = Gtk.GestureDrag()
        self._moving = False
        move.connect("drag-update", self._drag)
        move.connect("drag-end", lambda *_: setattr(self, "_moving", False))
        move.connect("cancel", lambda *_: setattr(self, "_moving", False))
        canvas.add_controller(move)
        w, h = self._size(ctx.state.output)
        self.set_default_size(w, h)
        self.connect("realize", lambda *_: GLib.idle_add(self.apply_size, ctx.state.output))
        ctx.on_stage.append(lambda: self.get_realized() and not self.is_fullscreen()
                            and self.apply_size(ctx.state.output))

    def _size(self, key: str) -> tuple[int, int]:
        """The stage's shape, as big as fits in the chosen output size (real pixels)."""
        bw, bh = OUTPUT_SIZES.get(key, OUTPUT_SIZES["1080"])
        _x, _y, sw, sh = self.ctx.state.layout().bounds()
        return model.output_size(sw, sh, bw, bh)

    def _drag(self, g: Gtk.GestureDrag, dx, dy) -> None:
        if abs(dx) + abs(dy) < 6 or self.is_fullscreen():
            return
        ok, x, y = g.get_start_point()
        surface = self.get_surface()
        if ok and surface is not None and not self._moving:
            self._moving = True  # the compositor owns the pointer until release
            surface.begin_move(g.get_device(), g.get_current_button() or 1, x, y,
                               g.get_current_event_time())

    def apply_size(self, key: str) -> bool:
        if key == "full":
            self.fullscreen()
            return GLib.SOURCE_REMOVE
        self.unfullscreen()
        self.unmaximize()
        w, h = self._size(key)
        surface = self.get_surface()
        scale = surface.get_scale() if surface is not None else 1.0  # fractional scaling aware
        self.set_default_size(round(w / scale), round(h / scale))
        return GLib.SOURCE_REMOVE

    def toggle_fs(self) -> None:
        self.unfullscreen() if self.is_fullscreen() else self.fullscreen()

    def _key(self, _c, keyval, *_):
        if keyval == Gdk.KEY_F11:
            self.toggle_fs()
            return True
        if keyval == Gdk.KEY_Escape and self.is_fullscreen():
            self.unfullscreen()
            return True
        return False


# ---------------------------------------------------------------- control window

class Preview(Gtk.Widget):
    """A window's paintable at a fixed size, fitted inside (a Gtk.Picture sizes itself to the
    window's shape, which makes pool cards uneven)."""

    def __init__(self, paintable, w: int, h: int) -> None:
        super().__init__()
        self.paintable, self.w, self.h = paintable, w, h
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self._sigs = []

    def do_root(self) -> None:  # follow the paintable only while on screen, so old cards don't pile up
        Gtk.Widget.do_root(self)
        self._sigs = [self.paintable.connect(n, lambda *_: self.queue_draw())
                      for n in ("invalidate-contents", "invalidate-size")]

    def do_unroot(self) -> None:
        for sig in self._sigs:
            self.paintable.disconnect(sig)
        self._sigs = []
        Gtk.Widget.do_unroot(self)

    def do_measure(self, orientation, _for_size):
        n = self.w if orientation == Gtk.Orientation.HORIZONTAL else self.h
        return n, n, -1, -1

    def do_snapshot(self, snap) -> None:
        W, H = self.get_width(), self.get_height()
        r = Graphene.Rect()
        r.init(0, 0, W, H)
        snap.append_color(Gdk.RGBA(0, 0, 0, 1), r)
        if self.paintable.tex is None:
            return
        dx, dy, dw, dh = model.fit_contain(*self.paintable.size(), W, H)
        p = Graphene.Point()
        p.init(dx, dy)
        snap.save()
        snap.translate(p)
        self.paintable.snapshot(snap, dw, dh)
        snap.restore()


def _icon_button(icon: str, tip: str, cb) -> Gtk.Button:
    b = Gtk.Button(icon_name=icon, tooltip_text=tip)
    b.add_css_class("flat")
    b.connect("clicked", lambda *_: cb())
    return b


class ControlWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, ctx: Ctx, output: OutputWindow) -> None:
        super().__init__(application=app, title="mosaic")
        self.ctx, self.output = ctx, output
        self.set_default_size(1280, 820)
        self.add_css_class("mosaic")

        self.toasts = Adw.ToastOverlay()
        ctx.toast = lambda msg: self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(msg)))

        header = Adw.HeaderBar()
        header.set_title_widget(Gtk.Box())  # the left side says what's live; no centred title
        brand = Gtk.Box(spacing=8, margin_start=4, margin_end=10)
        brand.append(Gtk.Image(icon_name=APP_ID, pixel_size=20))
        name = Gtk.Label(label="mosaic")
        name.add_css_class("brand")
        brand.append(name)
        header.pack_start(brand)
        self.livepill = Gtk.Box(spacing=7, valign=Gtk.Align.CENTER,
                                tooltip_text="The layout on the output window: what you're sharing")
        self.livepill.add_css_class("livepill")
        dot = Gtk.Box(valign=Gtk.Align.CENTER)
        dot.add_css_class("dot")
        self.livepill.append(dot)
        tag = Gtk.Label(label="live")
        tag.add_css_class("tag")
        self.livepill.append(tag)
        self.live_name = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=28)
        self.live_name.add_css_class("name")
        self.livepill.append(self.live_name)
        header.pack_start(self.livepill)
        self.hidden_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.hidden_btn = Gtk.MenuButton(label="hidden", popover=Gtk.Popover(child=self.hidden_list),
                                         tooltip_text="Windows you took out of the pool: click one to bring it back")
        self.hidden_btn.add_css_class("flat")
        header.pack_start(self.hidden_btn)

        out_btn = Gtk.Button(child=Adw.ButtonContent(icon_name="video-display-symbolic", label="output"),
                             tooltip_text="Show the output window (share that one)")
        out_btn.add_css_class("suggested-action")
        out_btn.connect("clicked", lambda *_: output.present())
        header.pack_end(out_btn)
        sizes = Gtk.Box(valign=Gtk.Align.CENTER,
                        tooltip_text="Size of the output window you share: smaller = lighter on Meet")
        sizes.add_css_class("linked")
        first = None
        for key, label in OUTPUT_LABELS:
            b = Gtk.ToggleButton(label=label, group=first, active=ctx.state.output == key)
            first = first or b

            def size_picked(btn, key=key):
                if btn.get_active() and ctx.state.output != key:
                    ctx.state.output = key
                    ctx.state.save()
                    output.apply_size(key)
                    output.present()

            b.connect("toggled", size_picked)
            sizes.append(b)
        header.pack_end(sizes)
        header.pack_end(self._ink_button())

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        body.append(self._sidebar())
        body.append(self._main())

        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(body)
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)

        ctx.thumbs_wanted = lambda: self.get_mapped() and not self.is_suspended()
        ctx.on_layouts.append(self._fill_layouts)
        ctx.on_pool.append(self._fill_pool)
        ctx.on_select.append(self._sync_tilebar)
        ctx.on_stage.append(self._mark_pool)
        ctx.on_stage.append(self._layout_counts)
        ctx.on_stage.append(lambda: [t.queue_draw() for t in self.thumbs])
        ctx.on_names.append(self._names_changed)
        self._fill_layouts()
        self._fill_pool()
        self._sync_tilebar()
        GLib.timeout_add(1000, self._tick)

    def _tick(self) -> bool:
        """Once a second: refresh the layout previews and which windows are capturing."""
        for t in self.thumbs:
            t.queue_draw()
        self._mark_pool()
        return GLib.SOURCE_CONTINUE

    # ---- ipad ink ----
    def _ink_button(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=12, margin_end=12,
                      margin_top=12, margin_bottom=12, width_request=300)
        head = Gtk.Box(spacing=8)
        title = Gtk.Label(label="ipad ink", xalign=0, hexpand=True)
        title.add_css_class("heading")
        head.append(title)
        status = Gtk.Label()
        status.add_css_class("hint")
        head.append(status)
        box.append(head)
        hint = Gtk.Label(label="stream the live stage to inkpad, write over it on the ipad, "
                               "and the ink shows on the output", xalign=0, wrap=True, max_width_chars=40)
        hint.add_css_class("hint")
        box.append(hint)
        entry = Gtk.Entry(text=self.ctx.state.inkpad, placeholder_text="inkpad address")

        def set_url(*_):
            self.ctx.state.inkpad = entry.get_text().strip()
            self.ctx.state.save()
            self.ctx.ink.start(self.ctx.state.inkpad)

        entry.connect("activate", set_url)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", set_url)
        entry.add_controller(focus)
        box.append(entry)
        stream = Gtk.ToggleButton(label="stream screen to ipad")
        stream.add_css_class("suggested-action")
        stream.connect("toggled", lambda b: self._set_streaming(b.get_active()))
        box.append(stream)
        send = Gtk.Button(label="send one snapshot")
        send.connect("clicked", lambda *_: self._send_screen())
        box.append(send)
        clear = Gtk.Button(label="clear ink")
        clear.connect("clicked", lambda *_: self._clear_ink())
        box.append(clear)
        btn = Gtk.MenuButton(child=Adw.ButtonContent(icon_name="input-tablet-symbolic", label="ipad"),
                             popover=Gtk.Popover(child=box), tooltip_text="iPad ink (inkpad)")
        btn.add_css_class("flat")
        btn.add_css_class("ipadbtn")
        self.ipad_btn = btn

        def show_status(ok: bool) -> None:
            status.set_label("connected" if ok else ("not connected" if self.ctx.ink.url else "off"))

        self.ctx.ink.on_status.append(show_status)
        show_status(self.ctx.ink.connected)
        return btn

    def _set_streaming(self, on: bool) -> None:
        """Stream the live stage to inkpad (STREAM_FPS at most, only frames that changed).
        Stopping leaves the last frame there as a still snapshot."""
        (self.ipad_btn.add_css_class if on else self.ipad_btn.remove_css_class)("streaming")
        if on and not getattr(self, "_streamer", None):
            self._streamer = Streamer()
        if on and not getattr(self, "_stream_src", 0):
            self._stream_sent, self._stream_lay, self._stream_err = -1, None, None
            self._stream_src = GLib.timeout_add(1000 // STREAM_FPS, self._stream_tick)
        elif not on and getattr(self, "_stream_src", 0):
            GLib.source_remove(self._stream_src)
            self._stream_src = 0
            self._send_screen()

    def _stream_tick(self) -> bool:
        st, ink = self._streamer, self.ctx.ink
        lay = self.ctx.state.layout()
        if st.error != self._stream_err:
            self._stream_err = st.error
            if st.error:
                self.ctx.toast(f"ipad stream: {st.error}")
        if st.busy or not ink.url or (self.ctx.seq == self._stream_sent and lay.id == self._stream_lay):
            return GLib.SOURCE_CONTINUE
        if lay.id != self._stream_lay:  # a new layout went live: bring the ipad to its page
            self._stream_lay = lay.id
            GLib.timeout_add(600, lambda lid=lay.id: ink.goto(lid) and False)
        self._stream_sent = self.ctx.seq
        tex = render_stage(self.ctx, lay, self.get_native().get_renderer(), max_side=STREAM_SIDE)
        st.offer(ink.url, lay.id, f"mosaic · {lay.name}", tex)
        return GLib.SOURCE_CONTINUE

    def _send_screen(self) -> None:
        lay = self.ctx.state.layout()  # the live stage: what's being shared
        tex = render_stage(self.ctx, lay, self.get_native().get_renderer())
        name = lay.name

        def done(err):
            self.ctx.toast(f"couldn't reach inkpad: {err}" if err else f"“{name}” is on the ipad")

        self.ctx.ink.send_screen(lay.id, f"mosaic · {name}", tex.save_to_png_bytes().get_data(), done)

    def _clear_ink(self) -> None:
        lay = self.ctx.state.layout()
        self.ctx.ink.clear(lay.id, lambda err: err and self.ctx.toast(f"couldn't reach inkpad: {err}"))

    # ---- layouts sidebar ----
    def _sidebar(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=252,
                      hexpand=False)  # set, so the labels' hexpand doesn't widen the sidebar
        box.add_css_class("side")
        head = Gtk.Box(margin_start=18, margin_end=10, margin_top=12, margin_bottom=6)
        title = Gtk.Label(label="layouts", xalign=0, hexpand=True)
        title.add_css_class("sectiontitle")
        head.append(title)
        add = _icon_button("list-add-symbolic", "New layout", self._new_layout)
        add.add_css_class("circular")
        head.append(add)
        box.append(head)
        self.layout_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE,
                                       activate_on_single_click=False)
        self.layout_list.add_css_class("layoutlist")
        self.layout_list.connect("row-selected", self._layout_picked)
        self.layout_list.connect("row-activated", lambda _lb, row: self._go_live(row.lid))
        sc = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        sc.set_child(self.layout_list)
        box.append(sc)
        acts = Gtk.Box(spacing=2, margin_start=10, margin_end=10, margin_bottom=8, margin_top=6,
                       halign=Gtk.Align.CENTER)
        acts.append(_icon_button("edit-copy-symbolic", "Duplicate this layout", self._dup_layout))
        acts.append(_icon_button("document-edit-symbolic", "Rename this layout", self._rename_layout))
        acts.append(_icon_button("user-trash-symbolic", "Delete this layout", self._delete_layout))
        box.append(acts)
        self.thumbs: list[Canvas] = []
        return box

    def _fill_layouts(self) -> None:
        self._filling = True
        self.layout_list.remove_all()
        self.thumbs, self.layout_meta = [], {}
        cur, live = self.ctx.state.edited(), self.ctx.state.layout()
        for l in self.ctx.state.layouts:
            row = Gtk.ListBoxRow(tooltip_text="click to edit, double-click to put it on the output")
            row.lid = l.id
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
            ov = Gtk.Overlay()
            thumb = Canvas(self.ctx, editable=False, layout_id=l.id)
            thumb.set_size_request(216, 122)
            thumb.add_css_class("layoutthumb")
            self.thumbs.append(thumb)
            ov.set_child(thumb)
            if l.id == live.id:
                badge = Gtk.Label(label="live", halign=Gtk.Align.START, valign=Gtk.Align.START)
                badge.add_css_class("badge-live")
                ov.add_overlay(badge)
            else:
                go = Gtk.Button(icon_name="media-playback-start-symbolic", tooltip_text="Put this on the output",
                                halign=Gtk.Align.END, valign=Gtk.Align.END)
                go.add_css_class("golive")
                go.connect("clicked", lambda _b, lid=l.id: self._go_live(lid))
                ov.add_overlay(go)
            card.append(ov)
            line = Gtk.Box(spacing=6, margin_start=2, margin_end=2)
            nm = Gtk.Label(label=l.name, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
            nm.add_css_class("layoutname")
            line.append(nm)
            meta = Gtk.Label()
            meta.add_css_class("meta")
            self.layout_meta[l.id] = meta
            line.append(meta)
            card.append(line)
            row.set_child(card)
            self.layout_list.append(row)
            if l.id == cur.id:
                self.layout_list.select_row(row)
        self._filling = False
        self._layout_counts()
        self.live_name.set_label(live.name)
        self.crumb.set_label(cur.name)
        self.banner.set_title(f"editing “{GLib.markup_escape_text(cur.name)}”: "
                              f"the output still shows “{GLib.markup_escape_text(live.name)}”")
        self.banner.set_revealed(cur.id != live.id)

    def _layout_counts(self) -> None:
        for l in self.ctx.state.layouts:
            meta = self.layout_meta.get(l.id)
            if meta is not None:
                n = len(l.tiles)
                meta.set_label(f"{n} window{'s' if n != 1 else ''}")

    def _layout_picked(self, _lb, row) -> None:
        """Open a layout in the editor; the output keeps showing the live one."""
        if self._filling or row is None or row.lid == self.ctx.state.editing:
            return
        self.ctx.state.editing = row.lid
        self.ctx.layouts_changed()

    def _go_live(self, lid: str) -> None:
        self.ctx.state.current = self.ctx.state.editing = lid
        self.ctx.layouts_changed()

    def _new_layout(self) -> None:
        self.ctx.state.add_layout()
        self.ctx.layouts_changed()

    def _dup_layout(self) -> None:
        self.ctx.state.add_layout(copy_from=self.ctx.state.edited())
        self.ctx.layouts_changed()

    def _rename_layout(self) -> None:
        lay = self.ctx.state.edited()
        entry = Gtk.Entry(text=lay.name, activates_default=True)
        dlg = Adw.MessageDialog(transient_for=self, heading="Rename layout")
        dlg.set_extra_child(entry)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("ok", "Rename")
        dlg.set_default_response("ok")
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)

        def done(_d, resp):
            name = entry.get_text().strip()
            if resp == "ok" and name:
                lay.name = name
                self.ctx.layouts_changed()

        dlg.connect("response", done)
        dlg.present()

    def _delete_layout(self) -> None:
        if len(self.ctx.state.layouts) < 2:
            self.ctx.toast("that's the only layout")
            return
        lay = self.ctx.state.edited()
        dlg = Adw.MessageDialog(transient_for=self, heading=f"Delete “{lay.name}”?")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("delete", "Delete")
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

        def done(_d, resp):
            if resp == "delete":
                self.ctx.state.delete_layout(lay.id)
                self.ctx.layouts_changed()

        dlg.connect("response", done)
        dlg.present()

    # ---- main area: tile bar, preview, pool ----
    def _main(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)

        self.banner = Adw.Banner(button_label="put it live")
        self.banner.connect("button-clicked", lambda *_: self._go_live(self.ctx.state.edited().id))
        box.append(self.banner)

        bar = Gtk.Box(spacing=6)
        bar.add_css_class("editbar")
        self.crumb = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=24)
        self.crumb.add_css_class("crumb")
        bar.append(self.crumb)
        sep = Gtk.Label(label="/")
        sep.add_css_class("crumbsep")
        bar.append(sep)
        self.tile_label = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        bar.append(self.tile_label)

        def pill(widget, icon, label, tip):
            widget.set_child(Adw.ButtonContent(icon_name=icon, label=label))
            widget.set_tooltip_text(tip)
            widget.add_css_class("flat")
            widget.add_css_class("pillbtn")
            return widget

        self.trim_btn = pill(Gtk.ToggleButton(), "zoom-fit-best-symbolic", "trim bars",
                             "Trim black bars off this window's edges")
        self.trim_btn.connect("toggled", self._trim_toggled)
        places = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        pop = Gtk.Popover(child=places)
        for label, side in model.SIDES:
            b = Gtk.Button(label=label)
            b.add_css_class("flat")
            b.get_child().set_xalign(0)
            b.connect("clicked", lambda _b, sd=side: (pop.popdown(), self._place(sd)))
            places.append(b)
        place = pill(Gtk.MenuButton(popover=pop), "view-dual-symbolic", "place",
                     "Put this window against a side of the others, matching their height or width")
        front = pill(Gtk.Button(), "go-top-symbolic", "to front", "Bring to front")
        front.connect("clicked", lambda *_: self._front())
        remove = pill(Gtk.Button(), "user-trash-symbolic", "remove", "Remove from this layout (Delete)")
        remove.add_css_class("danger")
        remove.connect("clicked", lambda *_: self._remove())
        self.tile_btns = [self.trim_btn, place, front, remove]
        for b in self.tile_btns:
            bar.append(b)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL, margin_start=6, margin_end=6,
                                 margin_top=4, margin_bottom=4))
        self.tile_all_btn = pill(Gtk.Button(), "view-grid-symbolic", "tile all",
                                 "Tile every window on the stage, as big as they fit (T)")
        self.tile_all_btn.connect("clicked", lambda *_: self._tile_all())
        bar.append(self.tile_all_btn)
        box.append(bar)

        self.preview = Canvas(self.ctx, editable=True)
        self.ctx.canvases.append(self.preview)
        box.append(self.preview)

        strip = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        strip.add_css_class("poolstrip")
        pool_head = Gtk.Box(spacing=8)
        pool_head.add_css_class("poolhead")
        lbl = Gtk.Label(label="windows", xalign=0)
        lbl.add_css_class("sectiontitle")
        pool_head.append(lbl)
        self.pool_count = Gtk.Label(valign=Gtk.Align.CENTER)
        self.pool_count.add_css_class("count")
        pool_head.append(self.pool_count)
        tip = Gtk.Label(label="click to add · drag onto the stage · double-click a name to rename",
                        xalign=1, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        tip.add_css_class("hint")
        pool_head.append(tip)
        strip.append(pool_head)

        self.pool = Gtk.Box(spacing=12, margin_start=16, margin_end=16, margin_top=10, margin_bottom=14,
                            valign=Gtk.Align.START)
        sc = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER, height_request=196)
        sc.set_child(self.pool)
        wheel = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES)
        wheel.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def scrolled(c, dx, dy):
            # a mouse wheel only scrolls up/down: turn that into left/right for the strip
            adj = sc.get_hadjustment()
            step = 1 if c.get_unit() == Gdk.ScrollUnit.SURFACE else 80
            adj.set_value(adj.get_value() + (dx + dy) * step)
            return True

        wheel.connect("scroll", scrolled)
        sc.add_controller(wheel)
        strip.append(sc)
        box.append(strip)
        return box

    def _sync_tilebar(self) -> None:
        lay = self.ctx.state.edited()
        i = self.ctx.selected
        ok = 0 <= i < len(lay.tiles)
        self.tile_label.set_label(self.ctx.state.name_of(lay.tiles[i].src) if ok
                                  else "click a tile to select it")
        (self.tile_label.remove_css_class if ok else self.tile_label.add_css_class)("crumbdim")
        for b in self.tile_btns:
            b.set_sensitive(ok)
        self.tile_all_btn.set_sensitive(bool(lay.tiles))
        self._syncing = True
        self.trim_btn.set_active(ok and self.ctx.trimmed(lay.tiles[i].src))
        self._syncing = False

    def _trim_toggled(self, btn) -> None:
        lay, i = self._sel_tile()
        if i >= 0 and not getattr(self, "_syncing", False):
            self.ctx.set_trim(lay.tiles[i].src, btn.get_active())

    def _sel_tile(self):
        lay = self.ctx.state.edited()
        i = self.ctx.selected
        return (lay, i) if 0 <= i < len(lay.tiles) else (lay, -1)

    def _front(self) -> None:
        lay, i = self._sel_tile()
        if i >= 0:
            lay.tiles.append(lay.tiles.pop(i))
            self.ctx.select(len(lay.tiles) - 1)
            self.ctx.changed()

    def _place(self, side: str) -> None:
        lay, i = self._sel_tile()
        if i >= 0:
            t = lay.tiles[i]
            t.x, t.y, t.w, t.h = model.attach(lay, i, side, self.ctx.aspect_of(t))
            self.ctx.changed()

    def _tile_all(self) -> None:
        lay = self.ctx.state.edited()
        tiles = [lay.tiles[k] for k in model.reading_order(lay.tiles)]
        rects = model.tile_all([self.ctx.aspect_of(t) for t in tiles])
        for t, r in zip(tiles, rects):
            t.x, t.y, t.w, t.h = r
        self.ctx.changed()

    def _remove(self) -> None:
        lay, i = self._sel_tile()
        if i >= 0:
            lay.tiles.pop(i)
            self.ctx.select(-1)
            self.ctx.changed()

    def _key(self, _c, keyval, *_):
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace) and self.preview.has_focus():
            self._remove()
            return True
        if keyval in (Gdk.KEY_t, Gdk.KEY_T) and self.preview.has_focus():
            self._tile_all()
            return True
        return False

    def _mark_pool(self) -> None:
        """Ring the windows already on the edited layout; a red dot on the ones capturing."""
        on = {t.src for t in self.ctx.state.edited().tiles}
        for src, card in self.cards.items():
            (card.add_css_class if src in on else card.remove_css_class)("onstage")
            self.recdots[src].set_visible(src in self.ctx.streams)

    def _names_changed(self) -> None:
        for src, label in self.card_labels.items():
            name = self.ctx.state.name_of(src)
            if label.get_label() != name:
                label.set_label(name)
                label.set_tooltip_text(name + "\n(double-click to rename)")
        self._sync_tilebar()

    def _fill_hidden(self) -> None:
        while (c := self.hidden_list.get_first_child()) is not None:
            self.hidden_list.remove(c)
        hidden = [w for w in self.ctx.state.windows if w.hidden]
        self.hidden_btn.set_visible(bool(hidden))
        self.hidden_btn.set_label(f"hidden ({len(hidden)})")
        for w in hidden:
            b = Gtk.Button(label=w.label())
            b.add_css_class("flat")
            b.get_child().set_xalign(0)
            b.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            b.get_child().set_max_width_chars(40)
            b.connect("clicked", lambda _b, src=w.src: (self.hidden_btn.popdown(), self.ctx.unhide(src)))
            self.hidden_list.append(b)

    def _fill_pool(self) -> None:
        self._fill_hidden()
        self.cards, self.card_labels, self.recdots = {}, {}, {}
        while (c := self.pool.get_first_child()) is not None:
            self.pool.remove(c)
        srcs = [src for src in self.ctx.open if not self.ctx.state.window(src).hidden]
        self.pool_count.set_label(str(len(srcs)))
        if not srcs:
            empty = Gtk.Label(label="waiting for windows: anything you open shows up here",
                              hexpand=True, wrap=True)
            empty.add_css_class("hint")
            self.pool.append(empty)
            return
        for src in srcs:
            self.cards[src] = self._card(src)
            self.pool.append(self.cards[src])
        self._mark_pool()

    def _card(self, src: str) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=212, hexpand=False)
        card.add_css_class("poolcard")
        ov = Gtk.Overlay()
        pic = Preview(self.ctx.paintable(src), 212, 119)
        pic.add_css_class("cardpic")
        ov.set_child(pic)
        rec = Gtk.Box(halign=Gtk.Align.START, valign=Gtk.Align.START, visible=src in self.ctx.streams,
                      tooltip_text="capturing: it's on a layout")
        rec.add_css_class("recdot")
        ov.add_overlay(rec)
        self.recdots[src] = rec
        acts = Gtk.Box(spacing=4, halign=Gtk.Align.END, valign=Gtk.Align.START)
        acts.add_css_class("cardactions")
        add = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Add to this layout, on the right")
        add.connect("clicked", lambda *_: self._add_tile(src))
        hide = Gtk.Button(icon_name="view-conceal-symbolic", tooltip_text="Hide this window from the pool")
        hide.connect("clicked", lambda *_: self.ctx.hide(src))
        acts.append(add)
        acts.append(hide)
        ov.add_overlay(acts)
        card.append(ov)

        drag = Gtk.DragSource(actions=Gdk.DragAction.COPY)

        def prepare(*_):
            v = GObject.Value()
            v.init(GObject.TYPE_STRING)
            v.set_string(src)
            return Gdk.ContentProvider.new_for_value(v)

        drag.connect("prepare", prepare)
        drag.connect("drag-begin", lambda s, _d: s.set_icon(Gtk.WidgetPaintable.new(pic), 0, 0))
        pic.add_controller(drag)
        click = Gtk.GestureClick()
        click.connect("released", lambda *_: self._pick_card(src))
        pic.add_controller(click)
        pic.set_cursor_from_name("pointer")

        name = Gtk.Label(label=self.ctx.state.name_of(src), xalign=0, hexpand=True,
                         ellipsize=Pango.EllipsizeMode.END, width_chars=1, max_width_chars=1,
                         tooltip_text=self.ctx.state.name_of(src) + "\n(double-click to rename)")
        name.add_css_class("cardname")
        dbl = Gtk.GestureClick()
        dbl.connect("pressed", lambda _g, n, *_: n == 2 and self._rename_card(name, src))
        name.add_controller(dbl)
        self.card_labels[src] = name
        card.append(name)
        return card

    def _rename_card(self, label: Gtk.Label, src: str) -> None:
        entry = Gtk.Entry(text=self.ctx.state.name_of(src), width_chars=24)
        pop = Gtk.Popover(child=entry)
        pop.set_parent(label)

        def done(*_):
            self.ctx.state.rename(src, entry.get_text().strip() or "window")
            pop.popdown()
            self.ctx.changed()
            self._fill_pool()
            self._sync_tilebar()

        entry.connect("activate", done)
        pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
        pop.popup()
        entry.grab_focus()

    def _pick_card(self, src: str) -> None:
        tiles = self.ctx.state.edited().tiles
        on = [i for i, t in enumerate(tiles) if t.src == src]
        if on:
            self.ctx.select(on[-1])
        else:
            self._add_tile(src)

    def _add_tile(self, src: str) -> None:
        lay = self.ctx.state.edited()
        p = self.ctx.paintables.get(src)
        lay.tiles.append(model.Tile(src, 0, 0, 1, 1))
        t = lay.tiles[-1]  # goes on the right of what's there, just as tall
        t.x, t.y, t.w, t.h = model.attach(lay, len(lay.tiles) - 1, "right",
                                          p.aspect() if p else 16 / 9)
        self.ctx.select(len(lay.tiles) - 1)
        self.ctx.changed()


# ---------------------------------------------------------------- app

class MosaicApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.ctx: Ctx | None = None
        self.control: ControlWindow | None = None

    def do_activate(self) -> None:
        if self.control:
            self.control.present()
            return
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.PREFER_DARK)
        # window icon straight from the repo, so it shows even without ./install.sh
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(DATA_DIR)
        Gtk.Window.set_default_icon_name(APP_ID)
        self.ctx = Ctx()
        output = OutputWindow(self, self.ctx)
        self.control = ControlWindow(self, self.ctx, output)
        self.control.connect("close-request", lambda *_: self.quit() or False)
        output.present()
        self.control.present()
        self.ctx.start_polling()

    def do_shutdown(self) -> None:
        if self.ctx:
            self.ctx.shutdown()
        Adw.Application.do_shutdown(self)


def main() -> int:
    return MosaicApp().run(sys.argv)
