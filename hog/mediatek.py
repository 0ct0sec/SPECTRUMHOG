# SPDX-License-Identifier: GPL-3.0-or-later
"""Strict, experimental MT7921 RAW80 snapshots; never open a streaming driver.

The IQB2 layout is from Mtk79ICAP commit 358cd7fbd359f07c1db86c8ff9022c9658b46816.
Only the repository's snapshot-only ABI is accepted. Each trigger has its own
capture generation. Missing, repeated or overlapping blocks invalidate the
whole capture. The firmware closes a dump with one empty record per ring
block (measured on the board on 2026-11-09: payload-free, format, ring-size
and follow bits clear, cursor 0, the sequence number after the last block,
sometimes with producer-defined bit 15 set); those are accepted after full
coverage, a late one from an earlier generation is skipped, and nothing else
may follow the ring. RAW80 carries two lanes of
signed 14-bit I/Q; one selected lane is exported as CS16, without adopting
the ESP32's Q inversion.

No coverage is certified by this module. A route must be separately validated
on its adapter before automatic selection is enabled; explicit ``--radio
mediatek`` is the operator's admission of the route for one session. Levels are uncalibrated
14-bit dBFS. Snapshot timestamps are MCU submission ticks, not an RF clock or
a promise of continuity between captures. A saved capture is exactly one
frozen ring (8192 samples of one lane, about 102 microseconds) as CS16; there
is no continuous recording.
"""
from __future__ import annotations

from dataclasses import dataclass
import fcntl
import math
import os
from pathlib import Path
import re
import select
import stat
import struct
import time

import numpy as np

from .proto import Capture, DeviceInfo, HogCancelled, HogError, HogProtocolError, HogTimeout, Spectrum
from .radios import RadioProfile

SAMPLE_RATE_HZ = 80_003_200
MAX_RING_BYTES = 262144
RING_BYTES = (16384, 32768, 65536, 131072, 262144)
IQB2 = struct.Struct("<IHHIIIIII")
META = struct.Struct("<IIIII")
TUNE = struct.Struct("=IIII")
IQB2_MAGIC = 0x32425149
META_MAGIC = 0x31504E53
# Linux asm-generic ioctl encoding (the supported ARM64 uConsole ABI).
IOC_TUNE = 0xC0107101
IOC_SNAPSHOT = 0x80107105
IOC_STOP = 0x00007106

# A panorama stitches fifteen 60 MHz tiles from 80 MHz snapshots, so the
# analog passband edges of each capture stay out of the displayed span. Tiles
# are centred on the 5 MHz tuning grid; the span ends where the last tile does.
PANORAMA_STEP_MHZ = 60
MAX_SWEEP_STEPS = 64
MEDIATEK_PROFILE = RadioProfile(
    key="mediatek",
    bands={"5": {"name": "5 GHz", "f0": 5035, "f1": 5935,
                  "centres": (5065, 5905, PANORAMA_STEP_MHZ), "rate": 0, "nfft": 1024, "navg": 4}},
    rates={0: SAMPLE_RATE_HZ}, rx_windows=((5035, 5965),), bandwidths=(0,),
    default_band="5", tune_step=5.0, frequency_digits=3, modes=("PANO", "LIVE"),
    continuous=False, live_period_s=0.2,
    capture_description="SPECTRUMHOG capture from AC1200 MT7921 RAW80 (one frozen snapshot, signed 14-bit "
                        "I/Q in 16-bit words, standard orientation, uncalibrated level under AGC)",
    capture_samples=8192,
    snapshot_samples=8192, fft_bin_centres=True,
    level_reference="uncalibrated 14-bit dBFS", raw_capture=True, gain_control=False,
    tune_grid_mhz=5.0,
)
PROFILE = MEDIATEK_PROFILE


@dataclass(frozen=True)
class Snapshot:
    """One complete frozen ring; iq is little-endian CS16 with 14 valid bits."""

    generation: int
    capture_id: int
    frequency_khz: int
    sample_rate_hz: int
    stop_word: int
    ring_bytes: int
    lane: int
    iq: bytes
    t0_us: int
    elapsed_us: int = 0
    sample_format: str = "ci16_le"
    valid_bits: int = 14

    @property
    def samples(self):
        return len(self.iq) // 4

    @property
    def duration_s(self):
        return self.samples / self.sample_rate_hz


class SnapshotAssembler:
    """Assemble exactly one generation, fail closed on any malformed record.

    The META sequence identifies the capture for diagnostics; the fresh driver
    generation returned by SNAP is the authority tying data to this request.
    Byte coverage is checked independently of sequence numbers. Repeated bytes
    cannot substitute for missing parts of the ring, even with fresh sequences.
    """

    def __init__(self, generation, frequency_khz, *, lane=0, sample_rate_hz=SAMPLE_RATE_HZ):
        if type(generation) is not int or not 0 <= generation <= 0xFFFFFFFF:
            raise ValueError("snapshot generation must be uint32")
        if type(frequency_khz) is not int or not 5035000 <= frequency_khz <= 5965000:
            raise ValueError("snapshot frequency is outside the RAW80 code range")
        if type(lane) is not int or lane not in (0, 1):
            raise ValueError("snapshot lane must be 0 or 1")
        if type(sample_rate_hz) is not int or sample_rate_hz <= 0:
            raise ValueError("snapshot sample rate must be a positive integer")
        self.generation = generation
        self.frequency_khz = frequency_khz
        self.lane = lane
        self.sample_rate_hz = sample_rate_hz
        self._input = bytearray()
        self._ring = None
        self._coverage = None
        self._have = 0
        self._next_seq = None
        self._tick = None
        self._broken = False
        self._snapshot = None
        self.stale_records = 0
        self.end_record_flags = 0   # OR of producer-defined bits seen on end records

    def _fail(self, message):
        self._broken = True
        self._input.clear()
        self._snapshot = None
        raise HogProtocolError("MediaTek snapshot: " + message)

    def feed(self, data):
        if self._broken:
            raise HogProtocolError("MediaTek snapshot assembler is invalid; start a new capture")
        # Keep memory bounded even when a driver or fixture reports bogus
        # lengths: metadata, one header per ring block and one per end record.
        if len(self._input) + len(data) > MAX_RING_BYTES + 130 * IQB2.size + META.size:
            self._fail("oversized record input")
        self._input.extend(data)
        while len(self._input) >= IQB2.size:
            magic, version, size, length, seq, cursor, flags, generation, tick = IQB2.unpack_from(self._input)
            if magic != IQB2_MAGIC or version != 1 or size != IQB2.size:
                self._fail("invalid IQB2 header")
            # End records are payload-free, with format, ring-size and follow
            # bits clear; bits above them are producer-defined (0x8000 was
            # seen on the board) and only recorded for diagnostics.
            end_record = not length and not flags & 0xFF and not cursor
            if (end_record and generation != self.generation
                    and 0 < (self.generation - generation) & 0xFFFFFFFF < 0x80000000):
                # An end record of an earlier generation delivered late: the
                # host stops reading at full coverage while the firmware is
                # still closing that dump, and the driver's two delivery paths
                # can reorder it into this capture. It carries no samples and
                # cannot alter a covered ring, so it is counted and skipped.
                self.stale_records += 1
                self.end_record_flags |= flags
                del self._input[:size]
                continue
            if self._snapshot is not None:
                # Only the firmware's end records may follow a complete ring.
                # A late block, another generation or any payload means the
                # stream is confused, and the capture is not trusted.
                if not end_record or generation != self.generation or seq != self._next_seq:
                    self._fail("unexpected record after the completed ring (generation %d, length %d, flags %#x, "
                               "cursor %d, seq %d, expected seq %d)" % (generation, length, flags, cursor, seq,
                                                                        self._next_seq))
                self.end_record_flags |= flags
                del self._input[:size]
                continue
            fmt = flags >> 4 & 15
            ring_code = flags >> 1 & 7
            if flags & ~0xFE or ring_code > 4 or fmt not in (4, 15):
                self._fail("unsupported format, flags or ring size")
            if length <= 0 or length > MAX_RING_BYTES or length % 4:
                self._fail("invalid payload length")
            if fmt == 15 and length != META.size:
                self._fail("invalid metadata length")
            if generation != self.generation:
                self._fail("capture generation mismatch")
            if len(self._input) < size + length:
                return
            payload = bytes(self._input[size:size + length])
            del self._input[:size + length]
            ring = 16384 << ring_code
            if fmt == 15:
                if self._ring is not None or length != META.size:
                    self._fail("duplicate or malformed metadata")
                magic, stop, frequency, bandwidth, meta_ring = META.unpack(payload)
                if (magic != META_MAGIC or meta_ring != ring or bandwidth != 80
                        or frequency != self.frequency_khz or stop >= ring // 4
                        or cursor != stop or tick != 0):
                    self._fail("invalid stop pointer, tuning or metadata")
                self._capture_id, self._stop = seq, stop
                self._ring = bytearray(ring)
                self._coverage = bytearray(ring // 16)
            else:
                if self._ring is None:
                    self._fail("RAW80 block before metadata")
                if (ring != len(self._ring) or cursor >= ring or cursor % 16
                        or length % 16 or length > ring or cursor + length > ring):
                    self._fail("invalid ring block bounds")
                if self._next_seq is not None and seq != self._next_seq:
                    self._fail("missing, duplicate or reordered block sequence")
                self._next_seq = (seq + 1) & 0xFFFFFFFF
                start, end = cursor // 16, (cursor + length) // 16
                if any(self._coverage[start:end]):
                    self._fail("overlapping or duplicate ring block")
                self._coverage[start:end] = b"\1" * (end - start)
                self._ring[cursor:cursor + length] = payload
                self._have += length
                if self._tick is None:
                    self._tick = tick
                if self._have == ring:
                    if not all(self._coverage):
                        self._fail("incomplete ring coverage")
                    self._decode()

    def _decode(self):
        words = np.frombuffer(self._ring, dtype="<u4")
        # Spare bits indicate packet-buffer contamination, not valid ADC data.
        if np.any(words & 0xC000C000):
            self._fail("invalid bits in signed 14-bit samples")
        start = ((self._stop + 4) & ~3) % len(words)
        words = np.concatenate((words[start:], words[:start]))[self.lane::2]
        iq = np.empty((len(words), 2), dtype="<i2")
        for column, shift in ((0, 16), (1, 0)):
            component = ((words >> shift) & 0x3FFF).astype(np.int32)
            iq[:, column] = (component ^ 0x2000) - 0x2000
        self._snapshot = Snapshot(self.generation, self._capture_id, self.frequency_khz,
                                  self.sample_rate_hz, self._stop, len(self._ring),
                                  self.lane, iq.tobytes(), self._tick)

    @property
    def complete(self):
        return self._snapshot is not None and not self._broken

    def finish(self):
        # Bytes shorter than a header after a complete ring are the start of
        # an end record the reader did not wait for; they cannot alter the
        # uniquely covered ring and are not an error.
        if not self.complete:
            self._fail("incomplete or truncated snapshot")
        return self._snapshot


def snapshot_spectrum(snapshot, nfft, navg):
    """Hann-windowed power in 14-bit dBFS, fftshift bin centres at k * fs/N."""
    if type(nfft) is not int or nfft not in (256, 512, 1024):
        raise HogError("MediaTek FFT size must be 256, 512 or 1024")
    if type(navg) is not int or not 1 <= navg <= 16 or nfft * navg > snapshot.samples:
        raise HogError("MediaTek averages exceed this snapshot's samples")
    if (snapshot.sample_format != "ci16_le" or snapshot.valid_bits != 14
            or len(snapshot.iq) != snapshot.ring_bytes // 2
            or snapshot.ring_bytes not in RING_BYTES
            or type(snapshot.sample_rate_hz) is not int or snapshot.sample_rate_hz <= 0):
        raise HogProtocolError("invalid MediaTek CS16 snapshot metadata")
    iq = np.frombuffer(snapshot.iq, dtype="<i2").reshape(-1, 2)
    if np.any(iq < -8192) or np.any(iq > 8191):
        raise HogProtocolError("MediaTek samples exceed signed 14-bit range")
    iq = iq[:nfft * navg].astype(np.float64)
    samples = ((iq[:, 0] + 1j * iq[:, 1]) / 8192.0).reshape(navg, nfft)
    samples -= samples.mean(axis=1, keepdims=True)
    window = np.hanning(nfft)
    fft = np.fft.fftshift(np.fft.fft(samples * window, axis=1), axes=1)
    power = np.mean(np.abs(fft) ** 2, axis=0) / window.sum() ** 2
    db = 10.0 * np.log10(np.maximum(power, 1e-32))
    bins = np.clip(np.rint(db * 100), -32768, 32767).astype("<i2").tobytes()
    return Spectrum(snapshot.frequency_khz / 1000, nfft, snapshot.sample_rate_hz,
                    bins, snapshot.elapsed_us, snapshot.t0_us)


class LinuxSnapshotTransport:
    """Exact-adapter access to the patched snapshot-only kernel ABI.

    Poll/read has a finite deadline. STOP is synchronous and must acknowledge
    the hardware stop before a caller can release ownership. A failed STOP is
    surfaced; cancelling a userspace wait alone never counts as stopped. The
    driver's ioctl/USB bounds remain a prerequisite of live validation.
    """

    def __init__(self, interface, device_path=None, *, timeout=3.0, sysfs="/sys"):
        if not isinstance(interface, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,15}", interface):
            raise ValueError("MediaTek needs an exact network interface name")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("MediaTek timeout must be finite and positive")
        self.interface = interface
        self.device_path = device_path
        self.timeout = timeout
        self.sysfs = Path(sysfs)
        self.fd = None
        self.frequency_khz = None
        self._generation = None
        self.bytes_in = 0
        self.stale_records = 0
        self.end_record_flags = 0
        self.cancelled = lambda: False

    def _identity(self):
        base = self.sysfs / "class/net" / self.interface
        params = self.sysfs / "module/mt7921_common/parameters"
        try:
            if ((params / "iq_snapshot_only").read_text().strip() != "Y"
                    or (params / "iq_snapshot_abi").read_text().strip() != "1"):
                raise HogError("MediaTek driver does not provide snapshot-only ABI 1")
            phy = (base / "phy80211").resolve(strict=True).name
            if not re.fullmatch(r"phy\d+", phy):
                raise HogError("MediaTek interface has an invalid PHY identity")
            adapter = (base / "device").resolve(strict=True)
            if (adapter / "driver").resolve(strict=True).name != "mt7921u":
                raise HogError("selected interface is not an mt7921u adapter")
            name = "mt7921_iq_" + phy
            misc = self.sysfs / "class/misc" / name
            if (misc / "device").resolve(strict=True) != adapter:
                raise HogError("MediaTek IQ node belongs to a different adapter")
            major, minor = (int(value) for value in (misc / "dev").read_text().strip().split(":"))
            path = Path(self.device_path or "/dev/" + name)
            entry = path.stat()
            if not stat.S_ISCHR(entry.st_mode) or entry.st_rdev != os.makedev(major, minor):
                raise HogError("MediaTek device path does not match the selected adapter")
            return path, adapter, entry.st_rdev
        except (OSError, ValueError) as exc:
            raise HogError("MediaTek snapshot-only driver/adapter unavailable: %s" % exc) from exc

    def open(self):
        self.close()
        path, adapter, device = self._identity()
        if self.cancelled():
            raise HogCancelled()
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            if os.fstat(self.fd).st_rdev != device or self._identity() != (path, adapter, device):
                raise HogError("MediaTek adapter changed while opening")
        except BaseException:
            os.close(self.fd)
            self.fd = None
            raise

    def _ioctl(self, command, values=(0, 0, 0, 0)):
        if self.fd is None:
            raise HogError("MediaTek snapshot device is closed")
        payload = bytearray(TUNE.pack(*values))
        fcntl.ioctl(self.fd, command, payload, True)
        return TUNE.unpack(payload)

    def configure(self, mhz):
        self.stop()
        self.frequency_khz = None
        if not math.isfinite(mhz) or not 5035 <= mhz <= 5965:
            raise HogError("MediaTek RAW80 centers must be 5035 to 5965 MHz")
        frequency, generation, flags, width = self._ioctl(IOC_TUNE, (round(mhz * 1000), 0, 0, 80))
        if flags or width != 80 or not 5035000 <= frequency <= 5965000:
            raise HogProtocolError("MediaTek driver returned unsupported tuning")
        self.frequency_khz, self._generation = frequency, generation
        return frequency / 1000

    def snapshot(self):
        if self.frequency_khz is None:
            raise HogError("MediaTek snapshot receiver is not tuned")
        if self.cancelled():
            raise HogCancelled()
        started = time.monotonic()
        try:
            frequency, generation, flags, width = self._ioctl(IOC_SNAPSHOT)
            if (flags or width != 80 or frequency != self.frequency_khz
                    or generation == self._generation):
                raise HogProtocolError("MediaTek trigger returned stale generation or tuning")
            self._generation = generation
            assembler = SnapshotAssembler(generation, frequency)
            deadline = started + self.timeout
            while not assembler.complete:
                if self.cancelled():
                    raise HogCancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HogTimeout("MediaTek snapshot timed out")
                readable, _, _ = select.select([self.fd], [], [], min(remaining, 0.05))
                if not readable:
                    continue
                try:
                    payload = os.read(self.fd, MAX_RING_BYTES + 4096)
                except BlockingIOError:
                    continue
                if not payload:
                    raise HogError("MediaTek snapshot device stopped or unplugged")
                self.bytes_in += len(payload)
                assembler.feed(payload)
            snapshot = assembler.finish()
            self.stale_records += assembler.stale_records
            self.end_record_flags |= assembler.end_record_flags
        finally:
            # An error here replaces cancellation: ownership cannot be declared
            # released if the device has not acknowledged its stop.
            self.stop()
        return Snapshot(**{**snapshot.__dict__, "elapsed_us": round((time.monotonic() - started) * 1e6)})

    def stop(self):
        if self.fd is not None:
            try:
                fcntl.ioctl(self.fd, IOC_STOP)
            except OSError as exc:
                raise HogError("MediaTek device stop unconfirmed: %s" % exc) from exc

    def close(self):
        if self.fd is not None:
            fd = self.fd
            try:
                self.stop()
            finally:
                self.fd = None
                self.frequency_khz = None
                os.close(fd)


class MediaTekRadio:
    """Engine-compatible snapshot spectrum backend with no continuous/raw API.

    LIVE takes one snapshot per frame; PANO retunes through a bounded list of
    centres and takes one snapshot at each, which the engine stitches like the
    other receivers' sweeps. Every centre is a validated RAW80 tuning.
    """

    profile = MEDIATEK_PROFILE

    def __init__(self, interface, device_path=None, timeout=3.0, *, transport=None):
        self.transport = transport or LinuxSnapshotTransport(interface, device_path, timeout=timeout)
        self.port_name = interface
        self.cancelled = lambda: False
        self.log = lambda message: None
        self.mhz = 5500.0
        self.info = DeviceInfo(family="MT7921 RAW80", protocol=1, mode="snapshot",
                               max_samples=8192, caps={"SPEC", "SPECDB", "HOGSTAT"},
                               fwopt="snapshot-only ABI 1", limits={"gain": (0, 0, 1)})
        self.last_snapshot = None

    @property
    def bytes_in(self):
        return self.transport.bytes_in

    def open(self):
        self.transport.cancelled = lambda: self.cancelled()
        self.transport.open()
        return self.info

    def close(self):
        self.last_snapshot = None
        self.transport.close()

    def temperature(self):
        return None

    def sync(self):
        self.transport.stop()

    def hog_status(self):
        result = {"interface": self.port_name, "driver": "mt7921u snapshot ABI 1",
                  "snapshot": "waiting for a valid snapshot",
                  "level_reference": self.profile.level_reference,
                  "sample_format": "ci16_le (14 valid bits)", "continuous": False}
        stale = getattr(self.transport, "stale_records", 0)
        result["stale_records"] = stale if type(stale) is int else 0
        end_flags = getattr(self.transport, "end_record_flags", 0)
        result["end_record_flags"] = "%#x" % end_flags if type(end_flags) is int else "0x0"
        snap = self.last_snapshot
        if snap is not None:
            result.update(generation=snap.generation, capture_id=snap.capture_id,
                          ring_bytes=snap.ring_bytes, samples=snap.samples,
                          fs_hz=snap.sample_rate_hz, snapshot_us=snap.duration_s * 1e6,
                          snapshot="capture %d; %.3f us; gaps between captures" %
                                   (snap.capture_id, snap.duration_s * 1e6))
        return result

    def set_freq(self, mhz):
        self.last_snapshot = None
        self.mhz = self.transport.configure(mhz)

    def gain_hardware(self):
        # Every idle open starts with AGC. No manual gains are exposed until
        # their lane/range semantics have been measured on this adapter.
        return None

    def gain_manual(self, index):
        raise HogError("MediaTek snapshot manual gain is not enabled")

    def bandwidth(self, value):
        if value != 0:
            raise HogError("MediaTek snapshot bandwidth is fixed at 80 MHz")

    def spec(self, rate, nfft, navg):
        if rate != 0:
            raise HogError("MediaTek snapshot rate must be RAW80 (0)")
        if (type(nfft) is not int or nfft not in (256, 512, 1024)
                or type(navg) is not int or not 1 <= navg <= 16
                or nfft * navg > self.profile.snapshot_samples):
            raise HogError("invalid MediaTek snapshot FFT settings")
        snapshot = self.transport.snapshot()
        if self.cancelled():
            raise HogCancelled()
        if snapshot.frequency_khz != round(self.mhz * 1000):
            raise HogProtocolError("MediaTek snapshot belongs to an obsolete tuning")
        spectrum = snapshot_spectrum(snapshot, nfft, navg)
        self.last_snapshot = snapshot
        return spectrum

    def capture(self, n, rate):
        """One complete frozen ring of the selected lane as CS16; never a stream."""
        if rate != 0:
            raise HogError("MediaTek snapshot rate must be RAW80 (0)")
        if n != self.profile.capture_samples:
            raise HogError("a MediaTek capture is one whole %d-sample snapshot" % self.profile.capture_samples)
        snapshot = self.transport.snapshot()
        if self.cancelled():
            raise HogCancelled()
        if snapshot.frequency_khz != round(self.mhz * 1000):
            raise HogProtocolError("MediaTek snapshot belongs to an obsolete tuning")
        if (snapshot.sample_format != "ci16_le" or snapshot.valid_bits != 14
                or snapshot.samples != n or len(snapshot.iq) != n * 4):
            raise HogProtocolError("MediaTek snapshot is not one complete CS16 ring")
        self.last_snapshot = snapshot
        return Capture(n, snapshot.sample_rate_hz, snapshot.frequency_khz / 1000, snapshot.iq,
                       snapshot.elapsed_us, snapshot.t0_us, datatype="ci16_le",
                       note="Lane %d, driver generation %d, capture %d, %.1f us of RF; 14 valid bits per "
                            "component; snapshots are not contiguous." % (
                                snapshot.lane, snapshot.generation, snapshot.capture_id,
                                snapshot.duration_s * 1e6))

    def sweep(self, f0, f1, step, rate, nfft, navg, on_step=None):
        """One snapshot spectrum per centre from f0 to f1; gaps remain between them."""
        if rate != 0:
            raise HogError("MediaTek snapshot rate must be RAW80 (0)")
        if not all(math.isfinite(value) for value in (f0, f1, step)) or step <= 0 or f1 < f0:
            raise HogError("invalid MediaTek sweep span")
        count = int(math.floor((f1 - f0) / step + 1e-9)) + 1
        if count > MAX_SWEEP_STEPS:
            raise HogError("MediaTek sweep has too many snapshots")
        centres = [f0 + index * step for index in range(count)]
        if not all(self.profile.supports_frequency(centre) for centre in centres):
            raise HogError("MediaTek sweep centres must be 5 MHz steps from 5035 to 5965 MHz")
        out = []
        for centre in centres:
            if self.cancelled():
                raise HogCancelled()
            self.set_freq(centre)
            spectrum = self.spec(rate, nfft, navg)
            out.append(spectrum)
            if on_step:
                on_step(spectrum)
        return out
