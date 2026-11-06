# SPDX-License-Identifier: GPL-3.0-or-later
"""Command and local-effect oracle recorded from audited revision 8dc8214."""
from contextlib import ExitStack
import json
from pathlib import Path
import string
import unittest
from unittest.mock import patch

from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE, C5_PROFILE

FIXTURE = Path(__file__).with_name('fixtures') / 'ui-baseline' / 'main-actions.json'
KEYS = tuple(string.ascii_letters + string.digits + '[]{}\\/?.,-+=') + (
    'LEFT', 'RIGHT', 'UP', 'DOWN', 'HOME', 'END', 'PGUP', 'PGDN',
    'ENTER', 'ESC', 'TAB', 'SPACE', 'F1', 'F2', 'F10', 'CTRL-C', 'BACKSPACE')
FIELDS = ('quit', 'tune_entry', 'show_labels', 'spectrum_style', 'auto_range', 'lo_db', 'hi_db',
          '_reference_mhz', '_aircraft_map_mode', '_aircraft_altitude_colours', '_aircraft_coverage',
          '_aircraft_range', '_aircraft_sort', '_aircraft_filter', '_range_snap')


def observe(cls, receiver, mode, key):
    with ExitStack() as stack:
        stack.enter_context(patch('time.monotonic', return_value=1000.0))
        stack.enter_context(patch('threading.Thread.start', side_effect=AssertionError('worker started')))
        app = cls(lambda: (_ for _ in ()).throw(AssertionError('receiver opened')),
                  headless=True, size=(80, 24))
        stack.callback(app.scr.out.close)
        profile = AIOV2_PROFILE if receiver == 'aiov2' else C5_PROFILE
        app.state.profile = profile
        configure_start(app.state, profile.default_band, mode)
        app.state.continuous = True
        before = {field: getattr(app, field) for field in FIELDS}
        app.handle_key(key)
        changed = {field: getattr(app, field) for field in FIELDS if getattr(app, field) != before[field]}
        return dict(commands=[[command, list(args)] for command, args in app.engine.cmds.queue],
                    changed=changed, panel=app.overlay_kind if app.overlay is not None else '',
                    pending=app._mode_request[0] if app._mode_request else None)


class ActionBehaviorFixtureTests(unittest.TestCase):
    def test_main_view_effects_match_audited_revision_for_every_receiver_mode_and_key(self):
        for receiver, modes in json.loads(FIXTURE.read_text()).items():
            for mode, groups in modes.items():
                self.assertEqual({key for group in groups for key in group['keys']}, set(KEYS))
                for group in groups:
                    for key in group['keys']:
                        with self.subTest(receiver=receiver, mode=mode, key=key):
                            self.assertEqual(observe(App, receiver, mode, key), group['effect'])


if __name__ == '__main__':
    unittest.main()
