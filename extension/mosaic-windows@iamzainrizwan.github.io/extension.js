// mosaic windows: lists the open windows (title, app, sizes) on the session bus so
// mosaic can capture each one straight from GNOME's screencast service, and renders
// small thumbnails for the windows mosaic isn't capturing (its pool).
//
//   gdbus call --session --dest org.gnome.Shell \
//     --object-path /io/github/iamzainrizwan/Mosaic \
//     --method io.github.iamzainrizwan.Mosaic.GetWindows
import Cairo from 'cairo';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const THUMB_W = 320, THUMB_H = 200;

// The window's frame (no shadow), scaled to fit THUMB_W x THUMB_H and saved as a png in
// the user's runtime dir. Returns the path, or '' when there's nothing to draw: a
// minimised or still-mapping window is skipped, never asked for an image.
function thumbnail(actor, w) {
    try {
        const f = w.get_frame_rect(), b = w.get_buffer_rect();
        if (w.minimized || !actor.visible || f.width <= 0 || f.height <= 0 || b.width <= 0)
            return '';
        const img = actor.get_image(null);
        if (!img || img.getWidth() <= 0 || img.getHeight() <= 0)
            return '';
        const k = img.getWidth() / b.width;  // image pixels per logical pixel
        const cw = f.width * k, ch = f.height * k;
        const s = Math.min(THUMB_W / cw, THUMB_H / ch, 1);
        const out = new Cairo.ImageSurface(Cairo.Format.ARGB32,
            Math.max(1, Math.round(cw * s)), Math.max(1, Math.round(ch * s)));
        const cr = new Cairo.Context(out);
        cr.scale(s, s);
        cr.setSourceSurface(img, -(f.x - b.x) * k, -(f.y - b.y) * k);
        cr.paint();
        const dir = GLib.build_filenamev([GLib.get_user_runtime_dir(), 'mosaic-thumbs']);
        GLib.mkdir_with_parents(dir, 0o700);
        const path = GLib.build_filenamev([dir, `${w.get_id()}.png`]);
        out.writeToPNG(path);
        cr.$dispose();
        return path;
    } catch (e) {
        return '';
    }
}

const IFACE = `
<node>
  <interface name="io.github.iamzainrizwan.Mosaic">
    <method name="GetWindows">
      <arg type="s" direction="out" name="windows_json"/>
    </method>
    <method name="GetThumbs">
      <arg type="at" direction="in" name="ids"/>
      <arg type="s" direction="out" name="paths_json"/>
    </method>
  </interface>
</node>`;

export default class MosaicWindows extends Extension {
    enable() {
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._dbus.export(Gio.DBus.session, '/io/github/iamzainrizwan/Mosaic');
    }

    disable() {
        this._dbus?.flush();
        this._dbus?.unexport();
        this._dbus = null;
    }

    // {window id: png path} for the given windows ('' when it can't be drawn now)
    GetThumbs(ids) {
        const want = new Set(ids.map(Number));
        const out = {};
        for (const actor of global.get_window_actors()) {
            const w = actor.get_meta_window();
            if (w && want.has(Number(w.get_id())))
                out[w.get_id()] = thumbnail(actor, w);
        }
        return JSON.stringify(out);
    }

    GetWindows() {
        const tracker = Shell.WindowTracker.get_default();
        const out = [];
        for (const actor of global.get_window_actors()) {
            const w = actor.get_meta_window();
            if (!w || w.is_skip_taskbar())
                continue;
            const app = tracker.get_window_app(w);
            const f = w.get_frame_rect();
            const b = w.get_buffer_rect();
            const mon = w.get_monitor();  // -1 when the window isn't on any monitor
            out.push({
                id: w.get_id(),
                title: w.get_title() ?? '',
                app: app?.get_name() ?? '',
                app_id: app?.get_id() ?? '',
                frame: [f.width, f.height],
                buffer: [b.width, b.height],
                scale: mon >= 0 ? global.display.get_monitor_scale(mon) : 1,
                minimized: w.minimized,
                // dialogs, pickers and popups: mosaic leaves these alone
                normal: w.get_window_type() === Meta.WindowType.NORMAL && !w.get_transient_for(),
            });
        }
        return JSON.stringify(out);
    }
}
