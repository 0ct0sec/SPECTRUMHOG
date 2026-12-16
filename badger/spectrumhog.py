# SPDX-License-Identifier: GPL-3.0-or-later
"""SPECTRUMHOG remote head for the Pimoroni Badger 2040 W.

Copy this file to the badge as /examples/spectrumhog.py (tools/badger_install.py
does it) and start it from the launcher. It joins the Wi-Fi network that a
hog started with --badge puts on the air for it, shows the pictures hog
sends and reports the buttons. hog draws everything; this file only
connects, shows, reports and sleeps, and draws its own start screen while
there is no hog to draw one. A and C together leave the app.

The installer writes hog's network into WIFI_CONFIG.py:

    HOG_NET = "hog-1a2b"          # hog's own network and its password
    HOG_NET_PSK = "..."
    HOG_NET_IP = "10.72.79.2"     # the badge's address on it: fixed, nobody hands addresses out
    HOG_NET_HOST = "10.72.79.1"   # hog's address on it: nothing to search for

Optional lines there, for an access point of someone else's that hog and
the badge are both on; it is used while hog's own network is not on the air:

    SSID = "..."                  # with PSK and COUNTRY, as Badger OS itself uses them
    HOG_HOST = "192.168.1.20"     # skip the search for hog on that network
    HOG_PORT = 47873

The protocol is hog/badge_proto.py's; the tests run this file under CPython
against the real server with a stand-in for the hardware below.
"""
import gc
import json
import struct
import sys
import time

try:
    import socket
except ImportError:                     # older MicroPython names
    import usocket as socket
try:
    import select
except ImportError:
    import uselect as select
try:
    from binascii import crc32
except ImportError:
    crc32 = None
try:
    from binascii import unhexlify
except ImportError:
    from ubinascii import unhexlify

VERSION = "1.6.0"
PROTO = 1
PORT = 47873
WIDTH, HEIGHT = 296, 128
FORMAT = "mono-y"                       # one bit a pixel, by column: the display's own buffer

HELLO, WELCOME, FRAME, SHOWN, KEY, CONFIG, PING, PONG, BYE = 0x01, 0x02, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16
FAST, FULL, TURBO = 0, 1, 2
RAW, DEFLATE, UNCHANGED = 0, 1, 255
PRESS, LONG, REPEAT = 1, 2, 3
BUTTON_A, BUTTON_B, BUTTON_C, BUTTON_UP, BUTTON_DOWN = 1, 2, 3, 4, 5
SUPPLY_USB, SUPPLY_UNKNOWN = 254, 255   # what feeds the badge, in one byte: else the battery's volts in steps of 20 mV
MAX_PAYLOAD = 16 * 1024

# The three-eyed hog as the start screen draws it.
# For each row of the bitmap: the count of its white
# runs, then each run's first column and its length, one byte each.
# hog/logo.py draws the same bitmap from the picture; the tests keep them alike.
# --- the mark: tools/make_logo.py writes these lines from hog/data/logo.png ---
LOGO_SIZE = (96, 100)
LOGO = unhexlify(
    "012b0a02240834080223093409021e073b07021c044005021b05400602180444040318012b0a470204150426063406470405"
    "150122012407350a4a01041303210639064a030411031e043e044c030411021e043e044d02040f031b0441054e03050e021a"
    "022b0a44025002060d0318042607330744045003060d0116032606340647035201060b0316032304390447035203060b0214"
    "0320043c0449035401060a03140120043c044b01540206090212031d043f044b03550206080312011d0241024d0155030608"
    "0210031b0441044d03560206080110021b0243024e02570104060310014f0157030606030e03140d3f0d4f0357030906010e"
    "02120320032a0c3d034b03500259010a06010e0212022004260535053c044d01500259010a04030d0312012202260535053c"
    "024d01500359030804020d021201230439044d0151025a020b04020d011201160923022e043b0242084d0152015a020b0402"
    "0d0112011d0223012d063c0141024d0152015a020a03030b0312011d032a04320440034d0152035a030b03010b0112031f02"
    "29032f0234033f024b0354015c010b03010b0112031f0328022f0236023e034b0354015c010a03010b0114011f0129033403"
    "40014b0154015c010a0103090314011d032b03330240034b0154035c03090102090214011d022d0641024b0155025d020801"
    "02090214031c0242024a0255025d02080102090215021c014301490255025d02080102090215031c014301480355025d020a"
    "0102090213011805200b350c43064c0255025d020e010208031103180520022501290235023a013e0243054c0356025d020e"
    "0003080211031b0220022501290235023a013e0243024c0356025d030c0001080211011b022102270237023d0243024e0156"
    "025f010a0001080211011a032206380543034e0156025f01080001080211011a0343034e0156025f01090001080211011a01"
    "290e45014e0156025f010a0001080211011a012703360345014e0156025f010a0001080211011a012702370245014e015602"
    "5f010a0001080211011a012702370245014e0156025f010c0001080211011a0127022c023202370245014e0156025f010c00"
    "01080211011a0127022c023202370245014e0156025f010a0001080211011a032702370244024e0156025f010a0003080211"
    "011a032703360343034e0156025d03090102080211021b02271243024d0256025d02090102080311031b02290e43024c0355"
    "035d02080102090212021c0341034c0255025d020a0102090212021d022902350241024c0255025d020a0102090212031d04"
    "2a0334023f044b0355025d020901030902140120022b0a3e024b0155025c030801030903140120033d034b0154035c030803"
    "010a021403220539064a0254025c010803010b0115021f093908490254015c010a03010b0115021d03260535054003490254"
    "015c010903030b0215021c032a0d4103490253025a030904020b0315031c022a0c4202480352035a020a04020d0117011a03"
    "23023b024303480152015a020804020d011a0223023b02440252015a020805020d03190322033b034403500359020806010e"
    "02190221033c034502500259010806020e02180221023d024602500258020806030e03180121023d0247014f035703080801"
    "1001160321023d0247034f0157010808021001160220033d0348024f015602060803140420013f014804550306090214021e"
    "033f034a02550206090412041e0240024a045403060b0211021d0340034d025401060b0110021c0440044e025401060f021b"
    "021e02400243024f02090f01160219031e022f0240024403490150010a0f01130116061e032f023f03440348024c01500108"
    "0f01130116041f023f0246044c015001080f021202160220033d0348024c024f02060f081c0222033b0442024908060f0218"
    "0722043a0441074f020a0e0318021b021e02240339034002440146024f03090e0118021c011f02260535053f024602510108"
    "0d0218021f04290432053e0346025102090d0119021f0222042a0c3b04400145025201070d011a0625042d063a0440065201"
    "050d0126032d0338045201050d0328032c0336045003040d032a0335035003040f03280432044e03040f0427032f044d0405"
    "110423052d0332054b0405140623042b03330a46060219133b0c"
)
# --- end of the mark ---

SILENCE_MS = 20000                      # hog says something every five seconds
LONG_MS = 700                           # A, B or C held this long is a long press
REPEAT_DELAY_MS, REPEAT_MS = 500, 300   # UP and DOWN repeat while held
QUIET_MS = 10000                        # a lost link is retried this long before the screen says so
JOIN_MS = 20000                         # how long a network is given to let the badge in
JOIN_TRIES = (8, 3)                     # asks for a network the radio has just heard, and for one it has not
TAP_AFTER_MS = 60                       # a look at the buttons this long after the last takes the taps in between


class LinkError(Exception):
    pass


class SetupError(LinkError):
    """Something only the owner can put right; the screen says what, at once."""


def _crc(data):
    if crc32 is not None:
        return crc32(data) & 0xFFFFFFFF
    value = 0xFFFFFFFF                  # a firmware without binascii.crc32: bit by bit
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ 0xEDB88320 if value & 1 else value >> 1
    return value ^ 0xFFFFFFFF


def message(kind, payload=b"", flags=0):
    head = b"HG" + bytes((kind, flags)) + struct.pack("<I", len(payload)) + payload
    return head + struct.pack("<I", _crc(head))


def inflate(data):
    """Undo zlib compression with whatever this firmware has; None when it has nothing."""
    try:
        import deflate
        import io
        return deflate.DeflateIO(io.BytesIO(data), deflate.ZLIB).read()
    except ImportError:
        pass
    try:
        import zlib
    except ImportError:
        try:
            import uzlib as zlib
        except ImportError:
            return None
    return zlib.decompress(data)


def can_inflate():
    try:
        return inflate(b"x\x9c\x03\x00\x00\x00\x00\x01") == b""
    except Exception:  # noqa: BLE001
        return False


class Reader:
    """Cut the received bytes into (type, payload) messages."""

    def __init__(self):
        self.buffer = b""

    def feed(self, data):
        self.buffer += data
        found = []
        while len(self.buffer) >= 8:
            if self.buffer[:2] != b"HG":
                raise LinkError("not a hog message")
            length = struct.unpack("<I", self.buffer[4:8])[0]
            if length > MAX_PAYLOAD:
                raise LinkError("message too long")
            end = 8 + length
            if len(self.buffer) < end + 4:
                break
            if _crc(self.buffer[:end]) != struct.unpack("<I", self.buffer[end:end + 4])[0]:
                raise LinkError("checksum mismatch")
            found.append((self.buffer[2], self.buffer[8:end]))
            self.buffer = self.buffer[end + 4:]
        return found


class Buttons:
    """Turn the buttons' levels into presses, long presses and repeats."""

    def __init__(self):
        self.down = {}                  # button -> [since ms, reported long or last repeat ms]

    def update(self, pressed, now):
        """`pressed` is the set of buttons held now; returns [(button, kind)]."""
        events = []
        if BUTTON_A in pressed and BUTTON_C in pressed:
            self.down = {}              # the launcher's own way out of an app
            return events
        for button in pressed:
            state = self.down.get(button)
            if state is None:
                self.down[button] = [now, 0]
                if button in (BUTTON_UP, BUTTON_DOWN):
                    events.append((button, PRESS))
            elif button in (BUTTON_UP, BUTTON_DOWN):
                since = state[1] or state[0] + REPEAT_DELAY_MS - REPEAT_MS
                if time_diff(now, since) >= REPEAT_MS:
                    state[1] = now
                    events.append((button, REPEAT))
            elif not state[1] and time_diff(now, state[0]) >= LONG_MS:
                state[1] = 1
                events.append((button, LONG))
        for button in list(self.down):
            if button not in pressed:
                state = self.down.pop(button)
                if button not in (BUTTON_UP, BUTTON_DOWN) and not state[1]:
                    events.append((button, PRESS))      # A, B and C act when let go, unless held long
        return events


def time_diff(later, earlier):
    try:
        return time.ticks_diff(later, earlier)
    except AttributeError:
        return later - earlier


def wrap(text, width, measure):
    """The text in lines no wider than `width`; `measure` gives the width of a piece of it.

    A word wider than the line is broken, so a long name or error does not
    run off the side of the screen.
    """
    lines, line = [], ""
    for word in text.split():
        longer = (line + " " + word) if line else word
        if line and measure(longer) > width:
            lines.append(line)
            line = word
        else:
            line = longer
        while line and measure(line) > width:
            cut = 1
            while cut < len(line) and measure(line[:cut + 1]) <= width:
                cut += 1
            if measure(line[:cut]) > width:
                break
            lines.append(line[:cut])
            line = line[cut:]
    if line:
        lines.append(line)
    return lines


class Badge:
    """The app: one connection after another, for as long as the badge is on."""

    def __init__(self, hal):
        self.hal = hal
        self.buttons = Buttons()
        self.sock = None
        self.reader = None
        self.poller = None
        self.policy = {"sleep": 0, "idle": 60}
        # What a badge that switches itself off must still know when it wakes:
        # how long it sleeps, and whether its display says the link is lost.
        self.saved = {"sleep": 0, "lost": False}
        try:
            self.saved.update(hal.load_state())
        except Exception:  # noqa: BLE001 - a damaged note is the same as none
            pass
        minutes = self.saved.get("sleep")
        self.policy["sleep"] = self.saved["sleep"] = minutes if type(minutes) is int and 0 <= minutes <= 1440 else 0
        self.lost = bool(self.saved.get("lost"))
        self.last_rx = 0
        self.last_key = hal.now()
        self.shown = 0                  # pictures shown or confirmed since connecting
        self.welcomed = False
        self.connected_at = 0
        self.failing_since = None
        self.woke_by_rtc = hal.woke_by_rtc()
        # What the display holds. A badge that woke on its clock still shows
        # what it went to sleep with: hog's picture, or the words of a wake
        # that found no hog.
        self.picture = self.woke_by_rtc and not self.lost       # hog's picture is up
        self.screen = "lost" if self.woke_by_rtc and self.lost else ""     # the app's own words, or ""
        self.host = None                # last shared address that spoke hog's protocol
        self.target = None              # address awaiting a WELCOME on this connection
        self.pair = ""                  # network name the uConsole must confirm after automatic discovery
        self.net = ""                   # the network the link runs on: "own" (hog's) or "shared"

    # ------------------------------------------------------------- status
    def greet(self):
        """The start screen: the mark, and the network being joined.

        A badge that woke on its clock still shows hog's last picture and
        keeps it. The words stand until the first picture or the first
        failure, so the search that follows redraws nothing.
        """
        if self.woke_by_rtc or self.picture or self.screen:
            return                              # a picture or other words are up: they stay
        own, name = self.hal.own_network(), self.hal.wifi_name()
        self.screen = "start"
        self.hal.splash("Looking for hog" if self.hal.wifi_connected() else
                        "Looking for " + own + (" or " + name if name else "") if own else
                        "Joining Wi-Fi " + name if name else "")

    def status(self, title, detail=""):
        """Say what is happening, once: e-paper is not for progress bars."""
        text = title + "|" + detail
        if text != self.screen and not self.woke_by_rtc:
            self.screen, self.picture = text, False
            self.hal.text(title, detail)

    def remember(self, **changes):
        """Keep a note across power-off; flash is written only when the note changes."""
        if any(self.saved.get(name) != value for name, value in changes.items()):
            self.saved.update(changes)
            try:
                self.hal.save_state(self.saved)
            except Exception:  # noqa: BLE001 - the badge works without its note
                pass

    def trouble(self, title, detail=""):
        """A failure: retried quietly at first, on the screen when it lasts."""
        now = self.hal.now()
        if self.failing_since is None:
            self.failing_since = now
        if self.screen or time_diff(now, self.failing_since) >= QUIET_MS:
            self.status(title, detail)

    # --------------------------------------------------------------- link
    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = self.reader = self.poller = self.target = None
        self.welcomed = False
        self.pair = ""

    def send(self, data):
        try:
            if hasattr(self.sock, "write"):
                view = memoryview(data)
                while view:
                    sent = self.sock.write(view)
                    if not sent:
                        raise LinkError("connection closed during send")
                    view = view[sent:]
            else:
                self.sock.sendall(data)
        except OSError as exc:
            raise LinkError("send failed: %s" % exc)

    def find(self):
        """hog's address: the one configured, the one that worked last, or a broadcast's answer."""
        host, port = self.hal.configured_host()
        self.pair = "" if host else self.hal.own_network()
        if host:
            return host, port
        if self.host is not None:
            host, self.host = self.host, None       # tried once; a failure searches again
            return host
        return self.hal.discover(port, self.pair)

    def join(self):
        """Be on a network hog can be on, and say which: "own" or "shared".

        hog's own network is the one to be on whenever it is on the air: it
        needs nobody else's access point, and hog's address on it is known.
        The shared network, when the badge was given one, is for the times
        hog runs without its own.
        """
        hal = self.hal
        own, shared = hal.own_network(), hal.wifi_name()
        if not own and not shared:
            raise SetupError("On the uConsole, with the badge on USB: tools/badger_install.py --run")
        on = hal.wifi_on()
        if on and on == own:
            return "own"
        if on and on == shared and not own:
            return "shared"
        # A look at what is on the air takes a second or two and saves the
        # long wait for a network that is not there. It is taken before
        # every connection that is not on hog's network already, so a badge
        # on the shared one moves over when hog's own has come up. One look
        # can miss a network; a badge that woke for one picture still takes
        # only one. None: the radio cannot say, and joining is how to know.
        there = hal.wifi_heard(own, 1 if self.woke_by_rtc else 2) if own else False
        if on and on == shared and not there:
            return "shared"                         # hog's own is not up: stay where the badge is
        wanted = ([own] if own and there is not False else []) + ([shared] if shared else [])
        if not wanted:
            raise LinkError("hog's network %s is not on the air (start hog with --badge)" % own)
        for name in wanted:
            # A picture stays up while a lost network is rejoined, and the
            # start screen has already named the network.
            if not self.picture and self.screen != "start":
                self.status("Joining Wi-Fi", name)
            if hal.wifi_join(name, JOIN_MS):
                return "own" if name == own else "shared"
        raise LinkError("Wi-Fi: " + hal.wifi_problem())

    def connect(self):
        hal = self.hal
        self.net = self.join()
        if self.net == "own":
            target = hal.own_host()                 # hog made this network: its address needs no search
        else:
            target = self.find()
            if target is None:
                if self.pair:
                    raise LinkError("paired hog %s not found on this network" % self.pair)
                raise LinkError("no hog found on this network (start it with --badge)")
        try:
            self.sock = hal.open(target)
        except OSError as exc:
            raise LinkError("hog at %s does not answer (%s)" % (target[0], exc))
        self.target = target
        self.reader = Reader()
        self.poller = select.poll()
        self.poller.register(self.sock, select.POLLIN)
        hello = {"proto": PROTO, "app": VERSION, "model": "badger2040w", "uid": hal.uid(), "fw": hal.firmware(),
                 "w": WIDTH, "h": HEIGHT, "format": FORMAT, "z": 1 if hal.can_inflate else 0,
                 "net": self.net,                                   # hog's own network, or a shared one
                 "sleep": int(self.saved.get("sleep") or 0),       # the setting this badge was last given
                 "batt": hal.battery(),                             # what feeds the badge (SUPPLY_USB, or volts / 0.02)
                 # A badge that woke on its clock still shows hog's last picture,
                 # unless that wake found no hog and said so on the display.
                 "wake": ("rtc" if not self.lost else "lost") if self.woke_by_rtc else
                         "button" if hal.woke_by_button() else "power",
                 # After a short loss of the link the last picture is still on the display.
                 "keeps": 1 if self.picture else 0}
        if self.pair:
            hello["pair"] = self.pair
        self.send(message(HELLO, json.dumps(hello).encode()))
        self.last_rx = self.connected_at = hal.now()
        self.shown = 0
        self.welcomed = False
        hal.quiet()                                 # a tap made while there was no link is not for hog

    def receive(self, wait_ms):
        if not self.poller.poll(wait_ms):
            return []
        try:
            data = self.sock.recv(2048)
        except OSError as exc:
            raise LinkError("receive failed: %s" % exc)
        if not data:
            raise LinkError("hog closed the connection")
        self.last_rx = self.hal.now()
        return self.reader.feed(data)

    # ------------------------------------------------------------- frames
    def frame(self, payload):
        if len(payload) < 8:
            raise LinkError("short frame")
        sequence, mode, encoding, width, height = struct.unpack("<HBBHH", payload[:8])
        started = self.hal.now()
        status = 0
        if encoding != UNCHANGED:
            data = payload[8:]
            if encoding == DEFLATE:
                data = inflate(data)
            if (width, height) != (WIDTH, HEIGHT) or data is None or len(data) != WIDTH * HEIGHT // 8:
                status = 1                      # not a picture for this display: say so, show nothing
            else:
                self.hal.show(data, mode)
                self.screen, self.picture = "", True
                if self.lost:
                    self.lost = False
                    self.remember(lost=False)
        self.shown += 1
        self.failing_since = None
        if self.shown == 1 and not self.woke_by_rtc:
            # Someone started or woke the badge: the time before it may sleep
            # runs from the first picture, not from the start of the search.
            self.last_key = self.hal.now()
        took = min(65535, max(0, time_diff(self.hal.now(), started)))
        self.send(message(SHOWN, struct.pack("<HHBbB", sequence, took, self.hal.battery(), self.hal.rssi(), status)))
        self.last_rx = self.hal.now()           # the update took its time; hog was not silent
        gc.collect()

    def handle(self, kind, payload):
        if not self.welcomed and kind != WELCOME:
            raise LinkError("expected hog's welcome")
        if kind == FRAME:
            self.frame(payload)
        elif kind == PING:
            self.send(message(PONG, bytes((self.hal.battery(),))))  # a picture that stays up reports nothing else
        elif kind in (CONFIG, WELCOME):
            fields = json.loads(payload)
            if not isinstance(fields, dict):
                raise LinkError("invalid link settings")
            sleep = fields.get("sleep", self.policy["sleep"])
            idle = fields.get("idle", self.policy["idle"])
            if type(sleep) is not int or not 0 <= sleep <= 1440 or type(idle) is not int or idle < 0:
                raise LinkError("invalid sleep settings")
            if kind == WELCOME:
                if fields.get("proto") != PROTO:
                    raise LinkError("incompatible hog protocol")
                if self.pair and fields.get("pair") != self.pair:
                    raise LinkError("expected the uConsole paired as %s" % self.pair)
                self.welcomed = True
                if self.net == "shared":
                    self.host = self.target
            self.policy.update(fields)
            self.remember(sleep=sleep)
            if not sleep:
                # Sleeping was switched off while this badge slept: it woke
                # for one picture and now stays up, as one someone started.
                self.woke_by_rtc = False

    # --------------------------------------------------------------- loop
    def keys(self):
        now = self.hal.now()
        for button, kind in self.buttons.update(self.hal.pressed(), now):
            self.last_key = now
            self.woke_by_rtc = False            # someone is here: stay awake for a while
            self.hal.blink()
            if self.sock is not None and self.welcomed:
                self.send(message(KEY, bytes((button, kind, 1))))

    def sleepy(self):
        """Whether to switch off until the next picture is due."""
        minutes = self.policy.get("sleep", 0)
        if not minutes or not self.shown:
            return False
        if self.woke_by_rtc:
            return True                         # woke for one picture and has it
        return time_diff(self.hal.now(), self.last_key) >= 1000 * self.policy.get("idle", 60)

    def farewell(self, minutes):
        """Tell hog the badge is going to sleep, and wait until hog has heard.

        hog answers by closing the connection. Switching the radio off right
        after writing would leave the words, and the report of the last
        picture before them, unsent.
        """
        try:
            self.send(message(BYE, json.dumps({"sleep": minutes}).encode()))
            started = self.hal.now()
            while time_diff(self.hal.now(), started) < 3000:
                if self.poller.poll(100) and not self.sock.recv(256):
                    return
        except (LinkError, OSError):
            pass                                # the link is gone anyway; sleep all the same

    def serve(self):
        """One connection, until it fails or the badge goes to sleep."""
        self.connect()
        while True:
            for kind, payload in self.receive(20):
                self.handle(kind, payload)
            self.keys()
            now = self.hal.now()
            if time_diff(now, self.last_rx) > SILENCE_MS:
                raise LinkError("hog went silent")
            if not self.welcomed and time_diff(now, self.connected_at) > 8000:
                raise LinkError("hog did not answer the greeting")
            if self.sleepy() and not self.hal.down() and not self.hal.waiting():
                minutes = int(self.policy["sleep"])
                self.farewell(minutes)
                self.close()
                self.hal.sleep(minutes)         # the badge is off from here; the app starts again on waking
                self.woke_by_rtc = self.hal.woke_by_rtc()
                return

    def run(self, cycles=None):
        self.greet()
        while cycles is None or cycles > 0:
            if cycles is not None:
                cycles -= 1
            try:
                self.serve()
            except SetupError as exc:
                self.close()
                self.status("Not paired with hog", str(exc))
                self.wait(5000)
            except Exception as exc:  # noqa: BLE001
                # A lost link, and anything else that went wrong (the radio's
                # driver, memory), is tried again: an app that ends leaves the
                # badge in the launcher, where it shows and wakes for nothing.
                self.close()
                gc.collect()
                reason = str(exc) if isinstance(exc, LinkError) else "%s: %s" % (type(exc).__name__, exc)
                if self.failing_since is None:
                    self.failing_since = self.hal.now()
                if self.dozes():
                    self.doze(reason)
                    continue
                self.trouble("No link to hog", reason)
                self.wait(2000)

    def dozes(self):
        """Whether a badge without a link sleeps until its next try instead of trying on.

        One that woke on its clock for a picture does; so does one that was
        left alone for as long as it would have stayed up with a link.
        Trying on keeps the radio on, and a battery does not last a day of it.
        """
        if not self.policy.get("sleep"):
            return False
        if self.woke_by_rtc:
            return True
        now = self.hal.now()
        return (self.failing_since is not None
                and time_diff(now, self.failing_since) >= 1000 * self.policy.get("idle", 60)
                and time_diff(now, self.last_key) >= 1000 * self.policy.get("idle", 60))

    def doze(self, reason):
        minutes = int(self.policy["sleep"])
        if self.screen != "lost":
            # Said once: what the display shows is no longer current, and it
            # does not say that the badge sleeps. The next wakes by the clock
            # find these words still up and redraw nothing.
            self.screen, self.picture = "lost", False
            self.hal.text("No link to hog", reason,
                          "Asleep; trying again every %d min. Any button wakes it." % minutes)
        if not self.lost:
            self.lost = True                    # remembered: switching off forgets what the display holds
            self.remember(lost=True)
        self.hal.sleep(minutes)
        self.woke_by_rtc = self.hal.woke_by_rtc()

    def wait(self, milliseconds):
        """Pause between attempts; the buttons are still watched (A and C leave the app)."""
        end = self.hal.now()
        while time_diff(self.hal.now(), end) < milliseconds:
            self.keys()
            self.hal.pause(20)


class Hardware:
    """The Badger 2040 W: display, buttons, Wi-Fi, RTC. Everything above is plain Python."""

    def __init__(self):
        import badger2040
        import machine
        import network
        self.badger2040, self.machine, self.network = badger2040, machine, network
        self.display = badger2040.Badger2040()
        self.display.led(0)
        self._woke_rtc = badger2040.woken_by_rtc()
        self._woke_button = badger2040.woken_by_button()
        try:                                        # the alarm that woke the badge is spent
            badger2040.rtc.clear_alarm_flag()
            badger2040.rtc.enable_alarm_interrupt(False)
            # ... and so is the record of what woke it: a soft restart keeps
            # that record, and would read as another wake by the clock.
            badger2040.reset_pressed_to_wake()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.buffer = memoryview(self.display.display)
            if len(self.buffer) != WIDTH * HEIGHT // 8:
                self.buffer = None
        except Exception:  # noqa: BLE001 - an old firmware without buffer access: draw pixel by pixel
            self.buffer = None
        self.can_inflate = can_inflate()
        self.wlan = network.WLAN(network.STA_IF)
        self.pins = {BUTTON_A: badger2040.BUTTONS[badger2040.BUTTON_A],
                     BUTTON_B: badger2040.BUTTONS[badger2040.BUTTON_B],
                     BUTTON_C: badger2040.BUTTONS[badger2040.BUTTON_C],
                     BUTTON_UP: badger2040.BUTTONS[badger2040.BUTTON_UP],
                     BUTTON_DOWN: badger2040.BUTTONS[badger2040.BUTTON_DOWN]}
        try:
            import WIFI_CONFIG
            self.config = WIFI_CONFIG
        except ImportError:
            self.config = None
        try:
            self._usb = machine.Pin("WL_GPIO2", machine.Pin.IN)     # the Pico W's "USB power is there"
            self._supply = machine.ADC(3)           # a third of what feeds the board, on pin 29
        except Exception:  # noqa: BLE001 - another board or firmware: the level stays unknown
            self._usb = self._supply = None
        self._led_until = None
        self._tapped = 0                            # buttons that went down since the last look, a bit each
        self._order = []                            # those edges, in the order they arrived
        self._pending = []                          # taps finished during an update, not yet reported
        self._looked = time.ticks_ms()
        try:
            # The display's update holds the app up for one to five seconds,
            # and a tap that begins and ends in that time shows on no pin
            # afterwards. Each button's interrupt notes it instead.
            for pin in self.pins.values():
                pin.irq(trigger=machine.Pin.IRQ_RISING, handler=self._edge)
        except Exception:  # noqa: BLE001 - a firmware without pin interrupts misses such taps
            pass
        self._on = ""                               # the network joined, as far as this run knows
        self._tried = ""                            # the network last tried
        self._heard = None                          # (name, address, channel) of the network last heard

    # time
    def now(self):
        return time.ticks_ms()

    def pause(self, milliseconds):
        time.sleep_ms(milliseconds)
        if self._led_until is not None and time.ticks_diff(time.ticks_ms(), self._led_until) >= 0:
            self._led_until = None
            self.display.led(0)

    # identity
    def uid(self):
        return "".join("%02x" % byte for byte in self.machine.unique_id())

    def firmware(self):
        import os
        return os.uname().release

    def woke_by_rtc(self):
        return self._woke_rtc and not self._woke_button

    def woke_by_button(self):
        return self._woke_button

    # buttons and light
    def _edge(self, pin):
        """A button went down. Runs between two steps of the app, also while the display updates."""
        pins = self.pins
        if pins[BUTTON_A].value() and pins[BUTTON_C].value():
            self.machine.reset()                    # Badger OS's way out of an app: this took its place on A and C
        for button in pins:
            if pins[button] is pin and not (self._tapped & (1 << button)):
                self._tapped |= 1 << button
                self._order.append(button)

    def down(self):
        """The buttons whose pins are down now. Does not consume a latched tap."""
        return set(button for button, pin in self.pins.items() if pin.value())

    def waiting(self):
        """Whether a tap made during an update has not been reported yet."""
        return bool(self._pending)

    def quiet(self):
        """Forget taps made while the app was not watching, such as while joining."""
        self._tapped = 0
        self._order = []
        self._pending = []

    def pressed(self):
        """The buttons held now, and at most one tap the app could not watch.

        Taps that finished during a display update are reported one per look,
        in the order they happened. Reporting them together made A and C,
        tapped apart, look like the shortcut that leaves the app, and both
        were dropped. A button that is still down is the hold itself.
        """
        self.display.keepalive()                    # on battery the power stays on while we run
        now = time.ticks_ms()
        if self._led_until is not None and time.ticks_diff(now, self._led_until) >= 0:
            self._led_until = None
            self.display.led(0)
        held = self.down()
        # An app that looks every few milliseconds sees each press on the
        # pin, and an edge it is told of besides is the contact's bounce.
        # After a long pause the edges are all there is of a short tap.
        if self._tapped and time.ticks_diff(now, self._looked) > TAP_AFTER_MS:
            for button in self._order:
                if button not in self._pending:
                    self._pending.append(button)
        self._tapped = 0
        self._order = []
        self._looked = now
        while self._pending and self._pending[0] in held:
            self._pending.pop(0)                    # that edge was this hold beginning
        if self._pending:
            button = self._pending[0]
            other = BUTTON_C if button == BUTTON_A else BUTTON_A if button == BUTTON_C else None
            if other is None or other not in held:
                held.add(self._pending.pop(0))
        return held

    # power
    def battery(self):
        """What feeds the badge, as the link carries it: SUPPLY_USB, or the battery's volts in steps of 20 mV."""
        try:
            if self._usb.value():
                return SUPPLY_USB
            # Pin 29 measures the supply and is also the Wi-Fi chip's clock.
            # It is borrowed with interrupts off, when nothing can be passing
            # to the chip, and given back as it was found.
            machine, read = self.machine, self._supply.read_u16
            memory, pad, function = machine.mem32, 0x4001c078, 0x400140ec      # pin 29's pad and its function
            was = memory[pad], memory[function]
            held = machine.disable_irq()
            try:
                memory[function] = 0x1f             # no function: the pin is the converter's input
                memory[pad] = 0x80                  # no output, no input buffer, no pulls
                read()                              # the first reading after the change is low
                raw = (read() + read() + read() + read()) // 4
            finally:
                memory[pad], memory[function] = was
                machine.enable_irq(held)
            return min(250, raw * 495 // 65535)     # full scale is three times 3.3 V: 495 steps of 20 mV
        except Exception:  # noqa: BLE001
            return SUPPLY_UNKNOWN

    def blink(self):
        """A press is felt at once on the LED; the picture follows when the display has it."""
        self.display.led(96)
        self._led_until = time.ticks_add(time.ticks_ms(), 80)

    # display
    def show(self, data, mode):
        display, speeds = self.display, self.badger2040
        if self.buffer is not None:
            self.buffer[:] = data
        else:
            display.set_pen(0)
            display.clear()
            display.set_pen(15)
            pixel = display.pixel
            for x in range(WIDTH):
                for part in range(HEIGHT // 8):
                    bits = data[x * (HEIGHT // 8) + part]
                    y = part * 8
                    while bits:
                        if bits & 0x80:
                            pixel(x, y)
                        bits = (bits << 1) & 0xFF
                        y += 1
        display.set_update_speed(speeds.UPDATE_NORMAL if mode == FULL else
                                 speeds.UPDATE_TURBO if mode == TURBO else speeds.UPDATE_FAST)
        display.update()

    def splash(self, detail):
        """The start screen: the mark on the left, the name and `detail` beside it."""
        display = self.display
        display.set_pen(0)
        display.clear()
        display.set_pen(15)
        width, height = LOGO_SIZE
        left, top = 6, (HEIGHT - 12 - height) // 2
        at = 0
        for y in range(height):                     # one rectangle for each run of white pixels
            count = LOGO[at]
            at += 1
            for _ in range(count):
                display.rectangle(left + LOGO[at], top + y, LOGO[at + 1], 1)
                at += 2
        display.set_font("bitmap8")
        column = left + width + 8                   # a character is at most seven pixels wide, times the size
        display.text("SPECTRUMHOG", column, 28, WIDTH - column, 2)
        display.text("badge " + VERSION, column, 50, WIDTH - column, 1)
        if detail:
            # Four lines fit between the version and the last line. A longer
            # network name is cut there rather than drawn over the last line.
            room = WIDTH - column - 2
            lines = wrap(detail, room, lambda piece: display.measure_text(piece, 1))[:4]
            for index, line in enumerate(lines):
                display.text(line, column, 70 + index * 9, room, 1)
        display.text("A and C together leave the app", 6, 116, WIDTH - 12, 1)
        display.set_update_speed(self.badger2040.UPDATE_FAST)
        display.update()

    def text(self, title, detail, foot=""):
        """Words of the app's own: a title, what there is to say, and a last line (how to leave, unless given)."""
        display = self.display
        display.set_pen(0)
        display.clear()
        display.set_pen(15)
        display.set_font("bitmap8")
        display.rectangle(0, 0, WIDTH, 18)
        display.set_pen(0)
        display.text("SPECTRUMHOG badge " + VERSION, 4, 2, WIDTH, 2)
        display.set_pen(15)
        display.text(title, 6, 24, WIDTH - 12, 2)
        # Three lines of large letters fit between the title and the last
        # line. A longer text takes the small ones, seven lines of them.
        size = 2
        lines = wrap(detail, WIDTH - 12, lambda piece: display.measure_text(piece, 2))
        if len(lines) > 3:
            size = 1
            lines = wrap(detail, WIDTH - 12, lambda piece: display.measure_text(piece, 1))[:7]
        for index, line in enumerate(lines):
            display.text(line, 6, 48 + index * 9 * size, WIDTH, size)
        display.text(foot or "A and C together leave the app", 6, 116, WIDTH - 12, 1)
        display.set_update_speed(self.badger2040.UPDATE_FAST)
        display.update()

    # Wi-Fi
    def own_network(self):
        """The name of hog's own network; empty until the installer has paired the badge with a hog."""
        config = self.config
        for name in ("HOG_NET", "HOG_NET_PSK", "HOG_NET_IP", "HOG_NET_HOST"):
            if not getattr(config, name, ""):
                return ""
        return config.HOG_NET

    def own_host(self):
        """Where hog is on its own network."""
        return self.config.HOG_NET_HOST, int(getattr(self.config, "HOG_PORT", PORT))

    def wifi_name(self):
        """The shared network to join when hog's own is not there; empty when WIFI_CONFIG.py names none."""
        return getattr(self.config, "SSID", "")

    def wifi_connected(self):
        return self.wlan.isconnected()

    def wifi_on(self):
        """The name of the network the radio is on; empty when it is on none."""
        if not self.wlan.isconnected():
            self._on = ""
            return ""
        if not self._on:
            # A restart of the app alone keeps the radio's link: ask which network that is.
            try:
                name = self.wlan.config("ssid")
                self._on = name.decode() if isinstance(name, bytes) else str(name)
            except Exception:  # noqa: BLE001
                self._on = "?"                      # some network: it is left for one whose name is known
        return self._on

    def _radio(self):
        """The Wi-Fi radio, switched on and told where it is."""
        try:
            import rp2
            if getattr(self.config, "COUNTRY", ""):
                rp2.country(self.config.COUNTRY)
        except Exception:  # noqa: BLE001
            pass
        wlan = self.wlan
        wlan.active(True)
        try:
            wlan.config(pm=0xa11140)                # no radio power saving: a button should not wait for it
        except Exception:  # noqa: BLE001
            pass
        return wlan

    def wifi_heard(self, name, looks):
        """Whether the network `name` is on the air, in up to `looks` scans; None when the radio cannot say."""
        wanted = name.encode()
        self._heard = None
        try:
            wlan = self._radio()
            for _ in range(looks):
                for found in wlan.scan():
                    if found[0] == wanted:
                        self._heard = (name, found[1], found[2])    # where it is: the join goes straight there
                        return True
                self.display.keepalive()
        except Exception:  # noqa: BLE001
            return None
        return False

    def wifi_problem(self):
        status = self.wlan.status()
        if self._tried and self._tried == self.own_network():
            return {-3: "hog's network %s: wrong password; install again" % self._tried,
                    -2: "hog's network %s not found" % self._tried,
                    -1: "hog's network %s: connection failed" % self._tried,
                    }.get(status, "no connection (status %s)" % status)
        return {-3: "wrong password", -2: "network %s not found" % self._tried,
                -1: "connection failed"}.get(status, "no connection (status %s)" % status)

    def wifi_join(self, name, timeout_ms):
        config = self.config
        if not name:
            return False
        own = name == self.own_network()
        wlan = self._radio()
        self._on, self._tried = "", name
        started = time.ticks_ms()
        if wlan.isconnected():
            try:
                wlan.disconnect()                   # on another network: one at a time
            except Exception:  # noqa: BLE001
                pass
            # The radio goes on saying it is connected for a moment after leaving.
            while wlan.isconnected() and time.ticks_diff(time.ticks_ms(), started) < 1000:
                time.sleep_ms(5)
        fixed = getattr(config, "HOG_NET_IP", "")
        left_behind = False
        if own:
            # hog's network hands out no addresses: the badge's is the one
            # the installer wrote, and hog's is the only other.
            host = config.HOG_NET_HOST
            wlan.ifconfig((fixed, getattr(config, "HOG_NET_MASK", "255.255.255.0"), host, host))
            password = config.HOG_NET_PSK
        else:
            # A shared network gives the badge an address. One left behind
            # by hog's network has to be asked away once the link is up.
            try:
                left_behind = bool(fixed) and wlan.ifconfig()[0] == fixed
            except Exception:  # noqa: BLE001
                pass
            password = getattr(config, "PSK", "")
        heard, self._heard = self._heard, None
        if heard is not None and heard[0] != name:
            heard = None
        # The radio's own search for a network is one quick pass, and it
        # misses an access point that a scan has just heard more often than
        # not. So it is asked again; told the address and channel the scan
        # found, a miss costs 60 ms instead of half a second.
        for _ in range(JOIN_TRIES[0] if heard is not None else JOIN_TRIES[1]):
            try:
                if heard is not None:
                    wlan.connect(name, password, bssid=heard[1], channel=heard[2])
                else:
                    wlan.connect(name, password)
            except TypeError:                       # a firmware whose connect() takes the name and password only
                heard = None
                wlan.connect(name, password)
            while time.ticks_diff(time.ticks_ms(), started) < timeout_ms:
                if wlan.isconnected() or wlan.status() < 0:
                    break
                self.display.keepalive()
                time.sleep_ms(50)
            # A refused password is not a miss: asking again changes nothing.
            if wlan.isconnected() or wlan.status() == -3 or time.ticks_diff(time.ticks_ms(), started) >= timeout_ms:
                break
        if not wlan.isconnected():
            return False
        if left_behind:
            try:
                wlan.ifconfig("dhcp")               # waits for the network's answer, ten seconds at most
            except Exception:  # noqa: BLE001
                # No address of this network's: the radio must not stay on
                # it with hog's, looking joined and reaching nobody.
                try:
                    wlan.disconnect()
                except Exception:  # noqa: BLE001
                    pass
                return False
        self._on = name
        return True

    def rssi(self):
        try:
            return max(-128, min(127, int(self.wlan.status("rssi"))))
        except Exception:  # noqa: BLE001
            return 0

    def configured_host(self):
        return getattr(self.config, "HOG_HOST", ""), int(getattr(self.config, "HOG_PORT", PORT))

    def _broadcasts(self):
        targets = ["255.255.255.255"]
        try:
            address, mask = self.wlan.ifconfig()[:2]
            parts = [int(a) | (~int(m) & 255) for a, m in zip(address.split("."), mask.split("."))]
            targets.append(".".join(str(part) for part in parts))   # this network's own broadcast address
        except Exception:  # noqa: BLE001
            pass
        return targets

    def discover(self, port, paired_name):
        """Ask the network where hog is; (address, TCP port) or None."""
        name = paired_name.encode()
        query = b"HGP?" + name if name else b"HOG?"
        answer = b"HGP!" if name else b"HOG!"
        targets = self._broadcasts()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            try:
                sock.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_BROADCAST", 0x20), 1)
            except Exception:  # noqa: BLE001
                pass
            for _ in range(3):
                sock.settimeout(1.0)
                for target in targets:
                    try:
                        sock.sendto(query, (target, port))
                    except OSError:
                        continue
                started = self.now()
                remaining = 1000
                while remaining > 0:
                    sock.settimeout(remaining / 1000)
                    try:
                        data, peer = sock.recvfrom(64)
                    except OSError:
                        break
                    if len(data) == 6 + len(name) and data[:4] == answer and data[6:] == name:
                        tcp_port = struct.unpack("<H", data[4:6])[0]
                        if tcp_port:
                            return peer[0], tcp_port
                    remaining = 1000 - time_diff(self.now(), started)
        finally:
            sock.close()
        return None

    def open(self, target):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(8)
        try:
            sock.connect(socket.getaddrinfo(target[0], target[1])[0][-1])
        except OSError:
            sock.close()
            raise
        return sock

    # a note that survives power-off
    def load_state(self):
        try:
            with open("/state/spectrumhog.json") as file:
                state = json.loads(file.read())
        except (OSError, ValueError):
            return {}
        return state if isinstance(state, dict) else {}

    def save_state(self, state):
        import os
        try:
            os.mkdir("/state")
        except OSError:
            pass
        with open("/state/spectrumhog.json", "w") as file:
            file.write(json.dumps(state))

    def sleep(self, minutes):
        """Off until the RTC's alarm or a button. On USB power the badge cannot switch
        itself off: the wait happens here, and a reset starts the app as a wake would."""
        try:
            self.wlan.disconnect()
            self.wlan.active(False)
        except Exception:  # noqa: BLE001
            pass
        self.display.led(0)
        badger, minutes = self.badger2040, max(1, minutes)
        try:
            # Badger OS's own sleep_for() sets the alarm to the start of a
            # minute: "one minute" is then five to sixty-five seconds.
            year, month, day, hour, minute, second, weekday = badger.rtc.datetime()
            due = time.localtime(time.mktime((year, month, day, hour, minute, second, weekday, 0)) + 60 * minutes)
            badger.rtc.clear_alarm_flag()
            badger.rtc.set_alarm(due[5], due[4], due[3], due[2])
            badger.rtc.enable_alarm_interrupt(True)
        except Exception:  # noqa: BLE001 - a clock that cannot be set so: sleep as Badger OS does
            badger.sleep_for(minutes)
        else:
            badger.turn_off()
        self.machine.reset()


def main():
    Badge(Hardware()).run()


# The launcher starts an app by importing it. A bench check imports this file
# without starting it by putting "hog_badge_import_only" into sys.modules first.
if sys.implementation.name == "micropython" and "hog_badge_import_only" not in sys.modules:
    main()
