# SPDX-License-Identifier: GPL-3.0-or-later
"""Channel activity of the live Wi-Fi monitor: what is counted, measured and drawn.

Frames are counted by channel in the frame reader, listening time by channel
in the hop, and the view turns their changes into frames per second of
listening. Nothing here opens a receiver or starts a worker.
"""
import math
import threading
import time
import types
import unittest

import numpy as np

from hog import ac1200, activity, dot11, theme
from hog.app import App
from hog.engine import Engine, State, configure_start
from hog.mediatek import MEDIATEK_PROFILE
from hog.radios import AC1200_MONITOR_PROFILE, AC1200_PROFILE
from hog.screen import Screen
from hog.widgets import Waterfall
from hog.wifi_worker import WiFiWorker
from tests.test_ac1200_monitor import MonitorRadioDouble
from tests.test_ac1200_workspace import (AP, BROADCAST, STA, WorkspaceRadio, beacon_body, data_frame, management,
                                         radiotap)
import tests.test_ac1200_workspace_ui as workspace

OTHER_AP = bytes.fromhex("02aabbcc0009")


class FrameCountTests(unittest.TestCase):
    def test_frames_are_counted_on_their_networks_channel_inside_the_tuned_block(self):
        obs = dot11.Observatory()
        # Tuned to the block's low edge, 5500 MHz. The network says it is on channel 104 (5520).
        obs.packet(radiotap(5500) + management(8, BROADCAST, AP, AP, beacon_body(channel=104)), 1.0)
        self.assertEqual(obs.heard, {5520: 1})
        obs.packet(radiotap(5500) + data_frame(AP, STA, AP, to_ds=True), 2.0)             # its station sends
        obs.packet(radiotap(5500) + data_frame(STA, AP, AP, from_ds=True), 2.1)           # it answers
        ack = bytes([0xD4, 0, 0, 0]) + STA + bytes(4)                                     # receiver address only
        obs.packet(radiotap(5500) + ack, 2.2)
        self.assertEqual(obs.heard, {5520: 4})
        # A sender that belongs to no listed network is counted where the receiver was tuned.
        stranger = bytes.fromhex("da0000000003")
        obs.packet(radiotap(5500) + management(4, BROADCAST, stranger, BROADCAST, b"\x00\x00"), 3.0)
        self.assertEqual(obs.heard, {5520: 4, 5500: 1})
        self.assertEqual(sum(obs.heard.values()), obs.frames)

    def test_a_network_outside_the_tuned_block_and_every_2_4_ghz_frame_count_where_tuned(self):
        obs = dot11.Observatory()
        obs.packet(radiotap(5500) + management(8, BROADCAST, AP, AP, beacon_body(channel=100)), 1.0)
        # The same network's frame delivered while tuned to another block is that tuning's traffic.
        obs.packet(radiotap(5180) + data_frame(STA, AP, AP, from_ds=True), 2.0)
        self.assertEqual(obs.heard, {5500: 1, 5180: 1})
        # 2.4 GHz channels overlap: a channel 6 beacon decoded on channel 5 is channel 5's traffic.
        obs.packet(radiotap(2432) + management(8, BROADCAST, OTHER_AP, OTHER_AP, beacon_body(b"cafe", channel=6)), 3.0)
        self.assertEqual(obs.aps[dot11.mac(OTHER_AP)]["mhz"], 2437)
        self.assertEqual(obs.heard[2432], 1)
        self.assertNotIn(2437, obs.heard)

    def test_a_frame_is_counted_on_its_networks_channel_only_where_the_tuning_listens(self):
        obs = dot11.Observatory()
        obs.packet(radiotap(5500) + management(8, BROADCAST, AP, AP, beacon_body(channel=104)), 1.0)
        self.assertEqual(obs.heard, {5520: 1})
        # The hop says the 5560 tuning listens on that one channel. A station of the 5520 network heard
        # there is 5560's traffic: on 5520 it would wait for listening time that channel never got for it.
        obs.coverage = {5560: frozenset((5560,))}
        obs.packet(radiotap(5560) + data_frame(AP, STA, AP, to_ds=True), 2.0)
        self.assertEqual(obs.heard, {5520: 1, 5560: 1})
        # A tuning the hop described as the whole block counts it on the network's channel, as before.
        obs.coverage = {5560: frozenset((5500, 5520, 5540, 5560))}
        obs.packet(radiotap(5560) + data_frame(AP, STA, AP, to_ds=True), 3.0)
        self.assertEqual(obs.heard, {5520: 2, 5560: 1})
        self.assertEqual(sum(obs.heard.values()), obs.frames)

    def test_dropped_packets_are_not_activity_and_the_table_of_frequencies_is_bounded(self):
        obs = dot11.Observatory()
        obs.packet(radiotap(5500, flags=0x40) + management(8, BROADCAST, AP, AP, beacon_body()), 1.0)   # bad checksum
        obs.packet(b"\x00\x00", 1.0)
        self.assertEqual((obs.heard, obs.frames), ({}, 0))
        stranger = bytes.fromhex("da0000000003")
        probe = management(4, BROADCAST, stranger, BROADCAST, b"\x00\x00")
        for mhz in range(5000, 5000 + 2 * dot11.MAX_HEARD_CHANNELS):       # a header can name any frequency
            obs.packet(radiotap(mhz) + probe, 2.0)
        self.assertEqual(len(obs.heard), dot11.MAX_HEARD_CHANNELS)
        obs.packet(radiotap(5000) + probe, 3.0)                            # a frequency already kept still counts
        self.assertEqual(obs.heard[5000], 2)


class ListenCreditTests(unittest.TestCase):
    def test_a_tuning_covers_its_control_channels(self):
        self.assertEqual(ac1200.covered_channels(5530, 80), (5500, 5520, 5540, 5560))
        self.assertEqual(ac1200.covered_channels(5510, 40), (5500, 5520))
        self.assertEqual(ac1200.covered_channels(2437, 20), (2437,))
        self.assertEqual(ac1200.covered_channels(2437.0, 0), (2437,))      # an unknown width is one channel

    def test_credit_adds_seconds_without_changing_the_table_it_was_given(self):
        table = {5500: 1.0}
        credited = ac1200.credit_listen(table, (5500, 5520), 0.25)
        self.assertEqual((table, credited), ({5500: 1.0}, {5500: 1.25, 5520: 0.25}))
        for seconds in (0, -1.0, float("nan")):
            self.assertIs(ac1200.credit_listen(table, (5500,), seconds), table)

    def test_stock_hop_credits_every_channel_of_the_block_and_names_the_tuning(self):
        radio = MonitorRadioDouble()
        state = State(profile=AC1200_MONITOR_PROFILE, mode="WIFI")
        state.survey_dwell_ms = 20
        engine = Engine(lambda: radio, state, threading.Lock())
        engine._connect()
        self.assertTrue(engine._apply("wifi_select", (5995,)))
        for _ in range(2):
            engine._wifi_hop_round()
        self.assertEqual(state.wifi_tuned, (5985, 80))
        self.assertEqual(sorted(state.wifi_listen), [5955, 5975, 5995, 6015])
        seconds = set(round(value, 6) for value in state.wifi_listen.values())
        self.assertEqual(len(seconds), 1)                       # the block's channels listen together
        self.assertGreaterEqual(seconds.pop(), 0.039)           # two 20 ms dwells
        engine._release_monitor()                               # leaving the receiver: nothing is tuned
        self.assertEqual(state.wifi_tuned, ())

    def test_snapshot_hop_credits_only_the_control_channel(self):
        state = State()
        state.profile, state.mode, state.connected = MEDIATEK_PROFILE, "WIFI", True
        state.survey_dwell_ms = 20
        engine = Engine(lambda: None, state, threading.Lock())
        engine.radio = WorkspaceRadio()
        self.assertTrue(engine._apply("wifi_select", (5560,)))
        engine._wifi_hop_round()
        self.assertEqual(state.wifi_tuned, (5530, 80))
        self.assertEqual(list(state.wifi_listen), [5560])

    def test_the_hop_tells_the_frame_reader_which_channels_each_tuning_listens_on(self):
        radio = MonitorRadioDouble()
        state = State(profile=AC1200_MONITOR_PROFILE, mode="WIFI")
        state.survey_dwell_ms = 20
        engine = Engine(lambda: radio, state, threading.Lock())
        engine._connect()
        engine.monitor_worker = types.SimpleNamespace(observatory=dot11.Observatory())
        self.assertTrue(engine._apply("wifi_select", (5995,)))
        engine._wifi_hop_round()
        self.assertEqual(engine.monitor_worker.observatory.coverage, {5995: frozenset((5955, 5975, 5995, 6015))})
        # The snapshot driver's frame receiver hears the control channel alone.
        state = State()
        state.profile, state.mode, state.connected = MEDIATEK_PROFILE, "WIFI", True
        state.survey_dwell_ms = 20
        engine = Engine(lambda: None, state, threading.Lock())
        engine.radio = WorkspaceRadio()
        engine.monitor_worker = types.SimpleNamespace(observatory=dot11.Observatory())
        self.assertTrue(engine._apply("wifi_select", (5560,)))
        engine._wifi_hop_round()
        self.assertEqual(engine.monitor_worker.observatory.coverage, {5560: frozenset((5560,))})

    def test_a_refused_tuning_is_not_listening(self):
        radio = MonitorRadioDouble()
        radio.tune_wifi.side_effect = ac1200.HogError("channel is disabled")
        state = State(profile=AC1200_MONITOR_PROFILE, mode="WIFI")
        state.survey_dwell_ms = 20
        engine = Engine(lambda: radio, state, threading.Lock())
        engine._connect()
        engine._wifi_hop_round()
        self.assertEqual((state.wifi_listen, state.wifi_tuned), ({}, ()))


class HistoryTests(unittest.TestCase):
    def index(self, mhz):
        return activity.INDEX[mhz]

    def test_rate_is_frames_per_second_of_listening_measured_one_row_after_the_dwell(self):
        history = activity.History()
        self.assertFalse(history.update({}, {5500: 0.0}, 100.0))            # first sight: a baseline only
        # One second later the hop has listened 0.12 s on the channel; its frames are still in the pipe.
        self.assertFalse(history.update({}, {5500: 0.12}, 101.0))
        self.assertTrue(math.isnan(history.rates(101.0)[self.index(5500)]))
        # A row later they are counted: 24 frames in 0.12 s.
        self.assertTrue(history.update({5500: 24}, {5500: 0.12}, 102.0))
        self.assertAlmostEqual(history.rates(102.0)[self.index(5500)], 200.0)
        row = history.wf.row_at(0)
        self.assertAlmostEqual(row[self.index(5500)], math.log10(201.0))
        self.assertTrue(math.isnan(row[self.index(5520)]))                  # never listened to: not drawn
        self.assertEqual(history.wf.age_at(0, 102.5), 0.5)
        # Between rows nothing is measured or kept.
        self.assertFalse(history.update({5500: 999}, {5500: 9.0}, 102.4))
        self.assertEqual(history.wf.count, 1)

    def test_a_silent_channel_is_zero_and_frames_wait_for_their_listening(self):
        history = activity.History()
        history.update({}, {5500: 0.0, 5520: 0.0}, 100.0)
        history.update({}, {5500: 0.5, 5520: 0.0}, 101.0)
        # Frames credited to 5520 while only 5500 was listened to are kept, not lost and not measured.
        history.update({5520: 30}, {5500: 0.5, 5520: 0.0}, 102.0)
        rates = history.rates(102.0)
        self.assertEqual(rates[self.index(5500)], 0.0)                      # listened, nothing heard
        self.assertTrue(math.isnan(rates[self.index(5520)]))
        self.assertEqual(history.wf.row_at(0)[self.index(5500)], 0.0)
        self.assertGreater(activity.LO, -1.0)
        self.assertLess(activity.LO, 0.0)                                   # so zero is above the floor colour
        history.update({5520: 30}, {5500: 0.5, 5520: 0.3}, 103.0)
        history.update({5520: 30}, {5500: 0.5, 5520: 0.3}, 104.0)
        self.assertAlmostEqual(history.rates(104.0)[self.index(5520)], 100.0)

    def test_a_channel_the_hop_stops_visiting_goes_blank_and_a_revisited_one_stays(self):
        history = activity.History()
        listen, heard = {5500: 0.0, 5180: 0.0}, {}
        now = 100.0
        history.update(heard, listen, now)
        for step in range(1, 12):                                           # both visited every second
            listen = {mhz: seconds + 0.1 for mhz, seconds in listen.items()}
            heard = {mhz: heard.get(mhz, 0) + 5 for mhz in listen}
            history.update(heard, listen, now + step)
        self.assertAlmostEqual(history.rates(now + 11)[self.index(5180)], 50.0)
        for step in range(12, 12 + int(activity.STALE_MIN_S) + 3):          # a hold: only 5500 from here on
            listen = {**listen, 5500: listen[5500] + 0.9}
            heard = {**heard, 5500: heard[5500] + 45}
            history.update(heard, listen, now + step)
        rates = history.rates(now + step)
        self.assertAlmostEqual(rates[self.index(5500)], 50.0)
        self.assertTrue(math.isnan(rates[self.index(5180)]))
        self.assertTrue(math.isnan(history.wf.row_at(0)[self.index(5180)]))
        self.assertFalse(math.isnan(history.wf.row_at(2 * int(activity.STALE_MIN_S))[self.index(5180)]))

    def test_frames_decoded_while_the_hop_is_stopped_are_not_divided_into_the_next_dwell(self):
        history = activity.History()
        index = self.index(5500)
        heard, listen = {5500: 0}, {5500: 0.0}
        history.update(heard, listen, 100.0)
        for step in range(1, 6):                                            # 10 frames in each 0.25 s dwell
            listen, heard = {5500: listen[5500] + 0.25}, {5500: heard[5500] + 10}
            history.update(heard, listen, 100.0 + step)
        self.assertAlmostEqual(history.rates(105.0)[index], 40.0)
        # A minute's pause: the receiver stays tuned, the reader keeps counting, nothing is credited.
        for step in range(6, 66):
            heard = {5500: heard[5500] + 40}
            history.update(heard, listen, 100.0 + step, listening=False)
        self.assertTrue(math.isnan(history.rates(165.0)[index]))            # and the old rate went stale
        for step in range(66, 72):
            listen, heard = {5500: listen[5500] + 0.25}, {5500: heard[5500] + 10}
            history.update(heard, listen, 100.0 + step)
            rate = history.rates(100.0 + step)[index]
            self.assertTrue(math.isnan(rate) or abs(rate - 40.0) < 1e-9, rate)
        self.assertAlmostEqual(history.rates(171.0)[index], 40.0)

    def test_rows_that_stop_arriving_end_the_history(self):
        history = activity.History()
        heard, listen = {5500: 0}, {5500: 0.0}
        history.update(heard, listen, 100.0)
        for step in range(1, 5):
            listen, heard = {5500: listen[5500] + 0.5}, {5500: heard[5500] + 5}
            history.update(heard, listen, 100.0 + step)
        self.assertEqual(history.wf.count, 3)
        # Another receiver was shown for ten minutes. Its return starts a new history:
        # old rows are not drawn straight under new ones, and the totals are a baseline again.
        self.assertFalse(history.update({5500: 9000}, {5500: 2.5}, 704.0))
        self.assertEqual(history.wf.count, 0)
        self.assertTrue(np.isnan(history.rates(704.0)).all())
        history.update({5500: 9000}, {5500: 2.5}, 705.0)
        history.update({5500: 9000}, {5500: 3.0}, 706.0)                    # half a second of listening ...
        history.update({5500: 9010}, {5500: 3.0}, 707.0)                    # ... and its ten frames a row later
        index = self.index(5500)
        self.assertAlmostEqual(history.rates(707.0)[index], 20.0)
        self.assertEqual(history.wf.count, 1)
        self.assertFalse(math.isnan(history.wf.row_at(0)[index]))

    def test_totals_that_start_again_are_a_new_baseline_and_unknown_frequencies_are_ignored(self):
        history = activity.History()
        history.update({5500: 100}, {5500: 2.0, 4321: 2.0}, 100.0)
        history.update({5500: 100}, {5500: 2.0, 4321: 2.0}, 101.0)
        # The receiver was reselected: both totals begin again from zero.
        history.update({5500: 3}, {5500: 0.2, 4321: 9.0}, 102.0)
        history.update({5500: 3}, {5500: 0.2, 4321: 9.0}, 103.0)
        self.assertTrue(math.isnan(history.rates(103.0)[self.index(5500)]))  # no negative or invented rate
        history.update({5500: 13}, {5500: 0.7}, 104.0)
        history.update({5500: 13}, {5500: 0.7}, 105.0)
        self.assertAlmostEqual(history.rates(105.0)[self.index(5500)], 20.0)
        history.clear()
        self.assertEqual(history.wf.count, 0)
        self.assertTrue(np.isnan(history.rates(105.0)).all())

    def test_every_planned_channel_has_one_column(self):
        self.assertEqual(len(activity.CHANNELS), len(set(activity.CHANNELS)))
        self.assertEqual([len(activity.PLANS[band]) for band in (2, 5, 6)], [14, 28, 59])
        self.assertEqual((activity.PLANS[2][0], activity.PLANS[5][0], activity.PLANS[6][0]),
                         ((1, 2412), (36, 5180), (1, 5955)))
        for band, plan in activity.PLANS.items():
            for channel, mhz in plan:
                self.assertEqual(ac1200.frequency_channel(mhz), (band, channel))
                self.assertEqual((activity.band_of(mhz), activity.channel_of(mhz)), (band, channel))
        self.assertEqual((activity.band_of(0), activity.channel_of(5505)), (0, 0))


class LayoutTests(unittest.TestCase):
    def test_channels_take_equal_whole_cells_and_leave_a_gap_when_wider_than_one(self):
        wide = activity.layout(5, 126, 5500)
        self.assertEqual((wide.columns, wide.bar_cells, wide.width, wide.selected), (4, 3, 112, 100))
        cells = wide.column_map()
        self.assertEqual(list(cells[:8]), [activity.INDEX[5180]] * 3 + [-1] + [activity.INDEX[5200]] * 3 + [-1])
        narrow = activity.layout(5, 38)
        self.assertEqual((narrow.columns, narrow.bar_cells, narrow.selected), (1, 1, 0))
        self.assertEqual(list(narrow.column_map()), [activity.INDEX[mhz] for _, mhz in activity.PLANS[5]])
        self.assertEqual(activity.layout(2, 126).columns, activity.MAX_COLUMNS)     # few channels: capped
        self.assertIsNone(activity.layout(6, 60))                                   # 59 channels do not fit
        self.assertIsNone(activity.layout(0, 126))
        self.assertEqual(activity.layout(5, 126, 2437).selected, 0)                 # another band's channel

    def test_band_follows_the_highlighted_row_then_the_scope_then_what_is_listed(self):
        counts = {(2, 1): 5, (5, 36): 2}
        self.assertEqual(activity.band_order(5955, counts, 5), (6, 5, 2))
        self.assertEqual(activity.band_order(None, counts, 0), (2, 5, 6))
        self.assertEqual(activity.band_order(2437, {}, 2), (2, 5, 6))
        self.assertEqual(activity.pick_band(5955, counts, 2), 6)
        self.assertEqual(activity.pick_band(None, counts, 5), 5)
        self.assertEqual(activity.pick_band(None, counts, 0), 2)
        self.assertEqual(activity.pick_band(None, {}, 0), 2)

    def test_the_block_takes_about_a_third_of_a_live_view_and_stays_small_for_a_scan(self):
        for height, expected in ((11, (1, 1)), (19, (1, 3)), (22, (2, 3)), (27, (2, 5)), (40, (3, 9))):
            self.assertEqual(activity.block_rows(height, True), expected, height)
        self.assertEqual((activity.block_rows(19, False), activity.block_rows(27, False)), ((1, 0), (2, 0)))

    def test_axis_names_each_bar_rows_upper_edge(self):
        self.assertEqual(activity.axis_labels(1, None), ["1k"])
        self.assertEqual(activity.axis_labels(2, None), ["1k", "30"])
        self.assertEqual(activity.axis_labels(3, None), ["1k", "100", "10"])
        self.assertEqual(activity.axis_labels(2, 7), ["7", ""])
        self.assertEqual([activity.rate_text(rate) for rate in (0, 8.26, 142.4, 2500)],
                         ["0.0 fr/s", "8.3 fr/s", "142 fr/s", "2.5k fr/s"])


class WaterfallColumnTests(unittest.TestCase):
    def test_clipped_wrapped_history_with_an_unpaired_oldest_row(self):
        scr = Screen(out=open("/dev/null", "w"))
        self.addCleanup(scr.out.close)
        scr.resize((3, 3))
        wf = Waterfall(2, depth=5)
        for i in range(7):
            wf.push(np.array([float(i), np.inf]))
        before = wf.rows.copy()
        wf.draw(scr, -1, -1, 4, 4, 0, 6, columns=[1, 0, -1, 1])
        lut = theme.WATERFALL
        colours = [lut[int(i / 6 * (len(lut) - 1))] for i in range(7)]
        self.assertEqual(scr.cells[0][0], ("▀", colours[4], colours[3], False))
        self.assertEqual(scr.cells[1][0], ("▀", colours[2], lut[0], False))
        self.assertEqual(scr.cells[0][1:], [("▀", lut[0], lut[0], False)] * 2)
        self.assertEqual(scr.cells[2], [(" ", lut[0], lut[0], False)] * 3)
        np.testing.assert_equal(wf.rows, before)

    def test_columns_select_and_repeat_stored_columns_and_leave_gaps_at_the_floor(self):
        scr = Screen(out=open("/dev/null", "w"))
        self.addCleanup(scr.out.close)
        scr.resize((8, 2))
        wf = Waterfall(4)
        wf.push(np.array([0.0, 1.0, 2.0, 3.0]), timestamp=1.0)             # the older row
        wf.push(np.array([3.0, 2.0, np.nan, 0.0]), timestamp=2.0)          # the newer row
        wf.draw(scr, 0, 0, 6, 1, 0.0, 3.0, columns=np.array([3, 3, -1, 0, 9, 2]))
        lut = theme.WATERFALL
        top = [cell[1] for cell in scr.cells[0][:6]]
        bottom = [cell[2] for cell in scr.cells[0][:6]]
        self.assertEqual({cell[0] for cell in scr.cells[0][:6]}, {"▀"})
        self.assertEqual(top, [lut[0], lut[0], lut[0], lut[-1], lut[0], lut[0]])       # NaN and gaps: the floor
        self.assertEqual(bottom, [lut[-1], lut[-1], lut[0], lut[0], lut[0], lut[2 * (len(lut) - 1) // 3]])
        self.assertEqual(scr.cells[0][6][0], " ")                                     # nothing past the width
        # Without the map a row is still resampled to the width, as the spectrum views draw it.
        wf.draw(scr, 0, 1, 4, 1, 0.0, 3.0)
        self.assertEqual([cell[1] for cell in scr.cells[1][:4]], [lut[-1], lut[2 * (len(lut) - 1) // 3], lut[0], lut[0]])


class ActivityViewTests(unittest.TestCase):
    def app(self, profile=AC1200_MONITOR_PROFILE, size=(128, 32)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = profile
        configure_start(s, profile.default_band, "WIFI")
        s.connected, s.device = True, "AC1200 on wlan1 (mt7921u)"
        s.aps = [workspace.AP1, workspace.AP2]
        s.survey_time = time.time()
        if profile.monitor_hop:
            s.wifi_monitor = {"running": True, "source": "dumpcap", "frames": 900, "rate": 42.0, "error": ""}
            s.wifi_channel_mhz, s.survey_running = 5530, True
            s.wifi_tuned = (5530, 80)
            s.survey_scope = "2.4, 5 and 6 GHz, hopping 34 tunings; 120 ms per tuning"
        return app

    def feed(self, app, seconds=12, rates=None):
        """A hop that visits every channel each second; returns the totals it left."""
        rates = rates or {5500: 200.0, 5520: 0.0, 5180: 10.0, 2437: 40.0}
        heard, listen = {}, {mhz: 0.0 for mhz in rates}
        end = time.monotonic()
        for step in range(seconds + 1):
            if step:
                for mhz, rate in rates.items():
                    listen[mhz] += 0.1
                    heard[mhz] = heard.get(mhz, 0) + int(round(rate * 0.1))
            app._activity.update(heard, listen, end - seconds + step)
        app.state.wifi_heard, app.state.wifi_listen = heard, listen
        return heard, listen

    def rows(self, app):
        app.draw()
        return app.scr.dump_text().splitlines()

    def heading(self, app):
        rows = self.rows(app)
        index = next(index for index, row in enumerate(rows) if "ACTIVITY" in row)
        return index, rows

    def test_live_view_draws_bars_a_readout_and_a_waterfall_for_the_highlighted_rows_band(self):
        app = self.app()
        self.feed(app)
        index, rows = self.heading(app)
        self.assertEqual((rows[index][0], rows[index][-1]), ("╠", "╣"))
        self.assertIn("ACTIVITY  5 GHz  frames/s by channel", rows[index])
        self.assertTrue(rows[index].rstrip("═╣").endswith("ch 100  200 fr/s"))
        self.assertEqual(app.scr.cells[index][3][1], theme.TITLE)
        # Two bar rows with a logarithmic axis, the channel names, then five rows of history.
        self.assertEqual((rows[index + 1][1:7], rows[index + 2][1:7]), ("  1k ┤", "  30 ┤"))
        labels = rows[index + 3]
        self.assertRegex(labels, r"^║  ch  36  40  44 ")
        self.assertEqual(rows[index + 4][1:4], "now")
        self.assertEqual(rows[index + 9][0], "╚")
        column = labels.index(" 100 ") + 1
        self.assertEqual(app.scr.cells[index + 3][column][1:], (theme.BLACK, theme.CURSOR, True))
        # 200 frames/s is log10(201)/log10(1001) of the scale: 12 of the 16 eighths, in the trace colours.
        self.assertEqual(app.scr.cells[index + 2][column][0], "█")
        self.assertEqual(app.scr.cells[index + 1][column][0], theme.EIGHTHS[4])
        self.assertIn(app.scr.cells[index + 1][column][1], theme.TRACE_LUT)
        # Channel 104 was listened to in silence: the thinnest bar, and a faint row instead of the floor.
        silent = labels.index(" 104 ") + 1
        self.assertEqual((app.scr.cells[index + 2][silent][0], app.scr.cells[index + 1][silent][0]),
                         (theme.EIGHTHS[1], " "))
        floor = theme.WATERFALL[0]
        busy_row, silent_row = app.scr.cells[index + 4][column], app.scr.cells[index + 4][silent]
        self.assertEqual((busy_row[0], silent_row[0]), ("▀", "▀"))
        self.assertNotEqual(silent_row[1], floor)
        self.assertIn(silent_row[1], theme.WATERFALL)
        self.assertGreater(theme.WATERFALL.index(busy_row[1]), theme.WATERFALL.index(silent_row[1]))
        # A channel the hop never visited has no bar and stays at the floor; so does the gap between channels.
        unvisited = labels.index(" 149 ") + 1
        self.assertEqual(app.scr.cells[index + 2][unvisited][0], " ")
        self.assertEqual(app.scr.cells[index + 4][unvisited][1:3], (floor, floor))
        self.assertEqual(app.scr.cells[index + 4][column + 3][1:3], (floor, floor))
        # Twelve seconds fill the five lines (two rows a line), oldest at the bottom.
        self.assertRegex(rows[index + 8][1:6], r"^\d+s +$")

    def band(self, app, row):
        """Columns of the lit band behind the channel numbers."""
        return [column for column, cell in enumerate(app.scr.cells[row]) if cell[2] == theme.MENU_BG]

    def test_the_tuned_channels_stand_on_a_lit_band_and_a_pause_removes_it(self):
        app = self.app()
        self.feed(app)
        index, rows = self.heading(app)
        labels = rows[index + 3]
        first = labels.index(" 100 ") + 1
        # 5500 to 5560: four channels of four cells, without the gap after the last. The
        # first three cells are the highlighted channel's own label, in the cursor's colours.
        self.assertEqual(self.band(app, index + 3), list(range(first + 3, first + 15)))
        self.assertEqual(app.scr.cells[index + 3][labels.index(" 104 ") + 1][1:], (theme.WHITE, theme.MENU_BG, True))
        self.assertEqual(app.scr.cells[index + 3][first][1:], (theme.BLACK, theme.CURSOR, True))   # the selection wins
        self.assertEqual(app.scr.cells[index + 3][labels.index(" 36 ") + 1][1:3], (theme.DIM, theme.BG))
        app.state.wifi_tuned = (5210, 80)                       # the hop moved on
        index, rows = self.heading(app)
        first = rows[index + 3].index(" 36 ") + 1
        self.assertEqual(self.band(app, index + 3), list(range(first, first + 15)))
        app.state.survey_running = False
        index, rows = self.heading(app)
        self.assertEqual(self.band(app, index + 3), [])
        self.assertIn("PAUSED on", "\n".join(rows))

    def test_the_band_follows_the_selection_and_keeps_each_bands_history(self):
        app = self.app()
        self.feed(app)
        index, rows = self.heading(app)
        self.assertIn("5 GHz", rows[index])
        app.handle_key("DOWN")                                  # the 2.4 GHz network
        index, rows = self.heading(app)
        self.assertIn("ACTIVITY  2.4 GHz", rows[index])
        self.assertTrue(rows[index].rstrip("═╣").endswith("ch 6  40 fr/s"))
        self.assertRegex(rows[index + 3], r"^║  ch  1 +2 +3 ")
        column = rows[index + 3].index(" 6 ") + 1
        self.assertNotEqual(app.scr.cells[index + 4][column][1], theme.WATERFALL[0])
        app.handle_key("UP")
        index, rows = self.heading(app)
        self.assertTrue(rows[index].rstrip("═╣").endswith("ch 100  200 fr/s"))

    def test_a_band_too_wide_for_the_view_gives_way_to_one_that_fits(self):
        app = self.app(size=(60, 32))
        six = ("02:aa:bb:cc:00:06", 5955, -60.0, 80, "tower")
        app.state.aps = [workspace.AP1, workspace.AP2, six]
        self.feed(app)
        index, rows = self.heading(app)
        self.assertIn("ACTIVITY  5 GHz", rows[index])
        # 6 GHz has 59 channels: they do not fit 60 columns. The block stays where it is,
        # showing a band that fits, instead of vanishing and handing its rows to the table.
        app._wifi_selected = (six[0], six[1])
        moved, rows = self.heading(app)
        self.assertEqual(moved, index)
        self.assertNotIn("6 GHz", rows[moved])
        self.assertNotIn(theme.CURSOR, [cell[2] for cell in app.scr.cells[moved + 3]])     # no channel of it to mark

    def test_the_block_reads_the_row_the_table_highlights_when_the_selection_is_gone(self):
        app = self.app()
        app.state.wifi_clients = {"0c:11:22:33:44:55": workspace.station("0c:11:22:33:44:55", mhz=2437)}
        self.feed(app)
        app._wifi_view, app._station_selected = "stations", "0c:99:99:99:99:99"        # an evicted station
        index, rows = self.heading(app)                         # one frame: the block and the table agree
        self.assertEqual(app._station_selected, "0c:11:22:33:44:55")
        self.assertIn("ACTIVITY  2.4 GHz", rows[index])
        self.assertIn("ch 6  40 fr/s", rows[index])

    def test_stations_and_handshakes_show_the_activity_of_their_rows_channel(self):
        app = self.app()
        app.state.wifi_clients = {"0c:11:22:33:44:55": workspace.station("0c:11:22:33:44:55", mhz=2437)}
        self.feed(app)
        app.handle_key("TAB")
        self.rows(app)                                          # the first frame selects the station
        index, rows = self.heading(app)
        self.assertIn("WI-FI STATIONS", rows[1])
        self.assertIn("ACTIVITY  2.4 GHz", rows[index])
        self.assertIn("ch 6  40 fr/s", rows[index])

    def test_a_channel_not_yet_measured_says_so_and_the_busy_share_joins_the_readout(self):
        app = self.app()
        index, rows = self.heading(app)
        self.assertTrue(rows[index].rstrip("═╣").endswith("ch 100  not heard yet"))
        self.assertNotIn("now", rows[index + 4])
        app = self.app()
        app.state.wifi_busy = ac1200.credit_busy({}, 5530, 80, 400, 28, time.time())
        self.feed(app)
        index, rows = self.heading(app)
        self.assertTrue(rows[index].rstrip("═╣").endswith("ch 100  200 fr/s  7.0 % busy"))

    def test_the_block_shrinks_with_the_view_and_leaves_small_terminals_to_the_table(self):
        expected = {(128, 32): (2, 5), (100, 30): (2, 4), (80, 24): (1, 3), (60, 18): (1, 1)}
        for size, (bars, falls) in expected.items():
            with self.subTest(size=size):
                app = self.app(size=size)
                self.feed(app)
                index, rows = self.heading(app)
                self.assertEqual(rows[index + bars + 2 + falls][0], "╚")
                self.assertTrue(rows[1].startswith("▐ WI-FI"), rows[1])
                self.assertEqual(len(rows[1]), size[0] - 2)  # two spaces after the receiver state
                self.assertTrue(all(len(row) == size[0] for row in rows[2:-2]))
                self.assertGreaterEqual(app._wifi_page, 2)      # the table keeps rows of its own
        for size in ((40, 12), (60, 12), (46, 20)):
            with self.subTest(size=size):
                app = self.app(size=size)
                self.feed(app)
                self.assertNotIn("ACTIVITY", "\n".join(self.rows(app)))

    def test_snapshot_receiver_shows_the_same_activity(self):
        app = self.app(MEDIATEK_PROFILE, size=(124, 27))
        app.state.wifi_tuned, app.state.wifi_channel_mhz = (5530, 80), 5520
        self.feed(app)
        index, rows = self.heading(app)
        self.assertIn("ACTIVITY  5 GHz", rows[index])
        first = rows[index + 3].index(" 104 ") + 1
        self.assertEqual(self.band(app, index + 3), list(range(first, first + 3)))   # its control channel only

    def test_a_scan_only_card_counts_networks_and_draws_no_waterfall(self):
        app = self.app(AC1200_PROFILE)
        app.state.wifi_heard, app.state.wifi_listen = {5500: 500}, {5500: 3.0}   # never fed without frame capture
        rows = self.rows(app)
        self.assertNotIn("ACTIVITY", "\n".join(rows))
        index = next(index for index, row in enumerate(rows) if "NETWORKS PER CHANNEL" in row)
        self.assertIn("ch 100  1 network", rows[index])
        self.assertEqual(rows[index + 4][0], "╚")               # two bar rows, the labels, then the frame
        self.assertEqual(app._activity.wf.count, 0)
        self.assertNotIn("▀", "\n".join(rows))

    def test_both_themes_draw_the_activity_in_their_own_waterfall_colours(self):
        seen = {}
        for name in theme.NAMES:
            theme.apply(name)
            self.addCleanup(theme.apply, theme.DEFAULT)
            app = self.app()
            self.feed(app)
            index, rows = self.heading(app)
            column = rows[index + 3].index(" 100 ") + 1
            seen[name] = app.scr.cells[index + 4][column][1]
            self.assertIn(seen[name], theme.gradient(theme.THEMES[name][1]["WATERFALL_STOPS"], steps=48))
        self.assertNotEqual(seen["neon"], seen["dos-cyan"])


class ChannelScanTests(unittest.TestCase):
    """t on a scan-only card narrows the scan to one channel, and t again widens it."""

    def test_engine_scans_one_channel_and_then_the_scope_it_was_narrowed_from(self):
        state = State(profile=AC1200_PROFILE, mode="WIFI")
        engine = Engine(lambda: None, state, threading.Lock())
        state.survey_band, state.survey_requested = 5, False
        self.assertTrue(engine._apply("wifi_select", (5955,)))
        self.assertEqual((state.survey_band, state.survey_channel, state.survey_requested), (6, 1, True))
        state.survey_requested = False
        self.assertTrue(engine._apply("wifi_select", (2437,)))          # another row while narrowed
        self.assertEqual((state.survey_band, state.survey_channel), (2, 6))
        self.assertTrue(engine._apply("wifi_select", (0,)))
        self.assertEqual((state.survey_band, state.survey_channel, state.survey_requested), (5, 0, True))
        state.survey_requested = False
        self.assertFalse(engine._apply("wifi_select", (5503,)))         # not a channel
        self.assertIn("supported Wi-Fi channel", state.error)
        self.assertFalse(state.survey_requested)

    def test_a_second_t_before_the_first_is_applied_widens_again(self):
        app = App(lambda: None, headless=True, size=(100, 30))
        self.addCleanup(app.scr.out.close)
        app.state.profile = AC1200_PROFILE
        configure_start(app.state, AC1200_PROFILE.default_band, "WIFI")
        app.state.connected, app.state.aps = True, [workspace.AP1]
        app._wifi_selected = (workspace.AP1[0], workspace.AP1[1])
        posted = []

        def post(command, *args):
            posted.append((command, args, threading.Event()))
            return posted[-1][2]

        app.engine.post = post
        app._scan_selected_wifi()
        app._scan_selected_wifi()                               # the engine has applied neither yet
        self.assertEqual([entry[:2] for entry in posted], [("wifi_select", (5500,)), ("wifi_select", (0,))])
        for _, _, done in posted:                               # both applied: the scope is wide again
            done.set()
        app._scan_selected_wifi()
        self.assertEqual(posted[-1][:2], ("wifi_select", (5500,)))
        # An applied request no longer speaks for the state: a channel set elsewhere is seen.
        posted[-1][2].set()
        app.state.survey_channel = 0
        app._scan_selected_wifi()
        self.assertEqual(posted[-1][:2], ("wifi_select", (5500,)))

    def test_a_scope_chosen_by_hand_is_what_a_release_keeps(self):
        state = State(profile=AC1200_PROFILE, mode="WIFI")
        engine = Engine(lambda: None, state, threading.Lock())
        engine._apply("wifi_select", (5955,))
        engine._apply("survey_control", ("b",))                         # the operator picks a band in S
        band = state.survey_band
        engine._apply("wifi_select", (0,))
        self.assertEqual((state.survey_band, state.survey_channel), (band, 0))

    def test_companion_worker_does_the_same(self):
        state, lock = State(), threading.Lock()
        worker = WiFiWorker(lambda: None, state, lock, auto_scan=False)
        state.survey_band = 5
        for name, args in (("select", (5955,)), ("select", (2437,))):
            worker.post(name, *args)
        worker._drain()
        self.assertEqual((state.survey_band, state.survey_channel, worker._want_scan), (2, 6, True))
        worker._want_scan = False
        worker.post("select", 0)
        worker._drain()
        self.assertEqual((state.survey_band, state.survey_channel, worker._want_scan), (5, 0, True))
        self.assertEqual(state.wifi_error, "")
        worker.post("select", 5955)
        worker.post("control", "b")
        worker.post("select", 0)
        worker._drain()
        self.assertEqual(state.survey_channel, 0)
        self.assertNotEqual(state.survey_band, 5)                       # the band chosen by hand stays


if __name__ == "__main__":
    unittest.main()
