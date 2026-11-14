# SPDX-License-Identifier: GPL-3.0-or-later
"""Pocket controls distinguish host output, trainer authority and telemetry."""
import unittest
from unittest.mock import Mock, patch

from hog import actions, elrs_view, helptext
from hog.app import App
from hog.elrs import ElrsLink


class PocketPanelTests(unittest.TestCase):
    def app(self, size=(80, 24), configured=False):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        snapshot = ElrsLink("/dev/serial/by-id/POCKET" if configured else None).snapshot()
        snapshot.update(transport="pocket-usb", capabilities={"bind": False, "telemetry": True},
                        baudrate=115200, detail="Press c to open the configured Pocket USB trainer.")
        link = Mock(spec=ElrsLink)
        link.snapshot.return_value = snapshot
        app.elrs_link = link
        return app, link

    def test_panel_is_offline_at_compact_and_normal_sizes(self):
        for size in ((40, 12), (80, 24), (124, 40)):
            with self.subTest(size=size):
                app, link = self.app(size)
                with patch("threading.Thread.start", side_effect=AssertionError("worker started")):
                    app.handle_key("F8")
                    app.draw()
                    app.panel.refresh()
                self.assertIn("NO POCKET PORT CONFIGURED", app.scr.dump_text())
                self.assertTrue(all(len(line) <= app.overlay.width - 4 for line in app.overlay.lines))
                self.assertIn("c connect", app.overlay.footer)
                self.assertNotIn("b bind", app.overlay.footer)
                self.assertIn("d " + ("stop" if size[0] < 60 else "disconnect"), app.overlay.footer)
                app.handle_key("END")
                app.draw()
                self.assertIn("GPS:", app.scr.dump_text())
                app.handle_key("HOME")
                app.draw()
                self.assertIn("NO POCKET PORT CONFIGURED", app.scr.dump_text())
                link.connect.assert_not_called()
                link.bind.assert_not_called()
                link.close.assert_not_called()
                self.assertTrue(app.engine.cmds.empty())

    def test_bind_is_rejected_by_dispatch_and_direct_panel_calls(self):
        app, link = self.app(configured=True)
        app.handle_key("F8")
        context = actions.snapshot(app, owner="elrs")
        self.assertIsNone(actions.resolve(context, "b"))
        self.assertNotIn("elrs.bind", {item.identity for item in actions.eligible_actions(context)})
        self.assertNotIn("b", actions.painted_actions(context))
        self.assertFalse(actions.dispatch(app, "b", owner="elrs"))
        app.handle_key("b")
        app.panel.bind()
        link.bind.assert_not_called()
        self.assertIn("bind on the handset", app.toast)
        for key in ("a", "t", "l", "SPACE", "ENTER"):
            app.handle_key(key)
        link.connect.assert_not_called()
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("c")
        link.connect.assert_called_once_with()
        app.handle_key("d")
        link.close.assert_called_once_with()

    def test_bind_capability_and_stale_painted_bind_are_rechecked(self):
        app, link = self.app(configured=True)
        module = ElrsLink("/dev/bridge").snapshot()
        link.snapshot.return_value = module
        app.handle_key("F8")
        painted_bind = actions.painted_actions(actions.snapshot(app, owner="elrs"))["b"]
        module["capabilities"] = {"bind": False, "telemetry": True}
        app.panel.refresh()
        self.assertIsNone(actions.resolve(actions.snapshot(app, owner="elrs"), "b"))
        self.assertNotIn("b bind", app.overlay.footer)
        painted_bind.run(app)
        link.bind.assert_not_called()
        # A Pocket snapshot without the new capability field must also reject binding.
        module["transport"] = "pocket-usb"
        del module["capabilities"]
        self.assertIsNone(actions.resolve(actions.snapshot(app, owner="elrs"), "b"))
        app.panel.bind()
        link.bind.assert_not_called()

    def test_pocket_help_retains_authority_and_connection_limits(self):
        app, link = self.app(configured=True)
        app.handle_key("F8")
        context = actions.snapshot(app, owner="elrs")
        source = helptext.context_lines(context)
        text = "\n".join(line[0] if isinstance(line, tuple) else line for line in source)
        for phrase in ("Connect Pocket USB trainer", "hold-to-enable", "handset-owned ARM",
                       "TX counts host writes only", "missing telemetry is not a serial failure",
                       "does not land", "explicit reconnect", "top USB-C data port"):
            self.assertIn(phrase, text)
        self.assertNotIn("Request ELRS binding", text)
        self.assertNotIn("before pressing b", text)
        original = app.panel
        app.handle_key("?")
        for key in ("c", "b", "d"):
            app.handle_key(key)
        app.handle_key("ESC")
        self.assertIs(app.panel, original)
        app.handle_key("ESC")
        link.connect.assert_not_called()
        link.bind.assert_not_called()
        link.close.assert_not_called()

    def test_serial_open_and_telemetry_do_not_claim_trainer_acceptance(self):
        app, link = self.app(configured=True)
        snapshot = link.snapshot.return_value
        snapshot.update(status="connected", frames_tx=20, frames_rx=2, bind_requested=True,
                        link_fresh=True, flight_fresh=False,
                        telemetry={"battery_voltage_v": {"value": 4.0, "age_s": 4.1,
                                                         "stale": True, "source": "flight"}})
        text = "\n".join(elrs_view.lines(snapshot, 200))
        for phrase in ("SERIAL OPEN", "Transport: pocket-usb", "CRSF RX 2 / TX 20",
                       "trainer acceptance is unverified", "handset-owned ARM",
                       "mirror is optional", "4.00 V [STALE 4.1s]",
                       "does not acknowledge trainer acceptance or motor state"):
            self.assertIn(phrase, text)
        self.assertNotIn("Bind requested", text)
        self.assertNotIn("b requests TX bind", text)
        self.assertLess(text.index("Battery:"), text.index("BENCH OUTPUT ONLY"))


if __name__ == "__main__":
    unittest.main()
