# SPDX-License-Identifier: GPL-3.0-or-later
"""Listening configuration is validated before the terminal or radio starts."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from hog.__main__ import main
from hog.engine import State
from hog.listen_channels import BUNDLED_PATH, default_path


class ListeningChannelLaunchTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        environment = mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)

    def write_list(self, path, name="Local"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"name": name, "channels": [
            {"name": "Tower", "frequency_mhz": 123.250, "channel": "123.255"},
        ]}), encoding="utf-8")
        return path

    def launch(self, *args):
        app = mock.Mock(state=State())
        with mock.patch("hog.app.App", return_value=app):
            self.assertEqual(main(["--frames", "1", "--radio", "aiov2", *args]), 0)
        app.run.assert_called_once()
        return app

    def test_bundled_user_and_explicit_lists_preserve_manual_start_channel(self):
        app = self.launch("--mode", "ADSB")
        self.assertEqual(app.listen_channels.path, BUNDLED_PATH)
        self.assertIsNone(app.listen_channels_path)
        self.assertEqual(app.state.aircraft_comms_mhz, 121.5)
        self.write_list(default_path(), "User")
        app = self.launch("--mode", "LIVE")
        self.assertEqual(app.listen_channels.name, "User")
        self.assertIsNone(app.listen_channels_path)
        path = self.write_list(self.root / "with spaces.json", "Trip")
        app = self.launch("--mode", "ADSB", "--airband", "126.525", "--airband-channels", str(path))
        self.assertEqual(app.listen_channels.name, "Trip")
        self.assertEqual(app.listen_channels_path, path)
        self.assertEqual(app.state.aircraft_comms_mhz, 126.525)

    def test_bad_configuration_reports_path_without_opening_receiver(self):
        path = self.root / "bad.json"
        for contents in (None, "{", '{"name":"bad","channels":[{"name":"oops","frequency_mhz":true}]}'):
            with self.subTest(contents=contents):
                if contents is not None:
                    path.write_text(contents, encoding="utf-8")
                with mock.patch("hog.app.App") as app, mock.patch("hog.aiov2.AIOV2Radio") as radio, \
                        contextlib.redirect_stderr(io.StringIO()) as error:
                    with self.assertRaises(SystemExit) as raised:
                        main(["--frames", "1", "--radio", "aiov2", "--airband-channels", str(path)])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("--airband-channels", error.getvalue())
                self.assertIn(str(path), error.getvalue())
                app.assert_not_called()
                radio.assert_not_called()

    def test_registered_aio_loads_user_channels_when_another_receiver_starts(self):
        path = self.write_list(default_path(), "User")
        for args in (("--radio", "c5"),
                     ("--radio", "mediatek", "--wifi-interface", "wlan9")):
            with self.subTest(args=args):
                app = mock.Mock(state=State())
                with mock.patch("hog.app.App", return_value=app), \
                        mock.patch("hog.proto.find_port", return_value="/dev/ttyACM0"), \
                        mock.patch("hog.aiov2.device_count", return_value=1), \
                        mock.patch("hog.ac1200.find_interface", return_value=None):
                    self.assertEqual(main(["--frames", "1", *args]), 0)
                self.assertEqual(app.listen_channels.name, "User")
                self.assertEqual(app.listen_channels.path, path)
                self.assertIsNone(app.listen_channels_path)
                self.assertIn("aiov2", [route.profile.key for route in
                                       app.engine.configure_receivers.call_args.args[0]])

    def test_invalid_user_channels_block_registered_aio_before_app_creation(self):
        path = self.write_list(default_path())
        path.write_text("invalid", encoding="utf-8")
        with mock.patch("hog.app.App", return_value=mock.Mock(state=State())) as app, \
                mock.patch("hog.proto.find_port", return_value="/dev/ttyACM0"), \
                mock.patch("hog.aiov2.device_count", return_value=1), \
                mock.patch("hog.ac1200.find_interface", return_value=None), \
                contextlib.redirect_stderr(io.StringIO()) as error:
            with self.assertRaises(SystemExit) as raised:
                main(["--frames", "1", "--radio", "c5"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn(str(path), error.getvalue())
        app.assert_not_called()

    def test_explicit_aircraft_settings_configure_an_initially_idle_aio(self):
        path = self.write_list(self.root / "trip channels.json", "Trip")
        starts = (("--radio", "c5"), ("--port", "/dev/example-c5"),
                  ("--frequency", "5880"),
                  ("--radio", "mediatek", "--wifi-interface", "wlan9"))
        for start in starts:
            for gps_flags, endpoint in ((("--no-gps",), None),
                                        (("--gpsd", "localhost:2948"), ("localhost", 2948))):
                with self.subTest(start=start, gps_flags=gps_flags):
                    app = mock.Mock(state=State())
                    log_path = str(self.root / "sightings.jsonl")
                    with mock.patch("hog.app.App", return_value=app), \
                            mock.patch("hog.proto.find_port", return_value="/dev/example-c5"), \
                            mock.patch("hog.aiov2.device_count", return_value=1), \
                            mock.patch("hog.aiov2.AIOV2Radio") as radio, \
                            mock.patch("hog.ac1200.find_interface", return_value=None), \
                            mock.patch("hog.gps.Client") as gps:
                        self.assertEqual(main(["--frames", "1", *start,
                                               "--airband-channels", str(path), "--airband", "126.525",
                                               "--aircraft-log", log_path,
                                               "--receiver-lat", "52.2297", "--receiver-lon", "21.0122",
                                               *gps_flags]), 0)
                    self.addCleanup(app.aircraft_log.close)
                    self.assertNotEqual(app.state.profile.key, "aiov2")
                    self.assertEqual(app.listen_channels.name, "Trip")
                    self.assertEqual(app.listen_channels_path, path)
                    self.assertEqual(app.state.aircraft_comms_mhz, 126.525)
                    self.assertEqual(app.state.aircraft_receiver, (52.2297, 21.0122))
                    self.assertEqual(app.gps_endpoint, endpoint)
                    self.assertTrue(app.aircraft_log.active)
                    self.assertEqual(app.aircraft_log.path, log_path)
                    radio.assert_not_called()
                    gps.assert_not_called()
                    app.aircraft_log.close()

    def test_invalid_explicit_channels_block_idle_aio_before_app_creation(self):
        with mock.patch("hog.app.App") as app, \
                mock.patch("hog.aiov2.device_count", return_value=1), \
                mock.patch("hog.ac1200.find_interface", return_value=None), \
                contextlib.redirect_stderr(io.StringIO()) as error:
            path = self.root / "missing.json"
            with self.assertRaises(SystemExit) as raised:
                main(["--frames", "1", "--radio", "c5", "--airband-channels", str(path)])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn(str(path), error.getvalue())
        app.assert_not_called()

    def test_c5_without_an_aio_ignores_user_aircraft_configuration(self):
        path = self.write_list(default_path())
        path.write_text("invalid", encoding="utf-8")
        app = mock.Mock(state=State())
        with mock.patch("hog.app.App", return_value=app), \
                mock.patch("hog.proto.find_port", return_value="/dev/ttyACM0"), \
                mock.patch("hog.aiov2.device_count", return_value=0), \
                mock.patch("hog.ac1200.find_interface", return_value=None):
            self.assertEqual(main(["--frames", "1", "--radio", "c5"]), 0)
        app.run.assert_called_once()
        app.engine.configure_receivers.assert_not_called()

    def test_invalid_user_config_blocks_aio_but_does_not_affect_c5(self):
        path = self.write_list(default_path())
        path.write_text("invalid", encoding="utf-8")
        with mock.patch("hog.app.App") as app, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                main(["--frames", "1", "--radio", "aiov2"])
            app.assert_not_called()
        app = mock.Mock(state=State())
        with mock.patch("hog.app.App", return_value=app):
            self.assertEqual(main(["--frames", "1", "--demo"]), 0)
        app.run.assert_called_once()

    def test_option_is_aio_only_and_not_compatible_with_device_listing(self):
        cases = [(["--frames", "1", "--radio", "c5"], "requires an AIO"),
                 (["--frames", "1", "--demo"], "requires an AIO"),
                 (["--list-devices"], "cannot be used")]
        for args, expected in cases:
            with self.subTest(args=args), mock.patch("hog.app.App") as app, \
                    mock.patch("hog.aiov2.device_count", return_value=0), \
                    mock.patch("hog.aiov2.list_devices") as devices, \
                    contextlib.redirect_stderr(io.StringIO()) as error:
                with self.assertRaises(SystemExit) as raised:
                    main([*args, "--airband-channels", "channels.json"])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(expected, error.getvalue())
                app.assert_not_called()
                devices.assert_not_called()

    def test_path_errors_cannot_emit_terminal_controls(self):
        with mock.patch("hog.app.App") as app, contextlib.redirect_stderr(io.StringIO()) as error:
            with self.assertRaises(SystemExit):
                main(["--frames", "1", "--radio", "aiov2", "--airband-channels",
                      str(self.root / "missing\x1b[2J\nnext.json")])
            self.assertNotIn("\x1b", error.getvalue())
            app.assert_not_called()


if __name__ == "__main__":
    unittest.main()
