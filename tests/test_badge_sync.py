# SPDX-License-Identifier: GPL-3.0-or-later
"""Control changes reach the other head without turning telemetry into extra refreshes."""
import contextlib
import socket
import threading
import time
import unittest
from unittest import mock

from hog import badge_canvas as bc, badge_proto as bp, badge_server
from hog.engine import Engine
from tests.test_badge import FakeBadge, app as badge_app, session, title


class ControlSyncTests(unittest.TestCase):
    def setUp(self):
        self.state, _, self.head = session()
        self.head.interval_s = 60.0
        self.engine = Engine(None, self.state, self.head.lock)
        self.server = badge_server.BadgeServer(self.head, port=0, host="127.0.0.1")
        self.addCleanup(self.server.close)
        self.badge = badge_server._Badge(socket.socket(), ("127.0.0.1", 1234))
        self.server._badge = self.badge
        self.badge.hello = {}
        self.badge.policy = self.server._policy()
        self.server._send = mock.Mock(return_value=True)
        self.now = time.monotonic()
        self.server._serve(self.badge, self.now)

    def frames(self):
        frames = []
        for call in self.server._send.call_args_list:
            for kind, _, payload in bp.Reader().feed(call.args[1]):
                if kind == bp.FRAME:
                    frames.append(bp.parse_frame(payload))
        return frames

    def acknowledge(self):
        sequence = self.badge.awaiting[0]
        _, _, payload = bp.Reader().feed(bp.shown_message(sequence, 900))[0]
        self.server._message(self.badge, bp.SHOWN, payload)

    def apply(self, command, *args):
        done = self.engine.post(command, *args)
        self.engine._drain_cmds()
        self.assertTrue(done.is_set())

    def test_new_connection_clears_the_display_even_just_after_host_boot(self):
        # A new badge has no confirmed picture. The time since boot can
        # be shorter than the interval between periodic ghost cleanups.
        with socket.socket() as sock:
            fresh = badge_server._Badge(sock, ("127.0.0.1", 1234))
            fresh.last_rx = fresh.last_tx = 10.0
            self.server._serve(fresh, 10.0)
        self.assertEqual(len(self.frames()), 2)
        self.assertEqual(self.frames()[-1][1], bp.FULL)

    def test_terminal_tuning_updates_the_badge_before_its_picture_interval(self):
        self.acknowledge()
        self.apply("control", "RIGHT")
        self.server._serve(self.badge, self.now + 0.1)
        self.assertEqual(len(self.frames()), 1)
        self.server._serve(self.badge, self.now + 0.5)
        self.assertEqual(len(self.frames()), 2)
        _, mode, _, _, picture = self.frames()[-1]
        self.assertEqual(mode, bp.FAST)
        self.assertEqual(title(bc.unpack(picture)), "LIVE %.3f MHz" % self.state.centre_mhz)
        self.acknowledge()
        self.server._serve(self.badge, self.now + 1.0)
        self.assertEqual(len(self.frames()), 2)

    def test_changes_during_a_display_update_send_only_the_latest_state_after_ack(self):
        for i in range(1, 5):
            self.apply("control", "RIGHT")
            self.server._serve(self.badge, self.now + i * 0.2)
        self.assertEqual(len(self.frames()), 1)
        self.acknowledge()
        self.server._serve(self.badge, self.now + 1.0)
        self.assertEqual(len(self.frames()), 2)
        self.assertEqual(title(bc.unpack(self.frames()[-1][-1])), "LIVE %.3f MHz" % self.state.centre_mhz)

    def test_spectrum_and_automatic_gain_updates_keep_the_picture_interval(self):
        self.acknowledge()
        self.state.live = self.state.live + 5
        self.state.rf_gain_index += 1
        self.state.frames_per_s += 10
        self.state.fm_snr_db = 20.0
        self.server._serve(self.badge, self.now + 0.1)
        self.server._serve(self.badge, self.now + 1.0)
        self.assertEqual(len(self.frames()), 1)

    def test_fm_seek_steps_do_not_trigger_pictures_but_the_final_station_does(self):
        self.acknowledge()
        self.state.mode, self.state.fm_seeking = "FM", True
        self.server._serve(self.badge, self.now + 0.1)
        self.server._serve(self.badge, self.now + 0.5)
        self.acknowledge()
        self.assertEqual(len(self.frames()), 2)
        for i in range(1, 5):
            self.state.centre_mhz += 0.1
            self.server._serve(self.badge, self.now + 0.5 + i * 0.2)
        self.assertEqual(len(self.frames()), 2)
        self.state.fm_seeking = False
        self.server._serve(self.badge, self.now + 2.0)
        self.server._serve(self.badge, self.now + 2.5)
        self.assertEqual(len(self.frames()), 3)


class AppSyncTests(unittest.TestCase):
    def test_a_running_badge_shows_a_terminal_change_without_waiting_a_minute(self):
        state, _, head = session()
        head.interval_s = 60.0
        engine = Engine(None, state, head.lock)
        server = badge_server.BadgeServer(head, port=0, host="127.0.0.1")
        self.addCleanup(server.close)
        server.start()
        hal = FakeBadge(server.port)
        badge = badge_app.Badge(hal)

        def run():
            with contextlib.suppress(FakeBadge.Stop):
                badge.run()

        thread = threading.Thread(target=run, daemon=True)

        def stop():
            hal.stop = True
            thread.join(timeout=3.0)
            badge.close()

        self.addCleanup(stop)
        thread.start()

        def wait_for(condition):
            deadline = time.monotonic() + 5.0
            while not condition() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(condition())

        wait_for(lambda: server.status().get("shown", 0) >= 1)
        engine.post("control", "RIGHT")
        engine._drain_cmds()
        wait_for(lambda: server.status().get("shown", 0) >= 2)
        self.assertEqual(title(bc.unpack(hal.shown[-1][0])), "LIVE %.3f MHz" % state.centre_mhz)
        self.assertEqual(hal.shown[-1][1], bp.FAST)


if __name__ == "__main__":
    unittest.main()
