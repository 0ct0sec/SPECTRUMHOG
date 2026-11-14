# SPDX-License-Identifier: GPL-3.0-or-later
"""ELRS launch options select a bridge without opening or transmitting to it."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from hog.__main__ import main
from hog.engine import State


class ElrsCliTests(unittest.TestCase):
    def error(self, argv, expected):
        with contextlib.redirect_stderr(io.StringIO()) as output, patch("hog.app.App") as app:
            with self.assertRaises(SystemExit) as raised:
                main(argv)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn(expected, output.getvalue())
        app.assert_not_called()

    def test_invalid_or_ambiguous_hardware_options_fail_before_startup(self):
        cases = (
            (["--demo", "--frames", "1", "--elrs-port", "/dev/test"], "cannot be used with --demo"),
            (["--elrs-baud", "420000"], "--elrs-baud requires --elrs-port"),
            (["--elrs-port", ""], "--elrs-port"),
            (["--elrs-port", "\0"], "--elrs-port"),
            (["--elrs-baud", "115200"], "--elrs-baud"),
            (["--port", "/dev/test", "--elrs-port", "/dev/test"], "must be separate"),
            (["--list-devices", "--elrs"], "--list-devices cannot be used with --elrs"),
            (["--list-wifi", "--elrs-port", "/dev/test"], "--list-wifi cannot be used with --elrs-port"),
        )
        for argv, expected in cases:
            with self.subTest(argv=argv):
                self.error(argv, expected)

    def test_symlink_cannot_select_c5_port_as_transmitter_bridge(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "receiver"
            target.touch()
            alias = Path(directory) / "bridge"
            alias.symlink_to(target)
            self.error(["--port", str(target), "--elrs-port", str(alias)], "must be separate")

    def test_detected_c5_cannot_be_selected_as_transmitter_bridge(self):
        with patch("hog.proto.find_port", return_value="/dev/c5"):
            self.error(["--frames", "1", "--elrs-port", "/dev/c5"], "detected C5 receiver")

    def test_demo_setup_renders_without_opening_any_serial_port(self):
        with tempfile.TemporaryDirectory() as directory:
            dump = Path(directory) / "setup.txt"
            with patch("hog.elrs._serial_port", side_effect=AssertionError("serial opened")):
                self.assertEqual(main(["--demo", "--elrs", "--frames", "1", "--size", "80x24",
                                       "--dump", str(dump)]), 0)
            text = dump.read_text()
        self.assertIn("NO TRANSMITTER CONFIGURED", text)
        self.assertIn("Auto takeoff / land: unavailable", text)

    def test_configured_bridge_stays_closed_until_explicit_panel_connect(self):
        app = Mock(state=State())
        with patch("hog.app.App", return_value=app), patch("hog.aiov2.device_count", return_value=0), \
                patch("hog.elrs._serial_port", side_effect=AssertionError("serial opened")):
            self.assertEqual(main(["--radio", "c5", "--port", "/dev/c5", "--no-wifi", "--frames", "1",
                                   "--elrs", "--elrs-port", "/dev/bridge", "--elrs-baud", "420000"]), 0)
        self.assertEqual(app.elrs_link.port, "/dev/bridge")
        self.assertEqual(app.elrs_link.baudrate, 420000)
        self.assertEqual(app.elrs_link.snapshot()["status"], "disconnected")
        app.open_overlay.assert_called_once_with("elrs")
        app.run.assert_called_once()

    def test_c5_legacy_discovery_cannot_open_the_bridge_before_panel_connect(self):
        from hog.proto import HogError
        app = Mock(state=State())
        port = Mock(device="/dev/ttyACM1", vid=0x239A, pid=0x80F4, description="USB CDC")
        with patch("hog.app.App", return_value=app) as app_type, \
                patch("hog.aiov2.device_count", return_value=0), \
                patch("hog.proto.serial.tools.list_ports.comports", return_value=[port]), \
                patch("hog.proto.serial.Serial", side_effect=AssertionError("serial opened")):
            self.assertEqual(main(["--radio", "c5", "--no-wifi", "--frames", "1",
                                   "--elrs-port", "/dev/ttyACM1"]), 0)
            c5_factory = app_type.call_args.args[0]
            with self.assertRaisesRegex(HogError, "selected the ELRS bridge"):
                c5_factory()

    def test_c5_reconnect_discovery_cannot_switch_to_the_bridge(self):
        from hog.proto import HogError
        app = Mock(state=State())
        with patch("hog.app.App", return_value=app) as app_type, \
                patch("hog.aiov2.device_count", return_value=0), \
                patch("hog.proto.find_port", side_effect=["/dev/c5", "/dev/bridge"]), \
                patch("hog.proto.serial.Serial", side_effect=AssertionError("serial opened")):
            self.assertEqual(main(["--radio", "c5", "--no-wifi", "--frames", "1",
                                   "--elrs-port", "/dev/bridge"]), 0)
            with self.assertRaisesRegex(HogError, "selected the ELRS bridge"):
                app_type.call_args.args[0]()


if __name__ == "__main__":
    unittest.main()
