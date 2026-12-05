"""State that survives restarts: capture sessions, window names, layouts.

Pure python (no GTK) so it can be tested headless.
Tiles live on an open canvas: the stage is whatever box wraps a layout's tiles, so it
grows as windows are added beside or below. An empty layout's stage is 1920x1080.
"""
from __future__ import annotations

import json
import os
import uuid
from difflib import SequenceMatcher
from dataclasses import asdict, dataclass, field

CANVAS_W, CANVAS_H = 1920, 1080
MIN_TILE = 80
SNAP = 16  # canvas px


def _id() -> str:
    return uuid.uuid4().hex[:8]


def config_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "mosaic", "state.json")


@dataclass
class Window:
    """A window mosaic knows about. src is "w<mutter window id>" while the window is open;
    a closed one keeps its record while a tile still points at it, so the tile can move
    over to the app's next window (see State.sync)."""
    src: str
    app_id: str = ""
    title: str = ""
    name: str = ""        # the user's rename; empty means use the title
    trim: bool = False    # crop black bars off its edges
    hidden: bool = False  # taken out of the pool by the user (for as long as it's open)

    def label(self) -> str:
        return self.name or self.title or "window"


def src_of(window_id: int) -> str:
    return f"w{window_id}"


@dataclass
class Tile:
    src: str      # a Window's src
    x: float
    y: float
    w: float
    h: float

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px <= self.x + self.w and self.y <= py <= self.y + self.h


@dataclass
class Layout:
    id: str = field(default_factory=_id)
    name: str = "layout"
    tiles: list[Tile] = field(default_factory=list)

    def bounds(self, skip: int = -1) -> tuple[float, float, float, float]:
        """The stage: the box around every tile (but tile skip); 1920x1080 if there are none."""
        ts = [t for i, t in enumerate(self.tiles) if i != skip]
        return bounds_of(ts)

    def hit(self, px: float, py: float) -> int:
        """Index of the topmost tile under a canvas point, or -1."""
        for i in range(len(self.tiles) - 1, -1, -1):
            if self.tiles[i].contains(px, py):
                return i
        return -1


@dataclass
class State:
    windows: list[Window] = field(default_factory=list)
    layouts: list[Layout] = field(default_factory=lambda: [Layout(name="layout 1")])
    current: str = ""      # the live layout: what the output window shows
    editing: str = ""      # the layout open in the editor (can differ from the live one)
    output: str = "1080"   # output window size: "1080", "720" or "full"
    inkpad: str = "http://alexandria.local/inkpad/"  # where the iPad writes (see ink.py)

    # ---- lookup ----
    def layout(self) -> Layout:
        """The live layout."""
        for l in self.layouts:
            if l.id == self.current:
                return l
        self.current = self.layouts[0].id
        return self.layouts[0]

    def edited(self) -> Layout:
        """The layout open in the editor; the live one unless another was picked."""
        for l in self.layouts:
            if l.id == self.editing:
                return l
        self.editing = self.layout().id
        return self.layout()

    def window(self, src: str) -> Window | None:
        return next((w for w in self.windows if w.src == src), None)

    def name_of(self, src: str) -> str:
        w = self.window(src)
        return w.label() if w else "window"

    def rename(self, src: str, name: str) -> None:
        w = self.window(src)
        if w:
            w.name = "" if name == w.title else name

    def on_tiles(self) -> set[str]:
        return {t.src for l in self.layouts for t in l.tiles}

    # ---- open windows ----
    def sync(self, open_windows: list[dict]) -> bool:
        """Bring the records up to date with the open windows (dicts with id, title, app_id
        from the shell extension). A new window takes over a closed one's record, and so its
        tiles, rename and trim, when it has the same title, or failing that when it's the
        closest title from the same app (a deck reopened next week has a new title, but
        the app's start page or an unrelated document is too different to count).
        Closed windows no tile uses are forgotten. Returns True if anything changed."""
        live = {src_of(w["id"]): w for w in open_windows}
        dead = [r for r in self.windows if r.src not in live]
        new = [src for src in live if self.window(src) is None]
        changed = bool(new)

        def take_over(rec: Window, src: str) -> None:
            dead.remove(rec)
            new.remove(src)
            for l in self.layouts:
                for t in l.tiles:
                    if t.src == rec.src:
                        t.src = src
            rec.src, rec.hidden = src, False

        for src in list(new):  # same title first, so it wins over a same-app guess
            title, app = live[src].get("title") or "", live[src].get("app_id") or ""
            rec = next((r for r in dead if r.title == title and r.app_id in ("", app)), None)
            if rec is not None:
                take_over(rec, src)
        used = self.on_tiles()
        guesses = []  # (similarity, record, new window) for closed windows still on tiles
        for rec in dead:
            for src in new:
                app, title = live[src].get("app_id") or "", live[src].get("title") or ""
                if rec.src in used and app and rec.app_id == app:
                    sim = SequenceMatcher(None, rec.title, title).ratio()
                    if sim >= 0.5:  # a deck vs the app's start page or some other document
                        guesses.append((sim, rec, src))
        for _sim, rec, src in sorted(guesses, key=lambda g: -g[0]):
            if rec in dead and src in new:
                take_over(rec, src)
        for src in new:
            self.windows.append(Window(src))
        for src, w in live.items():
            rec = self.window(src)
            title, app = w.get("title") or "", w.get("app_id") or ""
            if (rec.title, rec.app_id) != (title, app):
                rec.title, rec.app_id, changed = title, app, True
        used = self.on_tiles()
        keep = [r for r in self.windows if r.src in live or r.src in used]
        if len(keep) != len(self.windows):
            self.windows, changed = keep, True
        return changed

    # ---- layouts ----
    def add_layout(self, copy_from: Layout | None = None) -> Layout:
        n = len(self.layouts) + 1
        if copy_from:
            l = Layout(name=f"{copy_from.name} copy", tiles=[Tile(**asdict(t)) for t in copy_from.tiles])
        else:
            l = Layout(name=f"layout {n}")
        self.layouts.append(l)
        self.editing = l.id  # opens in the editor; the output keeps showing the live one
        return l

    def delete_layout(self, lid: str) -> None:
        if len(self.layouts) < 2:
            return
        self.layouts = [l for l in self.layouts if l.id != lid]
        if self.current == lid:
            self.current = self.layouts[0].id
        if self.editing == lid:
            self.editing = self.current

    # ---- persistence ----
    def save(self, path: str | None = None) -> None:
        path = path or config_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(asdict(self), f, indent=1)
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: str | None = None) -> "State":
        path = path or config_path()
        try:
            with open(path) as f:
                d = json.load(f)
        except (OSError, ValueError):
            st = cls()
            st.current = st.layouts[0].id
            return st
        windows = [Window(**w) for w in d.get("windows", [])]
        for sess in d.get("sessions", []):  # from the portal days: closed windows, by title
            for i, name in enumerate(sess.get("names", [])):
                windows.append(Window(f"{sess['id']}:{i}", title=name, trim=i in sess.get("trim", [])))
        st = cls(
            windows=windows,
            layouts=[Layout(id=l["id"], name=l["name"], tiles=[Tile(**t) for t in l["tiles"]])
                     for l in d.get("layouts", [])] or [Layout(name="layout 1")],
            current=d.get("current", ""),
            editing=d.get("editing", ""),
            output=d.get("output", "1080"),
            inkpad=d.get("inkpad", cls.inkpad),
        )
        st.layout(), st.edited()  # fix dangling ids
        return st


# ---- geometry helpers ----

def bounds_of(tiles: list[Tile]) -> tuple[float, float, float, float]:
    if not tiles:
        return 0.0, 0.0, float(CANVAS_W), float(CANVAS_H)
    x0, y0 = min(t.x for t in tiles), min(t.y for t in tiles)
    x1, y1 = max(t.x + t.w for t in tiles), max(t.y + t.h for t in tiles)
    return x0, y0, x1 - x0, y1 - y0


SIDES = [("right of the rest", "right"), ("below the rest", "below"),
         ("left of the rest", "left"), ("above the rest", "above")]


def attach(layout: Layout, idx: int, side: str, aspect: float) -> tuple[float, float, float, float]:
    """A tile against one side of the other tiles' box: as tall as that box when it goes
    left or right, as wide as it when it goes above or below."""
    aspect = aspect if aspect > 0 else 16 / 9
    if not [t for i, t in enumerate(layout.tiles) if i != idx]:
        return 0.0, 0.0, CANVAS_H * aspect, float(CANVAS_H)
    x, y, w, h = layout.bounds(skip=idx)
    if side in ("right", "left"):
        tw = h * aspect
        return (x + w if side == "right" else x - tw), y, tw, h
    th = w / aspect
    return x, (y + h if side == "below" else y - th), w, th


def place_new(layout: Layout, aspect: float, cx: float, cy: float) -> tuple[float, float, float, float]:
    """A tile dropped at (cx, cy): as tall as the stage (1080 on an empty one), centred there."""
    aspect = aspect if aspect > 0 else 16 / 9
    h = layout.bounds()[3] if layout.tiles else CANVAS_H
    return cx - h * aspect / 2, cy - h / 2, h * aspect, h


def _snap_lines(others: list[tuple[float, float]]) -> list[float]:
    lines = []
    for a, b in others:
        lines += [a, b, (a + b) / 2]
    return lines


def _snap1(lo: float, size: float, lines: list[float], thr: float) -> float:
    """Snap a span [lo, lo+size] so either edge (or its centre) meets a line."""
    best, best_d = lo, thr + 1
    for edge_off in (0, size, size / 2):
        for ln in lines:
            d = abs(lo + edge_off - ln)
            if d < best_d:
                best, best_d = ln - edge_off, d
    return best if best_d <= thr else lo


def snap_move(layout: Layout, idx: int, x: float, y: float, thr: float = SNAP) -> tuple[float, float]:
    """Snap a moved tile's edges or centre to the other tiles' edges and centres."""
    t = layout.tiles[idx]
    others = [o for i, o in enumerate(layout.tiles) if i != idx]
    x = _snap1(x, t.w, _snap_lines([(o.x, o.x + o.w) for o in others]), thr)
    y = _snap1(y, t.h, _snap_lines([(o.y, o.y + o.h) for o in others]), thr)
    return x, y


def snap_resize(layout: Layout, idx: int, w: float, aspect: float, thr: float = SNAP) -> tuple[float, float]:
    """Resize from the bottom-right corner keeping aspect; snap the right or bottom edge."""
    t = layout.tiles[idx]
    others = [o for i, o in enumerate(layout.tiles) if i != idx]
    w = max(MIN_TILE, w)
    right = t.x + w
    for ln in _snap_lines([(o.x, o.x + o.w) for o in others]):
        if abs(right - ln) <= thr and ln - t.x >= MIN_TILE:
            w = ln - t.x
            break
    else:
        bottom = t.y + w / aspect
        for ln in _snap_lines([(o.y, o.y + o.h) for o in others]):
            if abs(bottom - ln) <= thr and ln - t.y >= MIN_TILE:
                w = (ln - t.y) * aspect
                break
    return w, w / aspect


def output_size(stage_w: float, stage_h: float, box_w: int, box_h: int) -> tuple[int, int]:
    """Output window size for a stage: its shape, as big as fits in box_w x box_h."""
    _dx, _dy, w, h = fit_contain(stage_w, stage_h, box_w, box_h)
    return max(1, round(w)), max(1, round(h))


def fit_contain(pw: float, ph: float, w: float, h: float) -> tuple[float, float, float, float]:
    """Largest pw:ph box inside w x h, centred. Returns (dx, dy, dw, dh)."""
    if pw <= 0 or ph <= 0:
        return 0, 0, w, h
    k = min(w / pw, h / ph)
    dw, dh = pw * k, ph * k
    return (w - dw) / 2, (h - dh) / 2, dw, dh


# ---- tiling ----

def reading_order(tiles: list[Tile]) -> list[int]:
    """Tile indices top band first, then left to right (bands are a third of the stage)."""
    return sorted(range(len(tiles)), key=lambda i: (int((tiles[i].y + tiles[i].h / 2) // (CANVAS_H / 3)),
                                                     tiles[i].x + tiles[i].w / 2))


def tile_all(aspects: list[float]) -> list[tuple[float, float, float, float]]:
    """Arrange windows (in this order) in rows that fill the stage as much as possible.

    Every way of cutting the sequence into rows is tried (fine up to a dozen windows):
    tiles in a row share a height, each row spans the width, and the whole block is
    scaled down to fit the height if needed and centred. The cut covering the most
    stage wins, so two windows of any shape end up side by side, sized to match."""
    n = len(aspects)
    if not n:
        return []
    aspects = [a if a > 0 else 16 / 9 for a in aspects]
    best, best_area = None, -1.0
    for mask in range(1 << min(n - 1, 11)):  # bit k set: new row after window k
        rows, cur = [], [0]
        for k in range(1, n):
            if mask >> (k - 1) & 1:
                rows.append(cur)
                cur = []
            cur.append(k)
        rows.append(cur)
        heights = [CANVAS_W / sum(aspects[k] for k in r) for r in rows]
        s = min(1.0, CANVAS_H / sum(heights))
        area = s * s * sum(h * h * sum(aspects[k] for k in r) for r, h in zip(rows, heights))
        if area > best_area + 1e-6:
            best, best_area = (rows, heights, s), area
    rows, heights, s = best
    out: list = [None] * n
    y = (CANVAS_H - s * sum(heights)) / 2
    for r, h in zip(rows, heights):
        h *= s
        x = (CANVAS_W - h * sum(aspects[k] for k in r)) / 2
        for k in r:
            out[k] = (x, y, h * aspects[k], h)
            x += h * aspects[k]
        y += h
    return out


# ---- black bars ----

DARK = 24  # a channel at or below this counts as black
_DARK = bytes(0 if v <= DARK else 1 for v in range(256))


def content_box(px: bytes, stride: int, region: tuple[int, int, int, int],
                bpp: int = 3) -> tuple[int, int, int, int] | None:
    """Bounding box of the non-black pixels inside region (x, y, w, h) of a frame of
    bpp-byte RGB pixels, stride bytes per row; None if it's all black."""
    x0, y0, w, h = region
    left, right, top, bottom = w, 0, -1, -1
    for y in range(y0, y0 + h):
        row = px[y * stride + x0 * bpp:y * stride + (x0 + w) * bpp].translate(_DARK)
        lit = row.lstrip(b"\0")
        if not lit:
            continue
        left = min(left, (len(row) - len(lit)) // bpp)
        right = max(right, -(-len(row.rstrip(b"\0")) // bpp))
        top = y if top < 0 else top
        bottom = y + 1
    if top < 0:
        return None
    return x0 + left, top, right - left, bottom - top


def trim_bars(region: tuple[int, int, int, int], box: tuple[int, int, int, int] | None,
              min_bar: int = 4, min_frac: float = 0.3) -> tuple[int, int, int, int]:
    """Crop region to box when that only cuts off real black bars: each cut edge loses at
    least min_bar px (else the edge stays), and what's left is at least min_frac of the
    region each way, so a mostly dark frame (a dark slide, a fade) keeps its full size."""
    x, y, w, h = region
    if box is None:
        return region
    bx, by, bw, bh = box
    if bw < w * min_frac or bh < h * min_frac:
        return region
    l = bx - x if bx - x >= min_bar else 0
    t = by - y if by - y >= min_bar else 0
    r = (x + w) - (bx + bw) if (x + w) - (bx + bw) >= min_bar else 0
    b = (y + h) - (by + bh) if (y + h) - (by + bh) >= min_bar else 0
    return x + l, y + t, w - l - r, h - t - b
