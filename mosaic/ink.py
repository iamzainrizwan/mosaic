"""iPad ink from inkpad, drawn over the stage.

Each layout has its own inkpad page ("mosaic-<layout id>"). "send to ipad" posts a
snapshot of the live stage to inkpad's /screen, which makes it that page's background;
whatever is written over it on the iPad streams back here over inkpad's /events and is
drawn on top of the tiles, so the screenshare shows it. Page coordinates map onto the
stage through the snapshot's rectangle on the page (its `img`).

Network work runs on a background thread; everything it learns is applied on the main
thread through GLib.idle_add.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request

import cairo
import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib  # noqa: E402

PAGE_PREFIX = "mosaic-"
LIVE_TTL = 5.0     # an in-progress stroke nobody finished disappears after this long
HL_ALPHA = 0.4     # highlighter: inkpad multiplies it onto paper, here it's see-through


def page_id(layout_id: str) -> str:
    return PAGE_PREFIX + layout_id


def _rgba(hexcol: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
    h = hexcol.lstrip("#")
    try:
        return int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255, alpha
    except (ValueError, IndexError):
        return 0.1, 0.1, 0.1, alpha


def draw_stroke(cr: cairo.Context, st: dict) -> None:
    """inkpad's drawStroke, in cairo: pressure sets the width per segment, quadratic
    curves through the midpoints."""
    p, n = st.get("p") or [], len(st.get("p") or []) // 3
    if not n:
        return
    w = float(st.get("w", 3))
    hl = bool(st.get("hl"))
    cr.set_source_rgba(*_rgba(st.get("c", "#16181d"), HL_ALPHA if hl else 1.0))
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)

    def quad(x0, y0, cx, cy, ex, ey):
        cr.curve_to(x0 + 2 / 3 * (cx - x0), y0 + 2 / 3 * (cy - y0),
                    ex + 2 / 3 * (cx - ex), ey + 2 / 3 * (cy - ey), ex, ey)

    if hl:  # one path, one width, so overlaps don't darken
        cr.set_line_width(w)
        cr.move_to(p[0], p[1])
        x, y = p[0], p[1]
        for i in range(1, n - 1):
            ex, ey = (p[3 * i] + p[3 * i + 3]) / 2, (p[3 * i + 1] + p[3 * i + 4]) / 2
            quad(x, y, p[3 * i], p[3 * i + 1], ex, ey)
            x, y = ex, ey
        cr.line_to(p[3 * n - 3], p[3 * n - 2])
        cr.stroke()
        return
    if n == 1:
        cr.arc(p[0], p[1], w * (0.35 + 1.3 * p[2]) / 2, 0, 7)
        cr.fill()
        return
    sx, sy = p[0], p[1]
    for i in range(1, n):
        cx, cy = p[3 * i], p[3 * i + 1]
        cr.set_line_width(w * (0.35 + 1.3 * p[3 * i + 2]))
        cr.move_to(sx, sy)
        if i < n - 1:
            ex, ey = (cx + p[3 * i + 3]) / 2, (cy + p[3 * i + 4]) / 2
            quad(sx, sy, cx, cy, ex, ey)
            sx, sy = ex, ey
        else:
            cr.line_to(cx, cy)
        cr.stroke()


class Ink:
    """Follows inkpad's event stream and keeps mosaic's pages (strokes + snapshot rect)."""

    def __init__(self, on_change) -> None:
        self.on_change = on_change    # main thread, after anything visible changed
        self.on_status = []           # callbacks(connected: bool)
        self.url = ""
        self.connected = False
        self.pages: dict[str, dict] = {}   # page id -> inkpad page (only mosaic's)
        self.remote: dict[str, dict] = {}  # in-progress strokes: id -> {page, c, w, hl, p, t}
        self.version = 0
        self._gen = 0                  # bumps on every (re)start; old threads notice and quit
        self._cache: dict[object, tuple] = {}

    # ---- connection ----
    def start(self, url: str) -> None:
        """Follow the inkpad at url ("" stops)."""
        url = url.strip()
        if url and not url.endswith("/"):
            url += "/"
        if url == self.url and (self.connected or not url):
            return
        self.url = url
        self._gen += 1
        self.pages, self.remote = {}, {}
        self._set_connected(False)
        self._changed()
        if url:
            threading.Thread(target=self._follow, args=(self._gen, url), daemon=True).start()

    def _follow(self, gen: int, url: str) -> None:
        wait = 1.0
        while gen == self._gen:
            try:
                with urllib.request.urlopen(url + "state", timeout=10) as r:
                    book = json.load(r)
                GLib.idle_add(self._set_book, gen, book)
                with urllib.request.urlopen(url + "events", timeout=40) as r:  # pings every 15s
                    GLib.idle_add(self._connected_cb, gen, True)
                    wait = 1.0
                    for raw in r:
                        if gen != self._gen:
                            return
                        line = raw.decode("utf-8", "replace").strip()
                        if line.startswith("data: "):
                            try:
                                GLib.idle_add(self._handle, gen, json.loads(line[6:]))
                            except ValueError:
                                pass
            except (OSError, ValueError):
                pass
            GLib.idle_add(self._connected_cb, gen, False)
            time.sleep(wait)
            wait = min(wait * 2, 15.0)

    def _connected_cb(self, gen: int, ok: bool) -> bool:
        if gen == self._gen:
            self._set_connected(ok)
        return GLib.SOURCE_REMOVE

    def _set_connected(self, ok: bool) -> None:
        if ok != self.connected:
            self.connected = ok
            for cb in self.on_status:
                cb(ok)

    def _set_book(self, gen: int, book: dict) -> bool:
        if gen == self._gen:
            self.pages = {p["id"]: p for p in book.get("pages", []) if str(p.get("id", "")).startswith(PAGE_PREFIX)}
            self._changed()
        return GLib.SOURCE_REMOVE

    def _handle(self, gen: int, op: dict) -> bool:
        if gen != self._gen:
            return GLib.SOURCE_REMOVE
        t, pid = op.get("type"), op.get("page")
        if t == "addpage":
            pg = op.get("pageObj") or {}
            if str(pg.get("id", "")).startswith(PAGE_PREFIX):
                self.pages[pg["id"]] = pg
                self._changed()
            return GLib.SOURCE_REMOVE
        if not str(pid or "").startswith(PAGE_PREFIX):
            return GLib.SOURCE_REMOVE
        p = self.pages.get(pid)
        if t == "live":
            L = self.remote.setdefault(op["id"], {"page": pid, "c": op.get("c"), "w": op.get("w"),
                                                  "hl": op.get("hl"), "p": []})
            L["p"].extend(op.get("p") or [])
            L["t"] = time.monotonic()
        elif t == "stroke" and p is not None:
            self.remote.pop(op["stroke"].get("id"), None)
            p.setdefault("strokes", []).append(op["stroke"])
        elif t == "erase" and p is not None:
            ids = set(op.get("ids") or [])
            p["strokes"] = [s for s in p.get("strokes", []) if s.get("id") not in ids]
        elif t == "restore" and p is not None:
            p.setdefault("strokes", []).extend(op.get("strokes") or [])
        elif t == "clear" and p is not None:
            p["strokes"] = []
        elif t == "img" and p is not None:
            p["img"] = op.get("img")
        elif t == "delpage":
            self.pages.pop(pid, None)
        else:
            return GLib.SOURCE_REMOVE
        self._changed()
        return GLib.SOURCE_REMOVE

    def _changed(self) -> None:
        self.version += 1
        self.on_change()

    # ---- actions (fire and forget; done(error or None) on the main thread) ----
    def _post(self, path: str, data: bytes, ctype: str, done) -> None:
        url = self.url

        def run():
            err = None
            try:
                req = urllib.request.Request(url + path, data=data, headers={"Content-Type": ctype})
                with urllib.request.urlopen(req, timeout=20) as r:
                    r.read()
            except OSError as e:
                err = str(getattr(e, "reason", e))
            GLib.idle_add(lambda: done(err) and False)

        if not url:
            return done("no inkpad address set")
        threading.Thread(target=run, daemon=True).start()

    def send_screen(self, layout_id: str, title: str, png: bytes, done) -> None:
        pid = page_id(layout_id)
        q = urllib.parse.urlencode({"page": pid, "title": title})

        def then(err):
            if err is None:  # bring the iPad (follow mode) to the page
                self._post("op", json.dumps({"type": "goto", "page": pid, "from": "mosaic"}).encode(),
                           "application/json", lambda _e: None)
            done(err)

        self._post(f"screen?{q}", png, "image/png", then)

    def clear(self, layout_id: str, done) -> None:
        op = {"type": "clear", "page": page_id(layout_id), "from": "mosaic"}
        self._post("op", json.dumps(op).encode(), "application/json", done)

    # ---- drawing ----
    def has_ink(self, layout_id: str) -> bool:
        p = self.pages.get(page_id(layout_id))
        return bool(p and p.get("img"))

    def texture(self, key, layout_id: str, w: int, h: int) -> Gdk.Texture | None:
        """The layout's ink as a w x h texture covering the stage (transparent elsewhere),
        or None. Re-rendered only when the ink or the size changes; key is per canvas."""
        pid = page_id(layout_id)
        p = self.pages.get(pid)
        if not p or not p.get("img") or w < 1 or h < 1:
            return None
        now = time.monotonic()
        live = [L for L in self.remote.values() if L["page"] == pid and now - L.get("t", 0) < LIVE_TTL]
        strokes = p.get("strokes", [])
        if not strokes and not live:
            return None
        tag = (pid, self.version, w, h)
        hit = self._cache.get(key)
        if hit and hit[0] == tag:
            return hit[1]
        img = p["img"]
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        cr = cairo.Context(surf)
        cr.scale(w / img["w"], h / img["h"])
        cr.translate(-img["x"], -img["y"])
        for st in strokes:  # highlighter under the pen, as in inkpad
            if st.get("hl"):
                draw_stroke(cr, st)
        for st in strokes:
            if not st.get("hl"):
                draw_stroke(cr, st)
        for L in live:
            draw_stroke(cr, L)
        surf.flush()
        tex = Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
                                    GLib.Bytes.new(bytes(surf.get_data())), surf.get_stride())
        self._cache[key] = (tag, tex)
        return tex
