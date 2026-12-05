"""One captured window: a pipewiresrc pipeline feeding a shared Gdk.Paintable.

The same paintable is drawn by the pool card, the editor and the output, so each
frame is copied once and only re-drawn by GTK. Windows that aren't captured get
the shell extension's thumbnails in the same paintable.

Cost and safety:
  - frames stay on the GPU as DMA-BUFs. Plain-memory frames make GNOME 46 copy the
    window on the CPU, which segfaults the shell when the window can't be drawn
    (still mapping, minimised), so those modes are off unless MOSAIC_CPU_FRAMES=1
  - at most MAX_FPS frames per second are copied; the rest are dropped before
    any copy happens
  - windows that aren't on the live or edited layout are paused (PipeWire stops
    asking GNOME to render them)
"""
from __future__ import annotations

import ctypes
import os
import time

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
gi.require_version("GstAllocators", "1.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GLib, GObject, Graphene, Gst, GstAllocators, GstVideo  # noqa: E402

from .model import content_box, trim_bars  # noqa: E402

Gst.init(None)

MAX_FPS = 30

_PLACEHOLDER = Gdk.RGBA()
_PLACEHOLDER.parse("#2a2c33")

# GPU path: frames stay on the graphics card as DMA-BUFs and GTK draws them directly
# (no CPU copy). Verified on GNOME 46 / PipeWire 1.0.5: linear layout, BGRA.
_GPU = ("pipewiresrc path={node} do-timestamp=true keepalive-time=1000 "
        "! video/x-raw(memory:DMABuf),format=(string){{BGRx,BGRA}} "
        "! appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false")
_FAST = ("pipewiresrc path={node} do-timestamp=true keepalive-time=1000 "
         "! video/x-raw,format=(string){{BGRx,BGRA}} "
         "! appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false")
_SLOW = ("pipewiresrc path={node} do-timestamp=true keepalive-time=1000 "
         "! videoconvert ! video/x-raw,format=BGRA "
         "! appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false")

# GPU only by default: see the module docstring
_MODES = [_GPU, _FAST, _SLOW] if os.environ.get("MOSAIC_CPU_FRAMES") == "1" else [_GPU]


def _fourcc(s: str) -> int:
    return ord(s[0]) | ord(s[1]) << 8 | ord(s[2]) << 16 | ord(s[3]) << 24


_DRM_FORMAT = {"BGRA": _fourcc("AR24"), "BGRx": _fourcc("XR24")}  # little-endian ARGB/XRGB8888

_CROP_API = GstVideo.video_crop_meta_api_get_type()


def frame_crop(buf, fw: int, fh: int) -> tuple[int, int, int, int] | None:
    """The window's rectangle inside the frame, from the buffer's GstVideoCropMeta.

    GNOME pads window casts: an X11 window on a fractionally scaled monitor arrives in a
    frame sized at ceil(scale) with the window in the top-left corner, and the real
    region is only in the crop meta (pipewiresrc copies SPA_META_VideoCrop into it).
    PyGObject can't cast Gst.Meta to VideoCropMeta, so read its x, y, width, height
    (four guints after the 16-byte GstMeta header) through the wrapper's C pointer.
    """
    meta = buf.get_meta(_CROP_API)
    if meta is None:
        return None
    ptr = ctypes.c_void_p.from_address(id(meta) + object.__basicsize__).value  # PyGPointer.pointer
    if not ptr:
        return None
    x, y, w, h = (ctypes.c_uint * 4).from_address(ptr + 16)
    if w == 0 or h == 0 or x + w > fw or y + h > fh or (x, y, w, h) == (0, 0, fw, fh):
        return None
    return x, y, w, h


def _blank_outside(ch: bytes, fw: int, fh: int, w: int, h: int) -> bool:
    """True if channel ch (fw bytes per row) is zero everywhere outside the top-left w x h."""
    if ch[h * fw:].strip(b"\0"):
        return False
    return not any(ch[y * fw + w:(y + 1) * fw].strip(b"\0") for y in range(h))


def padded_crop(px: bytes, fw: int, fh: int, has_alpha: bool = True,
                size: tuple[int, int] | None = None) -> tuple[int, int, int, int] | None:
    """Spot GNOME 46's padded X11 casts from the pixels: on a fractionally scaled setup
    an XWayland window comes in a frame ceil(scale) times its size, drawn unscaled in the
    top-left corner with the rest blank, and no crop meta. px is the frame as A8R8G8B8,
    row by row (fw * 4 bytes each); size is the window size GNOME reports, which
    goes stale once the window is resized.

    Crop to size when the frame is k times it (k = 2, 3), otherwise to the top-left
    1/k of the frame, if everything outside that is transparent. Casts without alpha
    (BGRx) pad with black instead, which a dark window can also be, so for those the
    frame must match GNOME's size too. Last resort: the opaque part is the top-left 1/k
    within 2px, so shadows or holes never trigger it."""
    alpha = px[0::4]
    cands = [(min(size[0], fw), min(size[1], fh), True) for k in (2, 3)
             if size and abs(fw - k * size[0]) <= 2 and abs(fh - k * size[1]) <= 2]
    for sw, sh, sized in cands or [(round(fw / k), round(fh / k), False) for k in (3, 2)]:
        if has_alpha:
            if _blank_outside(alpha, fw, fh, sw, sh):
                return 0, 0, sw, sh
        elif sized and all(_blank_outside(px[i::4], fw, fh, sw, sh) for i in (1, 2, 3)):
            return 0, 0, sw, sh
    if not has_alpha:
        return None
    right, bottom = opaque_extent(alpha, fw, fh)
    if not right:
        return None  # nothing drawn yet: can't tell
    for k in (2, 3):
        if abs(right - fw / k) <= 2 and abs(bottom - fh / k) <= 2:
            return 0, 0, round(fw / k), round(fh / k)
    return None


def frame_blank(px: bytes, has_alpha: bool) -> bool:
    """True if nothing is drawn yet (all transparent, or all black without alpha)."""
    if has_alpha:
        return not px.strip(b"\0")
    return not any(px[i::4].strip(b"\0") for i in (1, 2, 3))


def opaque_extent(alpha: bytes, fw: int, fh: int) -> tuple[int, int]:
    """Right and bottom edge of the non-transparent part of the frame (0, 0 if none)."""
    right = bottom = 0
    for y in range(fh):
        n = len(alpha[y * fw:(y + 1) * fw].rstrip(b"\0"))
        if n:
            right, bottom = max(right, n), y + 1
    return right, bottom


_GDK_FORMAT = {
    GstVideo.VideoFormat.BGRX: Gdk.MemoryFormat.B8G8R8X8,
    GstVideo.VideoFormat.BGRA: Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
}


class LivePaintable(GObject.Object, Gdk.Paintable):
    def __init__(self) -> None:
        super().__init__()
        self.tex: Gdk.Texture | None = None
        self.crop: tuple[int, int, int, int] | None = None  # window region inside tex
        self.fed: "Stream | None" = None  # the stream whose frame this is (None: a thumbnail)

    def size(self) -> tuple[int, int]:
        """Size of the visible window (the crop if there is one), 0x0 before the first frame."""
        if self.tex is None:
            return 0, 0
        if self.crop:
            return self.crop[2], self.crop[3]
        return self.tex.get_width(), self.tex.get_height()

    def do_snapshot(self, snapshot, width, height):
        if self.tex is not None and self.crop:
            x, y, w, h = self.crop
            sx, sy = width / w, height / h
            r = Graphene.Rect()
            r.init(0, 0, width, height)
            snapshot.push_clip(r)
            snapshot.save()
            p = Graphene.Point()
            p.init(-x * sx, -y * sy)
            snapshot.translate(p)
            self.tex.snapshot(snapshot, self.tex.get_width() * sx, self.tex.get_height() * sy)
            snapshot.restore()
            snapshot.pop()
        elif self.tex is not None:
            self.tex.snapshot(snapshot, width, height)
        else:
            r = Graphene.Rect()
            r.init(0, 0, width, height)
            snapshot.append_color(_PLACEHOLDER, r)

    def do_get_intrinsic_width(self):
        return self.size()[0]

    def do_get_intrinsic_height(self):
        return self.size()[1]

    def do_get_intrinsic_aspect_ratio(self):
        w, h = self.size()
        return w / h if h else 0.0

    def do_get_flags(self):
        return 0

    def aspect(self) -> float:
        return self.do_get_intrinsic_aspect_ratio() or 16 / 9

    def set_texture(self, tex: Gdk.Texture, crop: tuple[int, int, int, int] | None = None) -> None:
        old = self.size()
        self.tex, self.crop = tex, crop
        if self.size() != old:
            self.invalidate_size()
        self.invalidate_contents()


class Stream(GObject.Object):
    """Emits 'frame' on the main thread for every new frame, 'ended' when the window goes."""

    __gsignals__ = {
        "frame": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "ended": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, src_id: str, node_id: int, size: tuple[int, int] | None = None,
                 paintable: LivePaintable | None = None, active: bool = True) -> None:
        super().__init__()
        self.src_id = src_id
        self.size = tuple(size) if size and len(size) == 2 else None  # window size from GNOME
        self.paintable = paintable or LivePaintable()
        self.alive = True
        self.active = active      # on the live or edited layout: full rate. off: paused
        self.started = time.monotonic()
        self._one_shot = not active  # paused from the start: run until the first frame
        self._pending: Gdk.Texture | None = None
        self._crop: tuple[int, int, int, int] | None = None   # from the crop meta
        self._pad: tuple[int, int, int, int] | None = None    # from padded_crop
        self._probe = 0  # frames left to check for GNOME's padding (after a size change)
        self.trim = False  # crop solid black bars off the edges (letterboxed slideshows)
        self._bars: tuple[int, int, int, int] | None = None  # region after trimming bars
        self._bars_seen = None  # last measurement: a new one must repeat before it's used
        self._bars_next = 0.0   # monotonic time of the next measurement
        self._bars_recheck = 0  # GLib source confirming a new measurement on a still window
        self._region = None     # crop before trimming, for the recheck
        self._scheduled = False
        self._caps = None
        self._info = None
        self._fmt = None
        self._last = 0.0
        self._got_frame = False
        self._node = node_id
        self._mode = 0
        self.pipeline = None
        self._build()

    @property
    def on_gpu(self) -> bool:
        return _MODES[self._mode] is _GPU

    def _build(self) -> None:
        self.pipeline = Gst.parse_launch(_MODES[self._mode].format(node=self._node))
        self.pipeline.get_by_name("sink").connect("new-sample", self._on_sample)
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._on_error)
        bus.connect("message::eos", self._on_end)
        self.pipeline.set_state(Gst.State.PLAYING if (self.active or self._one_shot) else Gst.State.PAUSED)

    # ---- streaming thread ----
    def _on_sample(self, sink):
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        now = time.monotonic()
        if now - self._last < 1 / MAX_FPS and not self._one_shot:
            return Gst.FlowReturn.OK  # over the frame cap: drop before copying anything
        self._last = now
        caps = sample.get_caps()
        if self._caps is None or not caps.is_equal(self._caps):
            info = GstVideo.VideoInfo.new_from_caps(caps)
            self._caps, self._info = caps, info
            self._fmt = _GDK_FORMAT.get(info.finfo.format, Gdk.MemoryFormat.B8G8R8A8)
            self._pad, self._probe = None, 10
            self._bars = self._bars_seen = None
        info, buf = self._info, sample.get_buffer()
        if buf.n_memory() == 0 or buf.get_size() == 0:
            # mutter couldn't capture the window this time (e.g. it's still mapping): skip the
            # frame. Rebuilding on plain memory here asks mutter for a CPU copy of the same
            # window, which crashes GNOME 46's shell.
            return Gst.FlowReturn.OK
        crop = frame_crop(buf, info.width, info.height)
        if crop != self._crop:
            print(f"{self.src_id}: frame {info.width}x{info.height}, window region {crop}", flush=True)
        self._crop = crop
        if self.on_gpu:
            self._pending = sample  # turned into a texture on the main thread; holds the buffer
        else:
            self._pending = Gdk.MemoryTexture.new(info.width, info.height, self._fmt,
                                                  GLib.Bytes.new(buf.extract_dup(0, buf.get_size())),
                                                  info.stride[0])
        if not self._scheduled:
            self._scheduled = True
            GLib.idle_add(self._flush)
        return Gst.FlowReturn.OK

    # ---- main thread ----
    def _dmabuf_texture(self, sample) -> Gdk.Texture:
        buf, info = sample.get_buffer(), self._info
        vm = GstVideo.buffer_get_video_meta(buf)
        b = Gdk.DmabufTextureBuilder()
        b.set_display(Gdk.Display.get_default())
        b.set_width(info.width)
        b.set_height(info.height)
        b.set_fourcc(_DRM_FORMAT[info.finfo.name])
        b.set_modifier(0)  # DRM_FORMAT_MOD_LINEAR
        b.set_n_planes(1)
        b.set_fd(0, GstAllocators.dmabuf_memory_get_fd(buf.peek_memory(0)))
        b.set_stride(0, vm.stride[0] if vm else info.stride[0])
        b.set_offset(0, vm.offset[0] if vm else 0)
        held = [sample]  # keeps the PipeWire buffer alive until GTK is done with the texture
        tex = b.build(lambda *_: held.clear(), 1)  # pygobject: data must be a non-NULL int
        if tex is None:
            raise GLib.Error("dmabuf import failed")
        return tex

    def _fall_back(self) -> None:
        """Rebuild with the next pipeline (GPU -> plain memory -> videoconvert, the last two only
        with MOSAIC_CPU_FRAMES=1); with none left the stream ends and mosaic retries later."""
        if self._mode + 1 >= len(_MODES):
            return self._on_end()
        self._mode += 1
        self._teardown()
        self._build()

    def _flush(self):
        self._scheduled = False
        tex, self._pending = self._pending, None
        if isinstance(tex, Gst.Sample):
            try:
                tex = self._dmabuf_texture(tex)
            except (GLib.Error, KeyError, TypeError) as e:
                if self._got_frame:  # GPU frames worked before: drop this one, don't switch modes
                    print(f"{self.src_id}: skipped a GPU frame ({e})", flush=True)
                    return GLib.SOURCE_REMOVE
                print(f"{self.src_id}: GPU frames unavailable ({e})", flush=True)
                self._fall_back()
                return GLib.SOURCE_REMOVE
        if tex is not None and self.alive:
            self._got_frame = True
            if self._probe and not self._crop:
                self._probe_padding(tex)
            self._region = region = self._crop or self._pad
            if self.trim and time.monotonic() >= self._bars_next:
                self._measure_bars(tex, region)
            self.paintable.set_texture(tex, (self._bars if self.trim else None) or region)
            self.paintable.fed = self
            self.emit("frame")
            if self._one_shot and not self.active:
                self._one_shot = False
                self.pipeline.set_state(Gst.State.PAUSED)
        return GLib.SOURCE_REMOVE

    def _probe_padding(self, tex: Gdk.Texture) -> None:
        w, h = tex.get_width(), tex.get_height()
        dl = Gdk.TextureDownloader.new(tex)
        dl.set_format(Gdk.MemoryFormat.A8R8G8B8)
        data, stride = dl.download_bytes()
        data = data.get_data()
        px = data if stride == w * 4 else b"".join(data[y * stride:y * stride + w * 4] for y in range(h))
        has_alpha = self._info.finfo.name != "BGRx"
        if frame_blank(px, has_alpha):
            self._probe -= 1  # nothing drawn yet: look again at the next one
            return
        self._pad = padded_crop(px, w, h, has_alpha, self.size)
        # a half-painted first frame can hide the padding: keep looking for a few frames
        self._probe = 0 if self._pad else self._probe - 1
        if self._pad or not self._probe:
            print(f"{self.src_id}: frame {w}x{h} ({self._info.finfo.name}), window {self.size}, "
                  f"opaque {opaque_extent(px[0::4], w, h)}, padding crop {self._pad}", flush=True)

    def _measure_bars(self, tex: Gdk.Texture, region) -> None:
        """Look for black bars about once a second. A result is only used once two
        measurements in a row agree, so a fade or a slide transition doesn't make
        the window jump around."""
        self._bars_next = time.monotonic() + 1.0
        w, h = tex.get_width(), tex.get_height()
        region = region or (0, 0, w, h)
        dl = Gdk.TextureDownloader.new(tex)
        dl.set_format(Gdk.MemoryFormat.R8G8B8)  # transparent padding reads as black too
        data, stride = dl.download_bytes()
        bars = trim_bars(region, content_box(data.get_data(), stride, region))
        bars = None if bars == region else bars
        if bars == self._bars:
            pass
        elif bars == self._bars_seen:
            self._bars = bars
            print(f"{self.src_id}: black bars trimmed to {bars}", flush=True)
        elif not self._bars_recheck:
            # GNOME only sends frames when the window changes: on a still slide no frame
            # would come to confirm this, so measure the same frame again in a second
            self._bars_recheck = GLib.timeout_add(1100, self._recheck_bars)
        self._bars_seen = bars

    def _recheck_bars(self) -> bool:
        self._bars_recheck = 0
        tex = self.paintable.tex
        if self.trim and self.alive and tex is not None and self.paintable.fed is self:
            self._measure_bars(tex, self._region)
            self.paintable.set_texture(tex, self._bars or self._region)
            self.emit("frame")
        return GLib.SOURCE_REMOVE

    def set_trim(self, on: bool) -> None:
        self.trim, self._bars, self._bars_seen, self._bars_next = on, None, None, 0.0
        tex = self.paintable.tex
        if self.alive and tex is not None and self.paintable.fed is self:
            if on:
                self._measure_bars(tex, self._region)
            self.paintable.set_texture(tex, self._region)
            self.emit("frame")

    def set_active(self, on: bool) -> None:
        if not self.alive or on == self.active:
            return
        self.active = on
        if not on and not self._got_frame:
            self._one_shot = True  # keep going until the first frame, then pause
            return
        self._one_shot = False
        self.pipeline.set_state(Gst.State.PLAYING if on else Gst.State.PAUSED)

    def _teardown(self) -> None:
        self.pipeline.set_state(Gst.State.NULL)
        self.pipeline.get_bus().remove_signal_watch()

    def _on_error(self, _bus, msg):
        # before the first frame an error means the format didn't negotiate: try the next mode
        if self.alive and not self._got_frame:
            return self._fall_back()
        self._on_end()

    def _on_end(self, *_):
        if self.alive:
            self.stop()
            self.emit("ended")

    def stop(self) -> None:
        self.alive = False
        if self._bars_recheck:
            GLib.source_remove(self._bars_recheck)
            self._bars_recheck = 0
        self._keep_last_frame()
        self._teardown()

    def _keep_last_frame(self) -> None:
        """The paintable outlives the stream (the pool and stage keep showing the window),
        but a GPU frame still holds one of PipeWire's buffers: swap in a CPU copy so
        nothing points into the stream once it's gone."""
        p = self.paintable
        if p.fed is not self:
            return
        p.fed = None
        if p.tex is None or isinstance(p.tex, Gdk.MemoryTexture):
            return
        try:
            dl = Gdk.TextureDownloader.new(p.tex)
            dl.set_format(Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED)
            data, stride = dl.download_bytes()
            p.set_texture(Gdk.MemoryTexture.new(p.tex.get_width(), p.tex.get_height(),
                                                Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED, data, stride),
                          p.crop)
        except GLib.Error:
            p.tex, p.crop = None, None
