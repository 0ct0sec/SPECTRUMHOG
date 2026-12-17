# SPDX-License-Identifier: GPL-3.0-or-later
"""Kraków listening presets use the indicated mode and actual carrier."""
from pathlib import Path
import unittest
from unittest.mock import patch

from hog.app import App
from hog.engine import configure_start
from hog.listen_channels import Channel, ChannelList, bundled_channels
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class PresetTests(unittest.TestCase):
    def app(self, mode="PANO", size=(40, 12)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        configure_start(app.state, "fm", mode)
        return app

    def test_every_row_tunes_in_one_command_and_reopens_on_its_carrier(self):
        for mode, group, count in (("FM", (), 24), ("NFM", ("RIGHT",), 6), ("AM", ("LEFT",), 11)):
            channels = bundled_channels(mode).channels
            self.assertEqual(len(set(c.frequency_mhz for c in channels)), count)
            for index, channel in enumerate(channels):
                with self.subTest(mode=mode, channel=channel):
                    app = self.app()
                    for key in ("P", *group, *(["DOWN"] * index)):
                        app.handle_key(key)
                    app.draw()
                    self.assertIn(channel.name, app.scr.dump_text())
                    self.assertTrue(app.engine.cmds.empty())
                    app.handle_key("ENTER")
                    self.assertIsNone(app.panel)
                    self.assertEqual(app.engine.cmds.qsize(), 1)
                    app.engine._drain_cmds()
                    self.assertEqual((app.state.mode, app.state.centre_mhz), (mode, channel.frequency_mhz))
                    self.assertFalse(app.state.error)
                    app.handle_key("P")
                    self.assertEqual(app.panel.selected_item, channel)

    def test_search_and_browsing_preserve_current_stream_and_key_bindings(self):
        app = self.app("FM")
        for key in ("F7", *"krakow", "ENTER"):
            app.handle_key(key)
        self.assertEqual(app.overlay_kind, "presets")
        self.assertEqual(app.panel.selected_item.name, "Radio Kraków")
        app.draw()
        x, y, _, _ = app.overlay._row_targets[1]
        app._handle_mouse(0, x + 1, y + 1, True)
        self.assertEqual(app.panel.selected_item.frequency_mhz, 87.8)
        app.handle_key("TAB")
        app._handle_mouse(0, x + 1, y + 1, True)
        self.assertEqual(app.panel.selected_item.frequency_mhz, 145.6625)
        app.handle_key("ESC")
        self.assertIsNone(app.panel)
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("p")
        self.assertEqual(app.engine.cmds.get_nowait(), ("control", ("p",)))
        app.state.profile = C5_PROFILE
        app.handle_key("P")
        self.assertIsNone(app.panel)

    def test_from_hf_and_between_audio_modes_with_buffered_input(self):
        app = self.app("USB")
        app.state.centre_mhz = 7.1
        app.state.fm_muted = app.state.paused = True
        for key in ("P", "RIGHT", "ENTER", "RIGHT"):
            app.handle_key(key)
        app.engine._drain_cmds()
        self.assertEqual((app.state.mode, app.state.centre_mhz), ("NFM", 145.66875))
        for key in ("P", "LEFT", "DOWN", "ENTER"):
            app.handle_key(key)
        app.engine._drain_cmds()
        self.assertEqual((app.state.mode, app.state.centre_mhz), ("FM", 87.8))
        self.assertTrue(app.state.fm_muted and app.state.paused)
        self.assertFalse(app.state.error)

    def test_airband_override_keeps_carrier_precision_and_empty_list(self):
        app = self.app("ADSB", (80, 24))
        channel = Channel("Arrival", 127.833333, "127.835")
        for entries in ((), (channel,)):
            app.listen_channels = ChannelList("Trip", entries, Path("trip.json"))
            app.handle_key("P")
            app.draw()
            self.assertIn("Trip", app.scr.dump_text())
            if not entries:
                app.handle_key("ENTER")
                self.assertTrue(app.engine.cmds.empty())
                app.handle_key("ESC")
                continue
            self.assertIn("127.833333", app.scr.dump_text())
            self.assertIn("127.835", app.scr.dump_text())
            with patch.object(app._aircraft_audio, "cancel", return_value=False):
                app.handle_key("ENTER")
                self.assertTrue(app.engine.cmds.empty())
                self.assertEqual(app.overlay_kind, "presets")
            app.handle_key("ENTER")
            app.engine._drain_cmds()
            self.assertEqual((app.state.mode, app.state.centre_mhz), ("AM", 127.833333))

    def test_same_mode_cancels_seek_and_invalid_preset_preserves_dial(self):
        app = self.app("FM")
        app.handle_key("k")
        app.engine._drain_cmds()
        self.assertTrue(app.state.fm_seeking)
        app.handle_key("P")
        app.handle_key("ENTER")
        app.engine._drain_cmds()
        self.assertFalse(app.state.fm_seeking)
        self.assertEqual(app.state.centre_mhz, 101.6)
        for command in (("FM", 87.4), ("AM", 10), ("NFM", 1741)):
            app.engine._apply("mode", command)
            self.assertTrue(app.state.error)
            self.assertEqual((app.state.mode, app.state.centre_mhz), ("FM", 101.6))
