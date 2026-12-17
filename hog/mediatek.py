# SPDX-License-Identifier: GPL-3.0-or-later
"""Strict, experimental MT7921 frozen-ring snapshots; never open a streaming driver.

The IQB2 layout is from Mtk79ICAP commit 358cd7fbd359f07c1db86c8ff9022c9658b46816.
Only the repository's snapshot-only ABI (1 or 2) is accepted. ABI 1 tunes
80 MHz RAW80 captures from 5035 to 5965 MHz. ABI 2 adds 2.4 GHz (the 40 MHz
channel widened to 80 MHz for each capture, centres 2422 to 2462 MHz), 20 and
40 MHz channels whose captures run at 40.0016 MS/s, a selectable control
subchannel for frame reception, and an optional 256 KiB ring. Each trigger has its own
capture generation. Missing, repeated or overlapping blocks invalidate the
whole capture. The firmware closes a dump with one empty record per ring
block (measured on the board on 2026-11-09: payload-free, format, ring-size
and follow bits clear, cursor 0, the sequence number after the last block,
sometimes with producer-defined bit 15 set); those are accepted after full
coverage, a late one from an earlier generation is skipped, and nothing else
may follow the ring. RAW80 carries two lanes of
signed 14-bit I/Q; export either lane or the pair as CS16, without adopting
the ESP32's Q inversion.

No coverage is certified by this module. A route must be separately validated
on its adapter before automatic selection is enabled; explicit ``--radio
mediatek`` is the operator's admission of the route for one session. Levels are uncalibrated
14-bit dBFS. Snapshot timestamps are MCU submission ticks, not an RF clock or
a promise of continuity between captures. A saved capture is exactly one
frozen ring (8192 or 32768 samples per lane) as CS16; there
is no continuous recording.
"""
from __future__ import annotations

from dataclasses import dataclass
import errno
import fcntl
import math
import os
from pathlib import Path
from typing import Literal
import re
import select
import stat
import struct
import time

import numpy as np

from .fft import spectrum_db
from .proto import Capture, DeviceInfo, HogCancelled, HogError, HogProtocolError, HogTimeout, Spectrum
from .radios import RadioProfile

SAMPLE_RATE_HZ = 80_003_200
NARROW_SAMPLE_RATE_HZ = 40_001_600   # 20 and 40 MHz channels: the tap runs at half rate
FORMAT_RAW80 = 4
FORMAT_RAW = 0
TUNE_RING256 = 1 << 4
TUNE_PRIMARY_SHIFT = 8
MAX_RING_BYTES = 262144
LONG_SAMPLES = MAX_RING_BYTES // 8  # two complex CS16 lanes
FFT_SIZES = (256, 512, 1024, 2048, 4096, 8192, 16384, 32768)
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
# On 2.4 GHz two 40 MHz tiles (2422 and 2462 MHz) span 2402 to 2482 MHz.
PANORAMA_STEP_MHZ = 60
MAX_SWEEP_STEPS = 64
MEDIATEK_PROFILE = RadioProfile(
    key="mediatek",
    bands={"2.4": {"name": "2.4 GHz", "f0": 2402, "f1": 2482,
                    "centres": (2422, 2462, 40), "rate": 0, "nfft": 1024, "navg": 4},
           "5": {"name": "5 GHz", "f0": 5035, "f1": 5935,
                  "centres": (5065, 5905, PANORAMA_STEP_MHZ), "rate": 0, "nfft": 1024, "navg": 4}},
    rates={0: SAMPLE_RATE_HZ}, rx_windows=((2422, 2462), (5035, 5965)), bandwidths=(0,),
    default_band="5", tune_step=5.0, frequency_digits=3, modes=("PANO", "LIVE", "BLE", "WIFI", "VTX"),
    continuous=False, live_period_s=0.2,
    capture_description="SPECTRUMHOG capture from AC1200 MT7921 RAW80/RAW (one frozen snapshot, signed 14-bit "
                        "I/Q in 16-bit words, standard orientation, uncalibrated level under AGC)",
    capture_samples=8192,
    snapshot_samples=8192, fft_bin_centres=True,
    level_reference="uncalibrated 14-bit dBFS", raw_capture=True, gain_control=False,
    # Wi-Fi channel rasters: 5000 + 5n MHz, and 2407 + 5n MHz on 2.4 GHz.
    tune_grid_mhz=5.0, tune_grid_offsets=((2400.0, 2500.0, 2.0),), band_keys=("2.4", "5"),
    video_window=(5040.0, 5960.0), monitor_hop=True,
)
PROFILE = MEDIATEK_PROFILE


def sample_rate(width):
    return SAMPLE_RATE_HZ if width == 80 else NARROW_SAMPLE_RATE_HZ


def tuning_supported(khz, width):
    """The driver's ABI 2 tuning plan; ABI 1 has only the 5 GHz 80 MHz part."""
    if type(khz) is not int or type(width) is not int:
        return False
    if khz == 2484000:
        return width == 20
    # 5 MHz channel rasters: 2407 + 5n MHz and 5000 + 5n MHz.
    if khz % 5000 != (2000 if khz < 3000000 else 0):
        return False
    if width == 80:
        return 5035000 <= khz <= 5965000 or 2422000 <= khz <= 2462000
    if width == 40:
        return 5015000 <= khz <= 5985000 or 2422000 <= khz <= 2462000
    if width == 20:
        return 5005000 <= khz <= 5995000 or 2412000 <= khz <= 2472000
    return False


# 5 GHz 80 MHz blocks by centre channel, with their 20 MHz control channels.
WIFI_BLOCKS_5 = {42: (36, 40, 44, 48), 58: (52, 56, 60, 64), 106: (100, 104, 108, 112),
                 122: (116, 120, 124, 128), 138: (132, 136, 140, 144), 155: (149, 153, 157, 161),
                 171: (165, 169, 173, 177)}


def wifi_hop_plan(band=0, channel=0):
    """Tunings that put the frame receiver on each Wi-Fi control channel.

    Returns [(control MHz, tuned centre MHz, width MHz, control subchannel)].
    2.4 GHz channels are tuned 20 MHz wide. A 5 GHz channel is tuned as its
    standard 80 MHz block with that channel as the control subchannel, so 20,
    40 and 80 MHz frames of a network on it can all be received. 6 GHz is
    outside the driver's tuning plan.
    """
    plan = []
    if band in (0, 2):
        for number in range(1, 15):
            if (not channel and number <= 13) or (band == 2 and number == channel):
                mhz = 2484 if number == 14 else 2407 + 5 * number
                plan.append((mhz, mhz, 20, 0))
    if band in (0, 5):
        for block, members in WIFI_BLOCKS_5.items():
            for index, number in enumerate(members):
                if not channel or (band == 5 and number == channel):
                    plan.append((5000 + 5 * number, 5000 + 5 * block, 80, index))
    return plan


def subchannels(khz, width):
    """How many 20 MHz control subchannels a tuning has."""
    return 1 if width == 20 else 2 if width == 40 or khz < 3000000 else 4


@dataclass(frozen=True)
class Snapshot:
    """One complete frozen ring; iq is little-endian CS16 with 14 valid bits."""

    generation: int
    capture_id: int
    frequency_khz: int
    sample_rate_hz: int
    stop_word: int
    ring_bytes: int
    lane: int | Literal["both"]
    iq: bytes
    t0_us: int
    elapsed_us: int = 0
    sample_format: str = "ci16_le"
    valid_bits: int = 14
    bandwidth_mhz: int = 80

    @property
    def channels(self):
        return 2 if self.lane == "both" else 1

    @property
    def samples(self):
        return len(self.iq) // (4 * self.channels)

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

    def __init__(self, generation, frequency_khz, *, lane=0, sample_rate_hz=None, bandwidth_mhz=80):
        if type(generation) is not int or not 0 <= generation <= 0xFFFFFFFF:
            raise ValueError("snapshot generation must be uint32")
        if type(bandwidth_mhz) is not int or not tuning_supported(frequency_khz, bandwidth_mhz):
            raise ValueError("snapshot frequency is outside the driver's tuning plan")
        if lane != "both" and (type(lane) is not int or lane not in (0, 1)):
            raise ValueError("snapshot lane must be 0, 1 or both")
        if sample_rate_hz is None:
            sample_rate_hz = sample_rate(bandwidth_mhz)
        if type(sample_rate_hz) is not int or sample_rate_hz <= 0:
            raise ValueError("snapshot sample rate must be a positive integer")
        self.generation = generation
        self.frequency_khz = frequency_khz
        self.bandwidth_mhz = bandwidth_mhz
        # 80 MHz tunings capture RAW80; narrower channels the half-rate RAW layout.
        self.sample_format = FORMAT_RAW80 if bandwidth_mhz == 80 else FORMAT_RAW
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
            if flags & ~0xFE or ring_code > 4 or fmt not in (self.sample_format, 15):
                self._fail("unsupported format, flags or ring size (flags %#x, expected format %d, "
                           "generation %d/%d, seq %d, length %d)" %
                           (flags, self.sample_format, generation, self.generation, seq, length))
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
                if (magic != META_MAGIC or meta_ring != ring or bandwidth != self.bandwidth_mhz
                        or frequency != self.frequency_khz or stop >= ring // 4
                        or cursor != stop or tick != 0):
                    self._fail("invalid stop pointer, tuning or metadata")
                self._capture_id, self._stop = seq, stop
                self._ring = bytearray(ring)
                self._coverage = bytearray(ring // 16)
            else:
                if self._ring is None:
                    self._fail("sample block before metadata")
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
        # Rotate both lanes together. In paired exports the original word
        # order already gives SigMF sample order I0 Q0 I1 Q1.
        words = np.concatenate((words[start:], words[:start]))
        if self.lane != "both":
            words = words[self.lane::2]
        iq = np.empty((len(words), 2), dtype="<i2")
        for column, shift in ((0, 16), (1, 0)):
            component = ((words >> shift) & 0x3FFF).astype(np.int32)
            iq[:, column] = (component ^ 0x2000) - 0x2000
        self._snapshot = Snapshot(self.generation, self._capture_id, self.frequency_khz,
                                  self.sample_rate_hz, self._stop, len(self._ring),
                                  self.lane, iq.tobytes(), self._tick,
                                  bandwidth_mhz=self.bandwidth_mhz)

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
    if type(nfft) is not int or nfft not in FFT_SIZES:
        raise HogError("MediaTek FFT size must be a power of two from 256 to 32768")
    if type(navg) is not int or not 1 <= navg <= 32 or nfft * navg > snapshot.samples:
        raise HogError("MediaTek averages exceed this snapshot's samples")
    if (snapshot.sample_format != "ci16_le" or snapshot.valid_bits != 14
            or len(snapshot.iq) != snapshot.ring_bytes // 2
            or snapshot.ring_bytes not in RING_BYTES
            or type(snapshot.sample_rate_hz) is not int or snapshot.sample_rate_hz <= 0):
        raise HogProtocolError("invalid MediaTek CS16 snapshot metadata")
    iq = np.frombuffer(snapshot.iq, dtype="<i2").reshape(-1, 2)
    if np.any(iq < -8192) or np.any(iq > 8191):
        raise HogProtocolError("MediaTek samples exceed signed 14-bit range")
    db = spectrum_db(iq[:nfft * navg], nfft, navg, 8192.0)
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
        self.width = 80
        self.flags = 0
        self.abi = 0
        self._generation = None
        self.bytes_in = 0
        self.stale_records = 0
        self.end_record_flags = 0
        self.cancelled = lambda: False

    def _identity(self):
        base = self.sysfs / "class/net" / self.interface
        params = self.sysfs / "module/mt7921_common/parameters"
        try:
            abi = (params / "iq_snapshot_abi").read_text().strip()
            if (params / "iq_snapshot_only").read_text().strip() != "Y" or abi not in ("1", "2"):
                raise HogError("MediaTek driver does not provide snapshot-only ABI 1 or 2")
            self.abi = int(abi)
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

    def configure(self, mhz, width=80, *, primary=0, long_ring=False):
        """Tune without capturing. ``primary`` picks the 20 MHz control
        subchannel frames are received on; ``long_ring`` asks for 256 KiB
        captures. ABI 1 drivers accept only the plain 5 GHz 80 MHz tuning.
        """
        self.stop()
        self.frequency_khz = None
        khz = round(mhz * 1000) if math.isfinite(mhz) else -1
        if not tuning_supported(khz, width):
            raise HogError("MediaTek centres are 5035-5965 or 2422-2462 MHz at 80 MHz (5 MHz steps), "
                           "and Wi-Fi channels at 20 or 40 MHz")
        if type(primary) is not int or not 0 <= primary < subchannels(khz, width):
            raise HogError("MediaTek control subchannel is outside the tuned width")
        requested = primary << TUNE_PRIMARY_SHIFT | (TUNE_RING256 if long_ring else 0)
        if self.abi < 2 and (requested or width != 80 or khz < 5035000):
            raise HogError("this tuning needs the snapshot driver's ABI 2; rebuild it from the current patch")
        frequency, generation, flags, tuned_width = self._ioctl(IOC_TUNE, (khz, 0, requested, width))
        if flags != requested or tuned_width != width or frequency != khz:
            raise HogProtocolError("MediaTek driver returned unsupported tuning")
        self.frequency_khz, self._generation = frequency, generation
        self.width, self.flags = width, flags
        return frequency / 1000

    def snapshot(self, *, lane=0):
        if self.frequency_khz is None:
            raise HogError("MediaTek snapshot receiver is not tuned")
        if self.cancelled():
            raise HogCancelled()
        started = time.monotonic()
        try:
            frequency, generation, flags, width = self._ioctl(IOC_SNAPSHOT)
            if (flags != self.flags or width != self.width or frequency != self.frequency_khz
                    or generation == self._generation):
                raise HogProtocolError("MediaTek trigger returned stale generation or tuning")
            self._generation = generation
            assembler = SnapshotAssembler(generation, frequency, lane=lane, bandwidth_mhz=width)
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
                if exc.errno == errno.ENODEV:
                    # The open handle outlived its adapter. Seen when the
                    # card's Bluetooth half made Linux reset the USB device.
                    raise HogError("MediaTek receiver is gone: Linux reset or unplugged the adapter; "
                                   "quit and start the session again") from exc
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
    """Engine-compatible spectrum and I/Q snapshots with no continuous API.

    LIVE takes one snapshot per frame; PANO retunes through a bounded list of
    centres and takes one snapshot at each, which the engine stitches like the
    other receivers' sweeps. Every centre is an 80 MHz tuning of the driver's
    plan. ``long_ring`` asks for 256 KiB captures (32768 samples, about 410
    microseconds) where the driver has them; ``tune_wifi`` points the monitor
    receiver at one Wi-Fi channel without capturing.
    """

    profile = MEDIATEK_PROFILE

    def __init__(self, interface, device_path=None, timeout=3.0, *, transport=None):
        self.transport = transport or LinuxSnapshotTransport(interface, device_path, timeout=timeout)
        self.port_name = interface
        self.cancelled = lambda: False
        self.log = lambda message: None
        self.mhz = 5500.0
        self.spectrum_lane = 0
        self.long_ring = False
        self._wifi_tuning = None    # (MHz, width, control subchannel) the frame receiver is pointed at
        self.info = DeviceInfo(family="AC1200 MT7921", protocol=1, mode="snapshot",
                               max_samples=8192, caps={"SPEC", "SPECDB", "HOGSTAT"},
                               fwopt="snapshot-only ABI 1", limits={"gain": (0, 0, 1)})
        self.last_snapshot = None

    @property
    def bytes_in(self):
        return self.transport.bytes_in

    def open(self):
        self.transport.cancelled = lambda: self.cancelled()
        self.transport.open()
        abi = getattr(self.transport, "abi", 1)
        abi = abi if type(abi) is int and abi else 1
        self.info.fwopt = "snapshot-only ABI %d" % abi
        self.info.max_samples = LONG_SAMPLES if abi >= 2 else self.profile.snapshot_samples
        self.info.caps.discard("SNAPSHOT_ABI2")
        if abi >= 2:
            self.info.caps.add("SNAPSHOT_ABI2")
        return self.info

    def close(self):
        self.last_snapshot = None
        self._wifi_tuning = None
        self.transport.close()

    def temperature(self):
        return None

    def sync(self):
        self._wifi_tuning = None
        self.transport.stop()

    def hog_status(self):
        abi = getattr(self.transport, "abi", 1)
        result = {"interface": self.port_name,
                  "driver": "mt7921u snapshot ABI %d" % (abi if type(abi) is int and abi else 1),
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
        self._wifi_tuning = None
        if self.long_ring:
            self.mhz = self.transport.configure(mhz, 80, long_ring=True)
        else:
            self.mhz = self.transport.configure(mhz)

    def tune_wifi(self, mhz, width=20, primary=0):
        """Point the monitor receiver at a Wi-Fi channel; no capture is taken.

        A held channel comes round again every dwell. It is already tuned:
        setting it again would stop reception for a channel change to itself.
        """
        self.last_snapshot = None
        tuning = (float(mhz), width, primary)
        if tuning != self._wifi_tuning:
            self._wifi_tuning = None
            self.mhz = self.transport.configure(mhz, width, primary=primary)
            self._wifi_tuning = tuning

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
        limit = self.info.max_samples if self.long_ring else self.profile.snapshot_samples
        if (type(nfft) is not int or nfft not in FFT_SIZES
                or type(navg) is not int or not 1 <= navg <= 32 or nfft * navg > limit):
            raise HogError("invalid MediaTek snapshot FFT settings")
        snapshot = self.snapshot(lane=self.spectrum_lane)
        spectrum = snapshot_spectrum(snapshot, nfft, navg)
        self.last_snapshot = snapshot
        return spectrum

    def snapshot(self, *, lane=0):
        """One frozen ring at the current tuning, for the host's own analysis."""
        snapshot = self.transport.snapshot(lane=lane) if lane != 0 else self.transport.snapshot()
        if self.cancelled():
            raise HogCancelled()
        if snapshot.frequency_khz != round(self.mhz * 1000):
            raise HogProtocolError("MediaTek snapshot belongs to an obsolete tuning")
        if snapshot.lane != lane:
            raise HogProtocolError("MediaTek snapshot belongs to a different lane")
        return snapshot

    def capture(self, n, rate, *, lane=0, width=80):
        """One whole ring, with samples counted per lane, from a single trigger."""
        if rate != 0:
            raise HogError("MediaTek snapshot rate is set by the channel width")
        long_ring = n == LONG_SAMPLES
        if type(n) is not int or (n != self.profile.capture_samples and not long_ring):
            raise HogError("a MediaTek capture must save one whole ring")
        if type(width) is not int or width not in (20, 40, 80):
            raise HogError("MediaTek capture width must be 20, 40 or 80 MHz")
        if (long_ring or width != 80) and "SNAPSHOT_ABI2" not in self.info.caps:
            raise HogError("long or narrow MediaTek captures need snapshot ABI 2")
        if lane != "both" and (type(lane) is not int or lane not in (0, 1)):
            raise HogError("MediaTek capture lane must be 0, 1 or both")
        changed = width != 80 or long_ring != self.long_ring
        if changed:
            self.transport.configure(self.mhz, width, long_ring=long_ring)
        snapshot = self.snapshot(lane=lane)
        # Restore the spectrum tuning only after a confirmed stop.
        if changed:
            self.set_freq(self.mhz)
        if (snapshot.sample_format != "ci16_le" or snapshot.valid_bits != 14
                or snapshot.sample_rate_hz != sample_rate(width) or snapshot.bandwidth_mhz != width
                or snapshot.ring_bytes != n * 8
                or len(snapshot.iq) != n * 4 * snapshot.channels):
            raise HogProtocolError("MediaTek snapshot is not the requested complete CS16 ring")
        self.last_snapshot = snapshot
        source = "Lanes 0 and 1 interleaved I0 Q0 I1 Q1" if lane == "both" else "Lane %d" % lane
        return Capture(n, snapshot.sample_rate_hz, snapshot.frequency_khz / 1000, snapshot.iq,
                       snapshot.elapsed_us, snapshot.t0_us, datatype="ci16_le", channels=snapshot.channels,
                       note="%s, %d MHz width, driver generation %d, capture %d, %.1f us of RF; "
                            "14 valid bits per component; snapshots are not contiguous." % (
                                source, width, snapshot.generation, snapshot.capture_id,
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
            raise HogError("MediaTek sweep centres must be 5 MHz steps within 2422-2462 or 5035-5965 MHz")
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
