# SPDX-License-Identifier: GPL-3.0-or-later
"""Saved listening lists preserve actual carriers and fail visibly on bad files."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from hog import listen_channels


class ListeningChannelTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        environment = mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)

    def write_list(self, path=None, **fields):
        path = path or self.root / "custom.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"name": "Local", "channels": [
            {"name": "Tower", "frequency_mhz": 123.250, "channel": "123.255"},
        ]}
        data.update(fields)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_bundled_table_has_verified_carriers_not_channel_designators(self):
        result = listen_channels.load_channels()
        self.assertEqual(result.name, "Krakow / Balice")
        self.assertEqual(result.path, listen_channels.BUNDLED_PATH)
        self.assertEqual([(item.frequency_mhz, item.channel) for item in result.channels], [
            (123.250, "123.255"), (121.075, "121.075"), (126.975, "126.975"),
            (126.525, "126.530"), (118.100, "118.105"), (121.975, "121.980"),
            (126.125, "126.130"), (119.275, "119.275"), (119.950, "119.950"),
            (118.600, "118.605"), (135.175, "135.180"),
        ])
        self.assertFalse(listen_channels.default_path().exists())

    def test_default_override_explicit_precedence_and_reload(self):
        default = self.write_list(listen_channels.default_path(), name="User list")
        explicit = self.write_list(name="Trip list")
        self.assertEqual(listen_channels.load_channels().path, default)
        self.assertEqual(listen_channels.load_channels().name, "User list")
        self.assertEqual(listen_channels.load_channels(explicit).name, "Trip list")
        self.write_list(explicit, name="Edited list", channels=[])
        self.assertEqual(listen_channels.load_channels(explicit).name, "Edited list")
        self.assertEqual(listen_channels.load_channels(explicit).channels, ())

    def test_missing_explicit_file_never_falls_back(self):
        with self.assertRaisesRegex(ValueError, "missing.json"):
            listen_channels.load_channels(self.root / "missing.json")

    def test_malformed_default_file_never_falls_back(self):
        path = self.write_list(listen_channels.default_path())
        path.write_text('{"name": "oops",', encoding="utf-8")
        with self.assertRaisesRegex(listen_channels.ChannelConfigError, "airband-channels.json") as raised:
            listen_channels.load_channels()
        self.assertIsInstance(raised.exception, ValueError)
        self.assertEqual(raised.exception.path, path)
        self.assertTrue(raised.exception.detail.startswith("Expecting"))
        self.assertNotIn(str(path), raised.exception.detail)
        self.assertEqual(str(raised.exception), "%s: %s" % (path, raised.exception.detail))
        path.write_bytes(b"\xff\xfe")
        with self.assertRaises(ValueError):
            listen_channels.load_channels()

    def test_default_stat_error_keeps_path_and_cause_separate(self):
        path = listen_channels.default_path()
        with mock.patch.object(Path, "stat", side_effect=PermissionError("permission denied")), \
                self.assertRaises(listen_channels.ChannelConfigError) as raised:
            listen_channels.load_channels()
        self.assertEqual(raised.exception.path, path)
        self.assertEqual(raised.exception.detail, "permission denied")
        self.assertEqual(str(raised.exception), "%s: permission denied" % path)

    def test_default_path_uses_xdg_or_home_and_explicit_paths_expand_home(self):
        self.assertEqual(listen_channels.default_path(), self.root / "spectrumhog" / "airband-channels.json")
        for invalid in ("", "relative/path"):
            with self.subTest(xdg=invalid), mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": invalid}), \
                    mock.patch("pathlib.Path.home", return_value=self.root):
                self.assertEqual(listen_channels.default_path(),
                                 self.root / ".config" / "spectrumhog" / "airband-channels.json")
        path = self.write_list()
        with mock.patch.dict("os.environ", {"HOME": str(self.root)}):
            self.assertEqual(listen_channels.load_channels("~/custom.json").path, path)

    def test_optional_published_label_and_fractional_carrier_are_preserved(self):
        path = self.write_list(channels=[{"name": "Arrival", "frequency_mhz": 127.833333}])
        channel = listen_channels.load_channels(path).channels[0]
        self.assertEqual(channel.frequency_mhz, 127.833333)
        self.assertEqual(channel.channel, "")

    def test_invalid_frequencies_include_entry_context(self):
        for value in (None, True, False, "123.250", float("nan"), float("inf"),
                      -float("inf"), 29.049999, 1740.000001, 10 ** 400):
            with self.subTest(value=value):
                path = self.write_list(channels=[{"name": "Tower", "frequency_mhz": value}])
                with self.assertRaisesRegex(ValueError, r"channels\[1\].frequency_mhz"):
                    listen_channels.load_channels(path)

    def test_range_boundaries_are_accepted(self):
        path = self.write_list(channels=[{"name": "Lower", "frequency_mhz": 29.05},
                                         {"name": "Upper", "frequency_mhz": 1740}])
        self.assertEqual([c.frequency_mhz for c in listen_channels.load_channels(path).channels], [29.05, 1740])

    def test_invalid_shape_and_terminal_control_text_are_rejected(self):
        invalid = [None, [], {"name": "x"}, {"channels": []}, {"name": "x", "channels": {}},
                   {"name": "x", "channels": [None]}]
        for value in ("", " ", "x\nnext", "\x1b[2J", "\x7f", "\x85", "\u202e", "x" * 81):
            invalid.append({"name": value, "channels": []})
            invalid.append({"name": "x", "channels": [{"name": value, "frequency_mhz": 123.25}]})
        invalid.append({"name": "x", "channels": [{"name": "Tower", "frequency_mhz": 123.25,
                                                    "channel": "123.255\n"}]})
        for data in invalid:
            with self.subTest(data=data):
                path = self.root / "invalid.json"
                path.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(ValueError):
                    listen_channels.load_channels(path)

    def test_lists_and_files_are_bounded_and_io_errors_are_reported(self):
        entry = {"name": "Tower", "frequency_mhz": 123.25}
        path = self.write_list(channels=[entry] * (listen_channels.MAX_CHANNELS + 1))
        with self.assertRaisesRegex(ValueError, "at most"):
            listen_channels.load_channels(path)
        path.write_bytes(b" " * (listen_channels.MAX_FILE_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "exceeds"):
            listen_channels.load_channels(path)
        with self.assertRaisesRegex(ValueError, str(self.root)):
            listen_channels.load_channels(self.root)


if __name__ == "__main__":
    unittest.main()
