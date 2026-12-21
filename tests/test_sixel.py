# SPDX-License-Identifier: GPL-3.0-or-later
"""Sixel overlays: the encoder, the screen's repaint and erase rules, and terminal detection."""
import io
import unittest
import unittest.mock

import numpy as np

from hog import sixel, theme
from hog.app import App
from hog.screen import Screen


def decode(payload):
    """Replay a sixel string into (levels, declared size, palette, transparent)."""
    assert payload.startswith("\x1bP") and payload.endswith("\x1b\\")
    params, _, body = payload[2:-2].partition("q")
    transparent = params.split(";")[1] == "1"
    assert body.startswith('"')
    raster, body = body[1:].split("#", 1)
    width, height = (int(v) for v in raster.split(";")[2:4])
    palette, levels = {}, {}
    colour, x, band, i = 0, 0, 0, 0
    body = "#" + body
    while i < len(body):
        ch = body[i]
        if ch == "#":
            j = i + 1
            while j < len(body) and (body[j].isdigit() or body[j] == ";"):
                j += 1
            fields = body[i + 1:j].split(";")
            colour = int(fields[0])
            if len(fields) > 1:
                palette[colour] = tuple(int(v) for v in fields[2:5])
            i = j
        elif ch == "!":
            j = i + 1
            while body[j].isdigit():
                j += 1
            count, ch = int(body[i + 1:j]), body[j]
            for _ in range(count):
                _plot(levels, x, band, ch, colour)
                x += 1
            i = j + 1
        elif ch == "$":
            x, i = 0, i + 1
        elif ch == "-":
            band, x, i = band + 1, 0, i + 1
        else:
            _plot(levels, x, band, ch, colour)
            x, i = x + 1, i + 1
    return levels, (width, height), palette, transparent


def _plot(levels, x, band, ch, colour):
    bits = ord(ch) - 63
    assert 0 <= bits < 64, ch
    for dy in range(6):
        if bits >> dy & 1:
            levels[x, band * 6 + dy] = colour


class EncoderTests(unittest.TestCase):
    def test_round_trip_keeps_every_painted_pixel_and_leaves_the_rest_transparent(self):
        rng = np.random.default_rng(7)
        image = rng.integers(0, 4, size=(20, 13)).astype(np.uint8)
        image[:3] = 0
        payload = sixel.encode(image, [(255, 0, 0), (0, 255, 0), (57, 255, 20)])
        levels, size, palette, transparent = decode(payload)
        self.assertTrue(transparent)
        self.assertEqual(size, (13, 20))
        self.assertEqual(palette, {1: (100, 0, 0), 2: (0, 100, 0), 3: (22, 100, 8)})
        painted = {(x, y): int(image[y, x]) for y in range(20) for x in range(13) if image[y, x]}
        self.assertEqual(levels, painted)
        # Whole bands only, and no band after the last one with data.
        self.assertEqual(payload.count("-"), 3)
        self.assertEqual(sixel.rows_covered(image, 22), 2)
        self.assertEqual(sixel.rows_covered(image[:18], 22), 1)

    def test_runs_compress_and_blank_tails_are_dropped(self):
        image = np.zeros((6, 40), dtype=np.uint8)
        image[:, 2:30] = 1
        payload = sixel.encode(image, [(1, 2, 3)])
        self.assertIn("#1??!28~$", payload)
        self.assertEqual(decode(payload)[0], {(x, y): 1 for x in range(2, 30) for y in range(6)})
        self.assertNotIn("-", payload)

    def test_scrolling_reuses_indices_but_respects_palette_and_band_shape(self):
        palette = [(255, 0, 0), (0, 255, 0)]
        stripe = np.array([1, 2, 0, 2, 1, 0], dtype=np.uint8)
        first = np.tile(stripe, (6, 1))
        second = np.roll(first, 1, axis=1)
        sixel.encode(np.vstack((first, second)), palette)
        with unittest.mock.patch.object(sixel, "_runs", wraps=sixel._runs) as runs:
            levels, _, inks, _ = decode(sixel.encode(second, palette[::-1]))
        runs.assert_not_called()
        self.assertEqual(inks[1], (0, 100, 0))
        self.assertEqual(levels[2, 5], 2)
        self.assertNotIn((2, 5), decode(sixel.encode(second, palette[:1]))[0])
        wide, size, _, _ = decode(sixel.encode(second.reshape(3, 12), palette))
        self.assertEqual(size, (12, 3))
        self.assertEqual(wide[8, 2], 2)

    def test_sparse_large_palette_keeps_empty_and_partial_bands(self):
        image = np.zeros((20, 31), dtype=np.uint8)
        image[0, :8] = 255
        image[5, 10:20] = 127
        image[18:, 23:28] = 1
        palette = [(index, 255 - index, index // 2) for index in range(255)]
        payload = sixel.encode(image, palette)
        levels, size, encoded_palette, transparent = decode(payload)
        self.assertTrue(transparent)
        self.assertEqual(size, (31, 20))
        self.assertEqual(len(encoded_palette), 255)
        self.assertEqual(levels, {(x, y): int(image[y, x]) for y in range(20)
                                  for x in range(31) if image[y, x]})
        self.assertEqual(payload.count("-"), 3)

    def test_run_lengths_cover_every_sixel_pattern_and_compression_boundary(self):
        for leading in (0, 1, 3, 4, 250):
            for count in (1, 2, 3, 4, 5, 130):
                with self.subTest(leading=leading, count=count):
                    bits = np.concatenate((np.zeros(leading, dtype=np.uint8),
                                           np.repeat(np.arange(1, 64, dtype=np.uint8), count),
                                           np.zeros(20, dtype=np.uint8)))
                    prefix = "!%d?" % leading if leading > 3 else "?" * leading
                    expected = prefix + "".join("!%d%s" % (count, chr(63 + value))
                                               if count > 3 else chr(63 + value) * count
                                               for value in range(1, 64))
                    self.assertEqual(sixel._runs(bits), expected)
        for bits in (np.zeros(100, dtype=np.uint8), np.empty(0, dtype=np.uint8)):
            self.assertEqual(sixel._runs(bits), "")
        self.assertEqual(sixel._runs(np.array([1, 0, 0, 0, 0, 1], dtype=np.uint8)), "@!4?@")
        mixed = np.repeat(np.array([0, 1, 0, 63, 0, 2, 0], dtype=np.uint8), [4, 4, 3, 5, 400, 1, 7])
        self.assertEqual(sixel._runs(mixed), "!4?!4@???!5~!400?A")

    def test_many_inks_preserve_partial_bands_strides_and_undefined_colours(self):
        rng = np.random.default_rng(31)
        # Noncontiguous input, every byte value, an empty band, and a final
        # partial band exercise dense packing and transparency together.
        image = rng.integers(0, 256, size=(257, 19), dtype=np.uint8).T
        image[0] = np.arange(257) % 256
        image[6:12] = 0
        for colours in (3, 17, 255):
            with self.subTest(colours=colours):
                palette = [(i, 255 - i, i // 2) for i in range(colours)]
                payload = sixel.encode(image, palette)
                levels, size, _, transparent = decode(payload)
                expected = {(x, y): int(image[y, x]) for y in range(19) for x in range(257)
                            if 0 < image[y, x] <= colours}
                self.assertEqual(levels, expected)
                self.assertEqual(size, (257, 19))
                self.assertTrue(transparent)
                self.assertEqual(payload.count("-"), 3)


class ScreenOverlayTests(unittest.TestCase):
    def screen(self):
        scr = Screen(out=io.StringIO())
        scr.resize((20, 8))
        self.addCleanup(scr.out.close)
        return scr

    def take(self, scr):
        text = scr.out.getvalue()
        scr.out.truncate(0)
        scr.out.seek(0)
        return text

    def test_cell_pixels_come_from_the_pty_or_stay_unknown(self):
        scr = self.screen()
        self.assertIsNone(scr.cell_px)
        self.assertFalse(scr.sixel)
        import struct
        scr.resize((60, 27))
        out, scr.out = scr.out, unittest.mock.Mock(fileno=lambda: 1)
        try:
            for reported, expected in (((27, 60, 600, 594), (10, 22)), ((27, 60, 0, 0), None),
                                       ((27, 60, 59, 594), None), ((24, 80, 800, 528), None)):
                with unittest.mock.patch("hog.screen.fcntl.ioctl", return_value=struct.pack("HHHH", *reported)):
                    self.assertEqual(scr._cell_pixels(), expected, reported)
        finally:
            scr.out = out

    def test_spill_rows_count_for_scrolling_but_not_for_repainting(self):
        scr = self.screen()
        # Rows 0-7: data reaching row 7 would scroll, data reaching row 6 is fine.
        self.assertFalse(scr.image(0, 6, 2, 1, "SPILL", spill=1))
        self.assertTrue(scr.image(0, 5, 2, 1, "SPILL", spill=1))
        scr.flush()
        self.take(scr)
        scr.clear()
        scr.put(0, 6, "info changes")
        scr.image(0, 5, 2, 1, "SPILL", spill=1)
        scr.flush()
        out = self.take(scr)
        self.assertIn("changes", out)
        self.assertNotIn("SPILL", out)

    def test_repainting_a_lower_overlay_repaints_the_ones_stacked_on_it(self):
        scr = self.screen()
        scr.image(1, 1, 4, 2, "UNDER")
        scr.image(3, 2, 4, 2, "ABOVE")
        scr.image(12, 1, 2, 2, "APART")
        scr.flush()
        self.take(scr)
        scr.clear()
        scr.put(1, 1, "x")   # under UNDER only
        scr.image(1, 1, 4, 2, "UNDER")
        scr.image(3, 2, 4, 2, "ABOVE")
        scr.image(12, 1, 2, 2, "APART")
        scr.flush()
        out = self.take(scr)
        self.assertLess(out.index("UNDER"), out.index("ABOVE"))
        self.assertNotIn("APART", out)
        # A change under the top overlay alone leaves the lower one in place.
        scr.clear()
        scr.put(1, 1, "x")
        scr.put(6, 3, "y")   # under ABOVE only
        scr.image(1, 1, 4, 2, "UNDER")
        scr.image(3, 2, 4, 2, "ABOVE")
        scr.image(12, 1, 2, 2, "APART")
        scr.flush()
        out = self.take(scr)
        self.assertIn("ABOVE", out)
        self.assertNotIn("UNDER", out)

    def test_sixel_replacement_keeps_erase_and_repaint_in_one_update(self):
        scr = self.screen()
        scr.sixel = True
        for image in ("FIRST", "SECOND"):
            scr.clear()
            scr.image(2, 1, 3, 2, image)
            scr.flush()
            out = self.take(scr)
            self.assertTrue(out.startswith("\x1b[?2026h"))
            self.assertTrue(out.endswith(image + "\x1b[?2026l"))
            if image == "SECOND":
                self.assertEqual(out.count("\x1b[2;3H"), 2)  # erase, then replace
        scr.flush()
        self.assertEqual(self.take(scr), "")
        scr.put(0, 0, "heading")
        scr.flush()
        self.assertNotIn("?2026", self.take(scr))

    def test_overlay_is_written_after_the_cells_and_only_when_needed(self):
        scr = self.screen()
        scr.put(0, 0, "map")
        self.assertTrue(scr.image(2, 1, 3, 2, "PAYLOAD"))
        scr.flush()
        out = self.take(scr)
        self.assertTrue(out.endswith("\x1b[2;3HPAYLOAD"))
        self.assertLess(out.index("map"), out.index("PAYLOAD"))
        # Nothing changed: no bytes at all, the terminal still shows the overlay.
        scr.clear()
        scr.put(0, 0, "map")
        scr.image(2, 1, 3, 2, "PAYLOAD")
        scr.flush()
        self.assertEqual(self.take(scr), "")
        # A cell under the overlay changed: the terminal erased that part, so repaint.
        scr.clear()
        scr.put(0, 0, "map")
        scr.put(3, 2, "x")
        scr.image(2, 1, 3, 2, "PAYLOAD")
        scr.flush()
        out = self.take(scr)
        self.assertIn("x", out)
        self.assertTrue(out.endswith("PAYLOAD"))
        # A change elsewhere leaves the overlay alone.
        scr.clear()
        scr.put(0, 0, "map")
        scr.put(3, 2, "x")
        scr.put(10, 6, "far")
        scr.image(2, 1, 3, 2, "PAYLOAD")
        scr.flush()
        out = self.take(scr)
        self.assertIn("far", out)
        self.assertNotIn("PAYLOAD", out)

    def test_reordered_overlapping_images_follow_the_new_draw_order(self):
        scr = self.screen()
        lower = (1, 1, 4, 2, "LOWER")
        upper = (3, 2, 4, 2, "UPPER")
        top = (1, 1, 1, 1, "TOP")
        apart = (12, 1, 2, 2, "APART")
        for image in (lower, upper, top, apart):
            scr.image(*image)
        scr.flush()
        self.take(scr)

        scr.clear()
        for image in (upper, lower, top, apart):
            scr.image(*image)
        scr.flush()
        out = self.take(scr)
        # LOWER now covers UPPER, and repainting it must restore TOP too.
        self.assertLess(out.index("LOWER"), out.index("TOP"))
        self.assertNotIn("UPPER", out)
        self.assertNotIn("APART", out)
        scr.flush()
        self.assertEqual(self.take(scr), "")

    def test_reordered_disjoint_images_do_not_need_repainting(self):
        scr = self.screen()
        left = (1, 1, 4, 2, "LEFT")
        right = (5, 1, 4, 2, "RIGHT")
        for image in (left, right):
            scr.image(*image)
        scr.flush()
        self.take(scr)
        scr.clear()
        for image in (right, left):
            scr.image(*image)
        scr.flush()
        self.assertEqual(self.take(scr), "")

    def test_repeated_identical_images_do_not_repaint_an_unchanged_stack(self):
        scr = self.screen()
        plane = (1, 1, 4, 2, "PLANE")
        crossing = (3, 2, 4, 2, "CROSSING")
        # Co-located aircraft can register the same sprite on either side
        # of another overlapping aircraft. The last copy determines depth.
        for image in (plane, crossing, plane):
            scr.image(*image)
        scr.flush()
        self.take(scr)
        scr.flush()
        self.assertEqual(self.take(scr), "")

        # Removing the top copy exposes the crossing aircraft, even though
        # both payloads still appear in the frame.
        scr.clear()
        for image in (plane, crossing):
            scr.image(*image)
        scr.flush()
        out = self.take(scr)
        self.assertIn("CROSSING", out)
        self.assertNotIn("PLANE", out)
        scr.flush()
        self.assertEqual(self.take(scr), "")

    def test_moved_or_vanished_overlay_rewrites_the_cells_it_covered(self):
        scr = self.screen()
        scr.image(2, 1, 3, 2, "ONE")
        scr.flush()
        self.take(scr)
        scr.clear()
        scr.image(4, 1, 3, 2, "ONE")
        scr.flush()
        out = self.take(scr)
        # Rows 2 and 3 from column 3: the old footprint, rewritten blank.
        self.assertIn("\x1b[2;3H", out)
        self.assertIn("\x1b[3;3H", out)
        self.assertTrue(out.endswith("\x1b[2;5HONE"))
        scr.clear()
        scr.flush()
        out = self.take(scr)
        self.assertIn("\x1b[2;5H", out)
        self.assertNotIn("ONE", out)
        self.assertEqual(scr._shown, [])

    def test_overlay_drawn_over_later_in_the_frame_stays_hidden(self):
        scr = self.screen()
        scr.image(2, 1, 3, 2, "UNDER")
        scr.fill(0, 0, 20, 8, " ", bg=theme.OVERLAY_BG)
        scr.flush()
        self.assertNotIn("UNDER", self.take(scr))
        self.assertEqual(scr._shown, [])

    def test_masked_image_keeps_bounds_and_receives_only_changed_relative_cells(self):
        scr = self.screen()
        mask = unittest.mock.Mock(return_value="MASKED")
        scr.image(2, 1, 5, 3, "ORIGINAL", mask=mask)
        scr.put(3, 2, "hi")
        scr.shadow(6, 3, 1, 1)
        scr.flush()
        mask.assert_called_once_with(((1, 1), (2, 1), (4, 2)))
        self.assertEqual(scr._shown[0][:5], (2, 1, 5, 3, "MASKED"))
        self.assertTrue(self.take(scr).endswith("MASKED"))
        # Registered bounds and the original payload remain reusable.
        self.assertEqual(scr.images[0][:5], (2, 1, 5, 3, "ORIGINAL"))

    def test_clear_and_resize_discard_old_image_masks(self):
        for reset in (lambda scr: scr.clear(), lambda scr: scr.resize((20, 8))):
            with self.subTest(reset=reset):
                scr = self.screen()
                mask = unittest.mock.Mock(return_value="OLD MASK")
                scr.image(2, 1, 3, 2, "ORIGINAL", mask=mask)
                reset(scr)
                scr.image(2, 1, 3, 2, "ICON")
                scr.put(3, 2, "popup")
                scr.flush()
                mask.assert_not_called()
                self.assertEqual(scr._shown, [])
                self.assertNotIn("ICON", self.take(scr))

    def test_overlays_never_touch_the_last_row_or_leave_the_screen(self):
        scr = self.screen()
        self.assertFalse(scr.image(0, 6, 2, 2, "LOW"))
        self.assertTrue(scr.image(0, 5, 2, 2, "OK"))
        self.assertFalse(scr.image(19, 0, 2, 1, "WIDE"))
        self.assertFalse(scr.image(-1, 0, 2, 1, "LEFT"))
        self.assertFalse(scr.image(0, 0, 0, 1, "EMPTY"))
        scr.flush()
        self.assertIn("OK", self.take(scr))

    def test_full_redraw_repaints_every_overlay(self):
        scr = self.screen()
        scr.image(2, 1, 3, 2, "KEEP")
        scr.flush()
        self.take(scr)
        scr.clear()
        scr.image(2, 1, 3, 2, "KEEP")
        scr.flush(force=True)
        self.assertTrue(self.take(scr).endswith("KEEP"))
        scr.resize((20, 8))
        self.assertEqual(scr.images, [])
        self.assertEqual(scr._shown, [])


class TerminalProbeTests(unittest.TestCase):
    def app(self):
        app = App(lambda: None, demo=True, size=(100, 32), headless=True)
        self.addCleanup(app.scr.out.close)
        return app

    def test_device_attributes_report_enables_sixel_without_becoming_a_key(self):
        app = self.app()
        app._keybuf = b"\x1b[?62;4;22cq"
        self.assertEqual(app._pop_key(0), "q")
        self.assertTrue(app.scr.sixel)
        app._keybuf = b"\x1b[?62;22c"
        self.assertIsNone(app._pop_key(0))
        self.assertFalse(app.scr.sixel)
        app._keybuf = b"\x1b[?1;2c"
        self.assertIsNone(app._pop_key(0))
        self.assertFalse(app.scr.sixel)

    def test_probe_is_sent_unless_the_environment_decides(self):
        app = self.app()
        app.scr.out = io.StringIO()
        with unittest.mock.patch.dict("os.environ", {"SPECTRUMHOG_SIXEL": ""}):
            app._probe_terminal()
        self.assertEqual(app.scr.out.getvalue(), "\x1b[c")
        self.assertFalse(app.scr.sixel)
        app.scr.out = io.StringIO()
        with unittest.mock.patch.dict("os.environ", {"SPECTRUMHOG_SIXEL": "0"}):
            app._probe_terminal()
        self.assertEqual(app.scr.out.getvalue(), "")
        with unittest.mock.patch.dict("os.environ", {"SPECTRUMHOG_SIXEL": "1"}):
            app._probe_terminal()
        self.assertEqual(app.scr.out.getvalue(), "")
        self.assertTrue(app.scr.sixel)


if __name__ == "__main__":
    unittest.main()
