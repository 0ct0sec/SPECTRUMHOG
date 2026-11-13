# SPDX-License-Identifier: GPL-3.0-or-later
"""A paused event log stays readable while reception and resizing continue."""
import unittest

from hog.app import App


class LogPanelTests(unittest.TestCase):
    def app(self, size=(40, 12), events=None):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.log.extend(events if events is not None else
                             ("Event %03d" % index for index in range(200)))
        app.open_overlay("log")
        app.draw()
        return app

    def visible(self, app):
        view = app.overlay
        return view.lines[view.scroll:view.scroll + view.page_rows(app.scr)]

    def test_all_retained_events_are_reachable(self):
        app = self.app()
        self.assertIn("Event 199", app.scr.dump_text())
        app.handle_key("HOME")
        app.draw()
        self.assertEqual(app.overlay.lines, list(app.state.log))
        self.assertIn("Event 000", app.scr.dump_text())
        app.handle_key("END")
        app.draw()
        self.assertIn("Event 199", app.scr.dump_text())

    def test_paused_snapshot_survives_live_deque_eviction_and_duplicates(self):
        app = self.app(events=["Repeated receiver event"] * 150 +
                       ["Event %03d" % index for index in range(50)])
        app.handle_key("HOME")
        app.handle_key("PGDN")
        app.draw()
        before = self.visible(app)
        original = list(app.overlay.lines)
        app.state.log.extend("New event %03d" % index for index in range(250))
        app.draw()
        self.assertEqual(self.visible(app), before)
        self.assertEqual(app.overlay.lines, original)
        self.assertIn("Scroll paused", app.scr.dump_text())
        self.assertNotIn("Repeated receiver event", app.state.log)
        app.handle_key("END")
        app.draw()
        self.assertEqual(app.overlay.lines, list(app.state.log))
        self.assertIn("New event 249", app.scr.dump_text())
        self.assertIn("Following latest", app.scr.dump_text())

    def test_first_scroll_freezes_the_snapshot_the_user_saw(self):
        app = self.app()
        original = list(app.overlay.lines)
        app.state.log.append("Arrived between frames")
        app.handle_key("UP")
        app.draw()
        self.assertEqual(app.overlay.lines, original)
        app.handle_key("END")
        app.draw()
        self.assertIn("Arrived between frames", app.scr.dump_text())

    def test_resize_preserves_the_paused_event(self):
        events = [("Event%02d " % index) * 20 for index in range(40)]
        app = self.app(events=events)
        app.handle_key("HOME")
        for _ in range(20):
            app.handle_key("DOWN")
        app.draw()
        event = self.visible(app)[0].split()[0]
        self.assertNotEqual(event, "Event00")
        app.state.log.extend("New message %d" % index for index in range(250))
        app.scr.resize((80, 24))
        app.draw()
        self.assertEqual(self.visible(app)[0].split()[0], event)
        self.assertEqual(app.panel.events, tuple(events))
        self.assertTrue(all(len(line) <= app.overlay.width - 4 for line in app.overlay.lines))
        app.scr.resize((40, 12))
        app.draw()
        self.assertEqual(self.visible(app)[0].split()[0], event)

    def test_contextual_help_keeps_paused_snapshot_until_end(self):
        app = self.app()
        app.handle_key("HOME")
        app.handle_key("PGDN")
        app.draw()
        panel, visible = app.panel, self.visible(app)
        app.handle_key("h")
        app.state.log.extend("New message %d" % index for index in range(250))
        app.draw()
        app.handle_key("ESC")
        app.draw()
        self.assertIs(app.panel, panel)
        self.assertEqual(self.visible(app), visible)
        app.handle_key("END")
        app.draw()
        self.assertIn("New message 249", app.scr.dump_text())

    def test_end_then_up_before_redraw_uses_latest_snapshot(self):
        app = self.app()
        app.handle_key("HOME")
        app.state.log.extend("New event %03d" % index for index in range(250))
        app.handle_key("END")
        app.handle_key("UP")
        app.draw()
        self.assertEqual(app.overlay.lines, list(app.state.log))
        self.assertTrue(app.overlay.user_scrolled)
        self.assertEqual(self.visible(app)[-1], "New event 248")


if __name__ == "__main__":
    unittest.main()
