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
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from . import model  # noqa: E402
from .canvas import Canvas  # noqa: E402
from .live import Stream, pixbuf_grey  # noqa: E402
from .portal import ScreenCast  # noqa: E402

APP_ID = "io.github.iamzainrizwan.mosaic"
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


PORTAL_LOG = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "mosaic", "portal.log")


def title_of(props: dict) -> str:
    """A window name from the portal's stream props, if GNOME ever sends one."""
    for key in ("title", "window_title", "name", "app_name", "app_id"):
        v = props.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def open_windows(thumbs: bool = False) -> list[dict]:
    """Open windows from the mosaic-windows shell extension ([] if it isn't enabled)."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        v = bus.call_sync("org.gnome.Shell", "/io/github/iamzainrizwan/Mosaic",
                          "io.github.iamzainrizwan.Mosaic",
                          "GetWindowsWithThumbs" if thumbs else "GetWindows", None,
                          GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 3000, None)
        return json.loads(v.unpack()[0])
    except (GLib.Error, ValueError):
        return []


def log_portal_reply(streams, restoring: bool) -> None:
    """Record exactly what the portal hands back per stream (to see what naming info exists)."""
    entry = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "restoring": restoring,
             "streams": [{"node_id": n, "props": p} for n, p in streams]}
    line = json.dumps(entry, default=repr)
    print("portal reply:", line, file=sys.stderr)
    try:
        os.makedirs(os.path.dirname(PORTAL_LOG), exist_ok=True)
        with open(PORTAL_LOG, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass

CSS = """
.poolcard { padding: 8px; border-radius: 10px; background: alpha(currentColor, 0.06); }
.poolcard picture { border-radius: 6px; background: black; }
.poolcard.onstage { box-shadow: inset 0 0 0 2px @accent_color; }
.tilebar { padding: 4px 8px; }
.hint { opacity: 0.6; }
"""


class Ctx:
    """Shared app state the widgets read from and report changes to."""

    def __init__(self) -> None:
        self.state = model.State.load()
        self.streams: dict[str, Stream] = {}
        self.casts: dict[str, ScreenCast] = {}
        self.selected = -1
        self.canvases: list[Canvas] = []
        self.on_select = []   # callbacks()
        self.on_pool = []     # callbacks()
        self.on_layouts = []  # callbacks()
        self.on_stage = []    # callbacks(), after a saved change that may reshape the stage
        self.toast = lambda msg: print(msg, file=sys.stderr)
        GLib.timeout_add_seconds(5, self._refresh_thumbs)

    def update_activity(self) -> None:
        """Only windows on the current layout capture at full rate; the rest pause."""
        on_stage = {t.src for t in self.state.layout().tiles}
        for src, st in self.streams.items():
            st.set_active(src in on_stage)

    def _refresh_thumbs(self) -> bool:
        for st in self.streams.values():
            if not st.active:
                st.snapshot()
        return GLib.SOURCE_CONTINUE

    def redraw(self) -> None:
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

    # ---- capture sessions ----
    def start_session(self, sess: model.Session, restoring: bool) -> None:
        cast = ScreenCast()
        self.casts[sess.id] = cast

        def ready(streams, open_remote, token):
            sess.token = token or sess.token
            log_portal_reply(streams, restoring)
            unnamed = []
            for i, (node_id, props) in enumerate(streams):
                while len(sess.names) <= i:
                    title = title_of(props)
                    sess.names.append(title or f"window {self.state.next_window_number()}")
                    if not title:
                        unnamed.append(sess.src_id(len(sess.names) - 1))
                if i in sess.hidden:
                    continue
                try:
                    fd = open_remote()  # one pipewire connection per window
                except GLib.Error as e:
                    self.toast(f"couldn't open {sess.names[i]}: {e.message}")
                    continue
                st = Stream(sess.src_id(i), fd, node_id, props.get("size"))
                os.close(fd)
                st.set_trim(i in sess.trim)
                st.connect("frame", self._on_frame)
                st.connect("ended", self._on_ended)
                self.streams[st.src_id] = st
            if sess not in self.state.sessions:
                self.state.sessions.append(sess)
            self.state.save()
            self.pool_changed()
            if unnamed:
                self._name_when_ready(unnamed)

        def fail(msg, cancelled):
            if restoring and cancelled:  # picker came up instead of a silent restore: give up on it
                return self._drop_session(sess)
            self.casts.pop(sess.id, None)
            what = ", ".join(sess.names) or "those windows"
            self.toast(f"couldn't reconnect {what}: add them again" if restoring else msg)

        cast.start(sess.token if restoring else "", ready, fail)

    def add_windows(self) -> None:
        self.start_session(model.Session(), restoring=False)

    def restore_all(self) -> None:
        """Reconnect saved sessions. Silent when GNOME still recognises the windows;
        otherwise the picker shows, and cancelling it drops that session."""
        for sess in list(self.state.sessions):
            if sess.token:
                self.start_session(sess, restoring=True)

    def _drop_session(self, sess: model.Session) -> None:
        cast = self.casts.pop(sess.id, None)
        if cast:
            cast.close()
        if sess in self.state.sessions:
            self.state.sessions.remove(sess)
        self.state.save()

    def _drop_if_dead(self, sid: str) -> None:
        """Forget a session once none of its windows are captured any more."""
        sess = self.state.session(sid)
        if sess and all(sess.src_id(k) not in self.streams for k in range(len(sess.names))):
            self._drop_session(sess)

    def trimmed(self, src: str) -> bool:
        sid, _, i = src.partition(":")
        sess = self.state.session(sid)
        return bool(sess and i.isdigit() and int(i) in sess.trim)

    def set_trim(self, src: str, on: bool) -> None:
        """Turn black-bar trimming on or off for one window (remembered across restarts)."""
        sid, _, i = src.partition(":")
        sess = self.state.session(sid)
        if not sess or not i.isdigit() or (int(i) in sess.trim) == on:
            return
        if on:
            sess.trim.append(int(i))
        else:
            sess.trim.remove(int(i))
        st = self.streams.get(src)
        if st:
            st.set_trim(on)
        self.state.save()

    def aspect_of(self, t: model.Tile) -> float:
        st = self.streams.get(t.src)
        return st.paintable.aspect() if st and st.paintable.tex is not None else t.w / t.h

    def forget(self, src: str) -> None:
        st = self.streams.pop(src, None)
        if st:
            st.stop()
        sid, _, i = src.partition(":")
        sess = self.state.session(sid)
        if sess and i.isdigit() and int(i) not in sess.hidden:
            sess.hidden.append(int(i))
            self._drop_if_dead(sid)
        self.state.save()
        self.pool_changed()

    def _name_when_ready(self, srcs: list[str], tries: int = 0) -> bool:
        """Once the new captures have a frame, match them to open windows by how they look."""
        live = [s for s in srcs if s in self.streams]
        waiting = [s for s in live if self.streams[s].paintable.tex is None]
        if waiting and tries < 12:  # up to ~6s for first frames
            GLib.timeout_add(500, self._name_when_ready, srcs, tries + 1)
            return GLib.SOURCE_REMOVE
        try:
            frames = {s: self.streams[s].grey_thumb(model.THUMB_W, model.THUMB_H) for s in live}
            frames = {s: f for s, f in frames.items() if f}
            thumbs = []
            for w in open_windows(thumbs=True):
                path, name = w.get("thumb"), (w.get("title") or w.get("app") or "").strip()
                if path and name and w.get("app_id") != f"{APP_ID}.desktop":
                    thumbs.append((name, pixbuf_grey(GdkPixbuf.Pixbuf.new_from_file_at_scale(
                        path, model.THUMB_W, model.THUMB_H, False))))
            names = model.match_by_look(frames, thumbs)
        except (GLib.Error, ValueError, TypeError) as e:
            print("naming by look failed:", e, file=sys.stderr)
            return GLib.SOURCE_REMOVE
        for src, name in names.items():
            if self.state.name_of(src).startswith("window "):  # don't clobber a rename
                self.state.rename(src, name)
        if names:
            self.state.save()
            self.pool_changed()
        return GLib.SOURCE_REMOVE

    def _on_frame(self, st: Stream) -> None:
        tiles = [t for t in self.state.layout().tiles if t.src == st.src_id]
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
        self.streams.pop(st.src_id, None)
        self.toast(f"{self.state.name_of(st.src_id)} was closed")
        self._drop_if_dead(st.src_id.partition(":")[0])
        self.pool_changed()


# ---------------------------------------------------------------- output window

OUTPUT_SIZES = {"1080": (1920, 1080), "720": (1280, 720)}
OUTPUT_LABELS = [("1080", "Output 1920×1080"), ("720", "Output 1280×720"), ("full", "Output fullscreen")]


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

def _icon_button(icon: str, tip: str, cb) -> Gtk.Button:
    b = Gtk.Button(icon_name=icon, tooltip_text=tip)
    b.add_css_class("flat")
    b.connect("clicked", lambda *_: cb())
    return b


class ControlWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, ctx: Ctx, output: OutputWindow) -> None:
        super().__init__(application=app, title="mosaic")
        self.ctx, self.output = ctx, output
        self.set_default_size(1200, 800)

        self.toasts = Adw.ToastOverlay()
        ctx.toast = lambda msg: self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(msg)))

        header = Adw.HeaderBar()
        add = Gtk.Button(label="Add windows", tooltip_text="Pick one or more windows to capture")
        add.add_css_class("suggested-action")
        add.connect("clicked", lambda *_: ctx.add_windows())
        header.pack_start(add)
        header.pack_end(_icon_button("video-display-symbolic", "Show the output window (share that one)",
                                     output.present))
        sizes = Gtk.DropDown.new_from_strings([label for _k, label in OUTPUT_LABELS])
        sizes.set_tooltip_text("Size of the output window you share: smaller = lighter on Meet")
        keys_ = [k for k, _l in OUTPUT_LABELS]
        sizes.set_selected(keys_.index(ctx.state.output) if ctx.state.output in keys_ else 0)

        def size_picked(dd, _p):
            ctx.state.output = keys_[dd.get_selected()]
            ctx.state.save()
            output.apply_size(ctx.state.output)
            output.present()

        sizes.connect("notify::selected", size_picked)
        header.pack_end(sizes)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        body.append(self._sidebar())
        body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        body.append(self._main())

        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(body)
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)

        ctx.on_layouts.append(self._fill_layouts)
        ctx.on_pool.append(self._fill_pool)
        ctx.on_select.append(self._sync_tilebar)
        ctx.on_stage.append(self._mark_pool)
        self._fill_layouts()
        self._fill_pool()
        self._sync_tilebar()

    # ---- layouts sidebar ----
    def _sidebar(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=220)
        title = Gtk.Label(label="Layouts", xalign=0, margin_start=14, margin_top=12, margin_bottom=6)
        title.add_css_class("heading")
        box.append(title)
        self.layout_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.layout_list.add_css_class("navigation-sidebar")
        self.layout_list.connect("row-selected", self._layout_picked)
        sc = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        sc.set_child(self.layout_list)
        box.append(sc)
        acts = Gtk.Box(spacing=2, margin_start=6, margin_end=6, margin_bottom=6, margin_top=6)
        acts.append(_icon_button("list-add-symbolic", "New layout", self._new_layout))
        acts.append(_icon_button("edit-copy-symbolic", "Duplicate layout", self._dup_layout))
        acts.append(_icon_button("document-edit-symbolic", "Rename layout", self._rename_layout))
        acts.append(_icon_button("user-trash-symbolic", "Delete layout", self._delete_layout))
        box.append(acts)
        return box

    def _fill_layouts(self) -> None:
        self._filling = True
        self.layout_list.remove_all()
        cur = self.ctx.state.layout()
        for l in self.ctx.state.layouts:
            row = Gtk.ListBoxRow()
            row.lid = l.id
            row.set_child(Gtk.Label(label=l.name, xalign=0, ellipsize=Pango.EllipsizeMode.END, margin_start=6, margin_top=6,
                                    margin_bottom=6))
            self.layout_list.append(row)
            if l.id == cur.id:
                self.layout_list.select_row(row)
        self._filling = False

    def _layout_picked(self, _lb, row) -> None:
        if self._filling or row is None or row.lid == self.ctx.state.current:
            return
        self.ctx.state.current = row.lid
        self.ctx.layouts_changed()

    def _new_layout(self) -> None:
        self.ctx.state.add_layout()
        self.ctx.layouts_changed()

    def _dup_layout(self) -> None:
        self.ctx.state.add_layout(copy_from=self.ctx.state.layout())
        self.ctx.layouts_changed()

    def _rename_layout(self) -> None:
        lay = self.ctx.state.layout()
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
        lay = self.ctx.state.layout()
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

        bar = Gtk.Box(spacing=4)
        bar.add_css_class("tilebar")
        self.tile_label = Gtk.Label(xalign=0, hexpand=True)
        self.tile_label.add_css_class("hint")
        bar.append(self.tile_label)
        self.trim_btn = Gtk.ToggleButton(icon_name="zoom-fit-best-symbolic",
                                         tooltip_text="Trim black bars off this window's edges")
        self.trim_btn.add_css_class("flat")
        self.trim_btn.connect("toggled", self._trim_toggled)

        places = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        pop = Gtk.Popover(child=places)
        for label, side in model.SIDES:
            b = Gtk.Button(label=label)
            b.add_css_class("flat")
            b.get_child().set_xalign(0)
            b.connect("clicked", lambda _b, sd=side: (pop.popdown(), self._place(sd)))
            places.append(b)
        place = Gtk.MenuButton(icon_name="view-dual-symbolic", popover=pop,
                               tooltip_text="Put this window against a side of the others, matching their height or width")
        place.add_css_class("flat")

        self.tile_btns = [
            self.trim_btn,
            place,
            _icon_button("go-top-symbolic", "Bring to front", self._front),
            _icon_button("window-close-symbolic", "Remove from this layout (Delete)", self._remove),
        ]
        for b in self.tile_btns:
            bar.append(b)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL, margin_start=4, margin_end=4))
        self.tile_all_btn = _icon_button("view-grid-symbolic",
                                         "Tile every window on the stage, as big as they fit (T)",
                                         self._tile_all)
        bar.append(self.tile_all_btn)
        box.append(bar)

        self.preview = Canvas(self.ctx, editable=True)
        self.ctx.canvases.append(self.preview)
        box.append(self.preview)

        pool_head = Gtk.Box(margin_start=14, margin_end=14, margin_top=8)
        lbl = Gtk.Label(label="Windows", xalign=0, hexpand=True)
        lbl.add_css_class("heading")
        pool_head.append(lbl)
        tip = Gtk.Label(label="click to add on the right (or select it), drag to drop it anywhere")
        tip.add_css_class("hint")
        pool_head.append(tip)
        box.append(pool_head)

        self.pool = Gtk.Box(spacing=10, margin_start=12, margin_end=12, margin_top=8, margin_bottom=12)
        sc = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER, height_request=170)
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
        box.append(sc)
        return box

    def _sync_tilebar(self) -> None:
        lay = self.ctx.state.layout()
        i = self.ctx.selected
        ok = 0 <= i < len(lay.tiles)
        self.tile_label.set_label(self.ctx.state.name_of(lay.tiles[i].src) if ok
                                  else "click a tile to select it")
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
        lay = self.ctx.state.layout()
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
        lay = self.ctx.state.layout()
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
        """Highlight the windows already on the current layout."""
        on = {t.src for t in self.ctx.state.layout().tiles}
        for src, card in self.cards.items():
            (card.add_css_class if src in on else card.remove_css_class)("onstage")

    def _fill_pool(self) -> None:
        self.cards = {}
        while (c := self.pool.get_first_child()) is not None:
            self.pool.remove(c)
        if not self.ctx.streams:
            empty = Gtk.Label(label="No windows yet. Open your apps, press “Add windows” and tick the ones you want.",
                              hexpand=True, wrap=True)
            empty.add_css_class("hint")
            self.pool.append(empty)
            return
        for src, st in self.ctx.streams.items():
            self.cards[src] = self._card(src, st)
            self.pool.append(self.cards[src])
        self._mark_pool()

    def _card(self, src: str, st: Stream) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, width_request=192, hexpand=False)
        card.add_css_class("poolcard")
        pic = Gtk.Picture(paintable=st.paintable, content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True,
                          width_request=176, height_request=99)
        card.append(pic)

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

        row = Gtk.Box(spacing=2)
        name = Gtk.Label(label=self.ctx.state.name_of(src), xalign=0, hexpand=True,
                         ellipsize=Pango.EllipsizeMode.END, width_chars=1, max_width_chars=1,
                         tooltip_text=self.ctx.state.name_of(src) + "\n(double-click to rename)")
        dbl = Gtk.GestureClick()
        dbl.connect("pressed", lambda _g, n, *_: n == 2 and self._rename_card(name, src))
        name.add_controller(dbl)
        row.append(name)
        row.append(_icon_button("list-add-symbolic", "Add to this layout, on the right", lambda: self._add_tile(src)))
        row.append(_icon_button("window-close-symbolic", "Stop capturing this window",
                                lambda: self.ctx.forget(src)))
        card.append(row)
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
        tiles = self.ctx.state.layout().tiles
        on = [i for i, t in enumerate(tiles) if t.src == src]
        if on:
            self.ctx.select(on[-1])
        else:
            self._add_tile(src)

    def _add_tile(self, src: str) -> None:
        lay = self.ctx.state.layout()
        st = self.ctx.streams.get(src)
        lay.tiles.append(model.Tile(src, 0, 0, 1, 1))
        t = lay.tiles[-1]  # goes on the right of what's there, just as tall
        t.x, t.y, t.w, t.h = model.attach(lay, len(lay.tiles) - 1, "right",
                                          st.paintable.aspect() if st else 16 / 9)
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
        self.ctx.restore_all()

    def do_shutdown(self) -> None:
        if self.ctx:
            for st in self.ctx.streams.values():
                st.stop()
        Adw.Application.do_shutdown(self)


def main() -> int:
    return MosaicApp().run(sys.argv)
