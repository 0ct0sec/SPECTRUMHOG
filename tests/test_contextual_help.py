# SPDX-License-Identifier: GPL-3.0-or-later
"""Contextual help suspends a controller; it never reopens its workflow."""
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hog import actions, helptext, theme
from hog.aircraft import Snapshot
from hog.app import App
from hog.engine import configure_start
from hog.mediatek import PROFILE as MEDIATEK_PROFILE
from hog.radios import AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE


class ContextualHelpTests(unittest.TestCase):
    def app(self, kind='log', size=(80, 24)):
        profile = AIOV2_PROFILE if kind in ('rds', 'aircraft', 'aircraft_stats', 'airband') else C5_PROFILE
        mode = 'FM' if kind == 'rds' else 'ADSB' if kind in ('aircraft', 'aircraft_stats', 'airband') else 'LIVE'
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        configure_start(app.state, profile.default_band, mode)
        app.state.log.extend('Event %d' % i for i in range(40))
        app.state.aircraft_snapshot = Snapshot(({'hex': 'ABC123', 'seen': 0, 'flight': 'TEST'},),
                                              1, time.monotonic())
        app.signals = [SimpleNamespace(mhz=2440.0 + i, level_db=-30, snr_db=20,
                                       width_mhz=.5, hint=None, near='') for i in range(20)]
        app.state.aps = [('aa:bb:cc:dd:ee:%02d' % i, 2412 + i, -30, 20, 'Net %d' % i) for i in range(20)]
        app.open_overlay('signals' if kind == 'signal_info' else kind)
        if kind == 'signal_info':
            app.handle_key('DOWN')
            app.handle_key('i')
        app.engine._drain_cmds()
        return app

    def test_every_ordinary_panel_returns_same_instance_without_commands(self):
        kinds = ('features', 'log', 'survey', 'radio', 'aps', 'capture', 'rds', 'aircraft',
                 'aircraft_stats', 'signals', 'signal_info', 'channels', 'vtx')
        for kind in kinds:
            for opening in ('h', '?', 'F1'):
                for closing in ('ESC', 'q', 'ENTER'):
                    with self.subTest(kind=kind, opening=opening, closing=closing):
                        app = self.app(kind)
                        parent, view = app.panel, app.overlay
                        view.scroll = 1
                        view.user_scrolled = True
                        position = (view.selected, view.scroll, view.user_scrolled)
                        app.handle_key(opening)
                        self.assertEqual(app.overlay_kind, 'help')
                        self.assertIs(app.panel.parent, parent)
                        help_panel = app.panel
                        for key in ('h', '?', 'F1'):
                            app.handle_key(key)
                            self.assertIs(app.panel, help_panel)
                        app.handle_key(closing)
                        self.assertIs(app.panel, parent)
                        self.assertIs(app.overlay, view)
                        self.assertEqual((view.selected, view.scroll, view.user_scrolled), position)
                        self.assertFalse(app.quit)
                        self.assertTrue(app.engine.cmds.empty(), list(app.engine.cmds.queue))

    def test_signal_details_keep_the_original_list_through_nested_help(self):
        app = self.app('signals')
        app.handle_key('DOWN')
        original = app.panel
        rows = original.items
        app.handle_key('i')
        details = app.panel
        app.signals.reverse()
        app.handle_key('?')
        app.handle_key('ENTER')
        self.assertIs(app.panel, details)
        app.handle_key('ESC')
        self.assertIs(app.panel, original)
        self.assertEqual(app.panel.items, rows)
        app.handle_key('ENTER')
        self.assertEqual(list(app.engine.cmds.queue), [('tune', (2441.0,))])

    def test_help_rejects_invalid_parent_before_return_or_draw(self):
        for kind in ('rds', 'vtx', 'aircraft', 'features'):
            for operation in ('draw', 'ESC', 'q', 'ENTER'):
                with self.subTest(kind=kind, operation=operation):
                    app = self.app(kind)
                    parent = app.panel
                    app.handle_key('?')
                    app.engine.post('mode', 'PANO')
                    app.engine._drain_cmds()
                    if operation == 'draw':
                        app.draw()
                    else:
                        app.handle_key(operation)
                    self.assertIsNone(app.panel)
                    self.assertTrue(parent.closed)
                    self.assertTrue(app.engine.cmds.empty())

    def test_applicable_parents_survive_engine_mode_changes(self):
        for kind in ('log', 'radio', 'capture', 'signals', 'signal_info', 'aps', 'channels', 'aircraft_stats'):
            with self.subTest(kind=kind):
                app = self.app(kind)
                parent = app.panel
                app.handle_key('?')
                app.engine.post('mode', 'PANO')
                app.engine._drain_cmds()
                app.draw()
                self.assertEqual(app.overlay_kind, 'help')
                app.handle_key('ESC')
                self.assertIs(app.panel, parent)
                self.assertFalse(parent.closed)
                self.assertTrue(app.engine.cmds.empty())

    def test_help_return_keeps_rendered_menu_toggle_and_capture_intent(self):
        app = self.app('features')
        menu = app.overlay
        menu.group = next(i for i, (name, _) in enumerate(menu.groups) if name == 'Session')
        menu.selected = next(i for i, action in enumerate(menu.actions) if action.key == 'SPACE')
        original = menu.action
        app.handle_key('?')
        app.state.paused = not app.state.paused
        app.handle_key('ESC')
        self.assertEqual(menu.action, original)
        app.handle_key('ENTER')
        self.assertIs(app.overlay, menu)
        self.assertNotEqual(menu.action, original)
        self.assertTrue(app.engine.cmds.empty())
        app = self.app('capture')
        app.state.connected = True
        captured = app._capture_settings
        app.handle_key('?')
        app.state.centre_mhz = 5180
        app.handle_key('ESC')
        self.assertEqual(app._capture_settings, captured)
        app.handle_key('ENTER')
        self.assertEqual(list(app.engine.cmds.queue), [('capture', (16384, *captured))])

    def test_menu_help_covers_navigation_and_retains_group(self):
        app = self.app('features')
        app.handle_key('RIGHT')
        parent = app.panel
        group = app.overlay.group
        app.handle_key('h')
        text = helptext.plain(app.overlay.lines)
        self.assertIn('Change workflow', text)
        self.assertIn('UNDERLYING WORKFLOW', text)
        self.assertIn('Gain down', text)
        # The global quit and the help keys belong to the menu's own sections;
        # the underlying workflow must not repeat them.
        self.assertEqual(text.count('Quit from any context'), 1)
        self.assertEqual(text.count('Keyboard help'), 1)
        self.assertLess(text.index('Keyboard help'), text.index('UNDERLYING WORKFLOW'))
        app.handle_key('ESC')
        self.assertIs(app.panel, parent)
        self.assertEqual(app.overlay.group, group)
        menu = app.overlay
        menu.group = next(i for i, (name, _) in enumerate(menu.groups) if name == 'Session')
        menu.selected = next(i for i, action in enumerate(menu.actions) if action.key == 'h')
        app.handle_key('ENTER')
        self.assertEqual(app.overlay_kind, 'help')
        self.assertIs(app.panel.parent, parent)

    def test_first_compact_help_page_starts_with_the_current_mode(self):
        for profile, mode, group, first in (
                (C5_PROFILE, 'LIVE', 'SPECTRUM', '3: Live spectrum'),
                (C5_PROFILE, 'BLE', 'DECODERS', '4: BLE advertising'),
                (AC1200_PROFILE, 'WIFI', 'WI-FI', '5: Wi-Fi networks'),
                (AIOV2_PROFILE, 'ADSB', 'AIRCRAFT', '7: Aircraft / ADS-B'),
                (AIOV2_PROFILE, 'NFM', 'AUDIO', '5: NFM voice'),
                (AIOV2_PROFILE, 'TETRA', 'DECODERS', 'T: TETRA downlink')):
            with self.subTest(mode=mode):
                app = App(lambda: None, headless=True, size=(40, 12))
                self.addCleanup(app.scr.out.close)
                app.state.profile = profile
                configure_start(app.state, profile.default_band, mode)
                app.handle_key('h')
                app.draw()
                lines = app.scr.dump_text().splitlines()
                self.assertIn(mode + ' CONTROLS  ' + group, lines[4])
                self.assertIn(first, lines[5])
                self.assertTrue(app.overlay.lines[2].startswith('  '))
                app.handle_key('SHIFT-TAB')
                app.scr.resize((124, 27))
                app.draw()
                self.assertIn('NOTES', app.scr.dump_text())
                app.handle_key('TAB')
                app.draw()
                self.assertIn(first, app.scr.dump_text())
                self.assertIn(' │ ', app.scr.dump_text().splitlines()[4])
                self.assertTrue(app.engine.cmds.empty())

    def test_section_shortcuts_apply_to_help_on_every_receiver(self):
        for profile in (C5_PROFILE, AIOV2_PROFILE, AC1200_PROFILE, MEDIATEK_PROFILE):
            for key in ('TAB', 'SHIFT-TAB'):
                with self.subTest(profile=profile.key, key=key):
                    context = actions.Snapshot(profile, mode=profile.modes[0], owner='help')
                    self.assertEqual(actions.resolve(context, key).identity, 'help.section')

    def test_compact_help_leads_with_menu_controls_and_jumps_stay_in_help(self):
        app = self.app('features', (40, 12))
        app.handle_key('RIGHT')
        app.handle_key('DOWN')
        menu = app.panel
        original = (app.overlay.group, app.overlay.selected, app.overlay.scroll)
        app.handle_key('h')
        app.draw()
        text = app.scr.dump_text()
        self.assertIn('Esc / q / Slash / F2', text)
        self.assertIn('Tab/Shift-Tab jump  Esc close', text)
        self.assertIn('PgUp/PgDn', text)
        self.assertNotIn('Keyboard help', text)
        app.handle_key('SHIFT-TAB')
        app.draw()
        self.assertIn('NOTES', app.scr.dump_text())
        app.handle_key('TAB')
        self.assertEqual(app.overlay.scroll, 0)
        app.handle_key('TAB')
        app.draw()
        self.assertIn('UNDERLYING WORKFLOW', app.scr.dump_text())
        self.assertIn('SPECTRUM', app.scr.dump_text())
        app.handle_key('ESC')
        self.assertIs(app.panel, menu)
        self.assertEqual((app.overlay.group, app.overlay.selected, app.overlay.scroll), original)
        self.assertTrue(app.engine.cmds.empty())

    def test_jumps_follow_source_order_across_columns_and_clamped_resizes(self):
        heading = theme.OVERLAY_TITLE
        source = [('FIRST', heading), *['Line %02d' % i for i in range(5)],
                  ('SECOND', heading), 'Second body', ('THIRD', heading), 'Third body']
        with patch('hog.helptext.context_lines', return_value=source):
            app = self.app(size=(124, 12))
            app.handle_key('h')
            # Start the right column at a nearby heading, keeping both columns legible.
            self.assertEqual(app.overlay.lines[0][2][0], 'SECOND')
            for key, index, name, column in (
                    ('TAB', 2, 'SECOND', 'Right'), ('TAB', 3, 'THIRD', 'Right'),
                    ('TAB', 1, 'FIRST', 'Left'), ('SHIFT-TAB', 3, 'THIRD', 'Right')):
                app.handle_key(key)
                app.draw()
                text = app.scr.dump_text()
                self.assertIn('Section %d/3' % index, text)
                self.assertIn(name, text)
                self.assertIn(column + ' column', text)
            for size in ((124, 27), (40, 12), (40, 24), (40, 12)):
                app.scr.resize(size)
                app.draw()
                self.assertIn('3/3  THIRD', app.scr.dump_text())
                self.assertIn('Third body', app.scr.dump_text())
            app.handle_key('SHIFT-TAB')
            app.draw()
            self.assertIn('Section 2/3', app.scr.dump_text())
            self.assertIn('Second body', app.scr.dump_text())
            app.handle_key('UP')
            app.draw()
            self.assertIn('1/3  FIRST', app.scr.dump_text())
            app.handle_key('END')
            app.handle_key('TAB')
            self.assertEqual(app.overlay.scroll, 0)

    def test_airband_keeps_inline_help_and_exit_semantics(self):
        for key in ('ESC', 'q', 'L'):
            app = self.app('airband')
            parent = app.panel
            app.handle_key('F1')
            self.assertIs(app.panel, parent)
            self.assertTrue(app._airband_help)
            app.handle_key('TAB')
            self.assertEqual(app._airband_page, 1)
            app.handle_key(key)
            self.assertIsNone(app.panel)
            self.assertEqual(list(app.engine.cmds.queue), [('aircraft_listen', (False,))])

    def test_frequency_entry_keeps_help_keys_isolated(self):
        for kind in ('main', 'vtx', 'airband'):
            app = self.app('log' if kind == 'main' else kind)
            if kind == 'main':
                app.handle_key('ESC')
            panel = app.panel
            app.handle_key('f')
            for key in ('?', 'h', 'F1'):
                app.handle_key(key)
            self.assertIs(app.panel, panel)
            self.assertEqual(app.tune_entry, '')
            self.assertTrue(app.engine.cmds.empty())

    def test_shutdown_and_receiver_change_dismiss_suspended_parents(self):
        for kind in ('vtx', 'radio', 'signal_info'):
            app = self.app(kind)
            parent = app.panel
            app.handle_key('?')
            app.panel.close('shutdown')
            self.assertTrue(parent.closed)
            self.assertIsNone(app.panel)
            self.assertTrue(app.engine.cmds.empty())
        for kind in ('signals', 'signal_info', 'capture'):
            app = self.app(kind)
            parent = app.panel
            app.handle_key('?')
            app.state.profile = AIOV2_PROFILE
            configure_start(app.state, 'fm', 'LIVE')
            app.draw()
            self.assertIsNone(app.panel)
            self.assertTrue(parent.closed)
            self.assertTrue(app.engine.cmds.empty())

    def test_global_quit_and_existing_cue_mute_precedence(self):
        app = self.app('aircraft')
        app.handle_key('?')
        app.handle_key('M')
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key('ESC')
        app.handle_key('M')
        self.assertEqual(list(app.engine.cmds.queue), [('fm_mute', ())])
        app.handle_key('?')
        app.handle_key('F10')
        self.assertTrue(app.quit)

    def test_controls_and_prose_survive_wrapping_and_two_columns(self):
        for receiver in (C5_PROFILE, AIOV2_PROFILE):
            for name, context in helptext.reference_contexts(receiver):
                source = helptext.context_lines(context)
                for width in (40, 80, 124):
                    lines = helptext.columns(source, width)
                    if width >= 110:
                        self.assertTrue(all(isinstance(line, list) for line in lines))
                        # Read the left column down, then the right, as displayed.
                        content = ' '.join(line[0][0] for line in lines) + ' ' + ' '.join(line[2][0] for line in lines)
                    else:
                        content = helptext.plain(lines)
                    self.assertEqual(content.split(), helptext.plain(source).split(), (receiver.key, name, width))
                    self.assertTrue(all(len(line) <= width - 10 for line in helptext.plain(lines).splitlines()))

    def test_help_keeps_the_reading_position_across_column_and_width_changes(self):
        source = [' '.join('word%02d%02d' % (line, word) for word in range(12))
                  for line in range(60)]
        with patch('hog.helptext.context_lines', return_value=source):
            app = self.app(size=(40, 12))
            app.handle_key('h')
            for _ in range(len(app.overlay.lines) * 3 // 4):
                app.handle_key('DOWN')
            app.draw()
            before = app.overlay.lines[app.overlay.scroll]
            for size in ((80, 24), (124, 27), (40, 12)):
                with self.subTest(size=size):
                    app.scr.resize(size)
                    app.draw()
                    self.assertIn(before.split()[0], app.scr.dump_text())
            self.assertEqual(app.overlay.lines[app.overlay.scroll], before)

    def test_scrolling_after_reflow_keeps_the_same_reading_column(self):
        source = [' '.join('word%02d%02d' % (line, word) for word in range(12))
                  for line in range(60)]
        with patch('hog.helptext.context_lines', return_value=source):
            app = self.app(size=(40, 12))
            app.handle_key('h')
            for _ in range(len(app.overlay.lines) * 3 // 4):
                app.handle_key('DOWN')
            app.scr.resize((124, 27))
            app.draw()
            app.handle_key('DOWN')
            app.draw()
            # The original paragraph moved into the right column. A subsequent
            # scroll starts a new anchor there, rather than in the left column.
            word = app.overlay.lines[app.overlay.scroll][2][0].split()[0]
            app.scr.resize((40, 12))
            app.draw()
            self.assertIn(word, app.scr.dump_text())

    def test_help_home_and_end_survive_reflow_and_clamp_to_available_rows(self):
        app = self.app(size=(40, 12))
        app.handle_key('h')
        app.handle_key('END')
        for size in ((124, 27), (80, 24), (40, 12)):
            app.scr.resize(size)
            app.draw()
            self.assertEqual(app.overlay.scroll,
                             len(app.overlay.lines) - app.overlay.page_rows(app.scr))
        app.handle_key('HOME')
        app.scr.resize((124, 27))
        app.draw()
        self.assertEqual(app.overlay.scroll, 0)

    def test_help_content_change_discards_a_previous_resize_anchor(self):
        source = ['Paragraph %d with enough text to wrap onto another row.' % i for i in range(60)]
        with patch('hog.helptext.context_lines', return_value=source) as content:
            app = self.app(size=(40, 12))
            app.handle_key('h')
            app.handle_key('END')
            app.scr.resize((124, 27))
            app.draw()
            content.return_value = ['Updated help for the current controls.']
            app.state.paused = True
            app.draw()
            app.scr.resize((40, 12))
            app.draw()
            self.assertEqual(app.overlay.scroll, 0)
            self.assertIn('Updated help', app.scr.dump_text())

    def test_help_end_uses_the_final_source_line_in_uneven_columns(self):
        for count in (5, 6, 39, 40):
            with self.subTest(count=count), patch('hog.helptext.context_lines',
                                                  return_value=['Line %02d' % i for i in range(count)]):
                app = self.app(size=(124, 12))
                app.handle_key('h')
                app.handle_key('END')
                app.draw()
                app.scr.resize((40, 12))
                app.draw()
                self.assertEqual(app.overlay.scroll,
                                 max(0, len(app.overlay.lines) - app.overlay.page_rows(app.scr)))
                self.assertIn('Line %02d' % (count - 1), app.scr.dump_text())


if __name__ == '__main__':
    unittest.main()
