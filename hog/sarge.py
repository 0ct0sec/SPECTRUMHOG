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
        self.bounds = None
        self.targets = {}
        self.picture = 0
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
        self.previous = {}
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
            self.reload()
            self.next_line = self.next_check = 0
            # Alternate a low-need reminder with a receiver observation.
            self.topic = "care" if self.topic == "care" else "arrival"
        self.until = None
        self.bounds = None
        self.targets.clear()
        self.last_tick = now

    def close(self, now):
        self.tick(now)
        self.last_tick = self.until = self.bounds = self.hunt = None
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

    def key(self, key, now):
        self.idle_since = now
        if self.until is not None and key != "O":
            self.close(now)
            return key == "ESC"
        return False

    def say(self, now, routine, mood, line, caption="", seconds=6):
        self.routine, self.mood, self.line, self.caption = routine, mood, line, caption
        self.since = now
        self.next_line = self.next_check = now + seconds

    def press(self, key, now):
        self.tick(now)
        c = self.care
        if key in ("1", "2", "3"):
            if self.hunt is None:
                return
            if int(key) != self.hunt:
                way = "right" if int(key) < self.hunt else "left"
                self.say(now, "TrackScent", "Working", f"Just dirt. Snout says {way}.")
                return
            self.hunt = None
            if c.spirit == 5:
                self.say(now, "HuntTruffle", "Happy", "Practice find. We put it back. Allegedly.")
                return
            if c.energy < 2:
                self.say(now, "Weary", "Weary", "Need two energy. Try a nap.")
                return
            c.reward(c.spirit)
            c.spirit, c.energy = 5, c.energy - 1
            full = c.tin == 3
            c.tin = min(c.tin + 1, 3)
            self.say(now, "HuntTruffle", "Excited", "Tin full. Evidence eaten." if full else
                     "One truffle. My nose will take the written exam now.")
        elif key == "p":
            if self.hunt:
                self.hunt = None
                self.say(now, "Look", "Content", "Search called off. Dirt reinstated.")
            elif c.energy < 2:
                self.say(now, "Yawn", "Weary", "Need two energy. Try a nap.")
            else:
                self.hunt = random.randint(1, 3)
                self.say(now, "Dig", "Working", "Practice hunt. Pick a patch." if c.spirit == 5 else
                         "One truffle. Three patches. Pick one.", "Truffle hunt")
            return
        elif self.hunt is not None:
            return
        elif key == "f":
            if c.chow == 5:
                self.say(now, "Shake", "Happy", "Full. We tried more gain. Still full.")
                return
            c.reward(c.chow)
            c.chow = 5
            self.say(now, "EatRation", "Happy", "One field biscuit. Two bites. Filed as a sandwich.")
        elif key == "n":
            if c.energy == 5:
                self.say(now, "Wake", "Happy", "Fully charged. Sadly, this only covers the pig.")
                return
            c.reward(c.energy)
            c.energy = 5
            self.say(now, "FieldNap", "Sleepy", "Wake me when the noise floor needs sweeping.")
        elif key == "s":
            if not c.tin or (c.energy == 5 and c.chow == 5):
                self.say(now, "Sniff", "Content", "Tin empty. Try a truffle hunt." if not c.tin else
                         "Chow and energy full. Saving it for later.")
                return
            c.reward(c.chow)
            c.chow, c.energy, c.tin = min(5, c.chow + 2), min(5, c.energy + 1), c.tin - 1
            self.say(now, "EatRation", "Happy", "One less in the tin. One more in the pig.")
        elif key == "e":
            c.spirit = max(c.spirit, 3)
            self.say(now, "EarScritch", "Happy", "The other ear has filed a request.")
        elif key == "SPACE":
            if self.routine == "Hide" and now < self.next_line:
                return
            self.pokes = self.pokes + 1 if now - self.poked_at < 9 else 1
            self.poked_at = now
            if self.pokes >= 7:
                self.pokes = 0
                self.say(now, "Hide", "Angry", "Rate limit exceeded. Retry after one dignity.", seconds=16)
            elif self.pokes >= 4:
                self.say(now, "PokeAnnoyed", "Angry", "I'm not a stress ball. I'm a stressed ball.")
            elif self.mood == "Sleepy":
                self.say(now, "WakeStartled", "Excited", "I was resting my one eye.")
            else:
                self.say(now, random.choice(("PokeHappy", "PokeStartled")), "Happy",
                         random.choice(("Morale up. Skills unchanged.", "Boop registered. Snout recalibrated.")))
            return
        elif key == "l":
            c.look = (c.look + 1) % len(LOOKS)
            self.say(now, "CloseUp", "Happy", (
                "Factory pink. 0xF92A.", "Rose. Pink with a skincare routine.", "Thermally throttled.",
                "24 karat RGB565. 16-bit bling.", "M'network.", "I'm a walking gamer keyboard.",
                "Three stars. Out of a possible two.", "Ascended. Still no antenna gain.")[c.look], LOOKS[c.look])
        elif key == "t":
            tricks = [name for need, _, name in TRICKS if c.bond >= need]
            if not tricks:
                self.say(now, "Drill", "Working", "Salute at bond 3. Fill a need at two or less.")
            else:
                name = tricks[self.trick % len(tricks)]
                self.trick += 1
                self.say(now, name, "Happy", {"Salute": "Present ears.", "TailChase": "Routing loop. Almost had it.",
                         "Moonwalk": "Walking backwards. Like my career."}[name], name)
            return
        elif key == "v":
            c.visits = not c.visits
            self.say(now, "Peek" if c.visits else "Stare", "Content",
                     "Visits on. I'll drop in between shifts." if c.visits else "Visits off. O still opens my door.")
        else:
            return
        self.save()

    def comment(self, app, now):
        """Take only a reading, never hold the receiver lock while drawing."""
        from .sarge_lines import reaction

        if self.hunt is not None or now < self.next_check:
            return
        c = self.care
        if self.topic != "care" and now >= self.next_line and min(c.chow, c.energy, c.spirit) <= 1:
            self.topic = "care"
            if c.energy <= min(c.chow, c.spirit):
                self.say(now, "Yawn", "Weary", "My eyelid's on overtime. Nap?", "Low energy")
            elif c.chow <= c.spirit:
                self.say(now, "Sniff", "Sad", "I can hear a biscuit tin through two walls.", "Low chow")
            else:
                self.say(now, "Dig", "Sad", "Got a spare finger? Right behind the ear.", "Low spirit")
            return
        battery = app._battery.snapshot()
        with app.lock:
            caption, routine, mood, *lines = reaction(
                app.state, now, app.signals, app._aircraft_replay_at is not None, battery, now < self.saved_until)
        # Keep frequencies and counts out of the rotation key.
        topic = lines[0]
        if self.topic == topic and now < self.next_line:
            self.next_check = now + .5
            return
        if topic in self.previous and len(lines) == 1:
            lines += ["One O. Two zeroes. I'm 60% punctuation.",
                      "I asked for a corner office. This thing has four.",
                      "I'm in parentheses. I'm an aside."]
        index = (self.previous.get(topic, -1) + 1) % len(lines)
        if index:
            routine = random.choice(("Stroll", "Look", "Hop", "Sneeze", "Wrap", "Trip", "Far",
                                     "Stare", "Stargaze", "Enter", "CloseUp", "Sniff"))
        self.previous[topic] = index
        self.topic = topic
        self.say(now, routine, mood, lines[index], caption, seconds=9)
        self.next_check = now + .5
