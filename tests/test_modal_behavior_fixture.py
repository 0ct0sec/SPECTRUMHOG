# SPDX-License-Identifier: GPL-3.0-or-later
"""Modal command and navigation oracle recorded from audited revision 8dc8214.

Only fixed data and clocks are used. Contextual help keys and the changing help
page length are intentionally outside this historical behavior fixture. Menu
volume/zoom aliases are compared with the recorded primary shortcut.
"""
from contextlib import ExitStack
from copy import deepcopy
import json
from pathlib import Path
import string
import unittest
from unittest.mock import patch

from hog import aircraft, carriers, listen_channels, measure
from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE, C5_PROFILE

FIXTURE = Path(__file__).with_name('fixtures') / 'ui-baseline' / 'modal-actions.json'
KEYS = tuple(string.ascii_letters + string.digits + '[]{}\\/?.,-+=') + (
    'LEFT', 'RIGHT', 'UP', 'DOWN', 'HOME', 'END', 'PGUP', 'PGDN',
    'ENTER', 'ESC', 'TAB', 'SPACE', 'F1', 'F2', 'F10', 'CTRL-C', 'BACKSPACE')
FIELDS = ('quit', 'tune_entry', 'show_labels', 'spectrum_style', 'auto_range', 'lo_db', 'hi_db',
          '_reference_mhz', '_aircraft_map_mode', '_aircraft_altitude_colours', '_aircraft_coverage',
          '_aircraft_range', '_aircraft_sort', '_aircraft_filter', '_aircraft_selected',
          '_aircraft_detail', '_aircraft_replay_at', '_airband_help', '_airband_saved',
          '_airband_page', '_airband_recall')


def panel_keys(kind):
    return KEYS if kind == 'airband' else tuple(key for key in KEYS if key not in ('h', '?', 'F1'))


def scenarios():
    for receiver, mode, kinds in (
        ('c5', 'LIVE', ('help', 'log', 'survey', 'radio', 'aps', 'capture', 'signals', 'signal_info', 'channels', 'vtx')),
        ('aiov2', 'FM', ('help', 'log', 'radio', 'capture', 'rds', 'signals', 'signal_info')),
        ('aiov2', 'ADSB', ('help', 'radio', 'capture', 'aircraft', 'aircraft_stats', 'airband')),
    ):
        for kind in kinds:
            for width, height in ((40, 12), (80, 24)):
                yield dict(receiver=receiver, mode=mode, kind=kind, size=[width, height], variant='')
    for receiver, mode, groups in (
        ('c5', 'LIVE', ('Spectrum', 'Wi-Fi', 'Decoders', 'Receiver', 'Display', 'Session')),
        ('aiov2', 'FM', ('Spectrum', 'Audio', 'Aircraft', 'Receiver', 'Display', 'Session')),
        ('aiov2', 'ADSB', ('Aircraft',)),
    ):
        for group in groups:
            yield dict(receiver=receiver, mode=mode, kind='features', size=[40, 12], variant=group)
    for variant in ('saved', 'help', 'paused-muted'):
        yield dict(receiver='aiov2', mode='ADSB', kind='airband', size=[40, 12], variant=variant)


def observe(cls, scenario, key):
    with ExitStack() as stack:
        stack.enter_context(patch('time.monotonic', return_value=1000.0))
        stack.enter_context(patch('threading.Thread.start', side_effect=AssertionError('worker started')))
        listing = listen_channels.ChannelList('Fixture channels', tuple(
            listen_channels.Channel('Channel %d' % i, 121.5 + i * .025) for i in range(12)),
            Path('/synthetic/channels.json'))
        stack.enter_context(patch('hog.listen_channels.load_channels', return_value=listing))
        app = cls(lambda: (_ for _ in ()).throw(AssertionError('receiver opened')),
                  headless=True, size=scenario['size'])
        stack.callback(app.scr.out.close)
        profile = AIOV2_PROFILE if scenario['receiver'] == 'aiov2' else C5_PROFILE
        app.state.profile = profile
        configure_start(app.state, profile.default_band, scenario['mode'])
        app.state.connected = True
        app.state.log.extend('Receiver event %d: fixed explanatory text for scrolling.' % i for i in range(30))
        app.state.aps = [('00:11:22:33:44:%02x' % i, 2412 + 5 * i, -30 - i, 20, 'Network %d' % i)
                         for i in range(12)]
        signals = [measure.Peak((98 if profile.key == 'aiov2' else 2440) + i * .125,
                               -30 - i, .2, 20, -70,
                               hint=carriers.CarrierHint('Candidate?', 'A synthetic width candidate; no decoded identity.',
                                                        ('Measured width can fit more than one signal type.',)))
                   for i in range(12)]
        app.signals = signals
        app.channels = [measure.ChannelPower(i + 1, 2412 + i * 5, 20, -35 - i, -25 - i, -70)
                        for i in range(12)]
        app.state.aircraft_receiver = (50.0, 20.0)
        rows = tuple(dict(hex='%06X' % i, flight='FLIGHT%d' % i, seen=.5, seen_pos=.5,
                          lat=50.1 + i * .01, lon=20.2, alt_baro=10000 + i * 1000,
                          messages=100 + i, rssi=-25) for i in range(1, 5))
        for now in (940.0, 980.0, 1000.0):
            app._aircraft_history.observe(aircraft.Snapshot(rows, 400, now), now=now,
                                           receiver=(50.0, 20.0), receiver_label='Fixture')
        app.state.aircraft_snapshot = aircraft.Snapshot(rows, 400, 1000.0)
        app._aircraft_selected = '000002'
        app._aircraft_stats.observe(app._aircraft_rows(), now=1000.0, snapshot=app.state.aircraft_snapshot)
        app.listen_channels = listing
        app.state.aircraft_scan = True
        app.state.aircraft_scan_hits = tuple((121.5 + i * .025, 14.0 + i, 990.0 + i) for i in range(8))
        app.state.aircraft_listen = True
        app.state.aircraft_audio_at = 1000.0
        app.state.aircraft_buffer = True
        app.state.aircraft_buffer_seconds = 45.0
        kind, variant = scenario['kind'], scenario['variant']
        if kind == 'signal_info':
            app.open_overlay('signals')
            app.overlay.selected, app.overlay.scroll = 4, 2
            list_view = app.overlay
            app._open_signal_info(signals[3])
        else:
            list_view = None
            app.open_overlay(kind)
        if kind == 'features':
            group = next(i for i, (name, _) in enumerate(app.overlay.groups) if name == variant)
            app.overlay.change_group(group - app.overlay.group)
            app.overlay.selected = min(1, len(app.overlay.actions) - 1)
        elif kind == 'airband':
            if variant in ('saved', 'help'):
                app._airband_saved, app._airband_help = variant == 'saved', variant == 'help'
            elif variant == 'paused-muted':
                app.state.paused, app.state.fm_muted, app.state.audio_record = True, True, True
        elif app.overlay.selectable:
            app.overlay.selected, app.overlay.scroll = 4, 2
        app._refresh_overlay()
        app.overlay.draw(app.scr)
        opening = [[command, list(args)] for command, args in app.engine.cmds.queue]
        app.engine.cmds.queue.clear()
        before = {field: deepcopy(getattr(app, field)) for field in FIELDS}
        before_stats = app._aircraft_stats.aircraft
        app.handle_key(key)
        if app.overlay is not None:
            app.overlay.draw(app.scr)
        changed = {field: getattr(app, field) for field in FIELDS if getattr(app, field) != before[field]}
        panel = app.overlay_kind if app.overlay is not None else ''
        view = None
        if app.overlay is not None:
            view = dict(selected=app.overlay.selected,
                        # Generated help wraps differently; pinned list headings no
                        # longer count toward the scroll offset. Commands and selected
                        # identities still match, with visible-page coverage tested in
                        # test_panel_usability.py.
                        scroll=app.overlay.scroll if panel != 'help' and not app.overlay.pinned_rows else None,
                        user_scrolled=app.overlay.user_scrolled)
            if panel == 'features':
                view.update(group=app.overlay.group_name, key=app.overlay.action.key)
            if panel in ('help', 'log') and app.panel.input_owner == 'reader_search':
                view.update(search=app.panel.finder.text)
        return dict(opening=opening,
                    commands=[[command, list(args)] for command, args in app.engine.cmds.queue],
                    changed=changed, panel=panel, view=view,
                    restored=list_view is not None and app.overlay is list_view,
                    statistics_reset=app._aircraft_stats.aircraft < before_stats,
                    pending=app._mode_request[0] if app._mode_request else None)


class ModalBehaviorFixtureTests(unittest.TestCase):
    def test_modal_effects_match_audited_revision(self):
        for case in json.loads(FIXTURE.read_text()):
            scenario = case['scenario']
            self.assertEqual({key for group in case['groups'] for key in group['keys']},
                             set(panel_keys(scenario['kind'])))
            for group in case['groups']:
                for key in group['keys']:
                    with self.subTest(**scenario, key=key):
                        expected = deepcopy(group['effect'])
                        if scenario['kind'] in ('help', 'log') and key == '/':
                            # Search holds the visible page and takes keyboard
                            # input without changing the receiver or scrolling.
                            expected['view'].update(user_scrolled=True, search='')
                        if (scenario['kind'] == 'features' and scenario['variant'] == 'Aircraft'
                                and scenario['mode'] == 'ADSB' and key == 'u'):
                            expected.update(panel='aircraft_source',
                                            view=dict(selected=1, scroll=None, user_scrolled=False))
                        if scenario['kind'] == 'features' and key == '=':
                            # Menus now accept the same volume/zoom alias as the
                            # main view. Retain the historical '+' command oracle.
                            expected = deepcopy(next(item['effect'] for item in case['groups']
                                                     if '+' in item['keys']))
                        if scenario['kind'] == 'radio' and key == 'S':
                            # The diagnostics panel no longer opens the survey
                            # settings: S from the view is the one way in. The
                            # key is now unbound here, like 'z'.
                            expected = deepcopy(next(item['effect'] for item in case['groups']
                                                     if 'z' in item['keys']))
                        if expected['panel'] in ('signals', 'aps', 'channels') and expected['view']:
                            expected['view']['scroll'] = None
                        if scenario['kind'] == 'features' and key in ('DOWN', 'PGDN', 'END'):
                            # At 40x12 each workflow reserves its own description
                            # rows. Down fits on the first page. PgDn starts at
                            # index one, and End reaches the final action.
                            pages = {
                                'Spectrum': (4, 'o'), 'Wi-Fi': (4, 'o'), 'Decoders': (4, '6'),
                                'Audio': (3, '9'), 'Aircraft': (3, 's'), 'Receiver': (3, 'b'),
                                'Display': (3, 'd'), 'Session': (3, 'F5'),
                            }
                            rows, next_key = pages[scenario['variant']]
                            view = expected['view']
                            if (scenario['variant'] == 'Spectrum' and scenario['mode'] == 'LIVE'
                                    and key in ('END', 'PGDN')):
                                # The C5 LIVE menu now ends at the trigger.
                                view.update(selected=4, key='!')
                            elif key == 'PGDN':
                                last = next(item['effect']['view'] for item in case['groups'] if 'END' in item['keys'])
                                if scenario['variant'] == 'Session' or 1 + rows < last['selected']:
                                    view.update(selected=1 + rows, key=next_key)
                                else:
                                    view.update(last)
                            elif (key == 'END' and scenario['variant'] == 'Aircraft'
                                  and scenario['mode'] == 'ADSB'):
                                # Source selection and history search precede replay.
                                view.update(selected=17)
                            elif key == 'END' and scenario['variant'] == 'Session':
                                view.update(selected=9, key='q')
                            view['scroll'] = max(0, view['selected'] + 1 - rows)
                        self.assertEqual(observe(App, scenario, key), expected)


if __name__ == '__main__':
    unittest.main()
