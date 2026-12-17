# SPDX-License-Identifier: GPL-3.0-or-later
"""The SPECTRUMHOG mark: one picture, drawn at startup and in the About panel.

The badge's own copy of it and its start screen are in test_badge.py.
"""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from hog import actions, badge_canvas, graphics, logo, sixel, theme, widgets
from hog.app import App, VERSION
from hog.engine import configure_start
from hog.radios import AC1200_MONITOR_PROFILE, AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE
from hog.screen import Screen
from tools import make_logo

try:
    from PIL import Image
except ImportError:                                                        # only --from needs Pillow
    Image = None

SEXTANTS = {graphics.sextant(mask): mask for mask in range(64)}
CELL = (10, 22)                                                            # the uConsole terminal's cell, in pixels
SOURCE = Path(__file__).resolve().parent / "fixtures" / "logo-source.png"


def unsextant(rows):
    """The pixels that rows of sextant glyphs light, six to a cell."""
    masks = np.array([[SEXTANTS[char] for char in row] for row in rows])
    bits = (masks[..., None] >> np.arange(6)) & 1
    return bits.reshape(len(rows), -1, 3, 2).transpose(0, 2, 1, 3).reshape(len(rows) * 3, -1).astype(np.uint8)


def mark_text(rows, cell_px=None):
    """The mark's cells as plain rows of text."""
    return ["".join(text for text, _ in runs)
            for runs in widgets.mark_cells(rows, logo.columns(rows, cell_px), theme.TEXT)]


def find_mark(scr, rows=widgets.MARK_ROWS, cell_px=None):
    """The cell where a mark `rows` high starts on the screen, or None."""
    mark = mark_text(rows, cell_px)
    cols = len(mark[0])
    return next(((x, y) for y in range(scr.h - rows + 1) for x in range(scr.w - cols + 1)
                 if all("".join(cell[0] for cell in scr.cells[y + i][x:x + cols]) == row
                        for i, row in enumerate(mark))), None)


class PictureTests(unittest.TestCase):
    def test_the_picture_is_two_tones_cut_to_what_is_drawn(self):
        art = logo.art()
        self.assertEqual(art.shape, (405, 388))
        self.assertEqual(set(np.unique(art)), {logo.GROUND, logo.HOG})
        lit = art != logo.GROUND
        self.assertTrue(lit[0].any() and lit[-1].any() and lit[:, 0].any() and lit[:, -1].any())   # no empty margin
        self.assertTrue(0.18 < lit.mean() < 0.25)                          # a drawing: not a few strokes, not a solid block
        self.assertEqual(logo.check(art), "")
        self.assertAlmostEqual(logo.aspect(), 388 / 405)
        with self.assertRaises(ValueError):
            art[0, 0] = logo.HOG                                           # shared by every caller: read only

    def test_the_third_eye_and_the_three_rings_are_in_the_drawing(self):
        lit = logo.art() == logo.HOG
        self.assertTrue(lit.any(axis=1).all())
        # Down the middle: three separate arcs, then the forehead.
        starts = np.flatnonzero(np.diff(np.r_[0, lit[:120, 194]]) == 1)
        self.assertEqual(starts.tolist(), [0, 28, 56, 105])
        # The pupil is surrounded by clear space inside the third eye.
        self.assertTrue(lit[138, 194])
        self.assertFalse(lit[138, 183] or lit[138, 204])
        self.assertTrue(lit[138, 163] and lit[138, 224])

    def test_the_file_is_a_png_that_opens_as_the_same_tones(self):
        data = logo.ART.read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(data, logo.encode_png(logo.art()))               # written by the tool, byte for byte
        self.assertLess(len(data), 4096)
        tones = np.array([[0, 1, 1, 1], [1, 1, 0, 0], [1, 0, 1, 0]], dtype=np.uint8)
        self.assertTrue(np.array_equal(logo.decode_png(logo.encode_png(tones)), tones))

    @unittest.skipIf(Image is None, "Pillow is not installed")
    def test_a_picture_viewer_sees_the_hog_light_on_a_dark_ground(self):
        picture = np.asarray(Image.open(logo.ART).convert("RGB"))
        art = logo.art()
        for tone, colour in enumerate(logo.FILE_COLOURS):
            self.assertTrue((picture[art == tone] == colour).all())

    def test_other_files_are_refused(self):
        grey = badge_canvas.png(np.ones((4, 4), dtype=np.uint8))          # a PNG, but not one with a palette
        for data in (b"", b"not a picture", grey, logo.ART.read_bytes()[:-40]):
            with self.subTest(length=len(data)), self.assertRaises(Exception):
                logo.decode_png(data)

    def test_a_picture_without_a_hog_or_with_a_margin_or_a_third_tone_is_refused(self):
        art = logo.art()
        self.assertIn("two tones", logo.check(np.where(art == logo.HOG, 2, art)))
        self.assertIn("no hog", logo.check(np.zeros_like(art)))
        self.assertIn("margin", logo.check(np.pad(art, 1)))

    @unittest.skipIf(Image is None, "Pillow is not installed")
    def test_the_picture_is_the_logos_pixels(self):
        self.assertTrue(np.array_equal(make_logo.tones_of(SOURCE), logo.art()))

    @unittest.skipIf(Image is None, "Pillow is not installed")
    def test_transparent_art_uses_opacity_even_for_black_ink(self):
        image = Image.new("RGBA", (6, 5), (255, 255, 255, 0))
        image.paste((0, 0, 0, 255), (1, 1, 5, 4))
        image.putpixel((2, 2), (0, 0, 0, 127))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "black.png"
            image.save(path)
            np.testing.assert_array_equal(make_logo.tones_of(path), [[1, 1, 1, 1], [1, 0, 1, 1], [1, 1, 1, 1]])


class ResizeTests(unittest.TestCase):
    def test_the_share_at_the_pictures_own_size_is_its_tones(self):
        self.assertTrue(np.allclose(logo.share(405, 388), logo.art() == logo.HOG))

    def test_the_share_keeps_the_covered_part_at_every_size(self):
        art = logo.art()
        for size in ((306, 440), (80, 120), (33, 58), (24, 29), (7, 5), (620, 926), (500, 300)):
            with self.subTest(size=size):
                share = logo.share(*size)
                self.assertEqual(share.shape, size)
                self.assertGreaterEqual(share.min(), -1e-9)
                self.assertLessEqual(share.max(), 1 + 1e-9)
                self.assertAlmostEqual(share.mean(), (art == logo.HOG).mean(), places=9)
        twice = logo.share(*(2 * side for side in art.shape))              # each pixel four times
        self.assertTrue(np.allclose(twice, np.repeat(np.repeat(art == logo.HOG, 2, axis=0), 2, axis=1)))
        with self.assertRaises(ValueError):
            logo.share(80, 120)[0, 0] = 1.0                                # cached: read only

    def test_small_pictures_keep_strokes_that_cover_less_than_half_a_pixel(self):
        for size in ((80, 120), (40, 60), (42, 94), (29, 44), (24, 48), (24, 29)):
            with self.subTest(size=size):
                tones = logo.tones(*size)
                self.assertEqual((tones.shape, tones.dtype), (size, np.uint8))
                covered = logo.share(*size)
                self.assertTrue(tones[covered >= 0.5].all())
                self.assertFalse(tones[covered < 0.2].any())
                if min(size) >= 60:
                    self.assertTrue(np.array_equal(tones == logo.HOG, covered >= 0.5))
                else:
                    self.assertTrue(tones[covered < 0.5].any())
                self.assertTrue(set(np.unique(tones)) == {logo.GROUND, logo.HOG})
        with self.assertRaises(ValueError):
            logo.tones(80, 120)[0, 0] = logo.HOG


class CellTests(unittest.TestCase):
    def test_the_mark_takes_the_columns_the_cells_shape_asks_for(self):
        self.assertEqual([logo.columns(rows) for rows in (8, 11, 14)], [16, 22, 27])       # cells twice as tall as wide
        self.assertEqual([logo.columns(rows, CELL) for rows in (8, 11, 14)], [17, 24, 30])
        self.assertEqual(logo.columns(11, (10, 10)), 11)
        self.assertEqual(logo.columns(1, (40, 10)), 1)

    def test_cells_are_sextants_of_the_small_picture(self):
        for rows, cols in ((14, 30), (11, 24), (11, 22), (8, 16)):
            with self.subTest(rows=rows, cols=cols):
                glyphs = logo.cells(rows, cols)
                self.assertEqual((len(glyphs), {len(row) for row in glyphs}), (rows, {cols}))
                self.assertTrue(set("".join(glyphs)) <= set(SEXTANTS))
                self.assertTrue(np.array_equal(unsextant(glyphs), logo.tones(rows * 3, cols * 2)))
                self.assertTrue(set(glyphs[0]) > {" "} and set(glyphs[-1]) > {" "})   # no blank row kept
                self.assertTrue(any(row[0] != " " for row in glyphs) and any(row[-1] != " " for row in glyphs))

    def test_mark_cells_are_those_glyphs_in_one_colour(self):
        rows = widgets.mark_cells(11, 37, (1, 2, 3))
        self.assertEqual(rows, [[(text, (1, 2, 3))] for text in logo.cells(11, 37)])


class RasterTests(unittest.TestCase):
    def test_contours_keep_the_sixel_edges_and_leave_the_snout_still(self):
        cols = logo.columns(11, CELL)
        plain = widgets._mark_levels(11, cols, CELL, False)
        animated = widgets._mark_levels(11, cols, CELL, True)
        # Every ink has the same four coverage levels. Zero stays transparent.
        coverage = np.where(animated, (animated - 1) % logo.SHADES + 1, 0)
        np.testing.assert_array_equal(coverage, plain)
        self.assertLessEqual(animated.max(), (1 + logo.CONTOURS) * logo.SHADES)
        self.assertTrue((animated[:50] > logo.SHADES).any())                # halo
        self.assertTrue((animated[74:90, 106:134] > logo.SHADES).any())    # third eye
        np.testing.assert_array_equal(animated[115:135, 95:145], plain[115:135, 95:145])

    def test_the_smooth_picture_indexes_a_palette_of_shades(self):
        height, width = 306, 440
        levels = logo.raster(height, width)
        self.assertEqual((levels.shape, levels.dtype), ((height, width), np.uint8))
        share = logo.share(height, width)
        self.assertTrue(np.array_equal(levels, np.rint(share * logo.SHADES)))
        self.assertEqual(set(np.unique(levels)), set(range(logo.SHADES + 1)))              # ground, three shades, the hog
        self.assertEqual(set(levels[share > 0.999]), {logo.SHADES})        # the hog whole is one colour
        self.assertEqual(set(levels[share < 0.001]), {0})                  # the ground is left as it is

    def test_the_palette_blends_the_hog_up_from_the_ground(self):
        ground, hog = (10, 20, 30), (210, 220, 230)
        colours = logo.palette(ground, hog)
        self.assertEqual(len(colours), logo.SHADES)
        self.assertEqual(colours[-1], hog)
        self.assertEqual(colours[0], (60, 70, 80))                         # a quarter of the way to the hog
        self.assertEqual(colours[1], (110, 120, 130))


class BadgePictureTests(unittest.TestCase):
    def test_the_bitmap_is_the_small_picture_in_two_tones(self):
        self.assertEqual(logo.fit(*logo.BADGE_BOX), (96, 100))
        picture = logo.badge_bitmap()
        self.assertEqual((picture.shape, picture.dtype), ((100, 96), np.uint8))
        self.assertTrue(np.array_equal(picture, logo.tones(100, 96) != logo.GROUND))
        self.assertTrue(np.array_equal(logo.bitmap(100, 96), picture))
        self.assertEqual(logo.bitmap(40).shape, (40, 38))                 # its width follows from the picture
        self.assertTrue(0.18 < picture.mean() < 0.25)

    def test_runs_pack_a_bitmap_and_open_again(self):
        picture = logo.bitmap(100, 96)
        packed = logo.runs(picture)
        self.assertLess(len(packed), 2048)
        self.assertTrue(np.array_equal(logo.unruns(packed, 96, 100), picture))
        rows = np.array([[0, 0, 0, 0], [1, 1, 1, 1], [1, 0, 0, 1], [0, 1, 1, 0]], dtype=np.uint8)
        self.assertEqual(logo.runs(rows), bytes([0, 1, 0, 4, 2, 0, 1, 3, 1, 1, 1, 2]))
        self.assertTrue(np.array_equal(logo.unruns(logo.runs(rows), 4, 4), rows))
        with self.assertRaises(ValueError):
            logo.unruns(packed + b"\x00", 96, 100)

    def test_the_launcher_icon_is_the_mark_on_a_dark_tile(self):
        icon = logo.icon()
        self.assertEqual(icon.shape, (52, 52))
        self.assertTrue(icon[:2].all() and icon[-2:].all() and icon[:, :2].all() and icon[:, -2:].all())
        self.assertEqual(logo.fit(*logo.ICON_BOX), (34, 36))
        mark = logo.tones(36, 34)
        top, left = (52 - mark.shape[0]) // 2, (52 - mark.shape[1]) // 2
        self.assertTrue(np.array_equal(icon[top:top + mark.shape[0], left:left + mark.shape[1]], mark))
        inside = icon[2:-2, 2:-2].copy()
        inside[top - 2:top - 2 + mark.shape[0], left - 2:left - 2 + mark.shape[1]] = 0
        self.assertEqual(int(inside.sum()), 4)                             # the four cut corners, nothing else
        self.assertGreaterEqual(min(top, left) - 2, 2)                     # clear of the tile's edge

    def test_the_three_rings_stay_separate_at_each_display_size(self):
        drawn = [("start screen", logo.badge_bitmap()), ("About page", logo.bitmap(40)),
                 ("icon", logo.icon()[8:44, 9:43])]
        drawn += [("%d rows of cells" % rows, logo.tones(rows * 3, logo.columns(rows, cell) * 2))
                  for rows in (8, 11, 14) for cell in (None, CELL)]
        for name, picture in drawn:
            with self.subTest(name=name):
                h, w = picture.shape
                for side in (picture, np.fliplr(picture)):
                    # Across the middle, three arcs on each side before the cheeks.
                    edges = np.diff(np.r_[0, side[h // 2, :w // 4], 0])
                    self.assertEqual(np.count_nonzero(edges), 6)


class ToolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.icon, self.app, self.art = self.folder / "icon.png", self.folder / "app.py", self.folder / "logo.png"
        self.svg = self.folder / "logo.svg"
        self.app.write_text("before\n" + make_logo.BEGIN + "LOGO_SIZE = (1, 1)\nLOGO = unhexlify(\n)\n" + make_logo.END
                            + "after\n")
        self.art.write_bytes(logo.ART.read_bytes())
        for patched in (patch.object(make_logo, "ICON", self.icon), patch.object(make_logo, "APP", self.app),
                        patch.object(make_logo, "SVG", self.svg), patch.object(logo, "ART", self.art)):
            patched.start()
            self.addCleanup(patched.stop)
        self.addCleanup(self.forget)                                       # after the paths are the real ones again

    @staticmethod
    def forget():
        for cached in (logo.art, logo.share, logo.tones, logo.cells):
            cached.cache_clear()

    def run_tool(self, *arguments):
        with contextlib.redirect_stdout(io.StringIO()) as said:
            status = make_logo.main(list(arguments))
        return status, said.getvalue()

    def test_the_files_in_the_repository_are_the_ones_the_tool_writes(self):
        for patched in (patch.object(make_logo, "ICON", make_logo.ROOT / "badger" / "icon-spectrumhog.png"),
                        patch.object(make_logo, "SVG", make_logo.ROOT / "docs" / "logo.svg"),
                        patch.object(make_logo, "APP", make_logo.ROOT / "badger" / "spectrumhog.py")):
            patched.start()
            self.addCleanup(patched.stop)
        self.assertEqual(make_logo.ICON.read_bytes(), make_logo.icon_png())
        self.assertEqual(make_logo.ICON.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(make_logo.APP.read_text(), make_logo.with_block(make_logo.APP.read_text()))
        status, said = self.run_tool("--check")
        self.assertEqual(status, 0)
        self.assertIn("match the picture", said)

    def test_guide_outlines_keep_holes_and_diagonal_contacts(self):
        ring = np.array([[1, 1, 1], [1, 0, 1], [1, 1, 1]], dtype=bool)
        self.assertEqual(list(make_logo.outlines(ring)), ["M0 0h3v3h-3z", "M2 1h-1v1h1z"])
        diagonal = np.eye(2, dtype=bool)
        self.assertEqual(list(make_logo.outlines(diagonal)), ["M0 0h1v1h1v1h-1v-1h-1z"])

    def test_check_reports_a_missing_or_stale_guide_logo_without_rewriting_it(self):
        self.assertIn(str(self.svg), self.run_tool("--check")[1])
        self.assertFalse(self.svg.exists())
        self.assertEqual(self.run_tool()[0], 0)
        self.assertEqual(self.svg.read_text(encoding="utf-8"), make_logo.guide_svg())
        self.svg.write_text("<svg/>")
        status, said = self.run_tool("--check")
        self.assertEqual(status, 1)
        self.assertIn(str(self.svg), said)
        self.assertNotIn(str(self.icon), said)
        self.assertNotIn(str(self.app), said)
        self.assertEqual(self.svg.read_text(), "<svg/>")

    def test_the_tool_writes_the_icon_and_the_badge_apps_bitmap_and_notices_stale_ones(self):
        status, said = self.run_tool("--check")                            # no icon yet, and an empty bitmap
        self.assertEqual(status, 1)
        self.assertIn(str(self.icon), said)
        self.assertIn(str(self.app), said)
        self.assertIn("run tools/make_logo.py", said)
        self.assertFalse(self.icon.exists())
        self.assertEqual(self.run_tool()[0], 0)
        self.assertEqual(self.icon.read_bytes(), make_logo.icon_png())
        source = self.app.read_text()
        self.assertTrue(source.startswith("before\n" + make_logo.BEGIN) and source.endswith(make_logo.END + "after\n"))
        self.assertIn("LOGO_SIZE = (96, 100)\n", source)
        self.assertTrue(all(len(line) <= 106 for line in source.splitlines()))
        scope = {"unhexlify": bytes.fromhex}
        exec(source[source.index(make_logo.BEGIN):source.index(make_logo.END)], scope)
        self.assertTrue(np.array_equal(logo.unruns(scope["LOGO"], *scope["LOGO_SIZE"]), logo.badge_bitmap()))
        self.assertEqual(self.run_tool("--check")[0], 0)
        self.icon.write_bytes(self.icon.read_bytes()[:-1])
        status, said = self.run_tool("--check")
        self.assertEqual(status, 1)
        self.assertIn(str(self.icon), said)
        self.assertNotIn(str(self.app), said)
        self.run_tool()
        self.app.write_text(self.app.read_text().replace("LOGO_SIZE = (96, 100)", "LOGO_SIZE = (96, 99)"))
        status, said = self.run_tool("--check")
        self.assertEqual(status, 1)
        self.assertIn(str(self.app), said)
        self.assertNotIn(str(self.icon), said)

    def test_broken_badge_markers_stop_the_export_before_writing(self):
        self.app.write_text("before\nafter\n")
        for args in ([], ["--check"]):
            with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
                make_logo.main(args)
            self.assertIn(str(self.app), err.getvalue())
        self.assertFalse(self.icon.exists())
        self.assertFalse(self.svg.exists())

    def test_the_tool_writes_the_terminals_picture_at_a_height(self):
        picture = self.folder / "mark.png"
        status, said = self.run_tool("--png", str(picture), "--height", "60")
        self.assertEqual(status, 0)
        self.assertIn("(57x60)", said)
        levels = logo.decode_png(picture.read_bytes())
        self.assertTrue(np.array_equal(levels, logo.raster(60, 57)))
        for arguments in (["--height", "0"], ["--check", "--from", "x.png"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                make_logo.main(arguments)

    @unittest.skipIf(Image is None, "Pillow is not installed")
    def test_the_tool_takes_a_new_picture_from_an_image(self):
        rgb = np.zeros((70, 90, 3), dtype=np.uint8) + 20                   # a dark ground with a margin to cut off
        rgb[20:50, 10:80] = (250, 240, 245)                                # a light hog
        rgb[15:20, 40:44] = (250, 240, 245)                                # with a peak on its back
        rgb[30:33, 60:63] = (20, 20, 20)                                   # and an eye
        rgb[56:62, 5:86:3] = (250, 240, 245)                               # a name under it, apart, and wider
        rgb[40:44, 20:30] = (255, 0, 128)                                  # a strong colour is not light: ground
        image = self.folder / "new.png"
        Image.fromarray(rgb).save(image)
        status, said = self.run_tool("--from", str(image))
        self.assertEqual(status, 0)
        self.assertIn("(70x35)", said)                                     # the hog and its peak; the name is left out
        art = logo.art()                                                   # the tool forgot the old picture
        self.assertEqual(art.shape, (35, 70))
        self.assertEqual(art[20, 30], logo.HOG)
        self.assertEqual((art[0, 31], art[0, 29]), (logo.HOG, logo.GROUND))  # the peak
        self.assertEqual(art[16, 51], logo.GROUND)                         # the eye
        self.assertEqual(art[27, 15], logo.GROUND)                         # the coloured patch
        self.assertTrue(np.array_equal(logo.decode_png(self.art.read_bytes()), art))
        self.assertEqual(self.icon.read_bytes(), make_logo.icon_png())     # and what is made from it follows
        self.assertIn('viewBox="0 0 70 35"', self.svg.read_text(encoding="utf-8"))
        self.assertEqual(self.run_tool("--check")[0], 0)

    @unittest.skipIf(Image is None, "Pillow is not installed")
    def test_a_large_drawing_is_kept_at_a_whole_fraction_of_its_size(self):
        rgb = np.zeros((400, 1300, 3), dtype=np.uint8)
        rgb[100:260, 50:1150] = 255                                        # 1100 by 160: a third is enough
        rgb[150:180, 300:360] = 0
        image = self.folder / "large.png"
        Image.fromarray(rgb).save(image)
        status, said = self.run_tool("--from", str(image))
        self.assertEqual(status, 0)
        self.assertEqual(logo.art().shape, (53, 367))
        self.assertLessEqual(logo.art().shape[1], make_logo.WIDEST)
        self.assertEqual((logo.art()[20, 95], logo.art()[5, 95]), (logo.GROUND, logo.HOG))     # the hole, a third the size

    @unittest.skipIf(Image is None, "Pillow is not installed")
    def test_an_image_that_is_not_a_mark_changes_nothing(self):
        before = self.art.read_bytes()
        blank, missing, text = self.folder / "blank.png", self.folder / "missing.png", self.folder / "words.png"
        Image.fromarray(np.zeros((20, 20, 3), dtype=np.uint8)).save(blank)
        sparse = self.folder / "sparse.png"
        image = Image.new("RGBA", (1100, 1))
        for x in (0, 1099):
            image.putpixel((x, 0), (0, 0, 0, 255))
        image.save(sparse)
        text.write_text("not an image")
        for image in (blank, missing, text, sparse):
            with self.subTest(image=image.name), contextlib.redirect_stderr(io.StringIO()) as said:
                with self.assertRaises(SystemExit):
                    make_logo.main(["--from", str(image)])
                self.assertIn(image.name, said.getvalue())
        self.assertEqual(self.art.read_bytes(), before)
        self.assertFalse(self.icon.exists())
        self.assertFalse(self.svg.exists())


class MarkLinesTests(unittest.TestCase):
    TEXT = [("SPECTRUMHOG", (1, 2, 3)), "A sentence long enough to need more than one line in a narrow column of text.",
            "", "Receiver  one", "          two with a name that is rather long indeed"]
    ROWS, COLS = widgets.MARK_ROWS, logo.columns(widgets.MARK_ROWS)

    def texts(self, lines):
        return ["".join(text for text, _ in widgets._line_segments(line)) for line in lines]

    def test_a_wide_panel_has_the_text_beside_the_mark(self):
        lines = widgets.mark_lines(self.TEXT, 90)
        mark = mark_text(self.ROWS)
        self.assertEqual((self.ROWS, self.COLS), (11, 22))
        self.assertEqual(len(lines), len(mark))                            # the mark is the taller of the two
        self.assertEqual(lines.mark, (0, 0, 11, 22))
        self.assertEqual([text[:self.COLS] for text in self.texts(lines)], mark)
        self.assertEqual([line[:-1] for line in lines], widgets.mark_cells(11, 22, theme.OVERLAY_FG))
        words = [line[-1][0] for line in lines]
        self.assertTrue(all(len(text) <= 2 + 44 for text in words))
        shown = [text[2:] for text in words if text.strip()]
        self.assertEqual(shown[0], "SPECTRUMHOG")
        self.assertEqual(shown[1:3], ["A sentence long enough to need more than one",
                                      "line in a narrow column of text."])
        self.assertEqual(shown[-2:], ["          two with a name that is rather", "          long indeed"])
        self.assertEqual(next(line[-1][1] for line in lines if "SPECTRUMHOG" in line[-1][0]), (1, 2, 3))
        # Five lines of text against eleven of the mark: the text is centred on it.
        first = next(index for index, text in enumerate(words) if text.strip())
        last = max(index for index, text in enumerate(words) if text.strip())
        self.assertLessEqual(abs(first - (len(words) - 1 - last)), 1)

    def test_the_cells_shape_sets_the_marks_width(self):
        lines = widgets.mark_lines(self.TEXT, 90, cell_px=CELL)
        self.assertEqual(lines.mark, (0, 0, 11, 24))
        self.assertEqual([text[:24] for text in self.texts(lines)], mark_text(11, CELL))

    def test_the_text_column_narrows_before_the_mark_moves_above_it(self):
        beside = widgets.mark_lines(self.TEXT, self.COLS + 2 + 36)
        self.assertEqual(beside.mark, (0, 0, 11, 22))                      # still beside
        self.assertTrue(all(len(text) <= self.COLS + 2 + 36 for text in self.texts(beside)))
        self.assertIn("  SPECTRUMHOG", [text[self.COLS:] for text in self.texts(beside)])
        tight = widgets.mark_lines(self.TEXT, self.COLS + 1 + 36)          # a column short: the gap gives one of its two
        self.assertEqual(tight.mark, (0, 0, 11, 22))
        self.assertTrue(all(len(text) <= self.COLS + 1 + 36 for text in self.texts(tight)))
        self.assertIn(" SPECTRUMHOG", [text[self.COLS:] for text in self.texts(tight)])
        self.assertEqual([text[self.COLS + 1:] for text in self.texts(tight)],
                         [text[self.COLS + 2:] for text in self.texts(beside)])            # the same 36 columns of text
        stacked = widgets.mark_lines(self.TEXT, self.COLS + 36)
        texts = self.texts(stacked)
        mark = mark_text(self.ROWS)
        left = 36 // 2
        self.assertEqual(stacked.mark, (0, left, 11, 22))
        self.assertEqual(texts[:len(mark)], [" " * left + row for row in mark])                  # centred above
        self.assertEqual(texts[len(mark):len(mark) + 2], ["", "SPECTRUMHOG"])
        self.assertTrue(all(len(text) <= self.COLS + 36 for text in texts))

    def test_a_panel_narrower_than_the_mark_has_the_text_alone(self):
        lines = widgets.mark_lines(self.TEXT, self.COLS - 1)
        texts = self.texts(lines)
        self.assertIsNone(lines.mark)
        self.assertEqual(texts[0], "SPECTRUMHOG")
        self.assertTrue(all(len(text) <= self.COLS - 1 for text in texts))
        self.assertTrue(all(set(text) <= set(map(chr, range(32, 127))) for text in texts))       # no glyph of the mark
        self.assertIsNotNone(widgets.mark_lines(self.TEXT, self.COLS).mark)                      # it fits exactly

    def test_a_page_shorter_than_the_mark_has_the_text_alone(self):
        for room in (90, self.COLS + 10):                                  # beside the text, or above it
            with self.subTest(room=room):
                self.assertIsNotNone(widgets.mark_lines(self.TEXT, room, page=11).mark)
                lines = widgets.mark_lines(self.TEXT, room, page=10)
                self.assertIsNone(lines.mark)
                self.assertEqual(self.texts(lines)[0], "SPECTRUMHOG")
                self.assertTrue(all(len(text) <= room for text in self.texts(lines)))

    def test_the_longer_text_sets_the_height_and_the_mark_is_centred_on_it(self):
        text = ["line %d" % index for index in range(15)]
        lines = widgets.mark_lines(text, 90)
        self.assertEqual(len(lines), 15)
        self.assertEqual(lines.mark, (2, 0, 11, 22))
        art = [text[:self.COLS] for text in self.texts(lines)]
        self.assertEqual(art[2:13], mark_text(self.ROWS))
        self.assertTrue(all(row == " " * self.COLS for row in art[:2] + art[13:]))


class SplashTests(unittest.TestCase):
    def app(self, size, profile=AIOV2_PROFILE, pictures=False):
        app = App(lambda: None, demo=True, size=size, headless=True)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        configure_start(app.state, profile.default_band, "LIVE" if "LIVE" in profile.modes else profile.modes[0])
        app.scr.flush = lambda force=False: None
        if pictures:
            app.scr.sixel, app.scr.cell_px = True, CELL
        return app

    def rows_with(self, app, text):
        return [y for y, row in enumerate(app.scr.dump_text().splitlines()) if text in row]

    def below_the_mark(self, app, size, y, rows):
        name_top = y + rows + 1                                            # one row between mark and name
        name = theme.LOGO if size[0] >= len(theme.LOGO[0]) + 2 else theme.LOGO_SMALL
        dump = app.scr.dump_text().splitlines()
        if size[0] < max(map(len, name)) + 2:
            self.assertIn("SPECTRUMHOG", dump[name_top + 2])
        else:
            self.assertIn(name[0].strip(), dump[name_top])
        self.assertEqual(dump[name_top - 1].strip(), "")
        self.assertIn("for the uConsole", " ".join(dump[name_top + 6:name_top + 8]))
        self.assertIn("AIO v2 RTL-SDR  ·  v" + VERSION, dump[name_top + 7])
        self.assertEqual(self.rows_with(app, "demo radio, no hardware"), [name_top + 9])
        # The whole block is centred and inside the screen.
        self.assertLessEqual(abs(y - (size[1] - 1 - (name_top + 9))), 1)
        self.assertGreaterEqual(y, 1)

    def test_the_mark_stands_centred_over_the_name_as_tall_as_the_screen_allows(self):
        for size, rows in (((128, 32), 14), ((124, 31), 14), ((124, 27), 14), ((100, 24), 11), ((80, 24), 11),
                           ((124, 23), 10), ((60, 21), 8), ((40, 30), 14)):
            with self.subTest(size=size):
                app = self.app(size)
                app.splash()
                cols = logo.columns(rows)
                x, y = find_mark(app.scr, rows)
                self.assertEqual(x, (size[0] - cols) // 2)
                self.assertLessEqual(cols + 2, size[0])
                self.below_the_mark(app, size, y, rows)
                self.assertEqual(app.scr.images, [])                       # cells, where the terminal has no pictures
                cells = [cell for row in app.scr.cells[y:y + rows] for cell in row[x:x + cols]]
                self.assertEqual({cell[2] for cell in cells}, {theme.BG})
                self.assertEqual({cell[1] for cell in cells if cell[0] != " "}, {theme.TEXT})   # in the text's colour

    def test_a_terminal_with_pictures_gets_the_marks_own_pixels(self):
        for size, rows in (((124, 31), 14), ((128, 32), 14), ((100, 24), 11), ((60, 21), 8)):
            with self.subTest(size=size):
                app = self.app(size, pictures=True)
                app.splash()
                cols = logo.columns(rows, CELL)
                self.assertEqual(len(app.scr.images), 1)
                x, y, w, h, payload, _ = app.scr.images[0]
                self.assertEqual((x, w, h), ((size[0] - cols) // 2, cols, rows))
                self.below_the_mark(app, size, y, rows)
                self.assertTrue(all(cell == (" ", theme.TEXT, theme.BG, False)
                                    for row in app.scr.cells[y:y + rows] for cell in row[x:x + cols]))
                height = rows * CELL[1] // sixel.BAND * sixel.BAND          # whole bands: nothing under the box
                width = min(cols * CELL[0], round(height * logo.aspect()))
                levels = np.zeros((height, cols * CELL[0]), dtype=np.uint8)
                left = (cols * CELL[0] - width) // 2
                levels[:, left:left + width] = logo.raster(height, width)
                self.assertEqual(payload, sixel.encode(levels, logo.palette(theme.BG, theme.TEXT)))
                self.assertLessEqual(height, rows * CELL[1])
                self.assertLessEqual(left, CELL[0])                        # the picture fills its box

    def test_the_mark_fits_any_box_whole(self):
        self.assertEqual(logo.fit(90, 100), (90, 94))                    # as wide as the box
        self.assertEqual(logo.fit(200, 100), (96, 100))                   # as tall as the box
        self.assertEqual(logo.fit(60, 100), (60, 63))
        self.assertEqual(logo.fit(1, 1), (1, 1))

    def test_narrow_cells_make_a_wide_mark_that_is_kept_inside_the_screen(self):
        app = self.app((40, 30), pictures=True)
        app.scr.cell_px = (7, 28)                                          # 14 rows would take 54 columns
        app.splash()
        x, y, w, h, _, _ = app.scr.images[0]
        self.assertEqual((w, h), (logo.columns(9, (7, 28)), 9))
        self.assertEqual((x, w), (2, 35))
        self.below_the_mark(app, (40, 30), y, 9)

    def test_pictures_need_the_cells_size_in_pixels(self):
        app = self.app((124, 31))
        app.scr.sixel = True                                               # sixel, but the pty reports no pixels
        app.splash()
        self.assertEqual(app.scr.images, [])
        self.assertIsNotNone(find_mark(app.scr, 14))

    def test_a_screen_without_the_rows_or_columns_keeps_the_name_alone(self):
        for size in ((124, 20), (60, 20), (40, 12), (21, 30), (20, 30)):
            for pictures in (False, True):
                with self.subTest(size=size, pictures=pictures):
                    app = self.app(size, pictures=pictures)
                    app.splash()
                    self.assertEqual(app.scr.images, [])
                    text = app.scr.dump_text()
                    self.assertFalse(set(text) & (set(SEXTANTS) - set(" █▌▐")))
                    if size[0] >= 40:
                        self.assertEqual(self.rows_with(app, "demo radio, no hardware"), [size[1] // 2 + 4])
                    self.assertEqual(len(app.scr.cells), size[1])
                    self.assertTrue(all(len(row) == size[0] for row in app.scr.cells))

    def test_the_splash_names_each_receiver(self):
        for profile, name in ((AIOV2_PROFILE, "AIO v2 RTL-SDR"), (C5_PROFILE, "XIAO ESP32-C5 radio"),
                              (AC1200_PROFILE, "HackerGadgets AC1200 Wi-Fi")):
            with self.subTest(receiver=profile.key):
                for width in (40, 48, 54, 55, 60, 80, 124):
                    app = self.app((width, 12), profile)
                    app.splash()
                    text = app.scr.dump_text()
                    self.assertIn("%s  ·  v%s" % (name, VERSION), text)
                    self.assertIn("spectrum hog for the uConsole", text)
                    if width < 55:
                        self.assertIn("SPECTRUMHOG", text)
                    self.assertIn("demo radio, no hardware", text)

    def test_the_terminals_answer_ends_the_wait_for_it(self):
        app = self.app((124, 31))
        self.assertFalse(app._sixel_asked)
        app.scr.out = io.StringIO()
        with patch.dict("os.environ", {"SPECTRUMHOG_SIXEL": ""}):
            app._probe_terminal()
        self.assertTrue(app._sixel_asked)
        app._keybuf = b"\x1b[?62;4;22c"
        self.assertIsNone(app._pop_key(0))
        self.assertFalse(app._sixel_asked)
        self.assertTrue(app.scr.sixel)
        for decided in ("0", "1"):                                         # the environment decides: nothing to wait for
            with patch.dict("os.environ", {"SPECTRUMHOG_SIXEL": decided}):
                app._sixel_asked = True
                app._probe_terminal()
            self.assertFalse(app._sixel_asked)


COLS = logo.columns(widgets.MARK_ROWS)                                     # the mark's columns where the cell size is unknown


class AboutPanelTests(unittest.TestCase):
    def app(self, size=(124, 27), profile=AIOV2_PROFILE, mode="LIVE", others=()):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        configure_start(app.state, profile.default_band, mode)
        app.state.connected = True
        app.state.receiver_profiles = (profile, *others) if others else ()
        return app

    def about(self, **options):
        app = self.app(**options)
        app.handle_key("F4")
        app.draw()
        return app

    def test_f4_opens_the_panel_with_the_mark_beside_what_the_session_is(self):
        app = self.about(others=(C5_PROFILE, AC1200_MONITOR_PROFILE))
        self.assertEqual(app.overlay_kind, "about")
        text = app.scr.dump_text()
        self.assertIn(" ABOUT ", text)
        x, y = find_mark(app.scr)
        rows = text.splitlines()
        beside = [row[x + COLS:] for row in rows[y:y + 11]]
        self.assertTrue(any("SPECTRUMHOG %s" % VERSION in row for row in beside))
        self.assertTrue(any("0ct0/0ct0sec.github.com" in row for row in beside))
        self.assertTrue(any("A spectrum analyser and Wi-Fi survey" in row for row in beside))
        self.assertTrue(any("Receiver  AIO v2 RTL-SDR" in row for row in beside))
        self.assertTrue(any("Also      XIAO ESP32-C5 radio" in row for row in beside))
        self.assertTrue(any("          HackerGadgets AC1200 Wi-Fi" in row for row in beside))
        self.assertTrue(any("Theme     %s" % theme.label() in row for row in beside))
        self.assertTrue(any("GPL-3.0-or-later (LICENSE, NOTICE)" in row for row in beside))
        self.assertNotIn("Rows ", text)                                    # one page: nothing to scroll
        self.assertIn("Esc close", text)
        self.assertTrue(app.engine.cmds.empty())                           # looking at it changes nothing

    def test_one_receiver_has_no_others_to_list(self):
        app = self.about()
        text = app.scr.dump_text()
        self.assertIn("Receiver  AIO v2 RTL-SDR", text)
        self.assertNotIn("Also", text)

    def mark_colours(self, app, x, y, cols=COLS):
        cells = [cell for row in app.scr.cells[y:y + 11] for cell in row[x:x + cols]]
        self.assertEqual({cell[2] for cell in cells}, {theme.OVERLAY_BG})
        return {cell[1] for cell in cells if cell[0] != " "}

    def test_contours_cycle_in_cells_without_moving_the_mark_or_text(self):
        app = self.about()
        x, y = find_mark(app.scr)
        colours = self.mark_colours(app, x, y)
        self.assertIn(theme.OVERLAY_FG, colours)
        self.assertGreater(len(colours), 8)
        self.assertEqual(app.scr.images, [])
        before = [row[x:x + COLS] for row in app.scr.cells[y:y + 11]]
        at = app._last_frame
        for seconds in (1, 4):
            app._last_frame = at + seconds
            app.draw()
            self.assertEqual(find_mark(app.scr), (x, y))
            self.assertIn("0ct0/0ct0sec.github.com", app.scr.dump_text())
            now = [row[x:x + COLS] for row in app.scr.cells[y:y + 11]]
            self.assertEqual(now == before, seconds == 4)
        self.assertTrue(app.engine.cmds.empty())

    def test_a_theme_change_repaints_the_open_panel(self):
        app = self.about()
        self.addCleanup(theme.apply, theme.current)
        before = theme.OVERLAY_FG
        app.handle_key("F9")
        app.draw()
        self.assertNotEqual(theme.OVERLAY_FG, before)
        self.assertIn(theme.OVERLAY_FG, self.mark_colours(app, *find_mark(app.scr)))
        self.assertIn("Theme     %s" % theme.label(), app.scr.dump_text())
        theme.apply("grayscale")
        app.draw()
        greys = self.mark_colours(app, *find_mark(app.scr))
        self.assertGreater(len(greys), 2)
        self.assertTrue(all(r == g == b for r, g, b in greys))

    def pictured(self, app):
        app.scr.sixel, app.scr.cell_px = True, CELL
        app.handle_key("F4")
        app.draw()
        return app

    def test_a_terminal_with_pictures_gets_the_mark_as_one_in_the_panel(self):
        app = self.pictured(self.app())
        cols = logo.columns(11, CELL)
        self.assertEqual(len(app.scr.images), 1)
        x, y, w, h, payload, _ = app.scr.images[0]
        self.assertEqual((w, h), (cols, 11))
        inks = widgets.contour_inks(app._last_frame)
        self.assertEqual(payload, widgets._mark_picture(11, cols, CELL, theme.OVERLAY_BG, theme.OVERLAY_FG, inks))
        self.assertTrue(all(cell == (" ", theme.OVERLAY_FG, theme.OVERLAY_BG, False)
                            for row in app.scr.cells[y:y + 11] for cell in row[x:x + cols]))
        rows = app.scr.dump_text().splitlines()
        self.assertIn("SPECTRUMHOG %s" % VERSION, "".join(row[x + cols:] for row in rows[y:y + 11]))
        self.assertIn("║", rows[y][:x])                                    # inside the panel's frame
        app.draw()                                                         # the same picture again: nothing new to send
        self.assertEqual(app.scr.images[0][:5], (x, y, w, h, payload))
        app._last_frame += 1
        app.draw()
        self.assertEqual(app.scr.images[0][:4], (x, y, w, h))
        self.assertNotEqual(app.scr.images[0][4], payload)
        app._last_frame += 3
        app.draw()
        self.assertEqual(app.scr.images[0][4], payload)
        self.addCleanup(theme.apply, theme.current)
        app.handle_key("F9")
        app.draw()
        self.assertNotEqual(app.scr.images[0][4], payload)                 # the next theme's colours

    def test_a_mark_scrolled_half_out_of_the_page_stays_in_cells(self):
        app = self.pictured(self.app(size=(60, 20)))                       # the mark above the text, a page to scroll
        self.assertEqual(len(app.scr.images), 1)
        self.assertEqual(app.scr.images[0][2:4], (logo.columns(11, CELL), 11))
        app.handle_key("DOWN")
        app.draw()
        self.assertEqual(app.scr.images, [])
        rows = app.scr.dump_text().splitlines()
        mark = mark_text(11, CELL)
        y = next(index for index, row in enumerate(rows) if mark[1].strip() in row)
        self.assertTrue(all(mark[1 + step].strip() in rows[y + step] for step in range(10)))    # its lower ten rows
        app.handle_key("HOME")
        app.draw()
        self.assertEqual(len(app.scr.images), 1)

    def test_help_over_the_panel_hides_its_picture(self):
        app = self.pictured(self.app())
        app.handle_key("h")
        app.draw()
        shown = [image for image in app.scr.images
                 if app.scr._under(*image[:4]) == image[5]]               # what the next flush would still paint
        self.assertEqual(shown, [])

    def test_narrower_screens_put_the_mark_above_the_text_then_drop_it(self):
        app = self.about(size=(80, 24))
        x, y = find_mark(app.scr)
        self.assertIn("SPECTRUMHOG %s" % VERSION, "".join(row[x + COLS:] for row in app.scr.dump_text().splitlines()[y:y + 11]))
        app = self.about(size=(60, 20))
        x, y = find_mark(app.scr)
        self.assertTrue(all(row[x + COLS:x + COLS + 10].strip(" ║█░") == ""  # no text beside it: the scroll bar, the frame
                            for row in app.scr.dump_text().splitlines()[y:y + 11]))
        self.assertIn("Rows 1-", app.scr.dump_text())                      # the text follows, a page down
        app.handle_key("END")
        app.draw()
        self.assertIn("GPL-3.0-or-later (LICENSE, NOTICE)", app.scr.dump_text())
        app = self.about(size=(40, 12))                                    # a page of four rows: the text alone
        text = app.scr.dump_text()
        self.assertFalse(set(text) & (set(SEXTANTS) - set(" █▌▐")))
        self.assertIn("SPECTRUMHOG %s" % VERSION, text)
        self.assertIn("0ct0/0ct0sec.github.com", text)
        self.assertIn("A spectrum analyser and Wi-Fi", text)
        self.assertNotIn("survey terminal for the ClockworkPi", text.splitlines()[5])   # wrapped, not cut
        app = self.about(size=(60, 18))                                    # a page of ten rows, one short of the mark
        self.assertFalse(set(app.scr.dump_text()) & (set(SEXTANTS) - set(" █▌▐")))
        self.assertIsNotNone(find_mark(self.about(size=(60, 19)).scr))

    def test_it_closes_like_the_other_reading_panels_and_keeps_help_one_key_away(self):
        for key in ("ESC", "q", "ENTER"):
            with self.subTest(key=key):
                app = self.about()
                app.handle_key(key)
                self.assertIsNone(app.panel)
                self.assertFalse(app.quit)
        app = self.about()
        about = app.panel
        app.handle_key("h")
        self.assertEqual(app.overlay_kind, "help")
        app.handle_key("ESC")
        self.assertIs(app.panel, about)
        app.handle_key("F4")                                               # not a toggle, and not a second panel
        self.assertIs(app.panel, about)
        app.handle_key("F10")
        self.assertTrue(app.quit)

    def test_about_precedes_the_badge_in_session_on_every_receiver(self):
        for profile, mode in ((AIOV2_PROFILE, "LIVE"), (AIOV2_PROFILE, "ADSB"), (AIOV2_PROFILE, "FM"),
                              (C5_PROFILE, "PANO"), (C5_PROFILE, "BLE"), (AC1200_PROFILE, "WIFI"),
                              (AC1200_MONITOR_PROFILE, "WIFI")):
            with self.subTest(receiver=profile.key, mode=mode):
                app = self.app(profile=profile, mode=mode)
                session = dict(app._feature_groups())["Session"]
                tools = [action for action in session if action.key.startswith("F")]
                self.assertEqual([action.key for action in tools], ["F4", "F5", "F6", "F8"])
                self.assertEqual([(action.key, action.label) for action in tools[:2]],
                                 [("F4", "About SPECTRUMHOG"), ("F5", "Badger 2040 W badge")])
                app.handle_key("F4")
                self.assertEqual(app.overlay_kind, "about")
                app.draw()
                self.assertIn("SPECTRUMHOG %s" % VERSION, app.scr.dump_text())

    def test_the_menu_runs_it_and_the_panel_survives_a_receiver_switch(self):
        app = self.app(others=(C5_PROFILE,))
        app.handle_key("/")
        menu = app.overlay
        menu.change_group(next(index for index, (name, _) in enumerate(menu.groups) if name == "Session") - menu.group)
        app.handle_key("HOME")
        for _ in range(3):  # Pause, capture and log precede the function keys.
            app.handle_key("DOWN")
        self.assertEqual(menu.action.key, "F4")
        app.handle_key("ENTER")
        self.assertEqual(app.overlay_kind, "about")
        app.state.profile = C5_PROFILE                                     # F3 from another head, say
        configure_start(app.state, C5_PROFILE.default_band, "LIVE")
        app.draw()
        self.assertEqual(app.overlay_kind, "about")
        self.assertIn("Receiver  XIAO ESP32-C5 radio", app.scr.dump_text())
        self.assertIn("Also      AIO v2 RTL-SDR", app.scr.dump_text())

    def test_the_keyboard_reference_lists_the_key_and_the_panel(self):
        from hog.key_reference import markdown
        for receiver in ("c5", "aiov2", "ac1200", "aiov2-wifi"):
            with self.subTest(receiver=receiver):
                rows = [row for row in markdown(receiver).splitlines() if "`F4`" in row]
                self.assertEqual(len(rows), 1)
                self.assertIn("About SPECTRUMHOG", rows[0])
                close = next(row for row in markdown(receiver).splitlines() if "`ESC` / `q` | Close panel" in row)
                self.assertIn("about", close.split("|")[1])

    def test_the_key_is_not_taken_inside_other_panels_or_frequency_entry(self):
        app = self.app()
        app.handle_key("l")
        app.handle_key("F4")
        self.assertEqual(app.overlay_kind, "log")
        app.handle_key("ESC")
        app.handle_key("f")
        app.handle_key("F4")
        self.assertIsNotNone(app.tune_entry)
        self.assertIsNone(app.panel)
        self.assertIsNone(actions.resolve(actions.snapshot(app, owner="log"), "F4"))


class DrawMarkTests(unittest.TestCase):
    def screen(self, size=(60, 20), pictures=False):
        scr = Screen(io.StringIO())
        scr.resize(size)
        scr.fill(0, 0, size[0], size[1], " ", theme.TEXT, (9, 9, 9))
        if pictures:
            scr.sixel, scr.cell_px = True, CELL
        return scr

    def test_draw_mark_draws_cells_in_its_colours_and_reports_its_width(self):
        scr = self.screen()
        self.assertEqual(widgets.draw_mark(scr, 3, 1, 11, fg=(200, 100, 50), bg=(9, 9, 9)), 22)
        self.assertEqual(find_mark(scr, 11), (3, 1))
        cells = [cell for row in scr.cells[1:12] for cell in row[3:25]]
        self.assertEqual({cell[2] for cell in cells}, {(9, 9, 9)})
        self.assertEqual({cell[1] for cell in cells if cell[0] != " "}, {(200, 100, 50)})
        self.assertFalse(any(cell[3] for cell in cells))                   # never bold
        self.assertEqual(widgets.draw_mark(scr, 50, 15, 8), 16)            # off two edges: clipped, no error
        self.assertEqual((len(scr.cells), len(scr.cells[0])), (20, 60))
        self.assertEqual(scr.cells[15][50][1:3], (theme.TEXT, theme.BG))   # the theme's own colours by default
        self.assertEqual(scr.images, [])

    def test_draw_mark_registers_a_picture_and_blanks_the_cells_under_it(self):
        scr = self.screen(pictures=True)
        self.assertEqual(widgets.draw_mark(scr, 3, 1, 11, fg=(200, 100, 50), bg=(9, 9, 9)), 24)
        self.assertEqual([image[:4] for image in scr.images], [(3, 1, 24, 11)])
        self.assertTrue(scr.images[0][4].startswith("\x1bP") and scr.images[0][4].endswith("\x1b\\"))
        self.assertTrue(all(cell == (" ", (200, 100, 50), (9, 9, 9), False)
                            for row in scr.cells[1:12] for cell in row[3:27]))
        self.assertEqual(scr.cells[0][3][2], (9, 9, 9))                    # nothing outside the box
        self.assertEqual(scr.cells[12][3][0], " ")

    def test_a_picture_that_would_leave_the_screen_is_drawn_in_cells(self):
        for x, y in ((40, 1), (3, 9), (-2, 1)):                           # past the right edge, on the last row, left of the screen
            with self.subTest(x=x, y=y):
                scr = self.screen(pictures=True)
                widgets.draw_mark(scr, x, y, 11)
                self.assertEqual(scr.images, [])
                self.assertTrue(any(cell[0] not in " " for row in scr.cells for cell in row))

    def test_the_picture_is_made_once_for_a_size_and_its_colours(self):
        widgets._mark_picture.cache_clear()
        arguments = (11, 24, CELL, (1, 2, 3), (200, 210, 220))
        first = widgets._mark_picture(*arguments)
        self.assertIs(widgets._mark_picture(*arguments), first)
        self.assertNotEqual(widgets._mark_picture(11, 24, CELL, (9, 9, 9), (200, 210, 220)), first)
        self.assertEqual(widgets._mark_picture.cache_info().misses, 2)
        # 240 pixel rows are forty whole sixel bands: no partial band reaches the row below the box.
        self.assertEqual(first.count("-") + 1, 11 * 22 // sixel.BAND)


if __name__ == "__main__":
    unittest.main()
