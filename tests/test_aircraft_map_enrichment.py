# SPDX-License-Identifier: GPL-3.0-or-later
"""Chart colours, captions and the coverage outline without hardware."""
import io
import unittest
from unittest.mock import patch

from hog import aircraft_motion, aircraft_map, aircraft_map_data, theme
from hog.screen import Screen


def screen(size=(100, 30), sixel=False):
    scr = Screen(out=io.StringIO())
    scr.resize(size)
    if sixel:
        scr.sixel, scr.cell_px = True, (10, 22)
    return scr


def draw(scr, rows, **kwargs):
    kwargs.setdefault("receiver", (0, 0))
    kwargs.setdefault("selected", None)
    kwargs.setdefault("radius_nm", 50)
    with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
        return aircraft_map.draw(scr, 0, 0, scr.w, scr.h, rows=rows, **kwargs)


def ink_of(scr, text):
    for y, line in enumerate(scr.dump_text().splitlines()):
        x = line.find(text)
        if x >= 0:
            return scr.cells[y][x][1]
    raise AssertionError("%r is not on screen" % text)


class MapEnrichmentTests(unittest.TestCase):
    def test_captions_carry_trend_arrows_and_emergency_marks(self):
        self.assertEqual(aircraft_map._telemetry_caption({"alt_baro": 12000, "baro_rate": 640, "gs": 350, "track": 90}),
                         "12000ft↑ 350kt 090T")
        self.assertEqual(aircraft_map._telemetry_caption({"alt_baro": "ground", "geom_rate": -640}),
                         "GND --kt TRK --")
        self.assertEqual(aircraft_map._telemetry_caption({"baro_rate": 640}), "--ft --kt TRK --")
        rows = [{"hex": "AAAAAA", "flight": "MAYDAY", "lat": .3, "lon": .3, "track": 0, "alt_baro": 5000,
                 "squawk": "7700"},
                {"hex": "BBBBBB", "flight": "IDENT1", "lat": -.3, "lon": -.3, "track": 0, "spi": True},
                {"hex": "CCCCCC", "flight": "NORMAL", "lat": .3, "lon": -.3, "track": 0, "alt_baro": 5000}]
        for sixel in (False, True):
            with self.subTest(sixel=sixel):
                scr = screen(sixel=sixel)
                targets = draw(scr, rows)
                text = scr.dump_text()
                self.assertIn("!MAYDAY", text)
                self.assertIn("IDENT1", text)
                self.assertNotIn("!IDENT1", text)
                self.assertIn("NORMAL", text)
                self.assertEqual(ink_of(scr, "!MAYDAY"), theme.ALERT)
                self.assertEqual(ink_of(scr, "IDENT1"), theme.PINK)
                self.assertEqual(ink_of(scr, "NORMAL"), theme.LIME)
                self.assertEqual({address for _, _, address in targets}, {"AAAAAA", "BBBBBB", "CCCCCC"})
                arrows = {address: scr.cells[y][x][1] for x, y, address in targets
                          if scr.cells[y][x][0] in aircraft_map.PIXEL_GLYPHS}
                if not sixel:
                    self.assertEqual(arrows["AAAAAA"], theme.ALERT)
                    self.assertEqual(arrows["CCCCCC"], theme.LIME)
        scr = screen((80, 30))
        draw(scr, rows, labels=False)
        self.assertIn("!", scr.dump_text())
        self.assertNotIn("MAYDAY", scr.dump_text())
        scr = screen()
        draw(scr, rows, selected="AAAAAA")
        self.assertEqual(ink_of(scr, "!MAYDAY"), theme.YELLOW)
        scr = screen()
        draw(scr, rows, available=False)
        self.assertEqual(ink_of(scr, "!MAYDAY"), theme.DIM)

    def test_altitude_colours_apply_to_arrows_sidebar_and_legend(self):
        rows = [{"hex": "LOWLOW", "flight": "LOW", "lat": .3, "lon": .3, "track": 0, "alt_baro": 2000},
                {"hex": "HIGHHI", "flight": "HIGH", "lat": -.3, "lon": -.3, "track": 0, "alt_baro": 36000},
                {"hex": "GROUND", "flight": "GND", "lat": .3, "lon": -.3, "track": 0, "alt_baro": "ground"},
                {"hex": "NOALTI", "flight": "NOALT", "lat": -.3, "lon": .3, "track": 0}]
        scr = screen((124, 30))
        targets = draw(scr, rows, altitude_colours=True, sort="address", filter_mode="all")
        text = scr.dump_text()
        self.assertIn("N ↑  50 NM  ALT ▆GND ▆<5k ▆<10k ▆<20k ▆<30k ▆<40k ▆40k+", text)
        self.assertIn("-/+ range  m list  w labels | ~ EST | s:address f:all", text)
        self.assertEqual(ink_of(scr, "▆GND"), theme.GROUND)
        self.assertEqual(ink_of(scr, "▆40k+"), theme.MAGENTA)
        arrows = {address: scr.cells[y][x][1] for x, y, address in targets
                  if scr.cells[y][x][0] in aircraft_map.PIXEL_GLYPHS}
        self.assertEqual(arrows["LOWLOW"], theme.ORANGE)
        self.assertEqual(arrows["HIGHHI"], theme.PURPLE)
        self.assertEqual(arrows["GROUND"], theme.GROUND)
        self.assertEqual(arrows["NOALTI"], theme.LIME)
        self.assertEqual(ink_of(scr, " LOW      LOWLOW"), theme.ORANGE)
        self.assertEqual(ink_of(scr, " NOALT    NOALTI"), theme.LIME)
        # The legend never covers the range caption or the scale bar.
        self.assertIn("┤ 25 NM", text)
        # Without room beside the caption the swatches use the legend row.
        scr = screen((70, 20))
        draw(scr, rows, altitude_colours=True, sort="address", filter_mode="all")
        text = scr.dump_text()
        self.assertIn("ALT ▆GND ▆<5k", text.splitlines()[19])
        self.assertIn("s:address f:all", text.splitlines()[19])
        self.assertNotIn("▆GND", text.splitlines()[0])
        scr = screen((50, 20))
        draw(scr, rows, altitude_colours=True, sort="address", filter_mode="all")
        self.assertIn("▆40k+", scr.dump_text().splitlines()[19])
        self.assertNotIn("s:address", scr.dump_text().splitlines()[19])
        scr = screen((124, 30))
        draw(scr, rows, altitude_colours=True, available=False)
        self.assertNotIn("▆", "".join(cell[0] for cell in scr.cells[0]) and "")
        arrows = {address: scr.cells[y][x][1] for x, y, address in draw(scr, rows, altitude_colours=True, available=False)
                  if scr.cells[y][x][0] in aircraft_map.PIXEL_GLYPHS}
        self.assertEqual(set(arrows.values()), {theme.DIM})

    def test_coverage_outline_joins_adjacent_sectors_only(self):
        coverage = ((5, 30), (15, 35), (25, 32), (185, 40), (355, 28))
        for sixel in (False, True):
            with self.subTest(sixel=sixel):
                plain, outlined = screen(sixel=sixel), screen(sixel=sixel)
                draw(plain, [])
                draw(outlined, [], coverage=coverage)
                changed = {(x, y) for y in range(outlined.h) for x in range(outlined.w)
                           if outlined.cells[y][x] != plain.cells[y][x]}
                if sixel:
                    self.assertEqual(changed, set())
                    self.assertNotEqual([image[4] for image in outlined.images], [image[4] for image in plain.images])
                else:
                    self.assertTrue(changed)
                    inks = {outlined.cells[y][x][1] for x, y in changed}
                    self.assertEqual(inks, {aircraft_map._COVERAGE_COLOR})
                    # Three adjacent sectors draw a connected stroke near the top-right;
                    # the lone southern sector and 355 deg only get a dot each.
                    south = [(x, y) for x, y in changed if y > outlined.h * .6]
                    self.assertLessEqual(len(south), 2)
                    self.assertGreater(len(changed), 6)
        # Invalid entries are ignored; a receiver is required.
        scr = screen()
        draw(scr, [], coverage=((float("nan"), 10), (10, -1), (10, 1e9), ("n", 1)))
        self.assertEqual(scr.dump_text(), (lambda s: (draw(s, []), s.dump_text())[1])(screen()))
        scr = screen()
        draw(scr, [], receiver=None, coverage=coverage)
        self.assertIn("No receiver position", scr.dump_text())

    def test_coverage_reports_with_positions_stay_where_they_were_heard(self):
        # The same bearing/range from two receivers draws at the same place
        # when the report carries its position, and apart when it does not.
        here, moved = (50.0, 20.0), (50.3, 20.4)
        lat, lon = aircraft_motion.destination(*here, 90, 20)
        marks = {}
        for receiver in (here, moved):
            for key, entry in (("position", (90, 20, lat, lon)), ("bearing", (90, 20))):
                plain, outlined = screen(), screen()
                draw(plain, [], receiver=receiver)
                draw(outlined, [], receiver=receiver, coverage=(entry,))
                marks[receiver, key] = {(x, y) for y in range(outlined.h) for x in range(outlined.w)
                                        if outlined.cells[y][x] != plain.cells[y][x]}
                self.assertTrue(marks[receiver, key])
        self.assertEqual(marks[here, "position"], marks[here, "bearing"])
        self.assertNotEqual(marks[moved, "position"], marks[moved, "bearing"])
        self.assertNotEqual(marks[here, "position"], marks[moved, "position"])

    def test_ink_priority_keeps_coverage_below_geography(self):
        self.assertLess(aircraft_map._INK_PRIORITY[aircraft_map._COVERAGE_COLOR],
                        min(aircraft_map._INK_PRIORITY[colour] for colour in aircraft_map._MAP_COLORS.values()))
        glyph, ink = aircraft_map._pixel_cell(aircraft_map._COVERAGE_COLOR, aircraft_map._MAP_COLORS["coast"],
                                              theme.BG, theme.BG)
        self.assertEqual((glyph, ink), ("▀", aircraft_map._MAP_COLORS["coast"]))


if __name__ == "__main__":
    unittest.main()
