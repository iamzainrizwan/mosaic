"""The stage (the box around a layout's tiles), drawn scaled-to-fit.

Used twice: read-only in the output window (what you share) and editable in
the control window (drag to move, bottom-right corner to resize, drop a window
from the pool onto it to add it).
"""
from __future__ import annotations

import os

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GObject, Graphene, Gsk, Gtk, Pango  # noqa: E402

from . import model  # noqa: E402


def _rgba(s: str) -> Gdk.RGBA:
    c = Gdk.RGBA()
    c.parse(s)
    return c


BLACK, ACCENT = _rgba("#000000"), _rgba("#78aeff")  # ACCENT: only if the theme has no accent_color
LABEL_BG, LABEL_FG = _rgba("rgba(0,0,0,0.65)"), _rgba("#e8e9ec")
HANDLE = 16  # widget px
LOGO_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data",
                         "io.github.iamzainrizwan.mosaic.svg")
_logo = None


def logo() -> Gdk.Texture | None:
    global _logo
    if _logo is None:
        try:
            _logo = Gdk.Texture.new_from_filename(LOGO_FILE)
        except Exception:  # noqa: BLE001  (missing file or no svg loader: just skip the logo)
            _logo = False
    return _logo or None


def _rect(x, y, w, h) -> Graphene.Rect:
    r = Graphene.Rect()
    r.init(x, y, w, h)
    return r


def _pt(x, y) -> Graphene.Point:
    p = Graphene.Point()
    p.init(x, y)
    return p


def _theme(widget: Gtk.Widget, name: str, fallback: Gdk.RGBA) -> Gdk.RGBA:
    """A named colour from the GTK theme (accent_color etc.), so the canvas matches it."""
    try:
        ok, c = widget.get_style_context().lookup_color(name)
        return c if ok else fallback
    except Exception:  # noqa: BLE001  (lookup_color is deprecated; keep working without it)
        return fallback


def _alpha(c: Gdk.RGBA, a: float) -> Gdk.RGBA:
    out = c.copy()
    out.alpha = c.alpha * a
    return out


def _round(x, y, w, h, r) -> Gsk.RoundedRect:
    rr = Gsk.RoundedRect()
    rr.init_from_rect(_rect(x, y, w, h), r)
    return rr


class Canvas(Gtk.Widget):
    """editable: the editor. Otherwise the output window, or (layout_id given) a small
    preview of one layout for the sidebar, drawn without the desk around it."""

    def __init__(self, ctx, editable: bool, layout_id: str | None = None) -> None:
        super().__init__()
        self.ctx = ctx
        self.editable = editable
        self.layout_id = layout_id
        self.set_overflow(Gtk.Overflow.HIDDEN)
        if layout_id is None:
            self.set_hexpand(True)
            self.set_vexpand(True)
            self.set_size_request(320, 180)
        self._frozen = None  # view kept still while a tile is dragged
        if editable:
            self._setup_editing()

    def lay(self) -> model.Layout:
        """The editor shows the layout being edited, the output the live one."""
        if self.layout_id is not None:
            return next((l for l in self.ctx.state.layouts if l.id == self.layout_id), self.ctx.state.layout())
        return self.ctx.state.edited() if self.editable else self.ctx.state.layout()

    # ---- geometry ----
    def view(self) -> tuple[float, float, float, float]:
        """The canvas area shown: the stage, plus room around it in the editor to drag into."""
        if self._frozen:
            return self._frozen
        x, y, w, h = self.lay().bounds()
        if not self.editable:
            return x, y, w, h
        m = max(w, h) * 0.12
        return x - m, y - m, w + 2 * m, h + 2 * m

    def geom(self) -> tuple[float, float, float]:
        """Scale and widget position of canvas (0, 0)."""
        W, H = self.get_width(), self.get_height()
        vx, vy, vw, vh = self.view()
        pad = 16 if self.editable else 0
        s = max(1e-4, min((W - 2 * pad) / vw, (H - 2 * pad) / vh))
        return s, (W - vw * s) / 2 - vx * s, (H - vh * s) / 2 - vy * s

    def to_canvas(self, x: float, y: float) -> tuple[float, float]:
        s, ox, oy = self.geom()
        return (x - ox) / s, (y - oy) / s

    # ---- drawing ----
    def do_snapshot(self, snap: Gtk.Snapshot) -> None:
        W, H = self.get_width(), self.get_height()
        s, ox, oy = self.geom()
        lay = self.lay()
        bx, by, bw, bh = lay.bounds()
        sx, sy, sw, sh = ox + bx * s, oy + by * s, bw * s, bh * s
        if self.editable:
            self._desk(snap, W, H)
            snap.append_outset_shadow(_round(sx, sy, sw, sh, 0), _alpha(BLACK, 0.55), 0, 6, 0, 24)
        elif self.layout_id is None:
            snap.append_color(BLACK, _rect(0, 0, W, H))
        snap.append_color(BLACK, _rect(sx, sy, sw, sh))
        if self.editable:
            fg = self.get_color()
            snap.append_border(_round(sx - 1, sy - 1, sw + 2, sh + 2, 0), [1] * 4, [_alpha(fg, 0.12)] * 4)
        if not lay.tiles and self.layout_id is None:
            self._empty(snap, sx, sy, sw, sh)
        snap.push_clip(_rect(0, 0, W, H))
        for i, t in enumerate(lay.tiles):
            x, y, w, h = ox + t.x * s, oy + t.y * s, t.w * s, t.h * s
            p = self.ctx.paintables.get(t.src)  # live frames, or a thumbnail while it starts
            tex = p.tex if p and t.src in self.ctx.open else None  # a closed window shows nothing
            if tex is not None:
                dx, dy, dw, dh = model.fit_contain(*p.size(), w, h)
                snap.save()
                snap.translate(_pt(x + dx, y + dy))
                p.snapshot(snap, dw, dh)
                snap.restore()
            elif self.editable or self.layout_id is not None:
                snap.append_color(_alpha(self.get_color(), 0.08), _rect(x, y, w, h))
            if self.editable:
                self._chrome(snap, i, t, x, y, w, h)
        if self.layout_id is None:
            self._ink(snap, lay, sx, sy, sw, sh)
        snap.pop()

    def _desk(self, snap, W, H) -> None:
        """The editor's background: a faint dot grid, so the stage reads as a sheet on it."""
        step = 22  # one cell, repeated by the GPU (no per-dot work in python)
        snap.push_repeat(_rect(0, 0, W, H), _rect(0, 0, step, step))
        snap.append_color(_alpha(self.get_color(), 0.09), _rect(step / 2, step / 2, 1.5, 1.5))
        snap.pop()

    def _ink(self, snap, lay, x, y, w, h) -> None:
        """iPad ink from inkpad over the stage (see ink.py), rendered at real pixels."""
        ink = getattr(self.ctx, "ink", None)
        if ink is None:
            return
        native = self.get_native()
        surface = native.get_surface() if native else None
        k = surface.get_scale() if surface is not None else 1.0
        tex = ink.texture(id(self), lay.id, round(w * k), round(h * k))
        if tex is not None:
            snap.append_texture(tex, _rect(x, y, w, h))

    def _empty(self, snap, x, y, w, h) -> None:
        """mosaic logo (plus a hint in the editor) while the layout has no tiles."""
        tex = logo()
        size = min(w, h) * 0.22
        cy = y + h / 2 - (size * 0.15 if self.editable else 0)
        if tex is not None:
            snap.save()
            snap.translate(_pt(x + (w - size) / 2, cy - size / 2))
            tex.snapshot(snap, size, size)
            snap.restore()
        if self.editable:
            lay = self.create_pango_layout("drag a window here from below, or click its +")
            lw, lh = lay.get_pixel_size()
            snap.save()
            snap.translate(_pt(x + (w - lw) / 2, cy + size / 2 + 12))
            snap.append_layout(lay, _alpha(self.get_color(), 0.5))
            snap.restore()

    def _chrome(self, snap, i, t, x, y, w, h) -> None:
        sel = i == self.ctx.selected
        accent = _theme(self, "accent_color", ACCENT)
        fg = self.get_color()
        if sel:
            snap.append_border(_round(x - 1, y - 1, w + 2, h + 2, 2), [2] * 4, [accent] * 4)
        else:
            snap.append_border(_round(x, y, w, h, 0), [1] * 4, [_alpha(fg, 0.16)] * 4)
        closed = t.src not in self.ctx.open
        lay = self.create_pango_layout(self.ctx.state.name_of(t.src) + ("  · closed" if closed else ""))
        lay.set_font_description(Pango.FontDescription.from_string("Sans 9"))
        lay.set_width(max(1, int(w - 36)) * Pango.SCALE)  # long titles stop at the tile's edge
        lay.set_ellipsize(Pango.EllipsizeMode.END)
        lw, lh = lay.get_pixel_size()
        if w > 60 and h > lh + 16:
            pill = _round(x + 8, y + 8, lw + 16, lh + 8, (lh + 8) / 2)
            snap.push_rounded_clip(pill)
            snap.append_color(accent if sel else LABEL_BG, pill.bounds)
            snap.pop()
            snap.save()
            snap.translate(_pt(x + 16, y + 12))
            snap.append_layout(lay, _theme(self, "accent_fg_color", LABEL_FG) if sel else LABEL_FG)
            snap.restore()
        if sel:  # resize handle: a dot on the corner
            r = HANDLE / 2.4
            dot = _round(x + w - r, y + h - r, 2 * r, 2 * r, r)
            snap.push_rounded_clip(dot)
            snap.append_color(accent, dot.bounds)
            snap.pop()
            snap.append_border(dot, [2] * 4, [_rgba("#ffffff")] * 4)

    # ---- editing ----
    def _setup_editing(self) -> None:
        self.set_focusable(True)
        self._drag = None
        g = Gtk.GestureDrag()
        g.connect("drag-begin", self._begin)
        g.connect("drag-update", self._update)
        g.connect("drag-end", self._end)
        self.add_controller(g)
        m = Gtk.EventControllerMotion()
        m.connect("motion", self._hover)
        self.add_controller(m)
        d = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY)
        d.connect("drop", self._drop)
        self.add_controller(d)

    def _corner(self, t: model.Tile, x: float, y: float) -> bool:
        s, ox, oy = self.geom()
        return abs(ox + (t.x + t.w) * s - x) < HANDLE and abs(oy + (t.y + t.h) * s - y) < HANDLE

    def _pick(self, x: float, y: float) -> tuple[int, str]:
        lay = self.lay()
        sel = self.ctx.selected
        if 0 <= sel < len(lay.tiles) and self._corner(lay.tiles[sel], x, y):
            return sel, "resize"
        i = lay.hit(*self.to_canvas(x, y))
        if i >= 0 and self._corner(lay.tiles[i], x, y):
            return i, "resize"
        return i, "move"

    def _hover(self, _c, x, y) -> None:
        i, mode = self._pick(x, y)
        self.set_cursor_from_name(None if i < 0 else ("se-resize" if mode == "resize" else "move"))

    def _begin(self, _g, x, y) -> None:
        self.grab_focus()
        i, mode = self._pick(x, y)
        self.ctx.select(i)
        if i < 0:
            self._drag = None
            return
        t = self.lay().tiles[i]
        self._drag = (i, mode, t.x, t.y, t.w, t.h)
        self._frozen = self.view()  # the stage changes shape as the tile moves: hold the view

    def _update(self, _g, dx, dy) -> None:
        if not self._drag:
            return
        i, mode, x0, y0, w0, h0 = self._drag
        s = self.geom()[0]
        lay = self.lay()
        if i >= len(lay.tiles):
            return
        t = lay.tiles[i]
        if mode == "move":
            t.x, t.y = model.snap_move(lay, i, x0 + dx / s, y0 + dy / s)
        else:
            t.w, t.h = model.snap_resize(lay, i, w0 + dx / s, w0 / h0)
        self.ctx.changed(save=False)

    def _end(self, *_):
        self._frozen = None
        if self._drag:
            self._drag = None
            self.ctx.changed()

    def _drop(self, _t, value, x, y) -> bool:
        src = str(value)
        lay = self.lay()
        cx, cy = self.to_canvas(x, y)
        p = self.ctx.paintables.get(src)
        aspect = p.aspect() if p else 16 / 9
        lay.tiles.append(model.Tile(src, *model.place_new(lay, aspect, cx, cy)))
        i = len(lay.tiles) - 1
        t = lay.tiles[i]
        t.x, t.y = model.snap_move(lay, i, t.x, t.y, thr=model.SNAP * 4)
        self.ctx.select(i)
        self.ctx.changed()
        return True


def render_stage(ctx, lay: model.Layout, renderer: Gsk.Renderer, max_side: int = 1600) -> Gdk.Texture:
    """The layout's stage as a texture, no ink or chrome, at most max_side px a side:
    the snapshot that goes to the iPad."""
    bx, by, bw, bh = lay.bounds()
    k = min(1.0, max_side / bw, max_side / bh)
    W, H = max(1, round(bw * k)), max(1, round(bh * k))
    snap = Gtk.Snapshot()
    snap.append_color(BLACK, _rect(0, 0, W, H))
    for t in lay.tiles:
        p = ctx.paintables.get(t.src)
        if p is None or p.tex is None or t.src not in ctx.open:
            continue
        x, y, w, h = (t.x - bx) * k, (t.y - by) * k, t.w * k, t.h * k
        dx, dy, dw, dh = model.fit_contain(*p.size(), w, h)
        snap.save()
        snap.translate(_pt(x + dx, y + dy))
        p.snapshot(snap, dw, dh)
        snap.restore()
    return renderer.render_texture(snap.to_node(), _rect(0, 0, W, H))
