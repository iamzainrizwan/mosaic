# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

mosaic tiles live app windows onto one 1920×1080 stage, switches between saved
layouts, and shows the stage in a borderless output window for screensharing. GNOME on
Wayland only: GTK 4 + libadwaita + PyGObject, GStreamer with the PipeWire plugin.

## Commands

- Run from the repo: `python3 -m mosaic` (or `bin/mosaic`, which pins `/usr/bin/python3`:
  the distro's gi/GTK/GStreamer bindings aren't in a venv, so don't use one)
- Tests (headless, `model.py` only): `python3 -m unittest`
- One test: `python3 -m unittest tests.test_model.Geometry.test_snap_resize_keeps_aspect`
- Install launcher, desktop entry, icons and the shell extension: `./install.sh` (per-user, no root)
- Poke the extension: `gdbus call --session --dest org.gnome.Shell --object-path /io/github/iamzainrizwan/Mosaic --method io.github.iamzainrizwan.Mosaic.GetWindows`

No build step, linter or dependency file.

## Architecture

- `model.py`: pure Python, no GTK, so it's the only thing the tests cover. `State`
  (window records, layouts, current layout, output size) persisted as JSON to
  `~/.config/mosaic/state.json` with an atomic tmp+replace write. Also the geometry
  helpers (placement, snapping, `fit_contain`, `tile_all`, black-bar `content_box`).
  Tiles sit on an open canvas: the stage is `Layout.bounds()`, the box around the tiles
  (1920×1080 when empty), so it grows as windows are attached beside or below. The
  output window takes the stage's shape; the editor shows it with a margin and freezes
  its view while a tile is dragged. A tile's height follows its window's shape
  (`Ctx._on_frame`), so mosaic never adds bars of its own.
- Windows: source ids are `"w<mutter window id>"`. `Window` records hold the title,
  app id, the user's rename, trim and hidden flags. `State.sync()` (every poll) adds
  new windows and lets a reopened one take over a closed record, and with it the tiles,
  by equal title, else the most similar title from the same app (≥ 0.5, so an app's
  start page doesn't steal a deck's tile). Closed records no tile uses are dropped.
- Layouts: `State.current` is the live layout (output window), `State.editing` the one
  open in the editor (`State.edited()`); they differ until the user puts it live.
- Capture: `Ctx.poll()` reads open windows from the GNOME Shell extension in
  `extension/` (ESM, shell 45–48, `GetWindows` on the session bus) every 2s.
  `Ctx._reconcile()` casts only open windows some layout's tile uses (a `mutter.WindowCast`
  each, stopped `LINGER_SECONDS` after no tile uses it); pool-only windows get thumbnails
  from the extension's `GetThumbs` instead, so they have no screencast session at all.
  Failed captures back off (`RETRY_SECONDS`, then wait for the window to change), and
  minimised windows are never started or thumbnailed. A cast: `org.gnome.Mutter.ScreenCast` CreateSession →
  RecordWindow(window-id) → Start → `PipeWireStreamAdded` gives the node, and
  `pipewiresrc path=<node>` reads it from the session's PipeWire daemon. No portal or
  picker. Mosaic's own windows are skipped by app id and title, and so are dialogs and
  transients (the extension's `normal` flag). A new window is only captured once it has
  been open with a real size for `SETTLE_SECONDS`: recording a short-lived window (a
  screenshare picker) can crash GNOME 46's shell in mutter's CPU-copy path. Without the extension
  nothing is captured (a toast says so).
- `live.py`: `Stream` = one `pipewiresrc ! appsink` pipeline feeding the window's
  `LivePaintable` (`Ctx.paintables`, one per open window, outliving its stream) that the
  pool card, editor canvas and output canvas all draw (one copy per frame); thumbnails go
  in the same paintable. Frames are DMA-BUF only (`Gdk.DmabufTextureBuilder`, linear
  modifier): a plain-memory consumer makes GNOME 46 copy the window on the CPU, which
  segfaults the shell (`cairo_image_surface_get_data` in libmutter) when the window
  can't be drawn. `MOSAIC_CPU_FRAMES=1` re-enables the plain-memory and `videoconvert`
  fallbacks. Empty buffers (mutter failed to capture) are skipped. `Ctx._drop` stops the
  pipeline before the mutter session, and a stopping stream swaps its last GPU frame for
  a CPU copy so nothing holds PipeWire's buffers. Frames arrive on the GStreamer thread; textures are built
  on the main thread via `GLib.idle_add`. Capped at `MAX_FPS`, dropped before any copy.
  Streams not on the live or edited layout are PAUSED (after their first frame).
  Per-window black-bar trimming (`Window.trim`) re-measures about once a second and
  only applies a result two measurements agree on.
- `app.py`: `Ctx` is the shared hub (state, streams, casts, canvases, callback lists
  `on_select`/`on_pool`/`on_layouts`/`on_stage`/`on_names`). After any change call the matching `Ctx` method
  (`changed`, `layouts_changed`, `pool_changed`): they re-run `update_activity()`
  (which streams play vs pause), redraw every canvas and save. `ControlWindow` is the
  editor (layouts sidebar, pool, editable canvas); `OutputWindow` is undecorated, sized
  in real pixels (divides by surface scale for fractional scaling).
- `canvas.py`: one `Canvas` widget used twice: `editable=True` in the control window
  (drag/resize/drop/selection chrome) and `editable=False` for the output.
- `ink.py`: iPad ink via inkpad (separate repo, served at `State.inkpad`). Each layout
  has an inkpad page `mosaic-<layout id>`; `render_stage` (canvas.py) snapshots the live
  stage, POSTed to inkpad's `/screen` as that page's background (`img` rect on the page);
  streaming (`Streamer`) posts jpegs to `/frame` at up to `STREAM_FPS` whenever `Ctx.seq`
  (bumped by every stage redraw, not by ink) moved, newest frame only, from a thread.
  A thread follows inkpad's `/state` + `/events` (SSE) and `Canvas._ink` draws the
  strokes over the stage, mapped through the `img` rect, cached as one texture per canvas.
- Extension changes only load after a Wayland log out/in; bump `version` in its
  `metadata.json` when changing it.

## Conventions

- README and UI copy are lowercase.
- Verify the GPU/PipeWire behaviour on the real desktop; tests can't touch GTK/GStreamer.
