<p align="center">
  <img src="data/io.github.iamzainrizwan.mosaic.svg" width="112" alt="mosaic logo">
</p>

<h1 align="center">mosaic</h1>

tile live app windows onto one 1920×1080 stage, flip between saved layouts, and
screenshare just that stage. a small, single-purpose take on what OBS scenes do,
for GNOME on Wayland.

- **pool**: every open window shows up on its own, no picker
- **layouts**: which window goes where and how big. edit any layout while another one
  stays on the output, then put it live with one click
- **swap**: drag a different window onto a tile to replace it, keeping the slot
- **output**: a clean window with nothing but the stage. park it on another workspace,
  press F11, and share it in Meet / Zoom / Discord
- remembers your tiles between launches; a reopened app takes its old tiles back

## run

needs GTK 4, libadwaita, PyGObject and GStreamer with the PipeWire plugin. on
Ubuntu 24.04 / Debian:

```
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gstreamer-1.0 \
  gir1.2-gst-plugins-base-1.0 gstreamer1.0-pipewire gstreamer1.0-plugins-base
./install.sh     # puts `mosaic` on PATH and in the app grid
mosaic
```

or without installing: `python3 -m mosaic` from the repo.

**shell extension:** `install.sh` also installs a small GNOME Shell extension
(`extension/`) that lists your open windows over D-Bus and draws thumbnails for the
pool. mosaic captures each window it puts on a tile straight from GNOME's screencast
service. On Wayland a new or updated extension only loads after you log out and back in
once. Without it mosaic can't see any windows.

## use

1. open the apps you want to show: they appear in the pool after a few seconds
2. drag windows from the pool onto the stage. drag to move, pull the bottom-right
   corner to resize. tiles snap to edges, thirds, the centre and each other
3. make more layouts (new / duplicate). clicking one opens it in the editor while the
   output keeps showing the live one (marked **live**); press ▶ on its preview,
   double-click it or hit **put it live** to put it live
4. pick an output size in the header (1920×1080 or 1280×720, in real screen pixels),
   drag the output window to another workspace and share it. it has no title bar, so
   the share is only the stage: drag anywhere on it to move it, double-click or F11 for
   fullscreen

only windows on a tile are captured: the live and edited layouts at up to 30fps, the
rest of the layouts paused. pool-only windows aren't captured at all; their thumbnails
come from the extension every few seconds.

**ipad ink**: with [inkpad](https://github.com/iamzainrizwan/inkpad) running, the
tablet button in the header has **stream screen to ipad**: the live stage streams to an
inkpad page (one per layout; the ipad jumps to it), at up to 6 frames a second while
anything on it changes. whatever you write over it on the ipad shows on the output,
live, on top of the windows. stopping the stream leaves the last frame as a still;
**send one snapshot** sends just a still. **clear ink** wipes the writing.

state lives in `~/.config/mosaic/state.json`.

## tests

```
python3 -m unittest
```

## licence

MIT
