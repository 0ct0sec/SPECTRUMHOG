# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Serial client for the SPECTRUMHOG / ESPsoup / ESP-SDR line protocol.

The firmware speaks ASCII command lines over the XIAO ESP32-C5's native USB
Serial/JTAG port. Every command gets exactly one text reply line; some replies
are followed by a binary payload (CRC32, zlib polynomial). Long-running
commands (SWEEP, CSPEC, GFSK, VFM, STREAM) emit framed blocks until the host sends
any line, then finish with an "END ..." line.

Wire formats (little endian) implemented here:

  SPEC <rate> <nfft> <navg>     -> "SPEC nfft crc us t0"     + nfft x int16 (0.01 dB)
  SWEEP f0 f1 step rate nfft navg
                                 -> "SWP mhz nfft crc us"    + nfft x int16, ...,
                                    "END SWEEP steps us"
  CSPEC rate nfft navg [mode]    -> "OK CSPEC fs nfft navg mode words lines",
                                    "SPL seq t_us lines nfft mode gap crc" + lines*nfft u8 (0.5 dB),
                                    ..., "END CSPEC seq blocks lost overruns why"
  GFSK rate R kbps mode ...      -> "OK GFSK ...", "GPK seq t_us n flags rssi10 cfo dev errs crc" + n bytes,
                                    ..., "END GFSK ..."
  VFM rate D px std pol sel kbps -> "OK VFM ...", "VFL seq t_us n px gap crc tip blank st"
                                    + n x (8-byte line header + px luminance bytes), ..., "END VFM ..."
  CAPT16 n rate                  -> "DATAT n crc us t0 seq lag" + 2n x int8 (I, Q)
  SURVEY ms band [channel]       -> SPECTRUMHOG addition, see docs/operator-manual.md#c5-command-reference

Only pyserial is required.
"""
from __future__ import annotations

import binascii
import math
import random
import struct
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Iterator, Optional

import serial
import serial.tools.list_ports

RATE_HZ = {0: 80_000_000, 1: 40_000_000, 2: 20_000_000, 3: 10_000_000, 4: 8_000_000, 5: 4_000_000}
ESPRESSIF_USB = (0x303A, 0x1001)
SURVEY_CHANNELS = {
    2: tuple(range(1, 15)),
    5: tuple(range(36, 65, 4)) + tuple(range(100, 145, 4)) + tuple(range(149, 178, 4)),
}


def validate_survey(dwell_ms: int, band: int, channel: int = 0) -> None:
    """Check a passive scan request before it reaches the radio.

    Channel zero scans the selected band; a single channel needs an explicit
    band. The Wi-Fi driver may further restrict channels to its country plan.
    """
    if type(dwell_ms) is not int or not 20 <= dwell_ms <= 1500:
        raise ValueError("survey dwell must be a whole number from 20 to 1500 ms")
    if type(band) is not int or band not in (0, 2, 5):
        raise ValueError("survey band must be 0 (both), 2, or 5")
    if type(channel) is not int or channel < 0:
        raise ValueError("survey channel must be a non-negative whole number")
    if channel and (band not in SURVEY_CHANNELS or channel not in SURVEY_CHANNELS[band]):
        raise ValueError("survey channel must belong to the selected 2.4 or 5 GHz band")


def clean_text(text: str, limit: int = 32) -> str:
    """A network name as one row of single-width cells: control characters,
    combining marks and double-width glyphs would break the cell grid."""
    out = []
    for ch in str(text):
        if ch == " " or (ch.isprintable() and unicodedata.category(ch)[0] in "LNPS"
                         and unicodedata.east_asian_width(ch) not in "WF"):
            out.append(ch)
        else:
            out.append("?")
    return "".join(out).strip()[:limit]


class HogError(Exception):
    """Protocol error: an ERR reply, a CRC mismatch, or a timeout."""


class HogTimeout(HogError):
    pass


class HogProtocolError(HogError):
    """A damaged exchange whose remaining replies must be resynchronised."""


class HogCancelled(Exception):
    """Cooperative shutdown, separate from failures that need radio recovery."""


@dataclass
class DeviceInfo:
    family: str = ""
    protocol: int = 0
    mode: str = ""
    max_samples: int = 0
    caps: set = field(default_factory=set)
    limits: dict = field(default_factory=dict)
    fwopt: str = ""
    hog: str = ""

    @property
    def is_spectrumhog(self) -> bool:
        return "HOG" in self.caps


@dataclass
class Spectrum:
    """One power spectrum in 0.01 dB units (arbitrary, device-constant reference)."""
    mhz: int
    nfft: int
    rate_hz: int
    bins: bytes            # nfft x int16 LE
    elapsed_us: int = 0
    t0_us: int = 0

    def as_db(self):
        return [v / 100.0 for v in struct.unpack("<%dh" % self.nfft, self.bins)]


@dataclass
class CspecBlock:
    seq: int
    t_us: int
    lines: int
    nfft: int
    mode: int
    gap: int
    data: bytes            # lines x nfft u8, 0.5 dB steps of |X|^2 (no host offset to remove)


@dataclass
class GfskPacket:
    seq: int
    t_us: int
    flags: int
    rssi_dbfs: float
    cfo_hz: int
    dev_hz: int
    errs: int
    data: bytes

    @property
    def crc_ok(self) -> bool:
        return bool(self.flags & 1)


@dataclass(frozen=True)
class VfmLine:
    line: int              # ITU line number; zero before vertical lock
    flags: int             # SYNC, FIELD2, VBI, VLOCK, VSYNC, NTSC, FULL
    field: int             # wrapping 8-bit field counter
    t16: int               # sync edge in 1/16 us, wrapping at 32 bits
    pixels: bytes          # sync tip 0, blanking 64, white 213


@dataclass(frozen=True)
class VfmBlock:
    seq: int
    t_us: int
    px: int
    gap: int               # lost input samples (bytes on the PARLIO source)
    tip_khz: int
    blank_khz: int
    status: int            # H-lock, V-lock, NTSC, sync tip highest
    lines: tuple[VfmLine, ...]


@dataclass
class Capture:
    n: int
    rate_hz: int
    mhz: int
    iq: bytes              # I,Q interleaved in the declared datatype
    elapsed_us: int = 0
    t0_us: int = 0
    datatype: str = "ci8"  # SigMF core:datatype; "ci16_le" for 16-bit receivers
    note: str = ""         # receiver-specific context appended to the description
    channels: int = 1      # interleaved complex channels; n counts samples per channel


def find_port(*, espressif_only: bool = False) -> Optional[str]:
    """Find Espressif USB Serial/JTAG, optionally falling back to any ttyACM.

    Receiver auto-selection uses the strict match so another serial device
    cannot take priority over a connected RTL-SDR. Explicit C5 operation keeps
    the legacy fallback for boards whose USB identity is unavailable.
    """
    ports = list(serial.tools.list_ports.comports())
    for p in ports:
        if (p.vid, p.pid) == ESPRESSIF_USB:
            return p.device
    if not espressif_only:
        for p in ports:
            if "ttyACM" in p.device:
                return p.device
    return None


class C5Radio:
    """Synchronous client. One thread drives the radio; replies are read in order."""

    def __init__(self, port: Optional[str] = None, timeout: float = 3.0):
        self.port_name = port or find_port()
        if not self.port_name:
            raise HogError("no ESP32-C5 found on any ttyACM port")
        self.timeout = timeout
        self._ser: Optional[serial.Serial] = None
        self._buf = bytearray()
        self.info = DeviceInfo()
        self.mhz = 2412
        self.bytes_in = 0
        self.tickle = True          # nudge stalled replies (request/response only)
        self.tickles = 0
        self._quiet_since = None
        self._stream_kind: Optional[str] = None
        self._stream_end: Optional[tuple[str, str]] = None
        self._cspec_shape: Optional[tuple[int, int, int]] = None
        self._vfm_shape: Optional[tuple[int, int, int]] = None
        self._vfm_source: Optional[int] = None
        self.log: Callable[[str], None] = lambda s: None
        self.cancelled: Callable[[], bool] = lambda: False

    # ------------------------------------------------------------ transport
    def open(self) -> DeviceInfo:
        """Open without touching DTR/RTS (a change can reset the chip through
        the USB Serial/JTAG peripheral). If the firmware does not answer, pulse
        a reset and try again."""
        self._check_cancelled()
        self.close()
        self._ser = serial.Serial(self.port_name, 115200, timeout=0.05, write_timeout=2.0)
        self._buf.clear()
        try:
            try:
                self.sync()
            except HogError:
                self.reset()
                self.sync()
            return self.identify()
        except BaseException:
            # Failed handshakes and cancellation must release the port even
            # for callers that never reached their normal cleanup block.
            try:
                self.close()
            except OSError:
                pass
            raise

    def reset(self):
        """Hard reset through the USB Serial/JTAG DTR/RTS logic, then wait for boot."""
        self._check_cancelled()
        assert self._ser is not None
        self._ser.dtr = False
        self._ser.rts = True
        time.sleep(0.1)
        self._ser.rts = False
        deadline = time.monotonic() + 3.0
        quiet = 0
        while time.monotonic() < deadline:
            # _fill stays true until its own deadline, even when the read was
            # empty, so it cannot say that the boot banner has gone quiet.
            before = self.bytes_in
            self._fill(time.monotonic() + 0.2)
            if self.bytes_in != before:
                quiet = 0
            else:
                quiet += 1
                if quiet >= 2 and len(self._buf):
                    break
        self._buf.clear()
        self.mhz = -1

    def close(self):
        if self._ser is not None:
            try:
                try:
                    if self._stream_kind is not None:
                        self._cancel_stream()
                finally:
                    self._ser.close()
            finally:
                self._ser = None

    def _check_cancelled(self):
        if self.cancelled():
            raise HogCancelled()

    def _cancel_stream(self):
        """Best-effort STOP during shutdown, without a flush or END wait."""
        self._stream_kind = None
        if self._ser is None:
            return
        previous_timeout = self._ser.write_timeout
        try:
            self._ser.write_timeout = 0.1
            self._ser.write(b"STOP\n")
        except OSError:
            pass
        finally:
            try:
                self._ser.write_timeout = previous_timeout
            except OSError:
                pass

    def _fill(self, deadline: float) -> bool:
        self._check_cancelled()
        assert self._ser is not None
        chunk = self._ser.read(max(1, self._ser.in_waiting or 1))
        self._check_cancelled()
        if chunk:
            self._buf += chunk
            self.bytes_in += len(chunk)
            self._quiet_since = None
            return True
        now = time.monotonic()
        if self.tickle and self._quiet_since is None:
            self._quiet_since = now
        elif self.tickle and now - self._quiet_since > 0.15:
            # a reply that stopped mid-way: nudge the link (the firmware ignores a bare CR)
            try:
                self._ser.write(b"\r")
                self.tickles += 1
            except serial.SerialTimeoutException:
                pass
            self._quiet_since = now
        return now < deadline

    def read_line(self, timeout: Optional[float] = None) -> str:
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while True:
            self._check_cancelled()
            nl = self._buf.find(b"\n")
            if nl >= 0:
                line = bytes(self._buf[:nl])
                del self._buf[: nl + 1]
                return line.decode("utf-8", "replace").rstrip("\r")
            if time.monotonic() >= deadline or not self._fill(deadline):
                raise HogTimeout("timeout waiting for a reply line (buffer %d bytes)" % len(self._buf))

    def read_exact(self, n: int, timeout: Optional[float] = None) -> bytes:
        self._check_cancelled()
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while len(self._buf) < n:
            if time.monotonic() >= deadline or not self._fill(deadline):
                raise HogTimeout("timeout waiting for %d payload bytes (have %d)" % (n, len(self._buf)))
        data = bytes(self._buf[:n])
        del self._buf[:n]
        return data

    def write_line(self, line: str):
        self._check_cancelled()
        assert self._ser is not None
        self.log("> " + line)
        self._ser.write((line + "\n").encode("ascii"))
        self._ser.flush()

    def sync(self, tries: int = 4):
        """Stop any running stream and resynchronise on an echoed nonce. The
        same nonce is reused for every attempt so a late echo still matches."""
        self._stream_kind = None
        self._stream_end = None
        self._cspec_shape = None
        self._vfm_shape = None
        self._vfm_source = None
        # Attaching to a running board does not reset its tuning. The next
        # frequency command must establish it even when it matches boot's
        # default or this client's last cached value.
        self.mhz = -1
        self.tickle = True
        self._quiet_since = None
        nonce = random.randrange(1, 1 << 31)
        want = "SYNC %d" % nonce
        for attempt in range(tries):
            self.write_line(want)
            deadline = time.monotonic() + 0.6 + 0.4 * attempt
            while time.monotonic() < deadline:
                try:
                    line = self.read_line(timeout=0.25)
                except HogTimeout:
                    continue
                if line == want:
                    # drain anything still queued (stale replies, boot banner)
                    drain_deadline = time.monotonic() + 0.2
                    while time.monotonic() < drain_deadline and self._fill(drain_deadline):
                        pass
                    self._buf.clear()
                    return
        raise HogError("no SYNC echo from %s: wrong firmware or port busy" % self.port_name)

    def cmd(self, line: str, timeout: Optional[float] = None) -> str:
        """Send one command, return its reply line; ERR replies raise."""
        if self._stream_kind is not None:
            raise HogError("stop %s before sending a command" % self._stream_kind)
        self.write_line(line)
        reply = self.read_line(timeout)
        self.log("< " + reply)
        if reply.startswith("ERR"):
            raise HogError("%s -> %s" % (line, reply))
        return reply

    def _expect_ok(self, line: str):
        reply = self.cmd(line)
        if reply != "OK":
            raise HogProtocolError("unexpected %s reply: %s" % (line.split()[0], reply))

    def _payload(self, size: int, crc_hex: str, timeout: Optional[float] = None) -> bytes:
        try:
            crc = int(crc_hex, 16)
            if not 0 <= crc <= 0xFFFFFFFF or not 0 <= size <= 1 << 20:
                raise ValueError
        except ValueError:
            raise HogProtocolError("invalid payload size or CRC") from None
        data = self.read_exact(size, timeout)
        if binascii.crc32(data) & 0xFFFFFFFF != crc:
            raise HogProtocolError("CRC mismatch on %d-byte payload" % size)
        return data

    # ------------------------------------------------------------ identity
    def identify(self) -> DeviceInfo:
        info = DeviceInfo()
        line = self.cmd("INFO")
        parts = line.split()
        try:
            if len(parts) < 4:
                raise ValueError
            info.family, info.protocol, info.mode, info.max_samples = parts[0], int(parts[1]), parts[2], int(parts[3])
            if info.protocol < 1 or info.max_samples < 1:
                raise ValueError
        except ValueError:
            raise HogProtocolError("unexpected INFO reply: " + line) from None
        line = self.cmd("CAPS")
        parts = line.split()
        if not parts or parts[0] != "CAPS":
            raise HogProtocolError("unexpected CAPS reply: " + line)
        info.caps = set(parts[1:])
        lim = self.cmd("LIMITS?")
        import json
        try:
            if not lim.startswith("LIMITS "):
                raise ValueError
            info.limits = json.loads(lim[7:])
            if not isinstance(info.limits, dict):
                raise ValueError
        except (ValueError, RecursionError):
            raise HogProtocolError("unexpected LIMITS reply: " + lim) from None
        for capability, field in (("FWOPT", "fwopt"), ("HOG", "hog")):
            if capability in info.caps:
                line = self.cmd(capability + "?")
                parts = line.split()
                if len(parts) < 2 or parts[0] != capability:
                    raise HogProtocolError("unexpected %s reply: %s" % (capability, line))
                setattr(info, field, line)
        self.info = info
        return info

    # ------------------------------------------------------------ receiver settings
    def set_freq(self, mhz: int):
        mhz = int(mhz)
        if mhz != self.mhz:
            # The radio may retune before an acknowledgement is lost. Neither
            # the old frequency nor the request is certain until OK arrives.
            self.mhz = -1
            self._expect_ok("FREQ %d" % mhz)
            self.mhz = mhz

    def set_freq_khz(self, khz: int):
        self.mhz = -1
        self._expect_ok("FREQK %d" % khz)
        self.mhz = khz / 1000.0

    def gain_hardware(self):
        self._expect_ok("GAIN HARDWARE")

    def gain_manual(self, index: int):
        self._expect_ok("GAIN MANUAL %d" % index)

    def bandwidth(self, mhz: int):
        self._expect_ok("BANDWIDTH %d" % mhz)

    def temperature(self) -> Optional[float]:
        if "TEMP" not in self.info.caps:
            return None
        line = self.cmd("TEMP?")
        p = line.split()
        try:
            if len(p) != 2 or p[0] != "TEMP":
                raise ValueError
            value = float(p[1])
            if not math.isfinite(value):
                raise ValueError
        except ValueError:
            raise HogProtocolError("unexpected TEMP reply: " + line) from None
        return value

    # ------------------------------------------------------------ snapshots
    def spec(self, rate: int, nfft: int, navg: int) -> Spectrum:
        head = self.cmd("SPEC %d %d %d" % (rate, nfft, navg))
        p = head.split()
        try:
            if len(p) < 4 or p[0] != "SPEC":
                raise ValueError
            n, elapsed = int(p[1]), int(p[3])
            t0 = int(p[4]) if len(p) > 4 else 0
            if n != nfft or n <= 0 or elapsed < 0 or t0 < 0:
                raise ValueError
        except ValueError:
            raise HogProtocolError("unexpected SPEC reply: " + head) from None
        bins = self._payload(n * 2, p[2])
        return Spectrum(self.mhz, n, RATE_HZ[rate], bins, elapsed, t0)

    def sweep(self, f0: int, f1: int, step: int, rate: int, nfft: int, navg: int,
              on_step: Optional[Callable[[Spectrum], None]] = None) -> list:
        """Device-side panorama: one spectrum per step from f0 to f1 (MHz)."""
        if self._stream_kind is not None:
            raise HogError("stop %s before starting a sweep" % self._stream_kind)
        self.write_line("SWEEP %d %d %d %d %d %d" % (f0, f1, step, rate, nfft, navg))
        out = []
        completed = False
        # The sweep stops on any byte, so no nudging until it has ended; the
        # flag must come back even when the sweep fails part way.
        self.tickle = False
        try:
            while True:
                line = self.read_line()
                p = line.split()
                if not p:
                    continue
                if p[0] == "SWP":
                    try:
                        if len(p) != 5:
                            raise ValueError
                        mhz, n, elapsed = int(p[1]), int(p[2]), int(p[4])
                        if n != nfft or mhz != f0 + len(out) * step or mhz > f1 or elapsed < 0:
                            raise ValueError
                    except ValueError:
                        raise HogProtocolError("unexpected SWEEP frame: " + line) from None
                    bins = self._payload(n * 2, p[3])
                    s = Spectrum(mhz, n, RATE_HZ[rate], bins, elapsed)
                    out.append(s)
                    if on_step:
                        on_step(s)
                elif p[0] == "END":
                    try:
                        if len(p) != 4 or p[1] != "SWEEP" or int(p[2]) != len(out) or int(p[3]) < 0:
                            raise ValueError
                    except ValueError:
                        raise HogProtocolError("unexpected SWEEP completion: " + line) from None
                    completed = True
                    break
                elif p[0] == "ERR":
                    raise HogError("SWEEP -> " + line)
                else:
                    raise HogProtocolError("unexpected line during SWEEP: " + line)
        finally:
            self.tickle = True
            # A failed step can retune before emitting its error, so the last
            # delivered spectrum is only authoritative after a complete sweep.
            self.mhz = out[-1].mhz if completed and out else -1
        return out

    def capture(self, n: int, rate: int) -> Capture:
        """Timestamped 8-bit I/Q snapshot (CAPT16, falls back to CAP16)."""
        timestamped = "CAPT" in self.info.caps
        head = self.cmd(("CAPT16" if timestamped else "CAP16") + " %d %d" % (n, rate))
        p = head.split()
        try:
            if len(p) < (5 if timestamped else 4) or p[0] != ("DATAT" if timestamped else "DATA"):
                raise ValueError
            count, elapsed = int(p[1]), int(p[3])
            t0 = int(p[4]) if timestamped else 0
            if count != n or count <= 0 or elapsed < 0 or t0 < 0:
                raise ValueError
        except ValueError:
            raise HogProtocolError("unexpected capture reply: " + head) from None
        data = self._payload(n * 2, p[2])
        return Capture(n, RATE_HZ[rate], self.mhz, data, elapsed, t0)

    # ------------------------------------------------------------ streams
    def _start_stream(self, line: str, kind: str, fields: tuple[str, ...]) -> dict:
        """Keep request/reply nudges out of a stream, including its startup."""
        if self._stream_kind is not None:
            raise HogError("stop %s before starting %s" % (self._stream_kind, kind))
        self.tickle = False
        self._quiet_since = None
        self._stream_kind = kind
        self._stream_end = None
        self._cspec_shape = None
        self._vfm_shape = None
        self.write_line(line)
        head = self.read_line()
        self.log("< " + head)
        if head.startswith("ERR"):
            # An explicit rejection never entered the stream. A timeout or
            # damaged OK is ambiguous: leave it active so stop() can drain it.
            self._stream_kind = None
            self.tickle = True
            self._quiet_since = None
            raise HogError("%s -> %s" % (line, head))
        p = head.split()
        if p[:2] != ["OK", kind] or len(p) < len(fields) + 2:
            raise HogProtocolError("unexpected %s reply: %s" % (kind, head))
        try:
            header = {key: int(value) for key, value in zip(fields, p[2:])}
        except ValueError:
            raise HogProtocolError("unexpected %s reply: %s" % (kind, head)) from None
        return dict(header, mhz=self.mhz)

    def _finish_stream(self, kind: str, line: str):
        self._stream_kind = None
        self._stream_end = (kind, line)
        self.tickle = True
        self._quiet_since = None

    def _stop_stream(self, end_token: str, frame_reader: Callable[[list], object], timeout: float = 5.0):
        """Send a stop line, then consume frames until the END line."""
        if self._stream_end is not None and self._stream_end[0] == end_token:
            return self._stream_end[1]
        if self._stream_kind is None:
            return ""
        if self._stream_kind != end_token:
            raise HogError("cannot stop %s while %s is running" % (end_token, self._stream_kind))
        try:
            self.write_line("STOP")
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    line = self.read_line(timeout=1.0)
                except HogTimeout:
                    continue
                p = line.split()
                if not p:
                    continue
                if p[0] == "END":
                    if len(p) < 2 or p[1] != end_token:
                        raise HogProtocolError("unexpected %s completion: %s" % (end_token, line))
                    self._finish_stream(end_token, line)
                    if p[-1] in ("stalled", "capture_error"):
                        # The firmware had already left the stream, so this
                        # STOP landed in the command loop and its ERR is still
                        # queued in front of the next reply.
                        self._discard_late_stop_reply()
                    return line
                # Once a frame header has declared a binary payload, a
                # timeout leaves us inside that payload. Its remaining bytes
                # cannot be searched for an END line; the link needs resync.
                if frame_reader(p) is None:
                    # An unknown header may precede binary data. Searching
                    # past it could promote payload bytes to an END reply.
                    raise HogProtocolError("unexpected line while stopping %s: %s" % (end_token, line))
            raise HogTimeout("no END %s after STOP" % end_token)
        except HogCancelled:
            self._cancel_stream()
            raise
        finally:
            self._stream_kind = None
            self.tickle = True
            self._quiet_since = None

    def _discard_late_stop_reply(self):
        try:
            extra = self.read_line(timeout=0.2)
        except HogTimeout:
            return
        if extra.startswith("ERR"):
            self.log("< " + extra)
            return
        self._buf[:0] = extra.encode("utf-8", "replace") + b"\n"

    def cspec_start(self, rate: int, nfft: int, navg: int, mode: int = 1, stride: int = 1) -> dict:
        header = self._start_stream("CSPEC %d %d %d %d %d" % (rate, nfft, navg, mode, stride),
                                    "CSPEC", ("fs", "nfft", "navg", "mode", "words", "lines"))
        if (min(nfft, navg, stride, header["words"], header["lines"]) <= 0
                or header["fs"] != RATE_HZ.get(rate)
                or (header["nfft"], header["navg"], header["mode"]) != (nfft, navg, mode)
                or header["lines"] != header["words"] // (nfft * navg * stride)):
            raise HogProtocolError("unexpected CSPEC configuration: %s" % header)
        self._cspec_shape = (header["lines"], nfft, mode)
        return header

    def _cspec_frame(self, p: list) -> Optional[CspecBlock]:
        if p[0] != "SPL":
            return None
        try:
            if len(p) != 8:
                raise ValueError
            seq, t_us, lines, nfft, mode, gap = (int(x) for x in p[1:7])
            if min(seq, t_us, gap) < 0 or lines <= 0 or nfft <= 0 or mode not in (0, 1, 2):
                raise ValueError
            if self._cspec_shape is not None and (lines, nfft, mode) != self._cspec_shape:
                raise ValueError
        except ValueError:
            raise HogProtocolError("unexpected CSPEC frame: " + " ".join(p)) from None
        per_line = nfft * (2 if mode == 2 else 1)
        data = self._payload(lines * per_line, p[7])
        return CspecBlock(seq, t_us, lines, nfft, mode, gap, data)

    def cspec_iter(self, timeout: float = 2.0) -> Iterator[CspecBlock]:
        """Yield blocks until the caller stops iterating (then call cspec_stop)."""
        while True:
            line = self.read_line(timeout)
            p = line.split()
            if not p:
                continue
            if p[0] == "END":
                if len(p) < 2 or p[1] != "CSPEC":
                    raise HogProtocolError("unexpected line during CSPEC: " + line)
                self._finish_stream("CSPEC", line)
                return
            if p[0] == "ERR":
                raise HogError("CSPEC -> " + line)
            blk = self._cspec_frame(p)
            if blk is None:
                raise HogProtocolError("unexpected line during CSPEC: " + line)
            yield blk

    def cspec_stop(self) -> str:
        return self._stop_stream("CSPEC", self._cspec_frame)

    def gfsk_start(self, rate: int = 4, R: int = 2, kbps: int = 1000, mode: int = 0, length: int = 64,
                   sync_hex: str = "8E89BED6", nbits: int = 32, maxerr: int = 1, chan: int = -1,
                   okonly: int = 0) -> dict:
        """BLE 1 Mbit catcher by default: 8 MS/s decimated by 2, access address 8E89BED6."""
        if chan < 0:
            chan = {2402: 37, 2426: 38, 2480: 39}.get(self.mhz, 37)
        return self._start_stream("GFSK %d %d %d %d %d %s %d %d %d %d" % (rate, R, kbps, mode, length, sync_hex, nbits, maxerr, chan, okonly),
                                  "GFSK", ("fin", "R", "fout", "sps", "mode"))

    def _gfsk_frame(self, p: list) -> Optional[GfskPacket]:
        if p[0] != "GPK":
            return None
        try:
            if len(p) != 10:
                raise ValueError
            seq, t_us, n, flags, rssi10, cfo, dev, errs = (int(x) for x in p[1:9])
            if min(seq, t_us, n, flags, errs) < 0 or n > 255:
                raise ValueError
            # rssi10 is an int16 and the offsets are int32. A longer integer
            # cannot be a level, and dividing it overflows the float conversion.
            if not -32768 <= rssi10 <= 32767 or any(not -0x80000000 <= value <= 0x7FFFFFFF for value in (cfo, dev)):
                raise ValueError
            rssi = rssi10 / 10.0
        except (ValueError, OverflowError):
            raise HogProtocolError("unexpected GFSK frame: " + " ".join(p)) from None
        data = self._payload(n, p[9])
        return GfskPacket(seq, t_us, flags, rssi, cfo, dev, errs, data)

    def gfsk_iter(self, timeout: float = 2.0,
                  on_idle: Optional[Callable[[], bool]] = None) -> Iterator[GfskPacket]:
        """Yield packets; on_idle may return True to stop a quiet receiver.

        Only an empty wait is idle. A partial header or payload timeout still
        raises, since the next command needs a complete frame boundary.
        """
        while True:
            try:
                line = self.read_line(timeout)
            except HogTimeout:
                if on_idle is None or self._buf:
                    raise
                if on_idle():
                    return
                continue
            p = line.split()
            if not p:
                continue
            if p[0] == "END":
                if len(p) < 2 or p[1] != "GFSK":
                    raise HogProtocolError("unexpected line during GFSK: " + line)
                self._finish_stream("GFSK", line)
                return
            if p[0] == "ERR":
                raise HogError("GFSK -> " + line)
            pkt = self._gfsk_frame(p)
            if pkt is None:
                raise HogProtocolError("unexpected line during GFSK: " + line)
            yield pkt

    def gfsk_stop(self) -> str:
        return self._stop_stream("GFSK", self._gfsk_frame)

    def vfm_source(self, source: int) -> None:
        """Select dump (0) or PARLIO (1); PARLIO also drives the capture pads."""
        if type(source) is not int or source not in (0, 1):
            raise HogError("VFM source must be 0 (dump) or 1 (PARLIO)")
        if "PARLIO" not in self.info.caps:
            raise HogError("firmware has no PARLIO source selection")
        self._vfm_source = None
        self._expect_ok("VFMSRC %d" % source)
        self._vfm_source = source

    def vfm_start(self, rate: int = 2, px: int = 96, std: int = 0, pol: int = 0,
                  *, D: int = 0, sel: int = 1, kbps: int = 800) -> dict:
        """Start monochrome PAL/NTSC lines; zero standard/polarity is automatic.

        Pixels cover the active picture unless sel bit 1 requests whole lines.
        The caller owns tuning, gain, bandwidth and the source selection.
        """
        values = (rate, px, std, pol, D, sel, kbps)
        if (any(type(value) is not int for value in values) or rate not in (2, 3)
                or not 16 <= px <= 256 or std not in (0, 1, 2) or pol not in (0, 1, 2)
                or D not in (0, 1, 2, 4) or D > RATE_HZ[rate] // 5_000_000
                or sel not in (0, 1, 2, 3) or not 0 <= kbps <= 850):
            raise HogError("invalid VFM rate, pixels, standard, polarity or USB budget")
        header = self._start_stream("VFM %d %d %d %d %d %d %d" % (rate, D, px, std, pol, sel, kbps),
                                    "VFM", ("fin", "D", "px", "std", "pol", "sel", "rate_Bps", "words"))
        # PARLIO always reports the 20 MS/s discriminator scale, even when
        # rate=3 was requested. Source zero uses the requested dump rate.
        valid_fin = {RATE_HZ[rate]}
        if self._vfm_source == 1:
            valid_fin = {20_000_000}
        elif self._vfm_source is None and "PARLIO" in self.info.caps:
            valid_fin.add(20_000_000)
        expected_d = D or (2 if header["fin"] == 20_000_000 else 1)
        if (header["fin"] not in valid_fin or header["D"] != expected_d
                or (header["px"], header["std"], header["pol"], header["sel"], header["rate_Bps"])
                != (px, std, {0: 0, 1: 2, 2: 1}[pol], sel, kbps * 1000)
                or not 1 <= header["words"] <= 65536):
            raise HogProtocolError("unexpected VFM configuration: %s" % header)
        self._vfm_shape = (px, std, sel)
        return header

    def _vfm_frame(self, p: list) -> VfmBlock:
        try:
            if len(p) != 10 or p[0] != "VFL":
                raise ValueError
            seq, t_us, n, px, gap = (int(x) for x in p[1:6])
            tip, blank, status = (int(x) for x in p[7:10])
            if (not 0 <= seq <= 0xFFFFFFFF or not 0 <= t_us <= 0x7FFFFFFFFFFFFFFF
                    or not 0 <= gap <= 0xFFFFFFFF or not 0 <= n <= 256
                    or not 16 <= px <= 256 or not 0 <= status <= 15
                    or any(not -0x80000000 <= x <= 0x7FFFFFFF for x in (tip, blank))):
                raise ValueError
            if self._vfm_shape is not None and px != self._vfm_shape[0]:
                raise ValueError
        except ValueError:
            raise HogProtocolError("unexpected VFM frame: " + " ".join(p)) from None
        data = self._payload(n * (8 + px), p[6])
        lines = []
        for offset in range(0, len(data), 8 + px):
            number, flags, field_count, t16 = struct.unpack_from("<HBBI", data, offset)
            ntsc = bool(flags & 32)
            if (flags & ~127 or not 0 <= number <= (525 if ntsc else 625)
                    or bool(number) != bool(flags & 8)
                    or (not flags & 8 and flags & (2 | 4 | 16))):
                raise HogProtocolError("invalid VFM line header")
            if self._vfm_shape is not None:
                _, standard, selection = self._vfm_shape
                if ((standard and ntsc != (standard == 2))
                        or bool(flags & 64) != bool(selection & 2)
                        or (selection & 1 and flags & 4)):
                    raise HogProtocolError("VFM line does not match the requested format")
            lines.append(VfmLine(number, flags, field_count, t16, data[offset + 8:offset + 8 + px]))
        return VfmBlock(seq, t_us, px, gap, tip, blank, status, tuple(lines))

    def vfm_iter(self, timeout: float = 0.5,
                 on_idle: Optional[Callable[[], bool]] = None) -> Iterator[VfmBlock]:
        """Yield CRC-checked line blocks, including zero-line lock telemetry.

        Only a wholly empty timeout may yield to on_idle. A partial header
        or payload must recover the link before another command can run.
        """
        while True:
            try:
                line = self.read_line(timeout)
            except HogTimeout:
                if on_idle is None or self._buf:
                    raise
                if on_idle():
                    return
                continue
            p = line.split()
            if not p:
                continue
            if p[0] == "END":
                if len(p) < 2 or p[1] != "VFM":
                    raise HogProtocolError("unexpected line during VFM: " + line)
                self._finish_stream("VFM", line)
                return
            if p[0] == "ERR":
                raise HogError("VFM -> " + line)
            yield self._vfm_frame(p)

    def vfm_stop(self) -> str:
        return self._stop_stream("VFM", self._vfm_frame)

    # ------------------------------------------------------------ SPECTRUMHOG additions
    def hog_status(self) -> dict:
        """Firmware uptime, heap health and user LED state, when advertised."""
        if "HOGSTAT" not in self.info.caps:
            raise HogError("firmware has no HOGSTAT command")
        if self._stream_kind is not None:
            raise HogError("stop %s before querying radio status" % self._stream_kind)
        line = self.cmd("HOGSTAT?")
        parts = line.split()
        required = {"uptime_ms", "heap", "min_heap", "largest", "led"}
        try:
            if not parts or parts[0] != "HOGSTAT" or len(parts) % 2 != 1:
                raise ValueError
            keys, values = parts[1::2], parts[2::2]
            if len(set(keys)) != len(keys):
                raise ValueError
            status = dict(zip(keys, (int(value) for value in values)))
            if not required <= status.keys() or any(value < 0 for value in status.values()):
                raise ValueError
            if status["led"] not in (0, 1):
                raise ValueError
        except ValueError:
            raise HogProtocolError("unexpected HOGSTAT reply: " + line) from None
        return status

    def led(self, on: bool) -> None:
        """Set the XIAO user LED without changing receiver settings."""
        if "LED" not in self.info.caps:
            raise HogError("firmware has no LED command")
        if type(on) not in (bool, int) or on not in (0, 1):
            raise HogError("LED state must be 0 or 1")
        if self._stream_kind is not None:
            raise HogError("stop %s before setting the LED" % self._stream_kind)
        reply = self.cmd("LED %d" % on)
        if reply != "OK":
            raise HogProtocolError("unexpected LED reply: " + reply)

    def survey(self, dwell_ms: int = 120, band: int = 0, on_line: Optional[Callable[[str], None]] = None,
               *, channel: int = 0) -> dict:
        """Wi-Fi beacon survey (firmware addition). band: 0 both, 2 or 5.

        channel=0 scans the band; a nonzero channel requires SURVEYCHAN.
        The firmware sends one SVA line per access point. An SVC channel
        line is accepted if one shows up.

        Returns {"channels": [(chan, mhz, frames, max_rssi, noise)], "aps": [(bssid, mhz, rssi, width, ssid)]}.
        """
        try:
            validate_survey(dwell_ms, band, channel)
        except ValueError as exc:
            raise HogError(str(exc)) from None
        if "HOG" not in self.info.caps and "SURVEY" not in self.info.caps:
            raise HogError("firmware has no SURVEY command")
        if channel and "SURVEYCHAN" not in self.info.caps:
            raise HogError("firmware has no single-channel survey; update it or select all channels")
        if self._stream_kind is not None:
            raise HogError("stop %s before starting a survey" % self._stream_kind)
        command = "SURVEY %d %d" % (dwell_ms, band)
        if channel:
            command += " %d" % channel
        previous_tickle = self.tickle
        self.tickle = False
        self._quiet_since = None
        res = {"channels": [], "aps": []}
        # The firmware scans every channel before the first line. A both-band
        # passive scan at 120 ms/channel measured 5.1 s on the bench, so a
        # 3 s read gives up while the radio is still on the air.
        channel_count = 1 if channel else 14 if band == 2 else 48
        scan_s = dwell_ms / 1000.0 * channel_count + 4.0
        deadline = time.monotonic() + scan_s + 5.0
        first = True
        try:
            self.write_line(command)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HogTimeout("SURVEY ended without END SURVEY")
                line = self.read_line(timeout=min(remaining, scan_s if first else 3.0))
                first = False
                if on_line:
                    on_line(line)
                # SVA bssid mhz rssi width ssid: five fields, then the name,
                # which may itself contain spaces.
                p = line.split(maxsplit=5)
                if not p:
                    continue
                if p[0] == "END":
                    try:
                        if len(p) != 4 or p[1] != "SURVEY":
                            raise ValueError
                        count, elapsed_us = int(p[2]), int(p[3])
                        if count != len(res["aps"]) or elapsed_us < 0:
                            raise ValueError
                    except ValueError:
                        raise HogProtocolError("unexpected SURVEY completion: " + line) from None
                    return res
                if p[0] == "ERR":
                    raise HogError("SURVEY -> " + line)
                # A network name is 32 arbitrary bytes; one with a newline in
                # it leaves a broken line behind, which is not worth a crash.
                try:
                    if p[0] == "SVC":
                        res["channels"].append((int(p[1]), int(p[2]), int(p[3]), int(p[4]), int(p[5])))
                    elif p[0] == "SVA":
                        ssid = clean_text(p[5]) if len(p) > 5 else ""
                        res["aps"].append((p[1], int(p[2]), int(p[3]), int(p[4]), ssid))
                except (ValueError, IndexError):
                    self.log("! survey line skipped: " + line)
        finally:
            self.tickle = previous_tickle
            self._quiet_since = None
            self.mhz = -1   # the survey retunes through the Wi-Fi driver; force a FREQ next time
