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
- Capture: `Ctx.poll()` reads open windows from the GNOME Shell extension in
  `extension/` (ESM, shell 45–48, `GetWindows` on the session bus) every 2s and starts a
  `mutter.WindowCast` per window: `org.gnome.Mutter.ScreenCast` CreateSession →
  RecordWindow(window-id) → Start → `PipeWireStreamAdded` gives the node, and
  `pipewiresrc path=<node>` reads it from the session's PipeWire daemon. No portal or
  picker. Mosaic's own windows are skipped by app id and title, and so are dialogs and
  transients (the extension's `normal` flag). A new window is only captured once it has
  been open with a real size for `SETTLE_SECONDS`: recording a short-lived window (a
  screenshare picker) can crash GNOME 46's shell in mutter's CPU-copy path. Without the extension
  nothing is captured (a toast says so).
- `live.py`: `Stream` = one `pipewiresrc ! appsink` pipeline feeding a `LivePaintable`
  that the pool card, editor canvas and output canvas all draw (one copy per frame).
  Pipeline modes are tried in order, falling back on error before the first frame:
  DMA-BUF on the GPU (`Gdk.DmabufTextureBuilder`, linear modifier) → plain-memory
  BGRx/BGRA → `videoconvert`. Empty buffers (mutter failed to capture) are skipped, never a reason to fall back. Frames arrive on the GStreamer thread; textures are built
  on the main thread via `GLib.idle_add`. Capped at `MAX_FPS`, dropped before any copy.
  Off-stage streams are PAUSED and grab a one-shot frame every 5s for thumbnails.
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
- Extension changes only load after a Wayland log out/in; bump `version` in its
  `metadata.json` when changing it.

## Conventions

- README and UI copy are lowercase.
- Verify the GPU/PipeWire behaviour on the real desktop; tests can't touch GTK/GStreamer.
