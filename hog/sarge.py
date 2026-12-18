# SPDX-License-Identifier: GPL-3.0-or-later
"""Sgt. Warhog's field care and visits. SGTWARHOG adaptations in NOTICE."""
from __future__ import annotations

from bisect import bisect_right
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
import fcntl
import json
import os
import random
import time

from . import user_config

LOOKS = ("Classic", "Rose", "Ice", "Gold", "Fedora", "Hype", "Star Crown", "Ascended")
ACCESSORIES = (4, 6, 7)  # Extra layers in the sampled LCD scenes.
TRICKS = ((3, "Mess Mate", "Salute"), (10, "Bunk Mate", "TailChase"), (25, "Old Guard", "Moonwalk"))
VISIT_SECONDS = 8
REVEAL = .65
CARE_CYCLE = 2880


@dataclass
class Care:
    # Same needs, thresholds and shared 48-minute cycle as warhog_core/care.cpp.
    chow: int = 2
    spirit: int = 3
    energy: int = 4
    bond: int = 0
    tin: int = 0
    seconds: int = 0
    look: int = 0
    visits: bool = True
    name: str = ""  # Missing and older records stay nameless until the first appearance.

    def __post_init__(self):
        if type(self.visits) is not bool:
            raise ValueError("Invalid visits setting")
        # A saved name may outlive its joke. Keep it safe for the frame and speech.
        if (not isinstance(self.name, str) or len(self.name) > 11 or self.name != self.name.strip()
                or not self.name.isascii() or not self.name.isprintable() or "|" in self.name):
            raise ValueError("Invalid pig name")
        for value, maximum in ((self.chow, 5), (self.spirit, 5), (self.energy, 5),
                               (self.bond, 65535), (self.tin, 3), (self.seconds, CARE_CYCLE - 1),
                               (self.look, len(LOOKS) - 1)):
            if type(value) is not int or not 0 <= value <= maximum:
                raise ValueError("Invalid care record")

    @property
    def rank(self):
        return next((rank for need, rank, _ in reversed(TRICKS) if self.bond >= need), "Stranger")

    def advance(self, seconds):
        end = self.seconds + seconds
        for need, period in (("chow", 480), ("spirit", 720), ("energy", 960)):
            loss = end // period - self.seconds // period
            setattr(self, need, max(0, getattr(self, need) - loss))
        self.seconds = end % CARE_CYCLE

    def clock_change(self, old):
        """Return elapsed seconds if the clock alone explains this change."""
        elapsed = (self.seconds - old.seconds) % CARE_CYCLE
        expected = replace(old)
        expected.advance(elapsed)
        return elapsed if self == expected else None

    def reward(self, old):
        if old <= 2:
            self.bond = min(65535, self.bond + 1)

    def apply(self, action, value=None):
        """Check the shared needs and tin before choosing a reply."""
        if action == "feed":
            if self.chow == 5:
                return "full"
            self.reward(self.chow)
            self.chow = 5
            return "feed"
        if action == "nap":
            if self.energy == 5:
                return "awake"
            self.reward(self.energy)
            self.energy = 5
            return "sleep"
        if action == "snack":
            if not self.tin:
                return "empty"
            if self.energy == self.chow == 5:
                return "save_snack"
            self.reward(self.chow)
            self.chow = min(5, self.chow + 2)
            self.energy = min(5, self.energy + 1)
            self.tin -= 1
            return "snack"
        if action == "find":
            if self.spirit == 5:
                return "practice"
            if self.energy < 2:
                return "too_tired"
            self.reward(self.spirit)
            self.spirit = 5
            self.energy -= 1
            if self.tin == 3:
                return "tin_full"
            self.tin += 1
            return "find"
        if action == "ear":
            self.spirit = max(self.spirit, 3)
        elif action == "look":
            self.look = value
        elif action == "visits":
            self.visits = value
        elif action == "name" or (action == "first_name" and not self.name):
            self.name = value


def read_care(path):
    try:
        with path.open("rb") as source:
            data = source.read(4097)
    except FileNotFoundError:
        return Care()
    if len(data) > 4096:
        raise ValueError("Oversized care record")
    return Care(**json.loads(data))


@contextmanager
def _lock_care(parent):
    """Lock the parent across comparison and rename, even for the first save."""
    parent.mkdir(parents=True, exist_ok=True)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    flags = fcntl.LOCK_EX | fcntl.LOCK_NB
    try:
        # Allow short simultaneous saves without stalling the receiver loop.
        for _ in range(2):
            try:
                fcntl.flock(directory, flags)
                break
            except BlockingIOError:
                time.sleep(.005)
        else:
            fcntl.flock(directory, flags)
        yield
    finally:
        os.close(directory)


class Sarge:
    """Only explicit care owns input. A visit is a timed drawing on the main view."""

    def __init__(self):
        self.care = Care(name="Pink Noise")  # Stable in fixtures. Interactive start loads the real pig.
        self.saved = replace(self.care)
        self.pending = []
        self.elapsed = 0
        self.path = None
        self.warning = ""
        self.next_visit = float("inf")  # no visits or file access in dumps and fixtures
        self.idle_since = 0
        self.until = None
        self.bounds = self.bubble = self.layout = None
        self.arrived_at = None
        self.targets = {}
        self.painted = ()
        self.picture = self.pointer = None
        self.last_tick = self.hidden_at = None
        self.fraction = 0.
        self.hunt = None
        self.pokes = 0
        self.poked_at = -10
        self.trick = 0
        self.line = self.punchline = ""
        self.letters = []
        self.quiet_at = 0
        self.caption = ""
        self.routine = self.mood = "Content"
        self.since = self.next_line = self.next_check = 0
        self.topic = ""
        self.observed = None
        self.observed_at = 0
        self.reported_change = False
        self.rng = random.Random()
        self.decks = {}
        self.last_phrase = {"chatter": "reading"}  # The first observation already covers the radio.
        self.saved_until = 0

    def start(self, now):
        self.path = user_config.config_path("sarge.json")
        self.reload()
        self.next_visit = now + random.uniform(25, 45)
        self.idle_since = now

    def reload(self):
        if self.path is None:
            return
        if self.warning:
            self.save(refresh=True)
            return
        try:
            self.care = read_care(self.path)
            self.saved = replace(self.care)
            self.elapsed = 0
        except (OSError, ValueError, TypeError, RecursionError):
            self.warning = "Care in RAM only"
            self.path = None

    def _reconcile(self, current):
        """Replay unsaved actions in order, counting overlapping time once."""
        elapsed = (current.seconds - self.saved.seconds) % CARE_CYCLE
        updated = replace(current)
        for at, action, value in self.pending:
            # A delayed preference must not undo a newer choice. A key
            # pressed now is applied separately, after these retries.
            if action in ("name", "look", "visits") and getattr(current, action) != getattr(self.saved, action):
                continue
            if at > elapsed:
                updated.advance(at - elapsed)
                elapsed = at
            updated.apply(action, value)
        updated.advance(max(0, self.elapsed - elapsed))
        return updated

    def save(self, action=None, value=None, *, refresh=False):
        """Apply each key to the latest record while holding the directory lock."""
        if self.path is None:
            return self.care.apply(action, value)
        if not (action or refresh or self.pending or self.elapsed):
            return
        base = self.care
        try:
            with _lock_care(self.path.parent):
                current = read_care(self.path)
                if self.saved.name and not current.name:
                    raise ValueError("Care record removed or reset")
                if (self.until is not None and not (action or refresh or self.pending)
                        and current.clock_change(self.saved) is None):
                    # A short automatic visit yields to fresh manual care.
                    self.warning = ""
                    return
                base = self._reconcile(current)
                updated = replace(base)
                reply = updated.apply(action, value)
                if updated != current:
                    user_config.write_json(self.path, asdict(updated))
                self.care = updated
                self.saved = replace(updated)
                self.elapsed = 0
                self.pending.clear()
                self.warning = ""
                return reply
        except (OSError, ValueError, TypeError, RecursionError):
            self.warning = "Care in RAM only"
            self.care = replace(base)
            reply = self.care.apply(action, value)
            if self.care != base:
                self.pending.append((self.elapsed, action, value))
            return reply

    def clear_layout(self):
        self.bounds = self.bubble = self.layout = None
        self.picture = self.pointer = None
        self.targets.clear()

    def suspend(self, now):
        """Help and the size warning cover the pig, including his controls."""
        if self.last_tick is not None:
            self.tick(now)
            self.hidden_at = now
            self.last_tick = None
            self.clear_layout()

    def tick(self, now):
        if self.hidden_at is not None:
            # Resume the same gesture, letter or pause. Receiver readings
            # and their expiry still use the real monotonic clock.
            gap = now - self.hidden_at
            self.hidden_at = None
            if self.arrived_at is not None:
                self.arrived_at += gap
            self.since += gap
            self.letters = [at + gap for at in self.letters]
            self.quiet_at += gap
            if self.next_line:
                self.next_line += gap
                self.next_check += gap
        # Account for visible time, never a long gap while hidden or suspended.
        if self.last_tick is not None and 0 < now - self.last_tick <= 4:
            self.fraction += now - self.last_tick
            whole = int(self.fraction)
            if whole:
                self.fraction -= whole
                self.care.advance(whole)
                self.elapsed += whole
                if self.care.seconds % 60 < whole:
                    self.save()
        self.last_tick = now

    def open(self, now, *, visiting=False):
        if self.until is None:
            self.reload()
            self.arrived_at = now
            self.next_line = self.next_check = 0
            # Alternate a low-need reminder with a receiver observation.
            self.topic = "care" if self.topic == "care" else "arrival"
            if not self.care.name and (not visiting or self.care.visits):
                self._rename(now)
            # A concurrent first naming can also change the visit preference.
            if visiting and not self.care.visits:
                self.close(now)
                return
        self.until = now + VISIT_SECONDS if visiting else None
        self.clear_layout()
        self.last_tick = now

    def close(self, now):
        self.tick(now)
        self.save()
        self.last_tick = self.until = self.hunt = self.arrived_at = None
        self.punchline = ""
        self.clear_layout()
        if self.next_visit != float("inf"):
            self.next_visit = now + random.uniform(120, 240)

    def visit(self, now, available):
        if self.until is not None:
            if not available or now >= self.until:
                self.close(now)
                return False
            return True
        # Recheck even a quiet window once per scheduled visit. Another
        # receiver can turn visits back on without restarting this one.
        if available and now >= self.next_visit and now - self.idle_since >= 6:
            self.open(now, visiting=True)
        return self.until is not None

    def contains(self, col, row):
        """What is still on the terminal, even between dismissal and redraw."""
        for box in self.painted:
            if box:
                x, y, w, h = box
                if x <= col < x + w and y <= row < y + h:
                    return True
        return False

    def key(self, key, now):
        self.idle_since = now
        if self.until is not None and key != "O":
            self.close(now)
            return key == "ESC"
        return False

    def _draw(self, name, choices):
        """Shuffle each pool independently, including across short visits."""
        deck = self.decks.setdefault(name, [])
        if not deck:
            deck.extend(choices)
            self.rng.shuffle(deck)
            if deck[-1] == self.last_phrase.get(name):
                deck[0], deck[-1] = deck[-1], deck[0]
        self.last_phrase[name] = deck.pop()
        return self.last_phrase[name]

    def phrase(self, topic):
        from .sarge_dialogue import LINES

        return self._draw(topic, LINES[topic])

    def _deliver(self, start):
        """Time one balloon once, independent of frame rate and resizing."""
        pace = self.rng.uniform(.022, .026)
        at = start
        self.letters = []
        for i, ch in enumerate(self.line):
            # Take a breath at a stop, never in the middle of a frequency.
            if ch == " " and self.line[i - 1] in ",.!?":
                at += .10 if self.line[i - 1] == "," else .20
            at += pace
            self.letters.append(at)
        self.quiet_at = at + max(1.35, .78 + .04 * len(self.line))
        gap = self.rng.uniform(.45, .80) if self.punchline else self.rng.uniform(3, 9)
        self.next_line = self.quiet_at + gap

    def visible_text(self, now):
        """Return just the letters on screen. Keep the full line for layout."""
        if self.hunt is None and now >= self.quiet_at:
            return ""
        return self.line[:bisect_right(self.letters, now)] if self.letters else self.line

    def say(self, now, routine, mood, topic, caption="", *, spontaneous=False, way="", before=""):
        text = self.phrase(topic).format(caption=caption, way=way, before=before, name=self.care.name)
        self._speak(now, routine, mood, text, caption, spontaneous=spontaneous)

    def _rename(self, now):
        from .sarge_dialogue import INTRODUCTIONS

        # A fresh session or another window may already have picked a name.
        if self.care.name != self.last_phrase.get("names"):
            self.decks.pop("names", None)
            self.last_phrase["names"] = self.care.name
        action = "name" if self.care.name else "first_name"
        self.save(action, self._draw("names", INTRODUCTIONS))
        name = self.care.name
        if name in INTRODUCTIONS:
            self._speak(now, "Paperwork", "Happy", f"I'm {name}.|{INTRODUCTIONS[name]}")
            self.topic = "introduction"
            self.next_check = now

    def _speak(self, now, routine, mood, text, caption="", *, spontaneous=False):
        self.line, _, self.punchline = text.partition("|")
        self.routine, self.mood, self.caption = routine, mood, caption
        self.since = now
        if spontaneous or self.punchline:
            arriving = self.arrived_at is not None and not self.next_line
            self._deliver(self.arrived_at + REVEAL if arriving else now)
            self.next_check = self.quiet_at if self.topic == "care" else now + .5
        else:
            # Care keys answer at once. A hunt clue stays until the next choice.
            self.letters = []
            self.quiet_at = now + 6
            self.next_line = self.next_check = now + (16 if routine == "Hide" else 6)

    def press(self, key, now):
        self.arrived_at = None  # Give a care action its full animation immediately.
        # A minute checkpoint in tick() can pick up another window's edit.
        # Toggle the setting the user saw when they pressed the key.
        shown = self.care
        self.tick(now)
        if key in ("1", "2", "3"):
            if self.hunt is None:
                return
            if int(key) != self.hunt:
                way = "right" if int(key) < self.hunt else "left"
                self.say(now, "TrackScent", "Working", "miss", way=way)
                return
            self.hunt = None
            reply = self.save("find")
            if reply == "too_tired":
                self.say(now, "Weary", "Weary", reply)
            else:
                self.say(now, "HuntTruffle", "Happy" if reply == "practice" else "Excited", reply)
        elif key == "p":
            if self.hunt:
                self.hunt = None
                self.say(now, "Look", "Content", "cancel")
                return
            self.save(refresh=True)
            if self.care.energy < 2:
                self.say(now, "Yawn", "Weary", "too_tired")
            else:
                self.hunt = random.randint(1, 3)
                topic = "practice_hunt" if self.care.spirit == 5 else "hunt"
                self.say(now, "Dig", "Working", topic, "Truffle hunt")
        elif self.hunt is not None:
            return
        elif key == "f":
            if self.save("feed") == "full":
                just_ate = self.routine == "EatRation" and now < self.next_line
                self.say(now, "Shake", "Happy", "again" if just_ate else "full")
            else:
                self.say(now, "EatRation", "Happy", "feed")
        elif key == "n":
            if self.save("nap") == "awake":
                self.say(now, "Wake", "Happy", "awake")
            else:
                self.say(now, "FieldNap", "Sleepy", "sleep")
        elif key == "s":
            reply = self.save("snack")
            if reply == "snack":
                self.say(now, "EatRation", "Happy", reply)
            else:
                self.say(now, "Sniff", "Content", reply)
        elif key == "e":
            self.save("ear")
            again = self.routine == "EarScritch" and now < self.next_line
            self.say(now, "EarScritch", "Happy", "other_ear" if again else "ear")
        elif key == "SPACE":
            if self.routine == "Hide" and now < self.next_line:
                return
            self.pokes = self.pokes + 1 if now - self.poked_at < 9 else 1
            self.poked_at = now
            if self.pokes >= 7:
                self.pokes = 0
                self.say(now, "Hide", "Angry", "hide")
            elif self.pokes >= 4:
                self.say(now, "PokeAnnoyed", "Angry", "annoyed")
            elif self.mood == "Sleepy":
                self.say(now, "WakeStartled", "Excited", "startled")
            else:
                self.say(now, random.choice(("PokeHappy", "PokeStartled")), "Happy", "poke")
            return
        elif key == "l":
            look = (shown.look + 1) % len(LOOKS)
            self.save("look", look)
            # A close-up of the snout cuts the whole hat out of the picture.
            routine = "Look" if look in ACCESSORIES else "CloseUp"
            self.say(now, routine, "Happy", LOOKS[look], LOOKS[look])
        elif key == "t":
            self.save(refresh=True)
            tricks = [name for need, _, name in TRICKS if self.care.bond >= need]
            if not tricks:
                self.say(now, "Drill", "Working", "learning")
            else:
                name = tricks[self.trick % len(tricks)]
                self.trick += 1
                self.say(now, name, "Happy", name, name)
        elif key == "v":
            visits = not shown.visits
            self.save("visits", visits)
            self.say(now, "Peek" if visits else "Stare", "Content", "visits_on" if visits else "visits_off")
        elif key == "N":
            self._rename(now)

    def _remark(self, old, reading):
        """Give a changing count or peak the first word, then share the time."""
        from .sarge_lines import follow_up

        reply = follow_up(old, reading)
        if old is None or old.topic != reading.topic:
            self.reported_change = False
            return reply, reading.routine, reading.mood
        if reply != reading.topic and (not self.reported_change or reply == "retuned"):
            self.reported_change = True
            return reply, reading.routine, reading.mood

        pool = self._draw("chatter", ("idle", "joke", "reading"))
        if pool == "joke":
            # Keep him in the picture for the punchline.
            routine = self.rng.choice(("Look", "Stare", "Sniff", "CloseUp", "Content"))
            return pool, routine, "Content"
        mood, routine = reading.mood, reading.routine
        if pool == "idle":
            reply, mood = pool, "Content"
        if mood in ("Happy", "Content", "Excited", "Working"):
            routine = self.rng.choice(("Stroll", "Look", "Hop", "Sneeze", "Wrap", "Trip", "Far",
                                       "Stare", "Stargaze", "Enter", "CloseUp", "Sniff"))
        return reply, routine, mood

    def comment(self, app, now):
        """React to changes and leave room for small talk between readings."""
        from .sarge_lines import reaction

        if self.hunt is not None or now < self.next_check:
            return
        c = self.care
        visiting = self.until is not None and self.next_line > 0
        if (not visiting and not self.punchline and self.topic != "care" and now >= self.next_line
                and min(c.chow, c.energy, c.spirit) <= 1):
            self.topic = "care"
            if c.energy <= min(c.chow, c.spirit):
                self.say(now, "Yawn", "Weary", "tired", "Low energy", spontaneous=True)
            elif c.chow <= c.spirit:
                self.say(now, "Sniff", "Sad", "hungry", "Low chow", spontaneous=True)
            else:
                self.say(now, "Dig", "Sad", "lonely", "Low spirit", spontaneous=True)
            return
        battery = app._battery.snapshot()
        with app.lock:
            reading = reaction(app.state, now, app.signals, app._aircraft_replay_at is not None,
                               battery, now < self.saved_until)
        topic = reading.topic
        if self.topic == "introduction":
            # Only a change since the first frame should interrupt his name.
            self.topic = topic
        # A fluttering squelch or changing count shouldn't strobe the balloon.
        interrupt = topic != self.topic and topic in ("latched", "paused", "error", "ble_error", "offline")
        self.next_check = now + .5
        if not interrupt:
            if now < self.next_line:
                self.next_check = min(self.next_check, self.next_line)
                if self.punchline or self.topic in ("care", topic) or now < max(self.quiet_at, self.since + 3):
                    return
            if self.punchline:
                self.line, self.punchline = self.punchline, ""
                self._deliver(self.next_line)
                return
            if visiting:
                return  # One whole remark per short visit.
        old = self.observed if now - self.observed_at < 300 else None
        reply, routine, mood = self._remark(old, reading)
        self.observed, self.observed_at = reading, now
        self.topic = topic
        self.say(now, routine, mood, reply, reading.caption, before=old.caption if old else "", spontaneous=True)
