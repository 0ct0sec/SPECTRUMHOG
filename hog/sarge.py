# SPDX-License-Identifier: GPL-3.0-or-later
"""Sgt. Warhog's field care and visits. SGTWARHOG adaptations in NOTICE."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import fcntl
import json
import os
import random

from . import user_config

LOOKS = ("Classic", "Rose", "Ice", "Gold", "Fedora", "Hype", "Star Crown", "Ascended")
ACCESSORIES = (4, 6, 7)  # Extra layers in the sampled LCD scenes.
TRICKS = ((3, "Mess Mate", "Salute"), (10, "Bunk Mate", "TailChase"), (25, "Old Guard", "Moonwalk"))
VISIT_SECONDS = 8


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

    def __post_init__(self):
        if type(self.visits) is not bool:
            raise ValueError("Invalid visits setting")
        for value, maximum in ((self.chow, 5), (self.spirit, 5), (self.energy, 5),
                               (self.bond, 65535), (self.tin, 3), (self.seconds, 2879),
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
        self.seconds = end % 2880

    def reward(self, old):
        if old <= 2:
            self.bond = min(65535, self.bond + 1)


def read_care(path):
    try:
        with path.open("rb") as source:
            data = source.read(4097)
    except FileNotFoundError:
        return Care()
    if len(data) > 4096:
        raise ValueError("Oversized care record")
    return Care(**json.loads(data))


class Sarge:
    """Only explicit care owns input. A visit is a timed drawing on the main view."""

    def __init__(self):
        self.care = Care()
        self.saved = Care()
        self.path = None
        self.warning = ""
        self.next_visit = float("inf")  # no visits or file access in dumps and fixtures
        self.idle_since = 0
        self.until = None
        self.bounds = self.bubble = self.layout = None
        self.arrived_at = None
        self.targets = {}
        self.picture = self.pointer = None
        self.last_tick = None
        self.fraction = 0.
        self.hunt = None
        self.pokes = 0
        self.poked_at = -10
        self.trick = 0
        self.line = ""
        self.caption = ""
        self.routine = self.mood = "Content"
        self.since = self.next_line = self.next_check = 0
        self.topic = ""
        self.observed = None
        self.observed_at = 0
        self.rng = random.Random()
        self.decks = {}
        self.last_phrase = {}
        self.saved_until = 0

    def start(self, now):
        self.path = user_config.config_path("sarge.json")
        self.reload()
        self.next_visit = now + random.uniform(25, 45)
        self.idle_since = now

    def reload(self):
        if self.path is None or self.warning:
            return
        try:
            self.care = read_care(self.path)
            self.saved = replace(self.care)
        except (OSError, ValueError, TypeError, RecursionError):
            self.warning = "Care in RAM only"
            self.path = None

    def save(self):
        if self.path is None or self.care == self.saved:
            return
        # Another receiver window may have fed him or turned off visits.
        # Like the watchlist, lock the parent across comparison and rename.
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if read_care(self.path) != self.saved:
                    raise ValueError("Care changed in another window")
                user_config.write_json(self.path, asdict(self.care))
                self.saved = replace(self.care)
                self.warning = ""
            finally:
                os.close(directory)
        except (OSError, ValueError, TypeError, RecursionError):
            self.warning = "Care in RAM only"

    def tick(self, now):
        # Account for visible time, never a long gap while hidden or suspended.
        if self.last_tick is not None and 0 < now - self.last_tick <= 4:
            self.fraction += now - self.last_tick
            whole = int(self.fraction)
            if whole:
                self.fraction -= whole
                self.care.advance(whole)
                if self.care.seconds % 60 < whole:
                    self.save()
        self.last_tick = now

    def open(self, now):
        if self.until is None:
            self.arrived_at = now
            self.reload()
            self.next_line = self.next_check = 0
            # Alternate a low-need reminder with a receiver observation.
            self.topic = "care" if self.topic == "care" else "arrival"
        self.until = None
        self.bounds = self.bubble = self.layout = None
        self.picture = self.pointer = None
        self.targets.clear()
        self.last_tick = now

    def close(self, now):
        self.tick(now)
        self.last_tick = self.until = self.hunt = self.arrived_at = None
        self.bounds = self.bubble = self.layout = None
        self.picture = self.pointer = None
        self.targets.clear()
        if self.next_visit != float("inf"):
            self.next_visit = now + random.uniform(120, 240)
        self.save()

    def visit(self, now, available):
        if self.until is not None:
            if not available or now >= self.until:
                self.close(now)
                return False
            return True
        if available and self.care.visits and now >= self.next_visit and now - self.idle_since >= 6:
            self.open(now)
            if not self.care.visits:
                self.last_tick = None
                return False
            self.until = now + VISIT_SECONDS
            return True
        return False

    def contains(self, col, row):
        for box in (self.bounds, self.bubble):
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

    def phrase(self, topic):
        """Shuffle each topic independently, including across short visits."""
        from .sarge_dialogue import LINES

        deck = self.decks.setdefault(topic, [])
        if not deck:
            deck.extend(LINES[topic])
            self.rng.shuffle(deck)
            if deck[-1] == self.last_phrase.get(topic):
                deck[0], deck[-1] = deck[-1], deck[0]
        self.last_phrase[topic] = deck.pop()
        return self.last_phrase[topic]

    def say(self, now, routine, mood, topic, caption="", *, seconds=6, way="", before=""):
        self.line = self.phrase(topic).format(caption=caption, way=way, before=before)
        self.routine, self.mood, self.caption = routine, mood, caption
        self.since = now
        self.next_line = self.next_check = now + seconds

    def press(self, key, now):
        self.arrived_at = None  # Give a care action its full animation immediately.
        self.tick(now)
        c = self.care
        if key in ("1", "2", "3"):
            if self.hunt is None:
                return
            if int(key) != self.hunt:
                way = "right" if int(key) < self.hunt else "left"
                self.say(now, "TrackScent", "Working", "miss", way=way)
                return
            self.hunt = None
            if c.spirit == 5:
                self.say(now, "HuntTruffle", "Happy", "practice")
                return
            if c.energy < 2:
                self.say(now, "Weary", "Weary", "too_tired")
                return
            c.reward(c.spirit)
            c.spirit, c.energy = 5, c.energy - 1
            full = c.tin == 3
            c.tin = min(c.tin + 1, 3)
            self.say(now, "HuntTruffle", "Excited", "tin_full" if full else "find")
        elif key == "p":
            if self.hunt:
                self.hunt = None
                self.say(now, "Look", "Content", "cancel")
            elif c.energy < 2:
                self.say(now, "Yawn", "Weary", "too_tired")
            else:
                self.hunt = random.randint(1, 3)
                self.say(now, "Dig", "Working", "practice_hunt" if c.spirit == 5 else "hunt", "Truffle hunt")
            return
        elif self.hunt is not None:
            return
        elif key == "f":
            if c.chow == 5:
                just_ate = self.routine == "EatRation" and now < self.next_line
                self.say(now, "Shake", "Happy", "again" if just_ate else "full")
                return
            c.reward(c.chow)
            c.chow = 5
            self.say(now, "EatRation", "Happy", "feed")
        elif key == "n":
            if c.energy == 5:
                self.say(now, "Wake", "Happy", "awake")
                return
            c.reward(c.energy)
            c.energy = 5
            self.say(now, "FieldNap", "Sleepy", "sleep")
        elif key == "s":
            if not c.tin or (c.energy == 5 and c.chow == 5):
                self.say(now, "Sniff", "Content", "empty" if not c.tin else "save_snack")
                return
            c.reward(c.chow)
            c.chow, c.energy, c.tin = min(5, c.chow + 2), min(5, c.energy + 1), c.tin - 1
            self.say(now, "EatRation", "Happy", "snack")
        elif key == "e":
            c.spirit = max(c.spirit, 3)
            again = self.routine == "EarScritch" and now < self.next_line
            self.say(now, "EarScritch", "Happy", "other_ear" if again else "ear")
        elif key == "SPACE":
            if self.routine == "Hide" and now < self.next_line:
                return
            self.pokes = self.pokes + 1 if now - self.poked_at < 9 else 1
            self.poked_at = now
            if self.pokes >= 7:
                self.pokes = 0
                self.say(now, "Hide", "Angry", "hide", seconds=16)
            elif self.pokes >= 4:
                self.say(now, "PokeAnnoyed", "Angry", "annoyed")
            elif self.mood == "Sleepy":
                self.say(now, "WakeStartled", "Excited", "startled")
            else:
                self.say(now, random.choice(("PokeHappy", "PokeStartled")), "Happy", "poke")
            return
        elif key == "l":
            c.look = (c.look + 1) % len(LOOKS)
            # A close-up of the snout cuts the whole hat out of the picture.
            routine = "Look" if c.look in ACCESSORIES else "CloseUp"
            self.say(now, routine, "Happy", LOOKS[c.look], LOOKS[c.look])
        elif key == "t":
            tricks = [name for need, _, name in TRICKS if c.bond >= need]
            if not tricks:
                self.say(now, "Drill", "Working", "learning")
            else:
                name = tricks[self.trick % len(tricks)]
                self.trick += 1
                self.say(now, name, "Happy", name, name)
            return
        elif key == "v":
            c.visits = not c.visits
            self.say(now, "Peek" if c.visits else "Stare", "Content", "visits_on" if c.visits else "visits_off")
        else:
            return
        self.save()

    def comment(self, app, now):
        """React to a change once, then rotate lines about the current view."""
        from .sarge_lines import follow_up, reaction

        if self.hunt is not None or now < self.next_check:
            return
        c = self.care
        if self.topic != "care" and now >= self.next_line and min(c.chow, c.energy, c.spirit) <= 1:
            self.topic = "care"
            if c.energy <= min(c.chow, c.spirit):
                self.say(now, "Yawn", "Weary", "tired", "Low energy")
            elif c.chow <= c.spirit:
                self.say(now, "Sniff", "Sad", "hungry", "Low chow")
            else:
                self.say(now, "Dig", "Sad", "lonely", "Low spirit")
            return
        battery = app._battery.snapshot()
        with app.lock:
            reading = reaction(app.state, now, app.signals, app._aircraft_replay_at is not None,
                               battery, now < self.saved_until)
        topic, routine = reading.topic, reading.routine
        # A fluttering squelch or changing count shouldn't strobe the balloon.
        urgent = topic in ("latched", "paused", "error", "ble_error", "offline")
        if now < self.next_line and (self.topic == topic or (not urgent and now - self.since < 3)):
            self.next_check = now + .5
            return
        old = self.observed if now - self.observed_at < 300 else None
        reply = follow_up(old, reading)
        if self.topic == topic and reading.mood in ("Happy", "Content", "Excited", "Working"):
            routine = self.rng.choice(("Stroll", "Look", "Hop", "Sneeze", "Wrap", "Trip", "Far",
                                       "Stare", "Stargaze", "Enter", "CloseUp", "Sniff"))
        self.observed, self.observed_at = reading, now
        self.topic = topic
        self.say(now, routine, reading.mood, reply, reading.caption, before=old.caption if old else "", seconds=9)
        self.next_check = now + .5
