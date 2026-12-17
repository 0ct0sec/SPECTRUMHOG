# SPDX-License-Identifier: GPL-3.0-or-later
"""Keyboard references are reproducible and never start a receiver or terminal."""
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from hog.__main__ import main
from hog.key_reference import markdown


class KeyReferenceTests(unittest.TestCase):
    def test_generated_readme_blocks_match_both_receivers(self):
        readme = (Path(__file__).resolve().parents[1] / 'README.md').read_text()
        for receiver in ('c5', 'aiov2'):
            start = '<!-- BEGIN GENERATED KEYS %s -->\n' % receiver
            end = '<!-- END GENERATED KEYS %s -->' % receiver
            self.assertEqual(readme.count(start), 1)
            self.assertEqual(readme.count(end), 1)
            block = readme.split(start, 1)[1].split(end, 1)[0]
            self.assertEqual(block, markdown(receiver))

    def test_cli_output_is_deterministic_and_skips_tty_and_workers(self):
        for receiver in ('c5', 'aiov2'):
            for _ in range(2):
                output = io.StringIO()
                with patch('sys.stdin.isatty', side_effect=AssertionError('TTY checked')), \
                        patch('sys.stdout.isatty', side_effect=AssertionError('TTY checked')), \
                        patch('threading.Thread.start', side_effect=AssertionError('worker started')), \
                        contextlib.redirect_stdout(output):
                    self.assertEqual(main(['--keys', receiver]), 0)
                self.assertEqual(output.getvalue(), markdown(receiver))

    def test_packaged_reference_can_be_regenerated_without_a_checkout(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--keys", "c5"], prog="spectrumhog"), 0)
        self.assertIn("`spectrumhog --keys c5`", output.getvalue())
        self.assertEqual(output.getvalue().replace("spectrumhog --keys", "python3 -m hog --keys"), markdown("c5"))

    def test_fresh_process_does_not_import_app_engine_or_receiver_driver(self):
        code = '''
import builtins
original = builtins.__import__
def guarded(name, globals=None, locals=None, fromlist=(), level=0):
    if name in ('hog.app', 'hog.engine', 'hog.aiov2') or (level and name in ('app', 'engine', 'aiov2')):
        raise AssertionError('operational import: ' + name)
    return original(name, globals, locals, fromlist, level)
builtins.__import__ = guarded
from hog.__main__ import main
raise SystemExit(main(['--keys', 'aiov2']))
'''
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, markdown('aiov2'))

    def test_every_explicit_launch_option_is_rejected_even_at_its_default(self):
        options = (('--radio', 'auto'), ('--port', '/tmp/unused'), ('--device', '0'), ('--serial', 'test'),
                   ('--list-devices',), ('--ppm', '0'), ('--frequency', '98'), ('--receiver-lat', '0'),
                   ('--receiver-lon', '0'), ('--gpsd', '127.0.0.1:2947'), ('--no-gps',), ('--demo',),
                   ('--frames', '1'), ('--dump', '/tmp/unused'), ('--size', '80x24'), ('--fps', '12'),
                   ('--mode', 'PANO'), ('--squelch', '8'), ('--airband', '121.5'),
                   ('--airband-channels', '/tmp/unused'), ('--aircraft-log', '/tmp/unused'),
                   ('--band', 'fm'), ('--survey',), ('--survey-band', 'all'), ('--survey-dwell', '120'),
                   ('--survey-channel', '0'), ('--fps=12',))
        for args in options:
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as raised:
                    main(['--keys', 'aiov2', *args])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn('--keys cannot be used with ' + args[0].split('=')[0], err.getvalue())

    def test_aliases_conditional_meanings_and_separate_replay_are_present(self):
        aio, c5 = markdown('aiov2'), markdown('c5')
        for text in ('`+` / `=`', '`h` / `?` / `F1`', '`F10` / `CTRL-C`', 'Frequency entry',
                     'airband', 'buffer', 'aircraft history', '10 kHz', '100 kHz', '6.25 kHz'):
            self.assertIn(text, aio)
        self.assertIn('`TAB`', c5)
        self.assertIn('BLE', c5)
        self.assertNotIn('| FM broadcast audio |', c5)
        self.assertIn('29.05', aio)

    def test_every_receiver_reference_advertises_global_redraw_and_quit(self):
        for receiver in ('c5', 'aiov2', 'aiov2-wifi', 'ac1200', 'mediatek'):
            with self.subTest(receiver=receiver):
                reference = markdown(receiver)
                self.assertIn('| All contexts | `CTRL-L` | Redraw screen |', reference)
                self.assertIn('| All contexts | `F10` / `CTRL-C` | Quit from any context |', reference)
                self.assertIn('| All contexts | `F9` | Next colour theme |', reference)


if __name__ == '__main__':
    unittest.main()
