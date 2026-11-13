# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional video export follows the app's receiver and cleanup lifecycle."""
import contextlib
import io
import itertools
import unittest
from unittest.mock import Mock, patch

from hog.__main__ import main
from hog.app import App
from hog.mediatek import PROFILE as MEDIA_TEK_PROFILE
from hog.radios import AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE


class VideoBridgeAppTests(unittest.TestCase):
    def app(self):
        app = App(lambda: None, demo=True, headless=True, size=(40, 12))
        self.addCleanup(app.scr.out.close)
        app.engine = Mock()
        app.draw = Mock()
        return app

    def test_video_export_is_optional_and_does_not_start_by_default(self):
        app = self.app()
        with patch("hog.video_bridge.VideoBridge") as bridge, patch("hog.app.time.sleep"):
            app.run(frames=1)
        bridge.assert_not_called()
        app.engine.start.assert_called_once_with()
        app.engine.post.assert_called_once_with("quit")
        app.engine.join.assert_called_once_with(timeout=3.0)

    def test_export_supplier_tracks_current_receiver_mode_connection_and_pause(self):
        app = self.app()
        app.video_port = 8767
        snapshot = object()
        app.state.vtx_snapshot = snapshot
        bridge = Mock(url="http://127.0.0.1:8767/video.mjpg")
        with patch("hog.video_bridge.VideoBridge", return_value=bridge) as factory:
            def inspect_supplier():
                supplier = factory.call_args.args[0]
                profiles = (C5_PROFILE, AIOV2_PROFILE, AC1200_PROFILE, MEDIA_TEK_PROFILE)
                for profile, mode, connected, paused in itertools.product(
                        profiles, ("VTX", "LIVE", "WIFI"), (False, True), (False, True)):
                    with self.subTest(profile=profile.key, mode=mode, connected=connected, paused=paused):
                        app.state.profile, app.state.mode = profile, mode
                        app.state.connected, app.state.paused = connected, paused
                        expected = snapshot if profile.key == "c5" and mode == "VTX" and connected and not paused else None
                        self.assertIs(supplier(), expected)
                app.state.profile, app.state.mode = C5_PROFILE, "VTX"
                app.state.connected, app.state.paused = True, False
                app.state.vtx_snapshot = None
                self.assertIsNone(supplier())

            app.draw.side_effect = inspect_supplier
            with patch("hog.app.time.sleep"):
                app.run(frames=1)
        self.assertEqual(factory.call_args.kwargs, {"port": 8767})
        bridge.start.assert_called_once_with()
        bridge.close.assert_called_once_with()
        app.engine.log.assert_called_once_with("Video feed: " + bridge.url)

    def test_draw_failure_stops_engine_and_closes_video_export(self):
        app = self.app()
        app.video_port = 8767
        bridge = Mock(url="http://127.0.0.1:8767/video.mjpg")
        app.draw.side_effect = RuntimeError("draw failed")
        with patch("hog.video_bridge.VideoBridge", return_value=bridge), patch("hog.app.time.sleep"):
            with self.assertRaisesRegex(RuntimeError, "draw failed"):
                app.run(frames=1)
        app.engine.post.assert_called_once_with("quit")
        app.engine.join.assert_called_once_with(timeout=3.0)
        bridge.close.assert_called_once_with()
        self.assertTrue(app.scr.out.closed)

    def test_missing_optional_encoder_is_a_clear_cli_error_before_radio_start(self):
        app = self.app()
        error = io.StringIO()
        with patch("hog.app.App", return_value=app), patch.dict("sys.modules", {"PIL": None}), \
                patch("hog.video_bridge.ThreadingHTTPServer") as server, contextlib.redirect_stderr(error):
            result = main(["--demo", "--frames", "1", "--video-port", "8767"])
        self.assertEqual(result, 1)
        self.assertEqual(error.getvalue(), "hog: video bridge needs Pillow (python3-pil)\n")
        app.engine.start.assert_not_called()
        app.engine.join.assert_not_called()
        server.assert_not_called()
        self.assertTrue(app.scr.out.closed)


if __name__ == "__main__":
    unittest.main()
