# SPDX-License-Identifier: GPL-3.0-or-later
"""Pocket launch selection, transport defaults, and serial-port isolation."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from hog.__main__ import main
from hog.engine import State


class PocketCliTests(unittest.TestCase):
    def error(self, argv, expected):
        with contextlib.redirect_stderr(io.StringIO()) as output, patch("hog.app.App") as app:
            with self.assertRaises(SystemExit) as raised:
                main(["--elrs-transport", "pocket-usb"] + argv)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn(expected, output.getvalue())
        app.assert_not_called()

    def test_transport_specific_baud_and_conflicting_options(self):
        for argv, expected in (
            (["--elrs-port", "/dev/pocket", "--elrs-baud", "400000"], "for pocket-usb must be 115200"),
            (["--elrs-port", "/dev/pocket", "--elrs-baud", "420000"], "for pocket-usb must be 115200"),
            (["--elrs-baud", "115200"], "requires --elrs-port"),
            (["--demo", "--elrs-port", "/dev/pocket"], "cannot be used with --demo"),
            (["--list-devices"], "cannot be used with --elrs-transport"),
            (["--list-wifi"], "cannot be used with --elrs-transport"),
            (["--keys", "c5"], "--keys cannot be used with --elrs-transport"),
        ):
            with self.subTest(argv=argv):
                self.error(argv, expected)

    def test_default_module_transport_rejects_pocket_line_coding(self):
        with contextlib.redirect_stderr(io.StringIO()) as output:
            with self.assertRaises(SystemExit):
                main(["--elrs-port", "/dev/pocket", "--elrs-baud", "115200"])
        self.assertIn("for module-bridge must be 400000 or 420000", output.getvalue())

    def test_configured_pocket_stays_closed_until_explicit_connect(self):
        from hog.pocket_usb import PocketUsbLink
        for extra in ([], ["--elrs-baud", "115200"]):
            with self.subTest(extra=extra):
                app = Mock(state=State())
                with patch("hog.app.App", return_value=app), \
                        patch("hog.aiov2.device_count", return_value=0), \
                        patch("serial.Serial", side_effect=AssertionError("serial opened")):
                    self.assertEqual(main([
                        "--radio", "c5", "--port", "/dev/c5", "--no-wifi", "--frames", "1",
                        "--elrs", "--elrs-transport", "pocket-usb", "--elrs-port", "/dev/pocket",
                    ] + extra), 0)
                self.assertIsInstance(app.elrs_link, PocketUsbLink)
                self.assertEqual(app.elrs_link.port, "/dev/pocket")
                self.assertEqual(app.elrs_link.baudrate, 115200)
                snap = app.elrs_link.snapshot()
                self.assertEqual((snap["status"], snap["transport"]), ("disconnected", "pocket-usb"))
                self.assertFalse(snap["capabilities"]["bind"])
                app.open_overlay.assert_called_once_with("elrs")

    def test_demo_previews_selected_transport_without_serial_io(self):
        for size in ("80x24", "120x40"):
            with self.subTest(size=size), tempfile.TemporaryDirectory() as directory:
                dump = Path(directory) / "pocket.txt"
                with patch("serial.Serial", side_effect=AssertionError("serial opened")):
                    self.assertEqual(main([
                        "--demo", "--elrs", "--elrs-transport", "pocket-usb", "--frames", "1",
                        "--size", size, "--dump", str(dump),
                    ]), 0)
                rendered = dump.read_text()
                self.assertIn("Pocket", rendered)
                self.assertNotIn("[b]", rendered)

    def test_configured_and_detected_c5_aliases_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "receiver"
            target.touch()
            alias = Path(directory) / "pocket"
            alias.symlink_to(target)
            self.error(["--port", str(target), "--elrs-port", str(alias)], "must be separate")
            with patch("hog.proto.find_port", return_value=str(target)):
                self.error(["--frames", "1", "--elrs-port", str(alias)], "detected C5 receiver")

    def test_c5_rediscovery_cannot_open_pocket(self):
        from hog.proto import HogError
        for devices in ([None, "/dev/pocket"], ["/dev/c5", "/dev/pocket"]):
            with self.subTest(devices=devices), patch("hog.app.App", return_value=Mock(state=State())) as app, \
                    patch("hog.aiov2.device_count", return_value=0), \
                    patch("hog.proto.find_port", side_effect=devices), \
                    patch("serial.Serial", side_effect=AssertionError("serial opened")):
                self.assertEqual(main([
                    "--radio", "c5", "--no-wifi", "--frames", "1",
                    "--elrs-transport", "pocket-usb", "--elrs-port", "/dev/pocket",
                ]), 0)
                with self.assertRaisesRegex(HogError, "selected the ELRS bridge"):
                    app.call_args.args[0]()


if __name__ == "__main__":
    unittest.main()
