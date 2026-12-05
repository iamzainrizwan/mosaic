"""Headless tests for layout maths and persistence: python3 -m unittest"""
import json
import os
import tempfile
import unittest

from mosaic import model
from mosaic.model import CANVAS_H, CANVAS_W, Layout, State, Tile, Window


class Geometry(unittest.TestCase):
    def test_place_new_matches_stage_height(self):
        x, y, w, h = model.place_new(Layout(), 16 / 9, 960, 540)
        self.assertEqual((x, y, w, h), (0, 0, 1920, 1080))   # empty: a 1080-high stage
        lay = Layout(tiles=[Tile("a:0", 0, 0, 1600, 900)])
        x, y, w, h = model.place_new(lay, 0.5, 2000, 450)
        self.assertEqual(h, 900)
        self.assertAlmostEqual(w / h, 0.5)
        self.assertAlmostEqual(x + w / 2, 2000)

    def test_attach_right_same_height(self):
        lay = Layout(tiles=[Tile("a:0", 0, 0, 1920, 1080), Tile("a:1", 50, 50, 10, 10)])
        x, y, w, h = model.attach(lay, 1, "right", 0.75)   # a notes window beside the slides
        self.assertEqual((x, y, h), (1920, 0, 1080))
        self.assertAlmostEqual(w, 810)
        x, y, w, h = model.attach(lay, 1, "below", 4.0)
        self.assertEqual((x, y, w, h), (0, 1080, 1920, 480))
        x, y, w, h = model.attach(lay, 1, "left", 1.0)
        self.assertEqual((x, w), (-1080, 1080))

    def test_bounds_is_the_stage(self):
        self.assertEqual(Layout().bounds(), (0, 0, CANVAS_W, CANVAS_H))
        lay = Layout(tiles=[Tile("a:0", 0, 0, 1920, 1080), Tile("a:1", 1920, 0, 810, 1080)])
        self.assertEqual(lay.bounds(), (0, 0, 2730, 1080))
        self.assertEqual(lay.bounds(skip=1), (0, 0, 1920, 1080))

    def test_output_size_keeps_stage_shape(self):
        self.assertEqual(model.output_size(2730, 1080, 1920, 1080), (1920, 760))
        self.assertEqual(model.output_size(1000, 2000, 1920, 1080), (540, 1080))

    def test_snap_move_to_edges_and_neighbours(self):
        lay = Layout(tiles=[Tile("a:0", 0, 0, 500, 300), Tile("a:1", 900, 400, 400, 300)])
        x, y = model.snap_move(lay, 1, 507, 9)
        self.assertEqual((x, y), (500, 0))      # left edge onto neighbour, top onto stage
        x, y = model.snap_move(lay, 1, 700, 600)
        self.assertEqual((x, y), (700, 600))    # nothing near: untouched

    def test_snap_resize_keeps_aspect(self):
        lay = Layout(tiles=[Tile("a:0", 0, 0, 800, 450)])
        w, h = model.snap_resize(lay, 0, 955, 16 / 9)
        self.assertEqual((w, h), (955, 955 / (16 / 9)))  # alone: nothing to snap to
        lay.tiles.append(Tile("a:1", 960, 600, 400, 300))
        w, h = model.snap_resize(lay, 0, 955, 16 / 9)
        self.assertEqual(w, 960)                 # right edge onto the neighbour's left
        self.assertAlmostEqual(w / h, 16 / 9)
        w, h = model.snap_resize(lay, 0, 5, 16 / 9)
        self.assertEqual(w, model.MIN_TILE)

    def test_fit_contain(self):
        self.assertEqual(model.fit_contain(1000, 500, 400, 400), (0, 100, 400, 200))
        self.assertEqual(model.fit_contain(0, 0, 10, 20), (0, 0, 10, 20))

    def test_hit_is_topmost(self):
        lay = Layout(tiles=[Tile("a:0", 0, 0, 500, 500), Tile("a:1", 100, 100, 100, 100)])
        self.assertEqual(lay.hit(150, 150), 1)
        self.assertEqual(lay.hit(400, 400), 0)
        self.assertEqual(lay.hit(1500, 900), -1)


def win(i, title, app="app.desktop"):
    return {"id": i, "title": title, "app_id": app}


class Windows(unittest.TestCase):
    def test_new_windows_get_records_titles_follow(self):
        st = State()
        self.assertTrue(st.sync([win(1, "notes"), win(2, "deck.pptx")]))
        self.assertEqual([w.src for w in st.windows], ["w1", "w2"])
        st.sync([win(1, "notes (edited)"), win(2, "deck.pptx")])
        self.assertEqual(st.name_of("w1"), "notes (edited)")
        st.rename("w1", "inkpad")
        st.sync([win(1, "notes again"), win(2, "deck.pptx")])
        self.assertEqual(st.name_of("w1"), "inkpad")          # renames stick

    def test_closed_unused_windows_are_forgotten(self):
        st = State()
        st.sync([win(1, "a"), win(2, "b")])
        st.layout().tiles.append(Tile("w2", 0, 0, 10, 10))
        st.sync([])
        self.assertEqual([w.src for w in st.windows], ["w2"])  # kept: a tile uses it

    def test_reopened_window_takes_over_by_title(self):
        st = State()
        st.sync([win(1, "deck.pptx", "onlyoffice.desktop")])
        st.layout().tiles.append(Tile("w1", 0, 0, 10, 10))
        st.window("w1").trim = True
        st.sync([])
        st.sync([win(7, "other.pptx", "onlyoffice.desktop"), win(8, "deck.pptx", "onlyoffice.desktop")])
        self.assertEqual(st.layout().tiles[0].src, "w8")
        self.assertTrue(st.window("w8").trim)

    def test_reopened_app_takes_over_by_similar_title(self):
        st = State()
        st.sync([win(1, "week13.pptx", "onlyoffice.desktop"), win(2, "music", "spotify.desktop")])
        st.layout().tiles.append(Tile("w1", 0, 0, 10, 10))
        st.sync([])
        st.sync([win(4, "ONLYOFFICE", "onlyoffice.desktop")])       # start page: not it
        self.assertEqual(st.layout().tiles[0].src, "w1")
        st.sync([win(4, "ONLYOFFICE", "onlyoffice.desktop"), win(5, "week14.pptx", "onlyoffice.desktop")])
        self.assertEqual(st.layout().tiles[0].src, "w5")
        self.assertEqual(st.name_of("w5"), "week14.pptx")

    def test_portal_sessions_migrate_by_title(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "state.json")
            with open(p, "w") as f:
                json.dump({"sessions": [{"id": "abc", "token": "t", "names": ["deck.pptx"], "hidden": [],
                                         "trim": [0]}],
                           "layouts": [{"id": "L", "name": "x", "tiles": [
                               {"src": "abc:0", "x": 0, "y": 0, "w": 10, "h": 10}]}],
                           "current": "L"}, f)
            st = State.load(p)
        st.sync([win(3, "deck.pptx", "onlyoffice.desktop")])
        self.assertEqual(st.layout().tiles[0].src, "w3")
        self.assertTrue(st.window("w3").trim)


class Persistence(unittest.TestCase):
    def test_roundtrip_and_layout_ops(self):
        st = State()
        st.sync([win(1, "desmos")])
        st.layout().tiles.append(Tile("w1", 1, 2, 3, 4))
        live = st.layout().id
        dup = st.add_layout(copy_from=st.layout())
        self.assertEqual(st.editing, dup.id)   # opens in the editor...
        self.assertEqual(st.current, live)     # ...without going live
        st.current = dup.id
        dup.tiles[0].x = 99
        self.assertEqual(st.layouts[0].tiles[0].x, 1)  # deep copy
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "mosaic", "state.json")
            st.save(p)
            back = State.load(p)
        self.assertEqual(back.current, dup.id)
        self.assertEqual(back.name_of("w1"), "desmos")
        self.assertEqual(back.layouts[1].tiles[0].x, 99)
        back.delete_layout(dup.id)
        self.assertEqual(back.current, back.layouts[0].id)
        back.delete_layout(back.current)                 # never deletes the last one
        self.assertEqual(len(back.layouts), 1)

    def test_edit_another_layout_without_going_live(self):
        st = State()
        first = st.layout()
        self.assertIs(st.edited(), first)          # nothing picked: edit the live one
        other = st.add_layout()
        self.assertIs(st.edited(), other)
        self.assertIs(st.layout(), first)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "state.json")
            st.save(p)
            back = State.load(p)
        self.assertEqual((back.current, back.editing), (first.id, other.id))
        back.delete_layout(other.id)               # deleting the edited one opens the live one
        self.assertEqual(back.edited().id, first.id)
        back.editing = "gone"
        self.assertEqual(back.edited().id, first.id)

    def test_missing_or_corrupt_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "state.json")
            self.assertEqual(len(State.load(p).layouts), 1)
            with open(p, "w") as f:
                f.write("{nope")
            self.assertEqual(State.load(p).layout().name, "layout 1")



class Tiling(unittest.TestCase):
    def test_tile_all_slide_and_text_side_by_side(self):
        rects = model.tile_all([16 / 9, 0.8])
        (ax, ay, aw, ah), (bx, by, bw, bh) = rects
        self.assertAlmostEqual(ah, bh)                  # one row, same height
        self.assertAlmostEqual(ax + aw, bx)             # touching, slide on the left
        self.assertAlmostEqual(aw + bw, CANVAS_W)       # spans the stage
        self.assertAlmostEqual(aw / ah, 16 / 9)
        self.assertAlmostEqual(ay + ah / 2, CANVAS_H / 2)

    def test_tile_all_four_slides_make_a_grid(self):
        rects = model.tile_all([16 / 9] * 4)
        for x, y, w, h in rects:
            self.assertAlmostEqual(w, CANVAS_W / 2)
            self.assertAlmostEqual(h, CANVAS_H / 2)
        self.assertEqual(len({(round(x), round(y)) for x, y, _w, _h in rects}), 4)

    def test_tile_all_stays_on_stage(self):
        for aspects in ([0.3], [3.0, 0.5, 1.0], [16 / 9] * 7):
            for x, y, w, h in model.tile_all(aspects):
                self.assertTrue(-1e-6 <= x and x + w <= CANVAS_W + 1e-6)
                self.assertTrue(-1e-6 <= y and y + h <= CANVAS_H + 1e-6)

    def test_reading_order(self):
        tiles = [Tile("a:0", 1000, 50, 400, 300), Tile("a:1", 0, 700, 400, 300), Tile("a:2", 0, 0, 400, 300)]
        self.assertEqual(model.reading_order(tiles), [2, 0, 1])


def frame(w, h, box, bpp=3):
    """A black w x h frame with a white box (x, y, bw, bh)."""
    bx, by, bw, bh = box
    rows = []
    for y in range(h):
        lit = by <= y < by + bh
        rows.append(b"\0" * bx * bpp + (b"\xff" if lit else b"\0") * bw * bpp + b"\0" * (w - bx - bw) * bpp)
    return b"".join(rows)


class BlackBars(unittest.TestCase):
    def test_content_box(self):
        px = frame(40, 30, (5, 3, 30, 20))
        self.assertEqual(model.content_box(px, 40 * 3, (0, 0, 40, 30)), (5, 3, 30, 20))
        self.assertEqual(model.content_box(px, 40 * 3, (10, 0, 30, 30)), (10, 3, 25, 20))  # inside a crop
        self.assertIsNone(model.content_box(b"\0" * 40 * 30 * 3, 40 * 3, (0, 0, 40, 30)))

    def test_content_box_ignores_near_black(self):
        px = bytearray(frame(10, 10, (2, 2, 6, 6)))
        px[0:3] = bytes([model.DARK] * 3)  # dark grey noise in the corner
        self.assertEqual(model.content_box(bytes(px), 30, (0, 0, 10, 10)), (2, 2, 6, 6))

    def test_trim_bars_letterbox(self):
        region = (0, 0, 1704, 1065)
        self.assertEqual(model.trim_bars(region, (0, 53, 1704, 959)), (0, 53, 1704, 959))

    def test_trim_bars_leaves_thin_edges_and_dark_frames(self):
        region = (0, 0, 1000, 600)
        self.assertEqual(model.trim_bars(region, (2, 100, 996, 400)), (0, 100, 1000, 400))
        self.assertEqual(model.trim_bars(region, (400, 250, 200, 100)), region)  # mostly dark
        self.assertEqual(model.trim_bars(region, None), region)

    def test_window_trim_survives_save(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            st = State(windows=[Window("w1", trim=True)])
            st.save(p)
            self.assertTrue(State.load(p).windows[0].trim)

if __name__ == "__main__":
    unittest.main()
