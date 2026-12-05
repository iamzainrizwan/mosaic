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
  (sessions, layouts, current layout, output size) persisted as JSON to
  `~/.config/mosaic/state.json` with an atomic tmp+replace write. Also the geometry
  helpers (placement, snapping, `fit_contain`, `tile_all`, black-bar `content_box`) and
  `match_by_look`. Tiles sit on an open canvas: the stage is `Layout.bounds()`, the box
  around the tiles (1920×1080 when empty), so it grows as windows are attached beside or
  below. The output window takes the stage's shape; the editor shows it with a margin
  and freezes its view while a tile is dragged. A tile's height follows its window's
  shape (`Ctx._on_frame`), so mosaic never adds bars of its own.
- Source ids are `"<session id>:<stream index>"`. One `Session` = one pass through the
  portal picker (may hold several windows); its `names` and `hidden` lists are indexed by
  stream index, and `token` is the portal restore token, refreshed on every start.
- `portal.py`: async xdg-desktop-portal ScreenCast flow over D-Bus
  (CreateSession → SelectSources → Start → OpenPipeWireRemote), with
  `persist_mode=PERSIST_UNTIL_REVOKED`; `restore_all()` reconnects saved sessions on
  launch. GNOME restores silently only if it still recognises the windows, otherwise it
  shows the picker (one per session), so dead sessions must not pile up: a session is
  dropped once all its windows close, and when a restore's picker is cancelled. Call `open_remote()` once **per stream**: sharing one PipeWire fd
  across pipelines corrupts the protocol and hangs.
- `live.py`: `Stream` = one `pipewiresrc ! appsink` pipeline feeding a `LivePaintable`
  that the pool card, editor canvas and output canvas all draw (one copy per frame).
  Pipeline modes are tried in order, falling back on error before the first frame:
  DMA-BUF on the GPU (`Gdk.DmabufTextureBuilder`, linear modifier) → plain-memory
  BGRx/BGRA → `videoconvert`. Frames arrive on the GStreamer thread; textures are built
  on the main thread via `GLib.idle_add`. Capped at `MAX_FPS`, dropped before any copy.
  Off-stage streams are PAUSED and grab a one-shot frame every 5s for thumbnails.
  Per-window black-bar trimming (`Session.trim`) re-measures about once a second and
  only applies a result two measurements agree on.
- `app.py`: `Ctx` is the shared hub (state, streams, casts, canvases, callback lists
  `on_select`/`on_pool`/`on_layouts`). After any change call the matching `Ctx` method
  (`changed`, `layouts_changed`, `pool_changed`): they re-run `update_activity()`
  (which streams play vs pause), redraw every canvas and save. `ControlWindow` is the
  editor (layouts sidebar, pool, editable canvas); `OutputWindow` is undecorated, sized
  in real pixels (divides by surface scale for fractional scaling).
- `canvas.py`: one `Canvas` widget used twice: `editable=True` in the control window
  (drag/resize/drop/selection chrome) and `editable=False` for the output.
- Window naming: the portal never says which window was picked. The GNOME Shell
  extension in `extension/` (ESM, shell 45–48) exports `GetWindowsWithThumbs` on the
  session bus with 64×40 PNG thumbnails; `Ctx._name_when_ready` waits for first frames,
  greyscales them and `model.match_by_look` pairs them up. Without the extension, names
  fall back to "window N". User renames are never overwritten (only names starting
  `window ` get replaced). Raw portal replies are logged to `~/.cache/mosaic/portal.log`.
- Extension changes only load after a Wayland log out/in; bump `version` in its
  `metadata.json` when changing it.

## Conventions

- README and UI copy are lowercase.
- Verify the GPU/PipeWire behaviour on the real desktop; tests can't touch GTK/GStreamer.
