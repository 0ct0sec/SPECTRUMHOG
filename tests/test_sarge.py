# SPDX-License-Identifier: GPL-3.0-or-later
"""Sarge lives in the terminal. Nothing here opens a receiver or a real care file."""
from dataclasses import asdict, replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from hog import aircraft, sarge_art, sarge_view, tetra, theme
from hog.app import App
from hog.engine import State
from hog.measure import Peak
from hog.power import BatteryStatus
from hog.radios import AC1200_PROFILE, AIOV2_PROFILE
from hog.sarge import ACCESSORIES, LOOKS, VISIT_SECONDS, Care, Sarge
from hog.sarge_dialogue import INTRODUCTIONS, LINES
from hog.sarge_lines import FOLLOW_UP, reaction


class CareTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        home = patch.dict("os.environ", XDG_CONFIG_HOME=self.temp.name)
        home.start()
        self.addCleanup(home.stop)
        self.path = Path(self.temp.name) / "spectrumhog/sarge.json"

    def test_original_cycle_no_penalty_between_visits_or_while_suspended(self):
        pet = Sarge()
        original = replace(pet.care)
        pet.open(10)
        pet.care.seconds = 479
        pet.tick(11)
        self.assertEqual(pet.care, replace(original, chow=1, seconds=480))
        pet.tick(999)
        pet.close(999)
        pet.open(2000)
        self.assertEqual(pet.care.seconds, 480)
        pet.care.advance(2400)
        self.assertEqual(pet.care, replace(original, chow=0, spirit=0, energy=1))

    def test_find_clue_free_practice_snack_and_exhaustion(self):
        pet = Sarge()
        original = replace(pet.care)
        pet.care.spirit = 1
        with patch("hog.sarge.random.randint", return_value=2):
            pet.press("p", 0)
            pet.press("1", 0)
            self.assertIn("right", pet.line)
            pet.press("3", 0)
            self.assertIn("left", pet.line)
            self.assertEqual(pet.care, replace(original, spirit=1))
            pet.press("2", 0)
            self.assertEqual(pet.care, replace(original, spirit=5, energy=3, tin=1, bond=1))
            pet.press("p", 0)
            pet.press("2", 0)
            self.assertIn("Practice", pet.line)
            pet.press("s", 0)
            self.assertEqual(pet.care, replace(original, chow=4, spirit=5, energy=4, bond=2))
            pet.care.energy = pet.care.spirit = 0
            pet.press("p", 0)
            self.assertIsNone(pet.hunt)
            pet.press("e", 0)
            self.assertEqual(pet.care.spirit, 3)
            pet.press("n", 0)
            self.assertEqual((pet.care.energy, pet.care.bond, pet.care.rank), (5, 3, "Mess Mate"))
            pet.press("t", 0)
            self.assertEqual(pet.routine, "Salute")

    def test_care_persists_privately_without_receiver_data(self):
        pet = Sarge()
        pet.start(0)
        self.assertFalse(self.path.exists())
        pet.open(1)
        name = pet.care.name
        self.assertIn(name, INTRODUCTIONS)
        self.assertEqual(json.loads(self.path.read_text())["name"], name)
        for key in "fflv":
            pet.press(key, 2)
        pet.close(3)
        fresh = Sarge()
        fresh.start(2000)
        self.assertEqual(fresh.care, Care(chow=5, bond=1, seconds=2, look=1, visits=False, name=name))
        self.assertEqual(json.loads(self.path.read_text()), asdict(fresh.care))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(fresh.visit(9000, True))

    def test_quiet_legacy_pig_gets_one_name_without_losing_care(self):
        old = Care(chow=1, spirit=2, energy=3, bond=25, tin=2, seconds=2879, look=4, visits=False)
        fields = asdict(old)
        del fields["name"]
        self.path.parent.mkdir()
        self.path.write_text(json.dumps(fields))
        pet = Sarge()
        pet.start(0)
        self.assertFalse(pet.visit(50, True))
        self.assertEqual(json.loads(self.path.read_text()), fields)
        pet.open(51)
        first = pet.care.name
        self.assertEqual(pet.punchline, INTRODUCTIONS[first])
        self.assertEqual(json.loads(self.path.read_text()), dict(fields, name=first))
        pet.close(51)
        fresh = Sarge()
        fresh.start(100)
        fresh.open(101)
        self.assertEqual(fresh.care, replace(old, name=first))
        self.assertFalse(fresh.punchline)
        fresh.press("N", 101)
        self.assertNotEqual(fresh.care.name, first)
        self.assertEqual(fresh.care, replace(old, name=fresh.care.name))
        self.assertEqual(json.loads(self.path.read_text()), asdict(fresh.care))

    def test_pokes_escalate_then_leave_him_in_peace(self):
        pet = Sarge()
        for i in range(4):
            pet.press("SPACE", i)
        self.assertEqual(pet.routine, "PokeAnnoyed")
        for i in range(4, 8):
            pet.press("SPACE", i)
        self.assertEqual(pet.routine, "Hide")
        pet.press("SPACE", 24)
        self.assertIn(pet.routine, ("PokeHappy", "PokeStartled"))
        self.assertEqual(pet.care, Care(seconds=7, name="Pink Noise"))

    def test_bad_record_survives_and_save_failures_leave_the_pet_usable(self):
        self.path.parent.mkdir()
        for data in ("{", "null", '{"look": 8}', '{"chow": true}', '{"visits": "yes"}',
                     '{"name": 1}', '{"name": "A|B"}', '{"name": "123456789012"}',
                     json.dumps({"name": "Hi\x1b[0m"}), json.dumps({"name": "🐷"})):
            self.path.write_text(data)
            pet = Sarge()
            pet.start(0)
            pet.open(0)
            pet.press("N", 0)
            pet.press("f", 0)
            self.assertIn("RAM", pet.warning)
            self.assertEqual(self.path.read_text(), data)
        self.path.unlink()
        pet = Sarge()
        pet.start(0)
        with patch("hog.user_config.write_json", side_effect=OSError):
            pet.press("v", 0)
        self.assertIn("RAM", pet.warning)
        self.assertFalse(pet.care.visits)

    def test_old_visits_cannot_undo_care_from_another_window(self):
        visiting, manual, waiting = Sarge(), Sarge(), Sarge()
        for pet in (visiting, manual, waiting):
            pet.start(0)
        self.assertTrue(visiting.visit(50, True))
        manual.open(51)
        self.assertEqual(manual.care.name, visiting.care.name)
        manual.press("v", 52)
        manual.press("N", 52)
        manual.press("f", 53)
        manual.close(53)
        visiting.close(54)
        self.assertFalse(waiting.visit(60, True))
        self.assertNotEqual(waiting.care.name, visiting.care.name)
        self.assertEqual(waiting.care, Care(chow=5, visits=False, bond=1, seconds=2, name=manual.care.name))
        # A stale timer must not strand this receiver on its private copy.
        self.assertFalse(visiting.warning)
        self.assertFalse(visiting.visit(visiting.next_visit, True))
        self.assertEqual(visiting.care, waiting.care)
        self.assertIsNone(visiting.arrived_at)

    def test_quiet_window_checks_for_visits_again_only_when_due(self):
        manual, quiet = Sarge(), Sarge()
        manual.start(0)
        manual.open(1)
        manual.press("v", 1)
        quiet.start(2)
        due = quiet.next_visit
        self.assertFalse(quiet.visit(due, True))
        self.assertGreater(quiet.next_visit, due)
        manual.press("N", due)
        manual.press("v", due)
        with patch("hog.sarge.read_care", side_effect=AssertionError("read between visits")):
            self.assertFalse(quiet.visit(due + 1, True))
            self.assertFalse(quiet.visit(quiet.next_visit, False))
        self.assertTrue(quiet.visit(quiet.next_visit, True))
        self.assertEqual(quiet.care, manual.care)

    def test_passive_timer_cannot_block_a_rename_or_double_charge_overlapping_time(self):
        visiting, manual = Sarge(), Sarge()
        self.path.parent.mkdir()
        original = Care(name="Pink Noise", seconds=2879)
        self.path.write_text(json.dumps(asdict(original)))
        for pet in visiting, manual:
            pet.start(0)
        self.assertTrue(visiting.visit(50, True))
        manual.open(51)
        visiting.close(54)
        manual.press("v", 54)
        manual.press("N", 54)
        self.assertFalse(manual.warning)
        self.assertNotEqual(manual.care.name, original.name)
        original.advance(4)
        expected = replace(original, name=manual.care.name, visits=False)
        self.assertEqual(manual.care, expected)
        self.assertEqual(json.loads(self.path.read_text()), asdict(expected))

    def open_pair(self, care):
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_text(json.dumps(asdict(care)))
        first, second = Sarge(), Sarge()
        for pet in first, second:
            pet.start(0)
            pet.open(1)
        return first, second

    def test_feed_and_nap_survive_both_windows_closing_and_a_restart(self):
        original = Care(name="Pink Noise", energy=1, seconds=2879)
        first, second = self.open_pair(original)
        first.press("f", 2)
        second.press("n", 2)
        second.close(3)
        first.close(3)
        fresh = Sarge()
        fresh.start(100)
        self.assertEqual(fresh.care, replace(original, seconds=1, chow=5, energy=5, spirit=2, bond=2))
        self.assertFalse(first.warning or second.warning or fresh.warning)

    def test_two_windows_check_the_shared_tin_before_answering(self):
        for tin, chow, energy, reply in ((1, 3, 2, "empty"), (2, 5, 3, "snack")):
            with self.subTest(tin=tin):
                original = Care(name="Pink Noise", tin=tin, chow=1, energy=1)
                first, second = self.open_pair(original)
                first.press("s", 1)
                second.press("s", 1)
                self.assertIn(second.line, LINES[reply])
                expected = replace(original, chow=chow, energy=energy, tin=0, bond=1)
                self.assertEqual(second.care, expected)
                self.assertEqual(json.loads(self.path.read_text()), asdict(expected))
                self.assertFalse(second.warning)

    def test_hunts_recheck_spirit_and_a_stale_empty_tin_can_serve_a_new_find(self):
        original = Care(name="Pink Noise", spirit=1)
        first, second = self.open_pair(original)
        for pet in first, second:
            pet.press("p", 1)
        first.press(str(first.hunt), 1)
        second.press(str(second.hunt), 1)
        self.assertIn(second.line, LINES["practice"])
        self.assertEqual(second.care, replace(original, spirit=5, energy=3, tin=1, bond=1))
        self.assertFalse(second.warning)

        first, second = self.open_pair(original)
        first.press("p", 1)
        first.press(str(first.hunt), 1)
        second.press("s", 1)
        self.assertIn(second.line, LINES["snack"])
        self.assertEqual(second.care, replace(original, chow=4, spirit=5, bond=2))

    def test_matching_choices_still_agree_if_the_key_triggers_a_minute_save(self):
        original = Care(name="Pink Noise", seconds=59)
        for key in "vl":
            with self.subTest(key=key):
                first, second = self.open_pair(original)
                first.press(key, 2)
                second.press(key, 2)
                self.assertEqual(second.care, first.care)
                self.assertEqual(json.loads(self.path.read_text()), asdict(first.care))

    def test_two_windows_cannot_toggle_visits_back_or_feed_twice(self):
        original = Care(name="Pink Noise")
        first, second = self.open_pair(original)
        for key in "vfl":
            first.press(key, 1)
            second.press(key, 1)
            if key == "f":
                self.assertIn(second.line, LINES["full"])
        first.press("N", 1)
        second.press("n", 1)
        expected = replace(original, visits=False, chow=5, bond=1, look=1, energy=5, name=first.care.name)
        self.assertEqual(second.care, expected)
        self.assertEqual(json.loads(self.path.read_text()), asdict(expected))
        self.assertFalse(first.warning or second.warning)

    def test_hunt_and_trick_see_energy_and_bond_earned_in_another_window(self):
        first, second = self.open_pair(Care(name="Pink Noise", energy=1, bond=1))
        first.press("n", 1)
        second.press("p", 1)
        self.assertIsNotNone(second.hunt)
        second.press("p", 1)
        first.press("f", 1)
        second.press("t", 1)
        self.assertEqual(second.routine, "Salute")
        self.assertEqual(second.care, first.care)

    def test_open_care_keeps_counting_after_another_window_feeds_him(self):
        first, second = self.open_pair(Care(name="Pink Noise"))
        first.press("f", 2)
        first.close(2)
        for now in range(2, 482):
            second.tick(now)
        self.assertEqual(second.care, Care(name="Pink Noise", chow=4, seconds=480, bond=1))
        self.assertEqual(json.loads(self.path.read_text()), asdict(second.care))

    def test_delayed_preferences_yield_to_newer_choices_but_retry_the_meal(self):
        original = Care(name="Pink Noise")
        first, second = self.open_pair(original)
        first.rng.seed(1)
        second.rng.seed(2)
        with patch("hog.user_config.write_json", side_effect=OSError):
            for key in "Nlf":
                first.press(key, 1)
        self.assertIn("RAM", first.warning)
        for key in "Nllv":
            second.press(key, 1)
        self.assertNotEqual(first.care.name, second.care.name)
        first.close(1)
        self.assertFalse(first.warning)
        self.assertEqual(first.care, replace(second.care, chow=5, bond=1))
        self.assertEqual(json.loads(self.path.read_text()), asdict(first.care))

    def test_retry_credits_a_meal_before_the_next_chow_loss(self):
        original = Care(name="Pink Noise", seconds=478, energy=2)
        first, second = self.open_pair(original)
        with patch("hog.user_config.write_json", side_effect=OSError):
            first.press("f", 1)
        second.press("n", 1)
        first.close(3)
        self.assertFalse(first.warning)
        self.assertEqual(first.care, replace(original, seconds=480, chow=4, energy=5, bond=2))
        self.assertEqual(json.loads(self.path.read_text()), asdict(first.care))

    def test_failed_write_keeps_the_latest_tin_and_retries_before_next_visit(self):
        original = Care(name="Pink Noise", tin=1, chow=1, energy=1)
        first, second = self.open_pair(original)
        first.press("s", 1)
        with patch("hog.user_config.write_json", side_effect=OSError):
            second.press("l", 1)
            second.close(1)
        self.assertIn("RAM", second.warning)
        self.assertEqual(second.care, replace(first.care, look=1))
        second.open(10)
        self.assertFalse(second.warning)
        self.assertEqual(json.loads(self.path.read_text()), asdict(second.care))

    def test_disappearing_record_does_not_replace_a_named_pig_with_default_care(self):
        original = Care(name="Pink Noise", bond=25, tin=3)
        first, _ = self.open_pair(original)
        self.path.unlink()
        first.press("f", 1)
        self.assertFalse(self.path.exists())
        self.assertIn("RAM", first.warning)
        self.assertEqual(first.care, replace(original, chow=5, bond=26))

    def test_busy_directory_defers_actions_then_rechecks_the_tin_on_close(self):
        original = Care(name="Pink Noise", tin=1, chow=1, energy=1)
        first, second = self.open_pair(original)
        with patch("hog.sarge.fcntl.flock", side_effect=BlockingIOError), patch("hog.sarge.time.sleep"):
            second.press("s", 1)
            second.press("l", 1)
        self.assertIn("RAM", second.warning)
        self.assertEqual(second.care.tin, 0)
        first.press("s", 1)
        second.close(1)
        self.assertFalse(second.warning)
        self.assertEqual(second.care, replace(original, tin=0, chow=3, energy=2, look=1, bond=1))
        self.assertEqual(json.loads(self.path.read_text()), asdict(second.care))

    def test_quiet_legacy_record_cannot_be_named_by_a_cancelled_visit(self):
        pet = Sarge()
        pet.start(0)
        self.path.parent.mkdir()
        self.path.write_text('{"visits": false}')
        self.assertFalse(pet.visit(50, True))
        self.assertEqual(self.path.read_text(), '{"visits": false}')
        self.assertIsNone(pet.last_tick)
        self.assertIsNone(pet.arrived_at)
        pet.open(51)
        self.assertEqual(pet.punchline, INTRODUCTIONS[pet.care.name])

    def test_two_windows_naming_the_same_pig_announce_the_first_saved_name(self):
        first, second = Sarge(), Sarge()
        for pet in (first, second):
            pet.start(0)
        # Both saw a missing file. The first window publishes during the retry.
        with patch("hog.sarge.fcntl.flock", side_effect=[BlockingIOError, None, None]), \
                patch("hog.sarge.time.sleep", side_effect=lambda _: first.open(1)):
            second.open(1)
        self.assertFalse(second.warning)
        self.assertEqual(second.care, first.care)
        self.assertEqual((second.line, second.punchline), (first.line, first.punchline))
        second.press("f", 2)
        self.assertEqual(json.loads(self.path.read_text()), asdict(second.care))

    def test_first_visit_respects_quiet_choice_made_during_naming(self):
        first, second = Sarge(), Sarge()
        for pet in first, second:
            pet.start(0)

        def meet_and_quiet(_):
            first.open(50)
            first.press("v", 50)

        with patch("hog.sarge.fcntl.flock", side_effect=[BlockingIOError, None, None, None]), \
                patch("hog.sarge.time.sleep", side_effect=meet_and_quiet):
            self.assertFalse(second.visit(50, True))
        self.assertEqual(second.care, first.care)
        self.assertIsNone(second.arrived_at)
        self.assertFalse(second.punchline)


class VisitTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        clock = patch("time.monotonic", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.app = App(lambda: None, size=(80, 24), headless=True)
        self.addCleanup(self.app.scr.out.close)
        self.app._battery.snapshot = BatteryStatus
        self.app.state.connected = True
        self.pet = self.app.sarge

    def test_automatic_visit_waits_expires_and_yields_the_first_radio_key(self):
        app = self.app
        app.draw()
        self.assertIsNone(self.pet.until)
        self.pet.next_visit = 99
        app.handle_key("f")
        self.now += 10
        app.draw()
        self.assertIsNone(self.pet.until)
        app.handle_key("ESC")
        app.draw()
        self.assertIsNone(self.pet.until)
        self.now += 7
        app.draw()
        self.assertIsNone(app.panel)
        self.assertIn(self.pet.care.name, app.scr.dump_text())
        self.now += 8
        app.draw()
        self.assertNotIn(self.pet.care.name, app.scr.dump_text())
        self.assertTrue(120 <= self.pet.next_visit - self.now <= 240)
        self.now = self.pet.next_visit
        app.draw()
        app.handle_key("SPACE")
        self.assertIsNone(self.pet.until)
        self.assertEqual(app.engine.cmds.get_nowait(), ("control", ("SPACE",)))
        self.assertEqual(self.pet.pokes, 0)

    def test_alerts_panels_and_capture_take_precedence(self):
        self.pet.next_visit = 99
        app = self.app
        app.handle_key("F7")
        self.now += 8
        app.draw()
        self.assertIsNone(self.pet.until)
        app.handle_key("ESC")
        self.now += 8
        app.state.audio_record = True
        app.draw()
        self.assertIsNone(self.pet.until)
        app.state.audio_record = False
        app.draw()
        self.assertIsNotNone(self.pet.until)
        app.say("WATCH ALERT", log=False)
        app.draw()
        self.assertIsNone(self.pet.until)
        self.assertIn("WATCH ALERT", app.scr.dump_text())

    def test_decoder_faults_dismiss_visits_but_allow_manual_care(self):
        app, pet = self.app, self.pet
        for mode, field in (("DATA", "data_error"), ("ADSB", "aircraft_error"),
                            ("TETRA", "tetra_error"), ("TETRA", "tetra_audio_error"),
                            ("BLE", "bt_status")):
            with self.subTest(field=field):
                app.state.profile = AC1200_PROFILE if mode == "BLE" else AIOV2_PROFILE
                app.state.band = app.state.profile.default_band
                app.state.mode = mode
                self.now += 10
                pet.next_visit = self.now
                app.draw()
                self.assertIsNotNone(pet.until)
                setattr(app.state, field, {"error": "failed"} if mode == "BLE" else "failed")
                app.draw()
                self.assertIsNone(pet.until)
                app.handle_key("O")
                app.draw()
                self.assertEqual(pet.topic, "ble_error" if mode == "BLE" else "error")
                app.handle_key("ESC")
                setattr(app.state, field, {} if mode == "BLE" else "")

    def test_visit_keeps_the_whole_name_and_both_clickable_keys(self):
        app, pet = self.app, self.pet
        pet.care.name = "Snoutington"
        for size in ((40, 12), (80, 24), (124, 27)):
            for cell in (None, (10, 22)):
                app.scr.resize(size)
                app.scr.sixel, app.scr.cell_px = bool(cell), cell
                self.now += 10
                pet.next_visit = self.now
                app.draw()
                self.now += 1.5
                app.draw()
                x, y, w, h = pet.bounds
                rows = app.scr.dump_text().splitlines()
                top, bottom = (rows[r][x:x + w] for r in (y, y + h - 1))
                self.assertRegex(top, r"^╔ O ═+ Esc ╗$")
                self.assertRegex(bottom, r"^╚[═ ]*Snoutington[═ ]*╝$")
                key = "O" if cell else "Esc"
                app._handle_mouse(0, x + top.index(key) + 1, y + 1, True)
                self.assertIsNone(pet.until)
                if cell:
                    self.assertEqual(app.overlay_kind, "sarge")
                    app.handle_key("ESC")
                self.assertIsNone(app.panel)
                self.assertTrue(app.engine.cmds.empty())

    def test_new_names_shuffle_with_matching_jokes_and_fit_one_visit(self):
        app, pet = self.app, self.pet
        app.handle_key("O")
        pet.rng.seed(97)
        seen = set()
        with patch.object(pet.rng, "uniform", side_effect=lambda a, b: b):
            for _ in INTRODUCTIONS:
                before = pet.care.name
                app.handle_key("N")
                name = pet.care.name
                self.assertNotEqual(name, before)
                self.assertTrue(name.isascii() and 1 <= len(name) <= 11)
                seen.add(name)
                self.assertEqual(pet.line, f"I'm {name}.")
                self.assertEqual(pet.punchline, INTRODUCTIONS[name])
                for beat in (pet.line, pet.punchline):
                    self.assertLessEqual(len(sarge_view._speech(beat, 17)), 4, beat)
                    self.assertLessEqual(len(sarge_view._speech(beat, 32)), 3, beat)
                pet.comment(app, pet.next_line)
                self.assertEqual(pet.line, INTRODUCTIONS[name])
                self.assertLess(pet.quiet_at + sarge_view.REVEAL, self.now + VISIT_SECONDS)
        self.assertEqual(seen, set(INTRODUCTIONS))
        app.handle_key("N")
        self.assertNotEqual(pet.care.name, name)

    def test_name_click_is_distinct_from_nap_and_never_renames_during_a_hunt(self):
        app, pet = self.app, self.pet
        app.scr.resize((40, 12))
        app.handle_key("O")
        app.draw()
        self.assertIn("n Nap N Name", app.scr.dump_text())
        self.assertEqual(set(pet.targets.values()), {"f", "p", "n", "N", "?", "ESC"})
        before = pet.care.name
        col, row = next(point for point, key in pet.targets.items() if key == "N")
        app._handle_mouse(0, col + 1, row + 1, True)
        name = pet.care.name
        self.assertNotEqual(name, before)
        col, row = next(point for point, key in pet.targets.items() if key == "n")
        app._handle_mouse(0, col + 1, row + 1, True)
        self.assertEqual(pet.routine, "FieldNap")
        self.assertFalse(pet.punchline)
        app.handle_key("p")
        app.handle_key("N")
        self.assertIsNotNone(pet.hunt)
        self.assertEqual(pet.care.name, name)
        self.assertTrue(app.engine.cmds.empty())

    def test_opening_help_picks_up_care_from_another_window(self):
        with tempfile.TemporaryDirectory() as home, patch.dict("os.environ", XDG_CONFIG_HOME=home):
            app, other = self.app, Sarge()
            self.pet.start(self.now)
            app.handle_key("O")
            app.handle_key("f")
            other.start(self.now)
            other.open(self.now)
            other.press("n", self.now)
            app.handle_key("?")
            app.handle_key("SHIFT-TAB")
            app.draw()
            for text in ("Chow 5/5", "Energy 5/5", "Bond 1"):
                self.assertIn(text, app.scr.dump_text())
            self.assertEqual(self.pet.care, other.care)

    def test_shift_tab_in_help_shows_the_current_record_on_one_page(self):
        app, pet = self.app, self.pet
        pet.care = Care(name="Snoutington", energy=1, bond=65535, tin=3, visits=False)
        app.handle_key("O")
        for size in ((40, 12), (80, 24), (124, 27), (177, 12)):
            app.scr.resize(size)
            app.handle_key("?")
            app.draw()
            self.assertIn("Shift-Tab care", app.scr.dump_text())
            app.handle_key("SHIFT-TAB")
            app.draw()
            for text in ("Snoutington · Old Guard", "Chow 2/5", "Spirit 3/5",
                         "Energy 1/5", "Truffles 3/3", "Bond 65535", "Visits off"):
                self.assertIn(text, app.scr.dump_text())
            app.handle_key("ESC")
        app.handle_key("s")
        app.handle_key("?")
        app.handle_key("SHIFT-TAB")
        app.draw()
        self.assertIn("Truffles 2/3", app.scr.dump_text())
        self.assertIn("Energy 2/5", app.scr.dump_text())
        self.assertTrue(app.engine.cmds.empty())

    def test_initial_pause_allows_an_introduction_but_a_new_alert_interrupts(self):
        app, pet = self.app, self.pet
        pet.care.name = ""
        app.state.paused = True
        app.handle_key("O")
        app.draw()
        self.now += 1.4
        app.draw()
        self.assertEqual(pet.visible_text(self.now), f"I'm {pet.care.name}.")
        app.state.connected = False
        self.now += .5
        app.draw()
        self.assertEqual(pet.topic, "offline")
        self.assertFalse(pet.punchline)

    def test_buffered_rename_on_a_paused_receiver_finishes_the_introduction(self):
        app, pet = self.app, self.pet
        app.state.paused = True
        app.handle_key("O")
        app.handle_key("N")
        app.draw()
        self.now += 1
        app.draw()
        self.assertEqual(pet.visible_text(self.now), f"I'm {pet.care.name}.")
        self.now = pet.next_line + 1.5
        app.draw()
        self.assertEqual(pet.visible_text(self.now), INTRODUCTIONS[pet.care.name])

    def test_help_and_size_warning_hold_the_same_letter_and_punchline(self):
        app, pet = self.app, self.pet
        app.handle_key("O")
        app.handle_key("N")
        self.now += .1
        app.draw()
        start = pet.visible_text(self.now)
        name = pet.care.name
        self.assertTrue(start and start != pet.line)
        app.handle_key("?")
        self.now += 45
        app.draw()
        app.handle_key("ESC")
        self.assertFalse(pet.targets)
        app.draw()
        self.assertEqual(pet.visible_text(self.now), start)
        self.now = pet.quiet_at + .1
        app.draw()
        self.assertIsNone(pet.bubble)
        app.scr.resize((39, 12))
        app.draw()
        self.now += 45
        app.scr.resize((40, 12))
        app.draw()
        self.assertIsNone(pet.bubble)
        self.assertEqual(pet.punchline, INTRODUCTIONS[name])
        self.assertLess(pet.care.seconds, 3)
        self.now += 2
        app.draw()
        self.assertEqual(pet.visible_text(self.now), INTRODUCTIONS[name])

    def test_visit_click_never_tunes_and_help_resumes_the_hunt(self):
        app = self.app
        self.pet.next_visit = 99
        app.draw()
        x, y, w, h = self.pet.bounds
        app._handle_mouse(0, x + w // 2, y + h // 2, True)
        self.assertEqual(app.overlay_kind, "sarge")
        app.draw()
        col, row = next(pt for pt, key in self.pet.targets.items() if key == "p")
        app._handle_mouse(0, col + 1, row + 1, True)
        patch_number = self.pet.hunt
        self.assertIn(patch_number, (1, 2, 3))
        app.draw()
        self.assertEqual(set(self.pet.targets.values()), {"1", "2", "3", "p", "?", "ESC"})
        app.handle_key("?")
        self.now += 3
        app.draw()
        self.assertIn("SARGE HELP", app.scr.dump_text())
        app.handle_key("ESC")
        app.handle_key(str(patch_number))
        self.assertEqual(self.pet.care.seconds, 0)
        self.assertEqual(self.pet.care.tin, 1)
        app.handle_key("ESC")
        self.assertIsNone(app.panel)
        self.assertTrue(app.engine.cmds.empty())

    def test_low_need_visits_leave_room_for_new_receiver_readings(self):
        self.pet.care.chow = 1
        self.pet.next_visit = 99
        self.app.draw()
        self.assertEqual(self.pet.caption, "Low chow")
        self.assertEqual(self.pet.visible_text(self.now), "")
        self.now += 1
        self.app.draw()
        self.assertTrue(0 < len(self.pet.visible_text(self.now)) < len(self.pet.line))
        self.pet.close(self.now)
        self.now = self.pet.next_visit
        self.app.draw()
        self.assertNotEqual(self.pet.caption, "Low chow")
        self.app.handle_key("O")
        self.app.state.paused = True
        self.now += 1
        self.app.draw()
        self.assertIn("paused", self.pet.caption)

    def test_search_and_resize_text_pixels_and_clean_close(self):
        app = self.app
        for key in ("F7", *"sarge", "ENTER"):
            app.handle_key(key)
        for size, cell in (((40, 12), None), ((80, 24), (10, 22)), ((124, 27), (10, 24))):
            app.scr.resize(size)
            app.scr.sixel = bool(cell)
            app.scr.cell_px = cell
            app.draw()
            self.assertIn(self.pet.care.name, app.scr.dump_text())
            x, y, w, h = self.pet.bounds
            self.assertGreaterEqual(y, 1)
            self.assertLess(y + h, size[1])
            if cell:
                self.assertLessEqual(abs(w * cell[0] - h * cell[1]), cell[0] // 2)
                self.assertTrue(any(img[:4] == self.pet.picture for img in app.scr._shown))
            for key in ("f", "n", "s", "e", "t", "l", "v", "SPACE"):
                app.handle_key(key)
                app.draw()
                for side in (x, x + w - 1):
                    edge = [row[side][0] for row in app.scr.cells[y + 1:y + h - 1]]
                    self.assertEqual(set(edge), {"║"})
        stage = self.pet.picture
        app.handle_key("ESC")
        app.draw()
        self.assertNotIn(self.pet.care.name, app.scr.dump_text())
        self.assertFalse(any(img[:4] == stage for img in app.scr._shown))
        self.assertTrue(app.engine.cmds.empty())

    def test_reacts_to_current_conditions_without_reading_identifiers(self):
        state = State(connected=True, mode="LIVE")
        signals = [Peak(2412, -40, 1, 20, -60), Peak(2462, -28, 1, 32, -60)]
        def caption(replay=False):
            return reaction(state, 100, signals, replay, BatteryStatus())[0]

        self.assertEqual(caption(), "2462.000 MHz")
        state.trigger_db = -25
        self.assertIn("Armed", caption())
        state.paused = True
        self.assertIn("Latched", caption())
        state.connected = False
        self.assertEqual(caption(), "OFFLINE")
        state = State(connected=True, mode="ADSB")
        state.aircraft_snapshot = aircraft.Snapshot(({"seen": 1},), 1, 100, 100, 100)
        self.assertEqual(caption(), "Contacts 1")
        self.assertIn("replay", caption(True))
        state = State(connected=True, mode="DATA", centre_mhz=162., data_count=5)
        self.assertEqual(caption(), "AIS x5")
        state = State(connected=True, mode="TETRA")
        state.tetra_snapshot = tetra.Snapshot(sync=True, received_at=100, slot_encryption=(True,))
        self.assertIn("Encrypted", caption())
        self.assertNotIn("Encrypted", reaction(state, 500, (), False, BatteryStatus())[0])

    def test_arrival_resolves_once_in_pixels_and_text(self):
        for pixels in (True, False):
            with self.subTest(pixels=pixels):
                app, pet = self.app, self.pet
                app.scr.sixel = pixels
                app.scr.cell_px = (10, 22) if pixels else None
                app.handle_key("O")
                frames = []
                for t in (0, .25, .48, .7):
                    self.now = pet.arrived_at + t
                    app.draw()
                    x, y, w, h = pet.bounds
                    if pixels:
                        frames.append(next(img[4] for img in app.scr._shown if img[:4] == pet.picture))
                    else:
                        frames.append(app.scr.dump_text())
                    self.assertEqual(pet.bubble is None, t < sarge_view.REVEAL)
                self.assertEqual(len(set(frames)), 4)
                self.now = pet.quiet_at + .1
                app.draw()
                self.assertIsNone(pet.bubble)
                self.assertIsNotNone(pet.picture)
                app.handle_key("ESC")
                app.draw()
                self.assertIsNone(pet.bubble)
                self.assertIsNone(pet.layout)

    def test_half_size_square_keeps_full_size_speech_in_both_modes(self):
        app, pet = self.app, self.pet
        app.scr.resize((124, 27))
        app.scr.sixel, app.scr.cell_px = True, (10, 22)
        # Compare with the original LCD silhouette for this same two-line reply.
        for visiting, size, original in ((True, (15, 7), (145, 93)), (False, (20, 9), (216, 137))):
            pet.open(self.now)
            pet.arrived_at = None
            pet.until = self.now + 8 if visiting else None
            pet.say(self.now, "Content", "Content", "peak", "2445.320 MHz")
            pet.line = "Tea at 2445.320 MHz? I'll bring the biscuits."
            app.scr.clear()
            with patch("hog.sarge_view.sixel.encode", side_effect=lambda image, palette: image):
                sarge_view.draw(app, self.now)
            yy, xx = np.nonzero(app.scr.images[0][4] == 8)
            self.assertAlmostEqual(np.ptp(xx) + 1, original[0] / 2, delta=1)
            self.assertAlmostEqual(np.ptp(yy) + 1, original[1] / 2, delta=1)
            x, y, w, h = pet.bounds
            self.assertEqual((w, h), size)
            self.assertEqual(pet.picture, (x + 1, y + 1, w - 2, h - 2))
            self.assertEqual(pet.bubble[2:], (28, 4))
            self.assertEqual(pet.layout[2][3], ["Tea at 2445.320 MHz?", "I'll bring the biscuits."])
            if visiting:
                self.assertEqual(set(pet.targets.values()), {"O", "ESC"})
                self.assertTrue(all(pet.contains(*pt) for pt in pet.targets))

    def test_speech_clears_the_picture_and_status_bars_at_all_sizes(self):
        app, pet = self.app, self.pet
        app.handle_key("O")
        self.now += 1
        for size, square in (((40, 12), (13, 6)), ((60, 16), (13, 6)), ((40, 17), (13, 6)),
                             ((40, 24), (16, 8)), ((80, 24), (16, 8)), ((124, 27), (18, 9))):
            app.scr.resize(size)
            app.draw()
            portrait = pet.bounds
            self.assertEqual(portrait[2:], square)
            for key in ("e", "p", "p", "n", "l"):
                app.handle_key(key)
                app.draw()
                self.assertEqual(pet.bounds, portrait)
                x, y, w, h = portrait
                bx, by, bw, bh = pet.bubble
                if size[1] < 17:
                    self.assertEqual(bx, x + w)
                else:
                    self.assertEqual(by + bh, y)
                px, py, pw, ph = pet.picture
                self.assertEqual(pet.picture, (x + 1, y + 1, w - 2, h - 2))
                for left, top, width, height in (portrait, pet.bubble):
                    self.assertGreaterEqual(left, 1)
                    self.assertGreaterEqual(top, 3)
                    self.assertLess(left + width, size[0])
                    self.assertLessEqual(top + height, size[1] - 3)
                # Dialogue can mention the tin or suggest a nap. Keep
                # labels and meters out of the picture itself.
                for row in app.scr.cells[py:py+ph]:
                    window = "".join(cell[0] for cell in row[px:px+pw])
                    self.assertNotRegex(window, r"Bond|Chow|Joy|Rest|Tin|Feed|Nap|F\d J\d|▰|▱")
                for words in pet.layout[2][3]:
                    self.assertIn(words, app.scr.dump_text())
                self.assertEqual({row for col, row in pet.targets}, {size[1] - 1})
                if pet.hunt:
                    self.assertTrue({"1", "2", "3", "p"} <= set(pet.targets.values()))
        app.say("WATCH ALERT", log=False)
        app.draw()
        self.assertIn("WATCH ALERT", app.scr.dump_text())
        self.assertFalse(pet.targets)

    def test_bubble_click_promotes_visit_and_cannot_reach_the_plot(self):
        app, pet = self.app, self.pet
        pet.next_visit = 99
        app.draw()
        self.now += 1
        app.draw()
        x, y, w, h = pet.bubble
        arrival, line = pet.arrived_at, pet.line
        app._plot = (0, 0, 80, 24, 2400., 2500.)
        app._handle_mouse(0, x + w // 2 + 1, y + h // 2 + 1, True)
        app.draw()
        self.assertEqual(app.overlay_kind, "sarge")
        self.assertEqual((pet.arrived_at, pet.line), (arrival, line))
        self.assertIsNotNone(pet.bubble)
        self.assertTrue(app.engine.cmds.empty())

    def test_second_click_cannot_tune_through_a_dismissed_visit_before_redraw(self):
        app, pet = self.app, self.pet
        pet.next_visit = self.now
        app.draw()
        self.now += 1
        app.draw()
        app._plot = (0, 0, 80, 24, 2400., 2500.)
        col, row = next(point for point, key in pet.targets.items() if key == "ESC")
        bx, by, _, _ = pet.bubble
        for x, y in ((col, row), (col, row), (bx, by)):
            app._handle_mouse(0, x + 1, y + 1, True)
            app._handle_mouse(0, x + 1, y + 1, False)
            self.assertIsNone(pet.until)
            self.assertIsNone(app._pointer_mhz)
        app.draw()
        app._plot = (0, 0, 80, 24, 2400., 2500.)
        app._handle_mouse(0, col + 1, row + 1, True)
        self.assertIsNotNone(app._pointer_mhz)

    def test_balloon_prefers_free_space_and_stays_put_between_lines(self):
        app, pet = self.app, self.pet
        app.scr.resize((124, 27))
        pet.line = "Can I sit here?"
        app._plot = (0, 3, 124, 21, 2400., 2523.)
        app.state.centre_mhz = 2462.
        app.signals = [Peak(2472, -20, 1, 40, -60)]
        pet.bounds, first, side, _ = sarge_view._layout(app, False)
        for x, y, w, h in (pet.bounds, first):
            self.assertFalse(x <= 62 < x + w or x <= 72 < x + w)
        app.scr.fill(*first, bg=theme.SELECT_BG)
        self.assertEqual(sarge_view._layout(app, False)[1], first)
        pet.line = "How about here?"
        portrait, second, _, _ = sarge_view._layout(app, False)
        self.assertEqual(portrait, pet.bounds)
        x, y, w, h = first
        bx, by, bw, bh = second
        # A new sentence can grow around its centre without jumping sides.
        self.assertEqual(y, by)
        self.assertLessEqual(abs(2 * x + w - 2 * bx - bw), 1)

    def test_follow_up_uses_recent_observations_and_holds_a_readable_line(self):
        pet, app = self.pet, self.app
        app.state.mode = "LIVE"
        app.state.trigger_db = -25
        pet.open(100)
        pet.comment(app, 100)
        app.state.paused = True
        pet.comment(app, 101)
        self.assertIn(pet.line, LINES["caught"])
        app.state = State(connected=True, mode="DATA", centre_mhz=162.)
        pet.comment(app, 102)
        self.assertIn(pet.line, LINES["caught"])
        pet.comment(app, pet.quiet_at + .6)
        app.state.data_count = 1
        app.state.data_reports = (("12:31", "PRIVATE"),)
        pet.comment(app, max(pet.quiet_at + .6, pet.since + 3))
        self.assertIn(pet.line, [line.format(caption="AIS x1") for line in LINES["first_report"]])
        previous = pet.line
        app.state.data_count = 20
        pet.comment(app, pet.since + 4)
        self.assertEqual(pet.line, previous)
        pet.comment(app, pet.next_line)
        self.assertIn(pet.line, [line.format(before="AIS x1", caption="AIS x20") for line in LINES["more"]])
        self.assertNotIn("PRIVATE", repr(pet.observed))
        pet.close(pet.since + 1)
        pet.open(600)
        app.state.data_count = 21
        pet.comment(app, 600)
        self.assertIn(pet.line, [line.format(caption="AIS x21") for line in LINES["AIS"]])

    def test_idle_jokes_and_readings_share_a_steady_view_and_a_busy_counter(self):
        for counting in (False, True):
            pet = Sarge()
            pet.rng.seed(45)
            self.app.state = State(connected=True, mode="BLE", ble_packets=1)
            pet.open(100)
            pet.comment(self.app, 100)
            self.assertEqual(pet.topic, "ble")
            if counting:
                self.app.state.ble_packets += 1
                pet.comment(self.app, pet.next_line)
                self.assertIn(pet.line, [s.format(caption="BLE x2", before="BLE x1") for s in LINES["more"]])
            pools, gaps = [], set()
            for i in range(12):
                if counting:
                    self.app.state.ble_packets += 1
                pet.comment(self.app, pet.next_line)
                if pet.punchline:
                    pools.append("joke")
                    self.assertIn(pet.line + "|" + pet.punchline, LINES["joke"])
                    pet.comment(self.app, pet.next_line)
                elif pet.line in LINES["idle"]:
                    pools.append("idle")
                else:
                    pools.append("reading")
                    topic = "more" if counting else "ble"
                    choices = [s.format(caption=pet.caption, before=f"BLE x{i+2}") for s in LINES[topic]]
                    self.assertIn(pet.line, choices)
                gap = pet.next_line - pet.quiet_at
                self.assertTrue(3 <= gap <= 9)
                gaps.add(round(gap, 2))
            self.assertGreater(len(gaps), 1)
            self.assertIn(pools[0], ("idle", "joke"))
            self.assertTrue(all(a != b for a, b in zip(pools, pools[1:])))
            for i in range(0, len(pools), 3):
                self.assertEqual(set(pools[i:i+3]), {"idle", "reading", "joke"})

    def test_even_the_slowest_joke_fits_in_one_visit(self):
        pet, app = self.pet, self.app
        pet.rng.seed(2)
        pet.open(self.now)
        pet.comment(app, self.now)
        pet.close(self.now)
        pet.next_visit = self.now + 180
        pet.decks["chatter"] = ["joke"] * len(LINES["joke"])
        seen = set()
        with patch.object(pet.rng, "uniform", side_effect=lambda a, b: b):
            for _ in LINES["joke"]:
                self.now = pet.next_visit
                self.assertTrue(pet.visit(self.now, True))
                pet.comment(app, self.now)
                setup, punchline = pet.line, pet.punchline
                seen.add(setup + "|" + punchline)
                self.assertEqual(pet.visible_text(pet.quiet_at - .1), setup)
                self.assertEqual(pet.visible_text(pet.quiet_at + .1), "")
                pet.comment(app, pet.next_line)
                self.assertEqual(pet.visible_text(pet.quiet_at - .1), punchline)
                self.assertLess(pet.quiet_at, self.now + VISIT_SECONDS)
                self.assertFalse(pet.visit(self.now + VISIT_SECONDS, True))
        self.assertEqual(seen, set(LINES["joke"]))

    def test_speech_pauses_at_a_question_without_stumbling_over_decimals(self):
        app, pet = self.app, self.pet
        app.handle_key("O")
        pet.decks["peak"] = ["Tea at {caption}? I'll bring the biscuits."]
        pet.say(self.now, "Look", "Content", "peak", "2445.320 MHz", spontaneous=True)
        decimal = pet.letters[pet.line.index(".")]
        self.assertIn("2445.3", pet.visible_text(decimal + .04))
        self.now = pet.letters[pet.line.index("?")] + .15
        state = pet.rng.getstate()
        for size in ((80, 24), (40, 12), (124, 27)):
            app.scr.resize(size)
            app.draw()
            self.assertEqual(pet.visible_text(self.now), "Tea at 2445.320 MHz?")
            self.assertEqual(pet.rng.getstate(), state)
        self.now += .2
        app.draw()
        self.assertIn("I'll", pet.visible_text(self.now))

    def test_joke_breath_leaves_only_the_portrait_and_no_stale_click_target(self):
        app, pet = self.app, self.pet
        for pixels in (True, False):
            app.scr.sixel = pixels
            app.scr.cell_px = (10, 22) if pixels else None
            app.scr.resize((40, 12))
            app.handle_key("O")
            pet.decks["joke"] = [LINES["joke"][0]]
            pet.say(self.now, "Look", "Content", "joke", spontaneous=True)
            self.now = pet.quiet_at - .1
            app.draw()
            square, bubble, punch = pet.bounds, pet.bubble, pet.punchline
            self.assertTrue(pet.contains(*bubble[:2]))
            self.assertNotIn("OTHER END", app.scr.dump_text())
            self.now = (pet.quiet_at + pet.next_line) / 2
            app.draw()
            self.assertEqual(pet.bounds, square)
            self.assertIsNone(pet.bubble)
            self.assertFalse(pet.contains(*bubble[:2]))
            self.assertFalse(any(image[:4] == bubble for image in app.scr._shown))
            self.assertIn(pet.care.name, app.scr.dump_text())
            self.now = pet.next_line + .1
            app.draw()
            self.assertEqual(pet.line, punch)
            self.assertTrue(0 < len(pet.visible_text(self.now)) < len(punch))
            self.now += 1
            app.draw()
            self.assertEqual(pet.bounds, square)
            self.assertIn("OTHER END", app.scr.dump_text())
            app.handle_key("ESC")

    def test_care_and_urgent_changes_cancel_a_pending_punchline(self):
        pet, app = self.pet, self.app
        app.handle_key("O")
        for action in ("e", "p", "pause", "close"):
            pet.say(self.now, "Look", "Content", "joke", spontaneous=True)
            self.now = pet.quiet_at + .1
            app.draw()
            self.assertIsNone(pet.bubble)
            if action == "pause":
                app.state.paused = True
                self.now += .5
                app.draw()
                self.assertEqual(pet.topic, "paused")
                app.state.paused = False
            elif action == "close":
                app.handle_key("ESC")
            else:
                app.handle_key(action)
                self.assertEqual(pet.visible_text(self.now), pet.line)
                if action == "p":
                    app.handle_key(str(1 if pet.hunt != 1 else 2))
                    self.now += 30
                    app.draw()
                    self.assertIn("right" if pet.hunt != 1 else "left", pet.visible_text(self.now))
                    app.handle_key("p")
            self.assertFalse(pet.punchline)

    def test_speech_points_into_the_square_and_tracks_the_head(self):
        app, pet = self.app, self.pet
        app.scr.resize((124, 31))
        app.scr.cell_px = (10, 22)
        app.scr.sixel = True
        app.handle_key("O")
        pet.press("e", self.now)
        with patch("hog.sarge_view._pixel_balloon", wraps=sarge_view._pixel_balloon) as paint:
            app.draw()
            _, box, side, tip, colour, _, asleep = paint.call_args.args
            x, y, w, h = pet.bounds
            self.assertEqual(side, "above")
            self.assertEqual(box[1] + box[3], y)
            self.assertEqual(pet.picture[1], y + 1)
            self.assertTrue(x + 1 <= tip[0] < x + w - 1 and y + 1 <= tip[1] < y + h - 1)
            self.assertEqual(colour, sarge_view.ink(pet.care.look, 0))
            self.assertFalse(asleep)
            self.assertTrue(any(img[:4] == pet.picture for img in app.scr._shown))
            pet.press("n", self.now)
            app.draw()
            self.assertTrue(paint.call_args.args[-1])
        frame = sarge_view.clip("Content")[0]
        scene = sarge_art.raster(frame, 0)
        pose = frame["pose"].copy()
        stage = x + 1, y + 1, w - 2, h - 2
        right = sarge_view._head(pose, scene, stage, "above", app.scr.cell_px)
        pose[6] = 0
        left = sarge_view._head(pose, scene, stage, "above", app.scr.cell_px)
        self.assertLess(left[0], x + w / 2)
        self.assertGreater(right[0], x + w / 2)
        hop = sarge_view.clip("Hop")[0]
        high = sarge_view._head(hop["pose"], sarge_art.raster(hop, 0),
                                stage, "above", app.scr.cell_px)
        self.assertLess(high[1], right[1])

    def test_only_a_close_up_lifts_the_bubble_then_settles_without_a_jump(self):
        for pixels in (True, False):
            app, pet = self.app, self.pet
            app.scr.resize((80, 24))
            app.scr.cell_px = (10, 22) if pixels else None
            app.scr.sixel = pixels
            app.handle_key("O")
            pet.care.look = 0
            app.handle_key("l")
            start = self.now
            heights, widths, boxes = [], set(), set()
            for tick in range(35):
                self.now = start + tick / 10 + .001
                app.draw()
                x, y, w, h = pet.bounds
                bx, by, bw, bh = pet.bubble
                boxes.add(pet.bounds)
                heights.append(by)
                widths.add((bx, bw, bh))
                self.assertGreaterEqual(by, 3)
                self.assertIn(by + bh, (y, y - 1))
                self.assertEqual(pet.picture, (x + 1, y + 1, w - 2, h - 2))
                if pixels:
                    self.assertTrue(any(image[:4] == pet.picture for image in app.scr._shown))
            self.assertEqual(len(boxes), 1)
            self.assertEqual(len(widths), 1)
            self.assertEqual(heights[0] + bh, y)
            self.assertEqual(heights[6] + bh, y - 1)
            self.assertEqual(heights[-1], heights[0])
            self.assertEqual(heights[:7], heights[32:25:-1])
            self.assertLessEqual(max(abs(np.diff(heights))), 1)
            for routine in ("Far", "Hop", "Enter", "Stroll", "FieldNap", "Look"):
                pet.say(self.now, routine, "Happy", "ear")
                app.draw()
                self.assertEqual(pet.bubble[1] + pet.bubble[3], y)
            app.handle_key("ESC")

    def test_short_reply_travels_with_the_pig_without_losing_the_picture(self):
        app, pet = self.app, self.pet
        app.scr.resize((124, 27))
        for cell in (None, (10, 22)):
            app.scr.sixel, app.scr.cell_px = bool(cell), cell
            app.handle_key("O")
            pet.arrived_at = None
            pet.say(self.now, "Wrap", "Content", "poke")
            pet.line = "Honk."
            start = self.now
            positions = []
            for tick in range(50):
                self.now = start + tick / 10 + .001
                app.draw()
                bx, by, bw, bh = pet.bubble
                x, y, w, h = pet.bounds
                self.assertTrue(1 <= bx and bx + bw < app.scr.w)
                self.assertEqual(by + bh, y)
                self.assertIn("Honk.", app.scr.dump_text())
                if tick == 30:
                    self.assertIsNone(pet.pointer)
                elif tick in (21, 42):
                    self.assertIsNotNone(pet.pointer)
                positions.append((bx, by))
                if cell:
                    self.assertTrue(any(img[:4] == pet.picture for img in app.scr._shown))
                else:
                    bottom = app.scr.cells[by + bh - 1]
                    self.assertEqual((bottom[bx][0], bottom[bx + bw - 1][0]), ("╰", "╯"))
            # Exit right, disappear, re-enter left. Avoid snapping back to
            # the top middle when the last visible pixel walks off screen.
            self.assertGreater(positions[21][0] + bw // 2, x + w // 2)
            self.assertLess(positions[42][0] + bw // 2, x + w // 2)
            steps = np.abs(np.diff(positions, axis=0))
            self.assertLessEqual(steps[:, 0].max(), 2)
            self.assertLessEqual(steps[:, 1].max(), 1)
            app.handle_key("ESC")

    def test_point_stays_short_and_leans_toward_the_speaker(self):
        box = (20, 6, 9, 4)
        for cell in ((10, 22), (8, 24), (12, 16)):
            for side, head in (("above", (4, 18)), ("above", (44, 18)),
                               ("right", (4, 4)), ("right", (4, 16))):
                (sx, sy), (tx, ty) = sarge_view._tail(box, side, head, cell)
                if side == "above":
                    self.assertEqual(sy, 10)
                    self.assertTrue(23 <= sx <= 26)
                else:
                    self.assertEqual(sx, 20)
                    self.assertTrue(6 < sy < 10)
                # Check the whole diagonal in physical pixels, not each axis alone.
                length = np.hypot((tx - sx) * cell[0], (ty - sy) * cell[1])
                self.assertAlmostEqual(length, 3.5 * cell[0])
                self.assertGreater((tx - sx) * (head[0] - sx), 0)
                self.assertAlmostEqual((tx - sx) * (head[1] - sy), (ty - sy) * (head[0] - sx))

    def test_point_stops_outside_the_silhouette_at_the_frame_edges(self):
        app, pet = self.app, self.pet
        app.handle_key("O")
        pet.arrived_at = None
        for size, routine, tick in (((40, 12), "Peek", 12), ((40, 18), "CloseUp", 6)):
            app.scr.resize(size)
            app.scr.sixel, app.scr.cell_px = True, (10, 22)
            pet.say(self.now, routine, "Happy", "poke")
            self.now += tick / 10 + .001
            app.scr.clear()
            with patch("hog.sarge_view.sixel.encode", side_effect=lambda image, palette: image):
                sarge_view.draw(app, self.now)
            # Compare the actual ink on both transparent layers before encoding.
            occupied = []
            for x, y, w, h, image, _ in app.scr.images:
                mask = np.zeros((size[1] * 22, size[0] * 10), dtype=bool)
                mask[y * 22:(y + h) * 22, x * 10:(x + w) * 10] = image > 0 if occupied else image == 8
                occupied.append(mask)
            self.assertEqual(len(occupied), 2)
            self.assertTrue(all(layer.any() for layer in occupied))
            self.assertFalse((occupied[0] & occupied[1]).any())

    def test_reading_the_bubble_does_not_scratch_an_ear(self):
        app, pet = self.app, self.pet
        app.handle_key("O")
        self.now += 1
        app.draw()
        bx, by, bw, bh = pet.bubble
        line = pet.line
        app._handle_mouse(0, bx + bw // 2 + 1, by + bh // 2 + 1, True)
        self.assertEqual(pet.line, line)
        px, py, pw, ph = pet.picture
        app._handle_mouse(0, px + pw // 2 + 1, py + ph // 2 + 1, True)
        self.assertEqual(pet.routine, "EarScritch")

    def test_pointer_softens_turns_and_never_trails_a_rising_head(self):
        follow = sarge_view._follow
        stage = (10, 5, 30, 12)
        start = follow(self.pet, (17, 15), stage, 0)
        turn = follow(self.pet, (30, 7), stage, .05)
        self.assertTrue(start[0] < turn[0] < 30)
        self.assertEqual(turn[1], 7)
        down = follow(self.pet, (30, 15), stage, .1)
        self.assertTrue(7 < down[1] < 15)
        self.assertEqual(follow(self.pet, (30, 15), stage, 1), (30, 15))
        self.pet.close(1)
        self.assertIsNone(self.pet.pointer)

    def test_original_lcd_ink_and_glyphs_survive_the_gestures(self):
        for look in range(len(LOOKS)):
            colour = sarge_view.ink(look, .5)
            palette = sarge_art.palette(colour)
            self.assertEqual(palette, [tuple(round(c * i / 8) for c in colour) for i in range(9)])
            for name in ("Content", "CloseUp", "Far", "Happy", "FieldNap", "Excited", "Look"):
                frame = sarge_view.clip(name)[0]
                original = frame["scene"] & 15
                if look in ACCESSORIES:
                    original[frame["scene"] & (1 << look) != 0] = 8
                np.testing.assert_array_equal(sarge_art.raster(frame, look, name, 0), original)

    def test_arrival_letters_keep_their_final_positions(self):
        app, pet = self.app, self.pet
        app.handle_key("O")
        app.draw()
        self.now += sarge_view.REVEAL + .08
        app.draw()
        bx, by, bw, bh = pet.bubble
        early = {(col, row): app.scr.cells[row][col][0]
                 for row in range(by + 1, by + bh - 1) for col in range(bx + 1, bx + bw - 1)
                 if app.scr.cells[row][col][0].isalnum()}
        self.assertGreater(len(early), 0)
        self.assertLessEqual(len(early), 3)
        self.now += 2
        app.draw()
        for (col, row), letter in early.items():
            self.assertEqual(app.scr.cells[row][col][0], letter)
        for words in pet.layout[2][3]:
            self.assertIn(words, app.scr.dump_text())

    def test_compact_portrait_keeps_original_punctuation_and_care_cues(self):
        app, pet = self.app, self.pet
        app.scr.resize((40, 12))
        app.handle_key("O")

        def picture():
            app.draw()
            x, y, w, h = pet.bounds
            return ["".join(c[0] for c in row[x + 1:x + w - 1])
                    for row in app.scr.cells[y + 1:y + h - 1]]

        app.handle_key("e")
        self.now += .55
        rows = picture()
        self.assertIn("♥", rows[0])
        self.assertIn("-  00", rows[2])
        app.handle_key("n")
        self.assertIn("z", picture()[0])
        self.now += .55
        self.assertIn("Z", picture()[0])
        for look in range(1, len(LOOKS)):
            app.handle_key("l")
            rows = picture()
            if look in ACCESSORIES:
                self.assertIn({4: "███", 6: "✶", 7: "◊"}[look], rows[0])
                self.assertIn("00  O", rows[2])

    def test_wardrobe_preview_shows_the_whole_accessory(self):
        pet = self.pet
        for look in range(1, len(LOOKS)):
            pet.press("l", self.now)
            self.assertEqual(pet.care.look, look)
            if look in ACCESSORIES:
                for frame in sarge_view.clip(pet.routine):
                    with_hat = sarge_art.raster(frame, look)
                    added = with_hat != sarge_art.raster(frame, 0)
                    self.assertTrue(added.any(), LOOKS[look])
                    self.assertFalse(added[0].any(), LOOKS[look])

    def test_floating_heart_rises_without_moving_the_speech_pointer(self):
        frame = sarge_view.clip("EarScritch")
        heights = []
        for current in (frame[4], frame[8]):
            scene = sarge_art.raster(current, 0)
            heart = np.zeros_like(scene, dtype=bool)
            heart[:34, 48:112] = scene[:34, 48:112] == 7
            heights.append(np.nonzero(heart)[0].min())
            self.assertLess(np.nonzero(heart)[1].max(), 80)
            self.assertFalse(sarge_art.silhouette(scene)[heart].any())
            box = (2, 4, 30, 12)
            before = sarge_view._head(current["pose"], scene, box, "above", (10, 22))
            scene[heart] = 0
            self.assertEqual(sarge_view._head(current["pose"], scene, box, "above", (10, 22)), before)
        self.assertLess(heights[1], heights[0])

    def test_footsteps_and_ear_flick_leave_the_recorded_pose_untouched(self):
        frame = sarge_view.clip("Content")[0]
        original = frame.tobytes()
        still = sarge_art.raster(frame, 0)
        flick = sarge_art.raster(frame, 0, "Content", 11)
        self.assertFalse(np.array_equal(flick[:40], still[:40]))
        np.testing.assert_array_equal(flick[40:], still[40:])
        for tick, step in enumerate(sarge_view.clip("Stroll")):
            np.testing.assert_array_equal(sarge_art.raster(step, 0, "Stroll", tick),
                                          step["scene"] & 15)
        self.assertEqual(frame.tobytes(), original)

    def test_idle_double_sniff_uses_only_the_original_nostrils(self):
        for name in ("Content", "Happy", "Working", "Excited"):
            for scene in sarge_view.clip(name).reshape(4, -1):
                for tick in (2, 3, 5, 7, 9):
                    frame = scene[tick]
                    sniff = sarge_art.raster(frame, 0, name, tick)
                    changed = sniff != (frame["scene"] & 15)
                    nose = sarge_art.expression(frame["pose"], tick, name)[3:5]
                    self.assertEqual(nose, "oo" if tick in (3, 7) else "00")
                    self.assertEqual(changed.any(), nose == "oo")
                    changed[43:57, 80:102] = False
                    self.assertFalse(changed.any())

    def test_fedora_tip_keeps_the_whole_brim_and_settles_on_the_turn(self):
        heights = []
        for tick, frame in enumerate(sarge_view.clip("Look")):
            mask = frame["scene"] & (1 << 4) != 0
            bare = sarge_art.raster(frame, 0)
            tipped = sarge_art.raster(frame, 4, "Look", tick)
            self.assertEqual((bare != tipped).sum(), mask.sum())
            heights.append(np.nonzero(bare != tipped)[0].min())
            if tick == 0 or tick >= 10:
                np.testing.assert_array_equal(tipped, sarge_art.raster(frame, 4))
        self.assertEqual(heights[:6], heights[10:4:-1])
        self.assertLess(heights[5], heights[0])

    def test_moonwalk_lights_alternate_underneath_the_original_hooves(self):
        for tick in (2, 8, 14, 20, 24):
            frame = sarge_view.clip("Moonwalk")[tick]
            original = frame["scene"] & 15
            lit = sarge_art.raster(frame, 0, "Moonwalk", tick)
            y, x = np.nonzero(lit != original)
            if tick == 24:
                self.assertFalse(len(x))
                continue
            self.assertGreaterEqual(y.min(), 76)
            self.assertTrue(np.all(original[y, x] <= 4))
            self.assertTrue(np.all(lit[y, x] == 7))
            self.assertEqual(x.mean() < frame["pose"][7], tick in (2, 14))

    def test_sleep_reuses_the_recorded_z_without_changing_the_pig(self):
        for tick in (4, 12, 20, 21, 44):
            frame = sarge_view.clip("Sleepy")[tick % 32]
            original = frame["scene"] & 15
            scene = sarge_art.raster(frame, 0, "Sleepy", tick)
            np.testing.assert_array_equal(scene == 8, original == 8)
            changed = scene != original
            if tick == 21:
                self.assertFalse(changed.any())
            else:
                self.assertTrue(changed.any())
                nap = sarge_view.clip("FieldNap")[tick % 32]["scene"] & 15
                self.assertTrue(np.all(nap[changed] == 4))

    def test_offstage_pig_leaves_the_words_without_a_stray_pointer(self):
        app, pet = self.app, self.pet
        app.scr.sixel, app.scr.cell_px = True, (10, 22)
        app.handle_key("O")
        pet.say(self.now, "Wrap", "Content", "ear")
        self.now += 3.05
        app.draw()
        self.assertIsNone(pet.pointer)
        self.assertTrue(any(img[:4] == pet.bubble for img in app.scr._shown))
        for words in pet.layout[2][3]:
            self.assertIn(words, app.scr.dump_text())
        self.now += 1.2
        app.draw()
        self.assertIsNotNone(pet.pointer)

    def test_text_pointer_stops_when_the_last_glyph_leaves_the_picture(self):
        app, pet = self.app, self.pet
        app.scr.resize((124, 27))
        app.handle_key("O")
        for look, cell, tick in ((7, None, 32), (0, (9, 24), 26)):
            app.scr.cell_px = cell
            pet.care.look = look
            pet.say(self.now, "Wrap", "Content", "ear")
            self.now += tick / 10 + .01
            app.draw()
            self.assertIsNotNone(pet.bubble)
            self.assertIsNone(pet.pointer)
            self.now = pet.since + 4.3
            app.draw()
            self.assertIsNotNone(pet.pointer)

    def test_balancing_keeps_words_and_readings_intact(self):
        cases = (("One aerial, several appointments.", "appointments."),
                 ("Bought a self-adhesive cable clip.", "self-adhesive"),
                 ("Tea at 2445.320 MHz? I'll bring the biscuits.", "2445.320 MHz?"),
                 ("Latched -30 dB. Keep that one for the album.", "-30 dB."))
        for text, phrase in cases:
            for width in range(17, 33):
                rows = sarge_view._speech(text, width)
                self.assertTrue(any(phrase in row for row in rows), rows)
                self.assertEqual(" ".join(rows), text)
        self.assertEqual(sarge_view._speech("Tea at 2445.320 MHz? I'll bring the biscuits.", 21),
                         ["Tea at 2445.320 MHz?", "I'll bring", "the biscuits."])

    def test_distance_zoom_and_wrap_clip_at_the_edges(self):
        def extent(frame):
            scene = sarge_art.raster(frame, 0)
            columns = np.flatnonzero(sarge_art.silhouette(scene).any(axis=0))
            return (int(columns[0]), int(columns[-1])) if len(columns) else None

        for frame in sarge_view.clip("Far"):
            if frame["pose"][8] == 71:
                left, right = extent(frame)
                self.assertLess(right - left, 40)
        self.assertEqual(extent(sarge_view.clip("CloseUp")[10]), (0, 159))
        wrap = sarge_view.clip("Wrap")
        self.assertGreater(extent(wrap[21])[0], 120)
        self.assertIsNone(extent(wrap[30]))
        self.assertLess(extent(wrap[42])[1], 40)

    def test_grayscale_applies_to_backdrop_effects_and_every_look(self):
        self.addCleanup(theme.apply, theme.current)
        theme.apply("grayscale")
        for look in range(len(LOOKS)):
            palette = sarge_art.palette(sarge_view.ink(look, 1.8))
            self.assertTrue(all(r == g == b for r, g, b in palette))
            self.assertGreater(len(set(palette)), 8)

    def test_shuffled_dialogue_fits_the_smallest_balloon_and_never_echoes(self):
        pet = self.pet
        pet.rng.seed(9)
        self.assertTrue(set(FOLLOW_UP.values()) <= LINES.keys())
        for topic, lines in LINES.items():
            with self.subTest(topic=topic):
                first = [pet.phrase(topic) for _ in lines]
                self.assertEqual(set(first), set(lines))
                self.assertNotEqual(first[-1], pet.phrase(topic))
                for phrase in lines:
                    self.assertEqual(phrase.count("|"), int(topic == "joke"))
                for template in (beat for phrase in lines for beat in phrase.split("|")):
                    self.assertTrue(template.strip())
                    caption = "Sensors x1234567890" if topic in ("more", "Sensors") else "Latched -99 dB"
                    words = template.format(caption=caption, before=caption, way="right", name="Snoutington")
                    for width, height in ((17, 4), (32, 3)):
                        rows = sarge_view._speech(words, width)
                        self.assertLessEqual(len(rows), height, words)
                        self.assertTrue(all(len(row) <= width for row in rows))
                        self.assertEqual("".join(rows).replace(" ", ""), words.replace(" ", ""))

    def test_second_biscuit_and_other_ear_get_their_own_replies(self):
        for t, (key, topic) in enumerate((("f", "feed"), ("f", "again"), ("f", "full"),
                                           ("e", "ear"), ("e", "other_ear"), ("n", "sleep"),
                                           ("SPACE", "startled"))):
            self.pet.press(key, t)
            self.assertIn(self.pet.line, LINES[topic])

    def test_bundle_contains_original_faces_all_routines_and_accessories(self):
        with np.load(sarge_art.ART) as gallery:
            self.assertEqual(len(gallery.files), 50)
            self.assertEqual(bytes(gallery["Excited"]["pose"][0, :6]), b"!!@00z")
            for name in gallery:
                scene = gallery[name]["scene"]
                self.assertEqual(scene.shape[1:], (80, 160))
                self.assertTrue(np.all(scene & 15 <= 8))
            variants = {sarge_art.raster(gallery["Content"][0], look).tobytes()
                        for look in (0, 4, 6, 7)}
            self.assertEqual(len(variants), 4)


if __name__ == "__main__":
    unittest.main()
