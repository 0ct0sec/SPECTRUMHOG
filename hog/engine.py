# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Radio engine: one background thread owns the receiver and fills shared State.

Modes
  PANO   device-side SWEEP over a band, stitched into a panorama (dB per bin)
  LIVE   snapshot spectra at one centre frequency (SPEC), or the continuous
         engine (CSPEC) when `continuous` is set
  BLE    GFSK packet catcher cycling the three advertising channels
  VTX    PAL/NTSC video line preview, with optional 5.8 GHz preset scan
  FM     AIO v2 broadcast FM mono audio and station seek
  NFM/AM AIO v2 analog voice audio with adjustable squelch
  ADSB   AIO v2 local aircraft reports; an
         airband AM listen retunes the single tuner and pauses decoding
  DATA   AIO v2 APRS, marine AIS and weather sensor reports
  TETRA  AIO v2 single-carrier downlink signalling and clear speech
  WIFI   AC1200 passive scan observations retained until the next requested scan;
         legacy C5 surveys return to the previous spectrum mode

Commands from the UI arrive through a queue; results are written under a lock.
"""
from __future__ import annotations

import collections
import json
import math
import os
import queue
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import numpy as np

from . import (airband, aircraft, aircraft_sources, audio_buffer, audiorec, ble, ctcss, denoise, fm, lora, measure,
               mediatek, packet_radio, rds, rfauto, speech, tetra, video, voice, vtxsnap)
from .ac1200 import covered_channels, credit_busy, credit_listen, monitor_hop_plan as stock_hop_plan
from .fft import spectrum_db
from .proto import HogCancelled, HogError, HogProtocolError, HogTimeout, SURVEY_CHANNELS, clean_text
from .radios import (C5_PROFILE, FM_MIN_MHZ, FM_MAX_MHZ, HF_SWITCH_MHZ, RadioProfile, ReceiverRegistry,
                    aio_bandwidth_choices, aio_direct_sampling, aio_programmed_bandwidth, bandwidth_text)

# Compatibility aliases for C5 callers and existing integrations.
BANDS = C5_PROFILE.bands
WIFI24 = {ch: 2407 + 5 * ch for ch in range(1, 14)}
WIFI24[14] = 2484
BLE_ADV = {37: 2402, 38: 2426, 39: 2480}
RATES = [0, 1, 2, 3, 4, 5]
NFFTS = [256, 512, 1024]
NAVGS = (1, 2, 4, 8, 16)
BANDWIDTHS = [0, 11, 16, 24, 32, 40]
SURVEY_DWELLS = (20, 60, 120, 250, 500, 1000, 1500)
VTX_DWELLS = (0.8, 1.6, 3.2)
SIDEBAND_MODES = voice.SIDEBAND_MODES
AUDIO_MODES = ("FM", "NFM", "AM", *SIDEBAND_MODES)
VOICE_MODES = ("NFM", "AM", *SIDEBAND_MODES)
# Modes that read a continuous AIO I/Q stream, where automatic gain acts.
STREAM_MODES = (*AUDIO_MODES, "ADSB", "TETRA", "DATA")
# Keep the offset local oscillator in the RTL-SDR tuner path, above HF.
VOICE_MIN_MHZ, VOICE_MAX_MHZ = 29.05, 1740.0
# USB, LSB and CW may enter the direct-sampling path. The dial stays high
# enough that the -250 kHz listening offset remains inside 0.1-1740 MHz.
SIDEBAND_MIN_MHZ = 0.35
# Direct sampling starts below HF_SWITCH_MHZ. A dial in the gap would park
# the listening offset on the other side of that switch.


def voice_limits(mode):
    """Inclusive MHz span for one offset-tuned listening mode, or None for other modes."""
    if mode in SIDEBAND_MODES:
        return SIDEBAND_MIN_MHZ, VOICE_MAX_MHZ
    if mode in ("NFM", "AM", "TETRA"):
        return VOICE_MIN_MHZ, VOICE_MAX_MHZ
    return None


def sideband_gap(mhz):
    """True when this dial would put the listening offset across the HF switch."""
    return math.isfinite(mhz) and HF_SWITCH_MHZ <= mhz < VOICE_MIN_MHZ


def sideband_allowed(mhz):
    low, high = SIDEBAND_MIN_MHZ, VOICE_MAX_MHZ
    return math.isfinite(mhz) and low <= mhz <= high and not sideband_gap(mhz)


def sideband_below_switch():
    """Highest six-digit dial that stays on the direct-sampling side."""
    return round(HF_SWITCH_MHZ - 1e-6, 6)


def sideband_move(mhz, step):
    """Step a sideband dial. A step that would land in the path gap jumps it."""
    value = mhz + step
    if sideband_gap(value):
        value = VOICE_MIN_MHZ if step > 0 else sideband_below_switch()
    return max(SIDEBAND_MIN_MHZ, min(VOICE_MAX_MHZ, value))


def voice_tune_ok(mode, mhz):
    if mode in SIDEBAND_MODES:
        return sideband_allowed(mhz)
    limits = voice_limits(mode)
    return limits is None or limits[0] <= mhz <= limits[1]


def voice_tune_error(mode):
    """Explain the dial limits shared by the engine and frequency entry."""
    low, high = voice_limits(mode)
    if mode in SIDEBAND_MODES:
        return ("USB/LSB/CW audio tunes %.2f to %.0f MHz, except %.1f up to %.2f MHz"
                % (low, high, HF_SWITCH_MHZ, VOICE_MIN_MHZ))
    if mode == "TETRA":
        return "TETRA tunes %.2f to %.0f MHz" % (low, high)
    return "AM/NFM audio tunes %.2f to %.0f MHz" % (low, high)


# Aeronautical VHF voice: 25 kHz channels on an 8.33 kHz grid. The guard
# frequency is a documented default, not a prediction of local traffic.
AIRBAND_MIN_MHZ, AIRBAND_MAX_MHZ = airband.MIN_MHZ, airband.MAX_MHZ
AIRBAND_DEFAULT_MHZ = airband.DEFAULT_MHZ
AIRBAND_GRID_PER_MHZ = airband.GRID_PER_MHZ
AIRBAND_SCANNING_STATUS = "Scanning airband AM - %s decoding paused"
AIRBAND_SCAN_SQUELCH_ERROR = "Airband scan needs a squelch above 0 dB; press . to raise it"
CONTROL_KEYS = frozenset(("TAB", "SPACE", "LEFT", "RIGHT", "PGUP", "PGDN", "HOME", "END",
                          "g", "G", "b", "r", "n", "v", "t", "p"))
RX_WINDOWS = C5_PROFILE.rx_windows   # where the C5 receiver locks, MHz


def band_default_mhz(name: str, bands=BANDS) -> float:
    """A cursor that sits on that panorama. 2.4 GHz keeps channel 6; the other
    bands use the middle of the span, so opening 5 GHz is not still 2437."""
    if name == "2.4":
        return 2437.0
    plan = bands[name]
    return (float(plan["f0"]) + float(plan["f1"])) / 2.0


def configure_start(state, band: str, mode: str) -> None:
    """Apply --band and --mode. The cursor moves into the band when it is outside."""
    plan = state.profile.bands[band]
    state.mode = mode
    state.band = band
    state.pano_f0 = float(plan["f0"])
    state.pano_f1 = float(plan["f1"])
    if not (plan["f0"] <= state.centre_mhz <= plan["f1"]):
        state.centre_mhz = band_default_mhz(band, state.profile.bands)
    state.band_mhz.setdefault(band, state.centre_mhz)
    if mode == "ADSB":
        state.centre_mhz = aircraft_sources.SOURCES[state.aircraft_source].mhz
    elif mode == "DATA":
        state.centre_mhz = packet_radio.PRESETS[0]


def rx_tunable(mhz: float, windows=RX_WINDOWS) -> bool:
    return math.isfinite(mhz) and any(lo <= mhz <= hi for lo, hi in windows)


def rx_window(mhz: float, windows=RX_WINDOWS):
    """The receiver window holding mhz, else the nearest one."""
    return min(windows, key=lambda window: max(window[0] - mhz, 0, mhz - window[1]))


def rx_clamp(mhz: float, direction: float = 0, windows=RX_WINDOWS) -> float:
    """Clamp to the receiver, stepping across any gap in its tuning range."""
    mhz = max(windows[0][0], min(windows[-1][1], mhz))
    for (_, a1), (b0, _) in zip(windows, windows[1:]):
        if a1 < mhz < b0:
            return b0 if direction > 0 else a1
    return mhz


# SigMF datatype -> dataset extension and bytes per complex sample.
CAPTURE_FORMATS = {"ci8": (".cs8", 2), "ci16_le": (".cs16", 4)}


def tuned_mhz(mhz: float, profile=C5_PROFILE):
    """Use the receiver's frequency precision without binary float drift."""
    value = round(float(mhz), profile.frequency_digits)
    return int(value) if not profile.frequency_digits else value


def airband_frequency(mhz: float) -> str:
    """Carrier MHz with at least three decimals and the full 8.33 kHz grid."""
    return ("%.6f" % mhz).rstrip("0").ljust(len("%.3f" % mhz), "0")


def airband_listening_status(mhz: float, source="1090") -> str:
    return "Listening %s MHz AM - %s decoding paused" % (
        airband_frequency(mhz), aircraft_sources.SOURCES[source].tuning)


def airband_step(mhz: float, key: str) -> float:
    """Move an airband channel: Left/Right 25 kHz, Up/Down 8.33 kHz,
    PgUp/PgDn 1 MHz, Home/End the VHF airband edges. Steps snap to the
    8.33 kHz grid so repeated six-digit rounding cannot drift off-channel."""
    if key == "HOME":
        return AIRBAND_MIN_MHZ
    if key == "END":
        return AIRBAND_MAX_MHZ
    grid = AIRBAND_GRID_PER_MHZ
    delta = {"LEFT": -3, "RIGHT": 3, "DOWN": -1, "UP": 1, "PGUP": -grid, "PGDN": grid}.get(key)
    if delta is None or not math.isfinite(mhz):
        return mhz
    index = round((mhz - AIRBAND_MIN_MHZ) * grid) + delta
    value = AIRBAND_MIN_MHZ + index / grid
    return round(max(VOICE_MIN_MHZ, min(VOICE_MAX_MHZ, value)), 6)


def snapshot_ffts(profile, caps):
    if profile.key != "mediatek":
        return NFFTS
    limit = mediatek.LONG_SAMPLES if "SNAPSHOT_ABI2" in caps else profile.snapshot_samples
    return tuple(size for size in mediatek.FFT_SIZES if size <= limit)


def snapshot_averages(nfft: int, profile=C5_PROFILE, caps=()) -> tuple:
    """Averaging choices a snapshot spectrum of this size may request.

    The C5's SPEC takes nfft * navg <= 16380 samples, so 1024 points stop at
    8 averages; sending 16 made the firmware answer ERR spec_args to every
    live poll, and LIMITS? does not advertise the bound."""
    limit = profile.snapshot_samples
    choices = NAVGS
    if profile.key == "mediatek":
        choices = (*NAVGS, 32)
        if "SNAPSHOT_ABI2" in caps:
            limit = mediatek.LONG_SAMPLES
    return tuple(navg for navg in choices if not limit or nfft * navg <= limit) or NAVGS[:1]


def continuous_params(rate: int, nfft: int):
    """What the continuous engine actually runs for a requested rate and FFT
    size: 4 to 10 MS/s, at most 256 points, and nfft * navg inside the
    firmware's 4096-sample block."""
    rate = max(rate, 3)
    nfft = min(nfft, 256)
    return rate, nfft, max(1, min(16, 4096 // nfft))


def snapshot_spectrum(sp, fft_bin_centres: bool) -> tuple:
    """dB bins and bin-edge bounds (MHz) of one snapshot spectrum.

    The residual LO spur sits in the centre bins. Host FFT bin zero is at
    -fs/2, while display and measurement bounds describe bin edges, so the
    host FFT bounds shift by half a bin to align the centres without
    resampling the FFT.
    """
    db = np.frombuffer(sp.bins, dtype="<i2").astype(float) / 100.0
    m = len(db) // 2
    db[m - 1:m + 2] = np.minimum(db[m - 1:m + 2], (db[m - 3] + db[m + 3]) / 2.0)
    fs = sp.rate_hz / 1e6
    half_bin = fs / (2 * sp.nfft) if fft_bin_centres else 0.0
    return db, sp.mhz - fs / 2.0 - half_bin, sp.mhz + fs / 2.0 - half_bin


def _clamp_gain(index: int, limits: tuple[int, int, int]) -> int:
    lo, hi, step = limits
    return lo + (max(lo, min(hi, index)) - lo) // step * step


def ble_default_gain(limits: tuple[int, int, int]) -> int:
    """Fixed C5 gain index used during a catch when AGC is selected."""
    return _clamp_gain(60, limits)


@dataclass(frozen=True)
class LiveFrame:
    """One published trace, before screen resampling or waterfall accumulation."""
    db: np.ndarray
    measurement: measure.SpectrumMeasurement

    @property
    def trigger_limits(self):
        """Whole dB within the wire format, CSPEC u8/2 or SPEC i16/100."""
        return (0, 127) if self.measurement.key[2] == "cont" else (-327, 327)

    def peak(self):
        return measure.source_peak(self.db, *self.measurement.key[:2])


@dataclass
class State:
    profile: RadioProfile = field(default_factory=lambda: C5_PROFILE)
    receiver_profiles: tuple = ()
    receiver_status: str = ""
    acquisition_generation: int = 0
    mode: str = "PANO"
    band: str = "2.4"
    connected: bool = False
    device: str = ""
    fw: str = ""
    error: str = ""
    # receiver settings
    centre_mhz: float = 2437.0
    gain: Optional[int] = None          # None = hardware AGC
    gain_range: tuple[int, int, int] = (0, 127, 1)
    gain_values: tuple[int, ...] = ()   # optional actual tuner gains, tenths of a dB
    freq_correction_ppm: Optional[int] = None  # correction confirmed by the receiver at open
    bandwidth: int = 0
    rate: int = 0
    nfft: int = 1024
    navg: int = 4
    snapshot_lane: int = 0  # MediaTek LIVE and panorama only
    continuous: bool = False
    # panorama
    pano_f0: float = 2400.0
    pano_f1: float = 2520.0
    pano: Optional[np.ndarray] = None
    pano_peak: Optional[np.ndarray] = None
    pano_rows: int = 0
    pano_measurement: Optional[measure.SpectrumMeasurement] = None
    sweeps_per_s: float = 0.0
    # live
    live_f0: float = 0.0
    live_f1: float = 0.0
    live: Optional[np.ndarray] = None
    live_peak: Optional[np.ndarray] = None
    live_rows: int = 0
    live_measurement: Optional[measure.SpectrumMeasurement] = None
    live_history: collections.deque[LiveFrame] = field(default_factory=lambda: collections.deque(maxlen=32))
    trigger_db: Optional[int] = None  # armed while running, latched while paused
    frames_per_s: float = 0.0
    cspec_gap: int = 0
    # C5 BLE packet catcher: its signal levels are dBFS, not host HCI dBm.
    ble_devices: dict = field(default_factory=dict)
    ble_packets: int = 0
    ble_channel: int = 37
    ble_hop: bool = True            # false: stay on ble_channel until hopping is resumed
    band_mhz: dict = field(default_factory=lambda: {name: band_default_mhz(name) for name in BANDS})
    # Wi-Fi survey
    aps: list = field(default_factory=list)
    survey_time: float = 0.0
    survey_dwell_ms: int = 120
    survey_band: int = 0
    survey_channel: int = 0
    survey_scope: str = ""
    survey_running: bool = False
    survey_requested: bool = True
    # An independent AC1200 can survey while the AIO keeps its tuner/stream.
    wifi_enabled: bool = False
    wifi_connected: bool = False
    wifi_device: str = ""
    wifi_error: str = ""
    wifi_status: dict = field(default_factory=dict)
    wifi_status_time: float = 0.0
    wifi_channels: tuple = ()
    wifi_caps: frozenset = field(default_factory=frozenset)
    # What the networks' own frames say, by (BSSID, MHz), and the stations
    # seen with them, by address. The stock driver fills the details from its
    # scan; the monitor reader of a snapshot session fills both from frames.
    wifi_details: dict = field(default_factory=dict)
    wifi_clients: dict = field(default_factory=dict)
    wifi_handshakes: dict = field(default_factory=dict)
    wifi_monitor: dict = field(default_factory=dict)
    wifi_channel_mhz: int = 0           # control channel the hop is on now
    # Share of each tuning's listening time the chip counted its receiver
    # busy, by (tuned centre MHz, width); see ac1200.credit_busy.
    wifi_busy: dict = field(default_factory=dict)
    # Channel activity of the live monitor, both by 20 MHz channel MHz and
    # both running totals: frames decoded (from the frame reader) and seconds
    # listened (from the hop). The view turns their changes into frames per
    # second of listening. ``wifi_tuned`` is the (centre, width) in use.
    wifi_heard: dict = field(default_factory=dict)
    wifi_listen: dict = field(default_factory=dict)
    wifi_tuned: tuple = ()
    # Independent host Bluetooth observer; never merge its dBm reports with
    # C5 packet-catcher measurements, even for the same advertiser address.
    bt_devices: dict = field(default_factory=dict)
    bt_packets: int = 0
    bt_status: dict = field(default_factory=dict)
    # device diagnostics, queried between streams
    radio_caps: frozenset = field(default_factory=frozenset)
    radio_status: dict = field(default_factory=dict)
    radio_status_time: float = 0.0
    radio_status_error: str = ""
    led_on: Optional[bool] = None
    # Analog VTX: sync evidence and a sparse grayscale line preview. RF level
    # is sampled before the stream; VFL has no live RSSI measurement.
    vtx_snapshot: Optional[video.VideoSnapshot] = None
    vtx_width: int = video.MAX_WIDTH
    vtx_status: str = ""
    vtx_scanning: bool = False
    vtx_dwell_s: float = VTX_DWELLS[0]
    vtx_scan_position: int = 0
    vtx_scan_total: int = 0
    vtx_frequency: float = 0.0
    vtx_lo_mhz: float = 0.0
    vtx_level_db: Optional[float] = None
    vtx_snr_db: Optional[float] = None
    vtx_measured_at: float = 0.0
    vtx_started_at: float = 0.0
    vtx_gain: Optional[int] = None
    # Strongest RF carrier measured during the current preset scan, as
    # (MHz, level dB, SNR dB). A measured carrier, not a video detection: a
    # digital link or any occupant shows here even when no analog sync locks.
    vtx_scan_best: tuple = ()
    # Snapshot receivers measure line sync per capture: the carriers found
    # with it, as (MHz, label, standard, level dB, seen at), and the period.
    vtx_hits: tuple = ()
    vtx_period_us: Optional[float] = None
    # LoRa chirps in recent 2.4 GHz captures (lora.Tracker.summary()).
    lora: dict = field(default_factory=dict)
    # All audio modes share continuous I/Q, ALSA output and volume controls.
    fm_status: str = ""
    fm_seeking: bool = False
    fm_direction: int = 1
    fm_scan_position: int = 0
    fm_scan_total: int = 0
    fm_snr_db: Optional[float] = None
    fm_volume: float = 0.5
    fm_muted: bool = False
    voice_squelch_db: float = 8.0
    voice_squelch_open: bool = False
    # Broadcast FM: what the tuned station's RDS has said so far, else None.
    fm_rds: Optional[rds.StationInfo] = None
    # NFM: the CTCSS tone detected on the open channel, and the last one heard
    # on this stream, in Hz.
    voice_tone_hz: Optional[float] = None
    voice_tone_last_hz: Optional[float] = None
    # Audio recording to captures/*.wav: the operator's intent, the file now
    # being written (one per contiguous stream) and its recorded length.
    audio_record: bool = False
    audio_record_path: str = ""
    audio_record_seconds: float = 0.0
    # Automatic RF on the AIO: with gain None, hog steps the tuner gain from
    # the I/Q level on its continuous streams (rf_gain_index) and the
    # hardware AGC serves the snapshot modes. Voice channels are fine-tuned
    # digitally (rf_afc_hz) and received carriers vote on the receiver's
    # reference error (rf_ppm_estimate, as a --ppm value).
    rf_gain_index: Optional[int] = None
    rf_level_dbfs: Optional[float] = None
    rf_afc_hz: Optional[float] = None
    rf_ppm_estimate: Optional[float] = None
    rf_ppm_channels: int = 0
    rf_denoise: bool = True
    # Each decoder supplies timed snapshots so the
    # UI can age telemetry even while acquisition is paused or disconnected.
    aircraft_source: str = "1090"
    aircraft_dwell_s: int = 0  # Zero holds this source. The tuner always has a real preset.
    aircraft_scan_sources: tuple[str, ...] = tuple(aircraft_sources.SOURCES)
    aircraft_failed_sources: tuple[str, ...] = ()  # Skipped until a retry or a new selection.
    aircraft_dwell_until: float = 0.0  # Monotonic, armed by the first good block.
    aircraft_preferred: tuple[str, ...] = ()  # Heard aircraft on the last completed visit.
    aircraft_snapshot: Optional[aircraft.Snapshot] = None
    aircraft_retained: Optional[aircraft.Snapshot] = None
    aircraft_status: str = ""
    aircraft_error: str = ""
    aircraft_receiver: Optional[tuple[float, float]] = None  # display reference latitude/longitude
    # Listening to airband AM voice pauses the selected aircraft decoder.
    aircraft_listen: bool = False
    aircraft_comms_mhz: float = AIRBAND_DEFAULT_MHZ
    aircraft_audio_at: float = 0.0  # monotonic acquisition time of the last received AM block
    # Five minutes of received PCM, independent of optional WAV recording.
    aircraft_buffer: bool = True
    aircraft_buffer_seconds: float = 0.0
    aircraft_replay_seconds: Optional[float] = None  # None is live; otherwise buffered audio behind live
    # Squelch scan over the airband while listening: window progress and the
    # channels recently found above threshold as (MHz, SNR dB, heard_at).
    aircraft_scan: bool = False
    aircraft_scan_speech: bool = False  # optional WebRTC confirmation, enabled with v
    aircraft_scan_holding: bool = False
    aircraft_scan_delay_s: float = airband.SCAN_HOLD_S
    aircraft_scan_position: int = 0
    aircraft_scan_total: int = 0
    aircraft_scan_hits: tuple = ()
    aircraft_scan_skipped: tuple = ()   # channels locked out with n until the panel closes
    tetra_snapshot: Optional[tetra.Snapshot] = None
    tetra_status: str = ""
    tetra_error: str = ""
    tetra_audio_error: str = ""
    data_reports: tuple = ()  # newest first, (local reception time, decoded text)
    data_count: int = 0
    data_running: bool = False
    data_error: str = ""
    # misc
    temperature: Optional[float] = None
    bytes_per_s: float = 0.0
    last_capture: str = ""
    log: collections.deque = field(default_factory=lambda: collections.deque(maxlen=200))
    peak_hold: bool = True
    paused: bool = False
    wf_acc: Optional[np.ndarray] = None   # max-hold waterfall row since the UI last took it
    wf_acquired_at: Optional[float] = None
    occupancy: measure.Occupancy = field(default_factory=measure.Occupancy)
    span_occupancy: measure.SpanOccupancy = field(default_factory=measure.SpanOccupancy)

    def reset_data(self):
        if self.data_error and self.error == self.data_error:
            self.error = ""
        self.data_error = ""
        self.data_reports = ()
        self.data_count = 0
        self.data_running = False

    def reset_live_history(self):
        """A new acquisition cannot inherit a trigger, its pause or earlier traces."""
        self.live_history.clear()
        if self.trigger_db is not None:
            self.trigger_db = None
            self.paused = False


class _Command(tuple):
    """A (name, args) request with acknowledgement after engine processing."""
    def __new__(cls, name, args):
        request = super().__new__(cls, (name, args))
        request.done = threading.Event()
        return request


class Engine(threading.Thread):
    def __init__(self, radio_factory, state: State, lock: threading.Lock):
        super().__init__(daemon=True, name="hog-engine")
        self.radio_factory = radio_factory
        self.state = state
        self.lock = lock
        self.cmds: queue.Queue = queue.Queue()
        self.radio = None
        self.receivers = None
        self._receiver_settings = {}
        self._receiver_workflows = {}
        self._pending_route = None
        self._pending_route_done = None
        self._route_blocked = False
        self._ownership_uncertain = ""
        self._survey_active = False
        self._survey_deadline = 0.0
        self._radio_held = False            # a listen has asked for the Wi-Fi card, ahead of the durable sign
        self.release_radio = None           # optional: stop the badge network if it holds that card
        self.gps_status = None              # optional: current gpsd fix, or None; never starts gpsd
        self._acquisition_cancel = threading.Event()
        self.wifi_worker = None
        self._bluetooth_retry = False
        self._bluetooth_at_start = False
        self.stop_flag = False
        self.retry_s = 2.0
        self._link_failures = 0
        self._bytes_mark = (time.monotonic(), 0)
        self._prev_mode = "PANO"
        self._shapes = {}
        self._floor = measure.NoiseFloor()
        self._floor_rx = None
        # While a stream (CSPEC, GFSK) runs, any line the host sends is the
        # stop line and is not executed, so receiver commands wait until the
        # stream has ended and are sent from the serve loop.
        self._streaming = False
        self._rx_dirty = False
        # Last IF width written to the open AIO. Zero is the driver's automatic
        # default, so a session that never narrows the filter sends nothing.
        self._aio_bandwidth_hz = 0
        self._capture_pending = collections.deque()
        self._status_pending = False
        self._led_pending: Optional[bool] = None
        self._needs_sync = False
        self._vtx_return = None
        self._vtx_scan_index = 0
        self._vtx_scan_plan = video.CHANNELS
        self._vtx_scan_complete = False
        self._fm_output = None
        self._fm_demod = None
        self._fm_rds = None
        self._voice_tone = None
        self._recorder = None
        self._fm_key = None
        self._fm_audio_error = ""
        self._spectrum_acquisition_error = ""  # receiver failure a fresh spectrum can clear
        self._fm_scan_plan = collections.deque()
        self._fm_seek_origin = None
        self._fm_candidate = False
        self._tetra_decoder = None
        self._tetra_streaming = False
        self._data_decoder = None
        self._tetra_output = None
        self._tetra_playback = None
        self._aircraft_decoder = None
        self._aircraft_streaming = False
        self._airband_request = None  # The badge and terminal share one listening panel.
        self._view_request = None
        self._aircraft_rotation = aircraft_sources.ScanRotation()
        self._aircraft_acquisition_error = ""  # receiver failure a fresh block/window can clear
        self._airband_scan_index = 0
        self._airband_scan_generation = 0
        self._airband_skip = set()
        self._airband_follow_lo = None
        self._airband_pending_audio = None
        self._airband_speech = None
        self._airband_speech_error = ""
        self._airband_speech_cursor = {}
        self._airband_hit_speech = False
        self._airband_buffer = audio_buffer.RollingBuffer()
        self._airband_replay = audio_buffer.ReplayPlayer(self._airband_replay_log)
        self._airband_replay_error = ""
        self._rf_gain = None             # rfauto.GainController while a stream runs under automatic gain
        self._rf_gain_pending = None     # index to send with the next stream read
        self._rf_gain_applied = None     # index automatic gain wrote to the tuner, diverging from state.gain
        self._rf_frequency = rfauto.FrequencyEstimate()
        self._rf_denoiser = None
        # Passive observers beside the tuned receiver; neither ever tunes.
        self._monitor_factory = None
        self._bluetooth_factory = None
        self.monitor_worker = None
        self.bluetooth_worker = None
        self._observatory = None    # networks and stations kept across a receiver switch
        self._wifi_hop_index = 0
        self._wifi_hop_key = None
        self._channel_time_mark = None  # the chip's (active, busy) totals when the last dwell ended
        self._wifi_scope_before_hold = None
        self._vtx_watch = None
        self._vtx_group = 0
        self._vtx_seek = None       # (carrier MHz being left, tunings visited) during "next"
        self._vtx_pass = 0
        self._lora = lora.Tracker()
        # Second heads (the badge) that keep their own waterfall: each is
        # called with every spectrum row and its acquisition time, with the
        # state lock held, and must only copy what it needs.
        self.row_taps = []

    # ------------------------------------------------------------ helpers
    def configure_receivers(self, routes):
        """Install the validated session catalogue before the owner starts."""
        if self.ident is not None or self.receivers is not None:
            raise RuntimeError("configure receiver routes once, before starting hog")
        registry = ReceiverRegistry(routes)
        route = registry.get(self.state.profile.key)
        self.receivers = registry
        self.radio_factory = route.factory
        with self.lock:
            self.state.receiver_profiles = registry.profiles
            self.state.receiver_status = "idle: %s" % route.profile.key

    def _route_intent(self, cmd, args):
        if self.receivers is None:
            return None
        s = self.state
        if cmd == "receiver":
            if len(args) != 1 or not isinstance(args[0], str):
                raise ValueError("select one available receiver by name")
            try:
                return self.receivers.get(args[0])
            except StopIteration:
                raise ValueError("receiver is not available: %s" % args[0]) from None
        if cmd == "receiver_next":
            routes = self.receivers.routes
            index = next(index for index, route in enumerate(routes) if route.profile.key == s.profile.key)
            return routes[(index + 1) % len(routes)]
        if cmd in ("tune", "centre"):
            frequency = float(args[0])
            if cmd == "tune" and s.mode == "VTX" and s.profile.video_window and s.profile.supports_video(frequency):
                return self.receivers.get(s.profile.key)    # watched off-grid by the receiver in use
            # Explicit frequency entry can leave an unsupported workflow.
            mode = "LIVE" if cmd == "tune" else s.mode
            return self.receivers.resolve(frequency=frequency, mode=mode, current=s.profile.key)
        if cmd == "band":
            return self.receivers.resolve(band=args[0], current=s.profile.key)
        if cmd == "mode":
            return self.receivers.resolve(mode=args[0], current=s.profile.key)
        return None

    def _save_receiver_settings(self):
        s = self.state
        names = ("mode", "band", "centre_mhz", "gain", "bandwidth", "rate", "nfft", "navg", "continuous",
                 "ble_channel", "ble_hop", "vtx_dwell_s", "paused", "peak_hold")
        self._receiver_settings[s.profile.key] = {name: getattr(s, name) for name in names}
        if s.trigger_db is not None:
            self._receiver_settings[s.profile.key]["paused"] = False
        self._receiver_settings[s.profile.key]["band_mhz"] = dict(s.band_mhz)
        self._receiver_workflows[s.profile.key] = (self._prev_mode, self._vtx_return)

    def _clear_spectrum(self):
        """Do not carry trigger, level or occupancy history across inputs. Lock held."""
        s = self.state
        s.pano = s.pano_peak = s.live = s.live_peak = s.wf_acc = None
        s.pano_measurement = s.live_measurement = None
        s.pano_rows = s.live_rows = 0
        s.reset_live_history()
        s.wf_acquired_at = None
        s.frames_per_s = s.sweeps_per_s = 0.0
        s.occupancy.update(None, (), time.monotonic())
        s.span_occupancy.update(None, (), time.monotonic())

    def _clear_receiver_history(self):
        """No DSP result, pending command or RF estimate crosses a handoff."""
        s = self.state
        self._capture_pending.clear()
        self._status_pending = False
        self._led_pending = None
        self._shapes.clear()
        self._floor.clear()
        self._floor_rx = None
        self._rf_frequency = rfauto.FrequencyEstimate()
        self._rf_gain = self._rf_gain_pending = self._rf_gain_applied = None
        self._rf_denoiser = None
        self._lora = lora.Tracker()
        self._needs_sync = self._rx_dirty = False
        self._spectrum_acquisition_error = ""
        # Restoring an audio mode after a receiver handoff is a fresh entry,
        # just like leaving and re-entering it with the mode keys.
        self._fm_audio_error = ""
        self._airband_buffer.clear()
        with self.lock:
            self._clear_spectrum()
            s.bytes_per_s = 0.0
            s.rf_gain_index = s.rf_level_dbfs = s.rf_afc_hz = s.rf_ppm_estimate = None
            s.rf_ppm_channels = 0
            s.fm_status = ""
            s.fm_snr_db = None
            s.voice_squelch_open = False
            s.tetra_snapshot = None
            s.tetra_status = s.tetra_error = ""
            s.reset_data()
            self._reset_aircraft_rotation()
            s.aircraft_snapshot = s.aircraft_retained = None
            s.aircraft_listen = False
            s.radio_caps = frozenset()
            s.radio_status = {}
            s.gain_values = ()
            s.device = s.fw = ""
            s.temperature = s.freq_correction_ppm = None
            s.lora = {}
            s.vtx_hits = ()
            self._reset_video_scan()
            self._clear_video()

    def _handoff(self, route, cmd, args):
        """Only the acquisition owner may close/open handles or publish profiles."""
        s = self.state
        if self._streaming:
            self._pending_route = (route, cmd, args)
            return True  # Let the stream's finally block drain and stop first.
        requested_mode = s.mode
        self._save_receiver_settings()
        self._route_blocked = False
        self._survey_active = False
        with self.lock:
            s.acquisition_generation += 1
            s.receiver_status = "switching %s -> %s" % (s.profile.key, route.profile.key)
            s.connected = False
        try:
            self._cancel_airband_replay()
            self._stop_streams()
            # Close is a barrier, not a best-effort hint. If it fails, the
            # destination must not start on potentially shared USB hardware.
            self._close_receiver()
            self._acquisition_cancel.clear()
            self._clear_receiver_history()
            self._prepare_route_resource(route)
            with self.lock:
                profile = route.profile
                s.profile = profile
                # The survey companion serves beside another receiver. With
                # the AC1200 itself selected, its own views are the Wi-Fi.
                s.wifi_enabled = self.wifi_worker is not None and profile.key != "ac1200"
                if profile.monitor_hop and self._monitor_factory is not None and not s.wifi_monitor:
                    # The reader starts with the first hop. Until then this is
                    # already a live table, not a scan that has yet to run.
                    s.wifi_monitor = {"running": False, "source": "", "frames": 0, "rate": 0.0, "error": ""}
                defaults = dict(mode="LIVE" if "LIVE" in profile.modes else profile.modes[0],
                                band=profile.default_band, centre_mhz=band_default_mhz(profile.default_band, profile.bands),
                                gain=None, bandwidth=profile.bandwidths[0] if profile.bandwidths else 0,
                                rate=next(iter(profile.rates)), nfft=1024, navg=4, continuous=False,
                                ble_channel=37, ble_hop=True, vtx_dwell_s=VTX_DWELLS[0],
                                paused=False, peak_hold=True,
                                band_mhz={})
                defaults.update(self._receiver_settings.get(profile.key, {}))
                for name, value in defaults.items():
                    setattr(s, name, value)
                self._prev_mode, self._vtx_return = self._receiver_workflows.get(
                    profile.key, ("PANO" if "PANO" in profile.modes else s.mode, None))
                if cmd in ("tune", "centre"):
                    s.centre_mhz = tuned_mhz(args[0], profile)
                    s.mode = "LIVE" if cmd == "tune" else requested_mode
                elif cmd == "band":
                    s.band = args[0]
                    s.centre_mhz = s.band_mhz.get(s.band, band_default_mhz(s.band, profile.bands))
                    s.mode = next((mode for mode in ("PANO", "LIVE") if mode in profile.modes), profile.modes[0])
                    if profile.key == "ac1200":
                        self._watch_wifi_band(s.band)
                plan = profile.bands[s.band]
                s.pano_f0, s.pano_f1 = float(plan["f0"]), float(plan["f1"])
            self.radio_factory = route.factory
            if cmd == "mode":
                self._apply("mode", args)
            try:
                self._connect()
            except HogCancelled:
                # Another selection can interrupt open even during a retry
                # wait, outside _serve. Let the queue finish this handoff
                # and close the interrupted owner before opening the next.
                if self.stop_flag or not self._acquisition_cancel.is_set():
                    raise
        except (HogError, OSError) as exc:
            self._route_blocked = True
            if getattr(s.profile, "key", "") not in ("ac1200", "mediatek"):
                self._radio_held = False
            with self.lock:
                s.connected = False
                s.pano = s.pano_peak = s.live = s.live_peak = s.wf_acc = None
                s.receiver_status = "handoff failed: %s" % route.profile.key
                s.error = "%s: %s" % (s.receiver_status, exc)
            self.log(s.error)
        return True

    def _close_receiver(self):
        if self._ownership_uncertain:
            raise HogError("receiver stop unconfirmed; recover the device and restart: " + self._ownership_uncertain)
        if self.radio is not None:
            if getattr(self.radio, "restores_interface", False) is True:
                self._release_monitor()
            try:
                self.radio.close()
            except (HogError, OSError) as exc:
                self._ownership_uncertain = str(exc)
                raise
            self.radio = None

    def _drop_radio(self, *, detach=False):
        """Close the open receiver. A monitor takeover stops its reader first.

        Routed sessions and the snapshot receiver already close through the
        ownership barrier. The standalone stock monitor does too: restoring
        managed mode under a live frame reader is how the interface gets
        left in monitor mode, and a failed restore has to be visible.

        On reconnect, detach the standalone AIO only once its USB worker
        has exited. A later close can confirm a previously stuck worker
        finally stopped. Shutdown leaves the standalone handle available
        for inspection after the thread ends.
        """
        radio = self.radio
        if radio is None:
            return
        # Only an explicit flag opts into the restore barrier.
        restores = getattr(radio, "restores_interface", False) is True
        if self.receivers is not None or self.state.profile.key == "mediatek" or restores:
            self._close_receiver()
            return
        if self.state.profile.key == "aiov2":
            radio.close()
            if detach:
                self.radio = None
            return
        if detach:
            self.radio = None
        try:
            radio.close()
        except Exception:  # noqa: BLE001
            pass

    def _release_monitor(self):
        """Stop the frame reader before its interface returns to managed mode.

        The stock card is a monitor only while its receiver is open. What the
        reader heard is kept, so the tables resume where they stopped when the
        receiver is selected again; entries still age out by their own clocks.
        """
        worker, self.monitor_worker = self.monitor_worker, None
        if worker is not None:
            worker.stop()
            if worker.ident is not None:
                worker.join(timeout=3.0)
            # A reader that outlived its stop may still be feeding its tables.
            self._observatory = None if worker.is_alive() else getattr(worker, "observatory", None)
        self._channel_time_mark = None
        with self.lock:
            self.state.survey_running = False
            self.state.wifi_channel_mhz = 0
            self.state.wifi_busy = {}
            self.state.wifi_tuned = ()

    def _release_for_badge(self):
        """Stop the badge's access point when it is on the card this listen needs.

        The caller has already made `radios_in_use` name that card, so the
        network is not started again underneath the listen.
        """
        release = self.release_radio
        if release is not None and not release():
            raise HogError("the Wi-Fi card is still the badge's network; the listen did not start")

    def _prepare_route_resource(self, route):
        # The card leaves the badge's network before monitor mode takes it.
        # The flag stays up until the selected receiver itself says so, so a
        # gap between this and the profile change cannot start the network.
        entering = route is not None and getattr(route, "resource", "") == "ac1200"
        if entering:
            self._radio_held = True
            self._release_for_badge()
        else:
            self._radio_held = False
        if self.wifi_worker is None:
            return
        if route.resource == "ac1200":
            if not self.wifi_worker.suspend(timeout=2.0):
                raise HogError("AC1200 survey has not confirmed completion; %s" % (
                    "switch again when the scan ends" if route.profile.key == "ac1200" else "I/Q remains stopped"))
        else:
            self.wifi_worker.resume()

    def _wifi_conflicts(self):
        return self.receivers is not None and (
            self._survey_active or self.receivers.get(self.state.profile.key).resource == "ac1200")

    def _routed_survey(self, command, args):
        """Lend AC1200 to an explicit survey, then restore the selected route."""
        # The card may be the badge's access point. It is named busy, and
        # given up, before the spectrum stops: a failure here leaves the
        # receiver where it was.
        self._radio_held = True
        try:
            self._release_for_badge()
        except (HogError, OSError) as exc:
            self._radio_held = False
            self._route_blocked = True
            with self.lock:
                self.state.error = "survey handoff failed: %s" % exc
            return True
        try:
            if not self._survey_active:
                with self.lock:
                    self.state.acquisition_generation += 1
                    self.state.connected = False
                    self.state.receiver_status = "AC1200 survey; spectrum idle"
                self._stop_streams()
                self._close_receiver()
                self._acquisition_cancel.clear()
                self._clear_receiver_history()
                self._survey_active = True
                self._route_blocked = False
                self._survey_deadline = time.monotonic() + 185.0
                self.wifi_worker.resume()
            self.wifi_worker.post(command, *args)
        except (HogError, OSError) as exc:
            self._route_blocked = True
            with self.lock:
                self.state.error = "survey handoff failed: %s" % exc
        finally:
            self._radio_held = False
        return True

    def _finish_routed_survey(self):
        if not self._survey_active:
            return
        if not self.wifi_worker.activity_done.is_set():
            if time.monotonic() < self._survey_deadline:
                return
            self._route_blocked = True
            self._survey_active = False
            with self.lock:
                self.state.error = "survey did not confirm completion; I/Q remains stopped"
            return
        self._survey_active = False
        try:
            self._connect()  # Resource barrier proves the Wi-Fi owner released.
        except (HogError, OSError) as exc:
            self._route_blocked = True
            with self.lock:
                self.state.error = "survey restore failed: %s" % exc

    def configure_wifi(self, radio_factory, *, auto_scan=True):
        """Attach the independent Wi-Fi receiver before starting the engine."""
        if self.ident is not None or self.wifi_worker is not None:
            raise RuntimeError("configure the Wi-Fi receiver once, before starting hog")
        if self.state.profile.key not in ("aiov2", "c5"):
            raise ValueError("a companion Wi-Fi receiver requires an AIO v2 or C5 profile")
        from .wifi_worker import WiFiWorker
        self.wifi_worker = WiFiWorker(radio_factory, self.state, self.lock, auto_scan=auto_scan)
        with self.lock:
            self.state.wifi_enabled = True

    def configure_observers(self, *, monitor=None, bluetooth=None, bluetooth_at_start=False):
        """Install the frame and Bluetooth readers' factories before starting.

        ``monitor`` returns a started-on-demand thread reading frames from the
        receiver's monitor interface; ``bluetooth`` returns the passive LE
        reader or raises OSError with the reason there is none.

        ``bluetooth_at_start`` starts that reader with the engine instead of
        when its view first opens. The AC1200's controller stops answering
        after about two idle minutes and Linux then resets the whole USB
        device, which would take a snapshot session's receiver with it; a
        controller that scans from the start is never idle. A stock monitor
        that joins an AIO or C5 session is the same hazard once it is
        selected, so opening that receiver starts the scan even when this
        flag is false. The flag stays false there: a launch that never
        selects the card sends the controller nothing.
        """
        if self.ident is not None:
            raise RuntimeError("configure observers once, before starting hog")
        self._monitor_factory, self._bluetooth_factory = monitor, bluetooth
        self._bluetooth_at_start = bool(bluetooth_at_start and bluetooth is not None)

    def _start_observers(self):
        # The snapshot card is already a monitor, so its reader can start
        # now. The stock card is still managed until open(); a reader started
        # here exits and sits out its retry, and the first seconds of the
        # hop are silent. The hop round starts that reader once open() has
        # the interface listening. A session that starts on another receiver
        # has no monitor interface yet either.
        if self.state.profile.monitor_hop and self.state.profile.key != "ac1200":
            self._ensure_monitor()
        if self._bluetooth_at_start:
            self._ensure_bluetooth()

    def _ensure_monitor(self):
        if self.monitor_worker is None and self._monitor_factory is not None and not self.stop_flag:
            worker = self._monitor_factory(self.state, self.lock)
            if self._observatory is not None and hasattr(worker, "observatory"):
                worker.observatory = self._observatory
            self.monitor_worker = worker
            worker.start()

    def _ensure_bluetooth(self):
        """Start the passive Bluetooth reader the first time its view opens."""
        worker = self.bluetooth_worker
        if worker is not None and worker.is_alive():
            self._bluetooth_retry = False       # a retry asked for while one reads is already answered
            return
        if worker is not None and not self._bluetooth_retry:
            return
        self._bluetooth_retry = False
        if self._bluetooth_factory is None or self.stop_flag:
            with self.lock:
                if not self.state.bt_status:
                    self.state.bt_status = {"running": False, "error": "no Bluetooth controller configured"}
            return
        # The controller shares the card with the badge's network. The scan
        # keeps running after its view closes, so the card stays taken.
        self._radio_held = True
        try:
            self._release_for_badge()
        except HogError as exc:
            self._radio_held = False
            self.bluetooth_worker = None
            with self.lock:
                self.state.bt_status = {"running": False, "error": clean_text(str(exc), 200)}
            self.log("Bluetooth: %s" % exc)
            return
        try:
            self.bluetooth_worker = self._bluetooth_factory(self.state, self.lock)
        except OSError as exc:
            self.bluetooth_worker = None
            self._radio_held = False
            with self.lock:
                self.state.bt_status = {"running": False, "error": clean_text(str(exc), 200)}
            return
        try:
            self.bluetooth_worker.start()
        finally:
            self._radio_held = False        # the running reader is what keeps the card
        self.log("Bluetooth: passive scan on %s" % self.bluetooth_worker.controller)

    def _stop_observers(self):
        for worker in (self.monitor_worker, self.bluetooth_worker):
            if worker is not None:
                worker.stop()
        for worker in (self.monitor_worker, self.bluetooth_worker):
            if worker is not None and worker.ident is not None:
                worker.join(timeout=3.0)

    def _wifi_command(self, cmd):
        # With the AC1200 itself selected the companion is suspended and the
        # receiver's own hop, hold and scope controls answer instead.
        if self.wifi_worker is None or self.state.profile.key == "ac1200":
            return None
        return {"wifi_scan": "scan", "wifi_select": "select", "wifi_status": "status",
                "survey_control": "control"}.get(cmd)

    def log(self, msg: str):
        with self.lock:
            self.state.log.append("%s %s" % (time.strftime("%H:%M:%S"), msg))

    def airband_requested(self):
        """Under the state lock, include a queued listen or close in input routing."""
        if self._airband_request is not None:
            listen, done = self._airband_request
            if not done.is_set():
                return listen
        return self.state.aircraft_listen

    def request_aircraft_source(self, *args):
        """Do not save a choice behind a badge request that leaves aircraft reception."""
        with self.lock:
            mode = self.state.mode
            if self._view_request is not None and not self._view_request.done.is_set():
                cmd, target = self._view_request
                # A receiver switch can restore any of its saved views.
                mode = target[0] if cmd == "mode" and target else None
            if mode != "ADSB" or self.airband_requested():
                return None
            request = _Command("aircraft_source", args)
            self.cmds.put(request)
            return request.done

    def post(self, cmd: str, *args):
        wifi_command = self._wifi_command(cmd)
        if wifi_command is not None and (not self._wifi_conflicts() or wifi_command == "control"):
            # Wi-Fi never waits for an AIO read or asks its stream to stop.
            # A scan that might be on the badge's card is queued instead, so
            # the engine thread can stop that network before the scan starts.
            if self.release_radio is None or wifi_command == "control":
                return self.wifi_worker.post(wifi_command, *args)
        if cmd == "quit":
            # Reads poll this flag even while a synchronous scan is waiting
            # for its first reply. The queue wakes a disconnected/paused wait.
            self.stop_flag = True
            if self.wifi_worker is not None:
                self.wifi_worker.post("quit")
        request = _Command(cmd, args)
        if self.receivers is not None and cmd in ("tune", "centre", "band", "mode", "receiver", "receiver_next"):
            # Reject gaps before invalidating a perfectly good acquisition.
            # Generation advances at request time so a slow old snapshot
            # cannot publish while its handoff waits in this queue.
            with self.lock:
                try:
                    route = self._route_intent(cmd, args)
                except (ValueError, TypeError, IndexError):
                    route = None
                if route is not None and (cmd not in ("receiver", "receiver_next") or
                                          route.profile.key != self.state.profile.key or
                                          self._route_blocked or not self.state.connected):
                    self.state.acquisition_generation += 1
                    if route.profile.key != self.state.profile.key and not self._streaming:
                        self._acquisition_cancel.set()
        if cmd in ("mode", "receiver", "receiver_next", "aircraft_listen"):
            with self.lock:
                if cmd == "aircraft_listen":
                    listen = bool(args[0]) if args else not self.airband_requested()
                    self._airband_request = (listen, request.done)
                else:
                    self._view_request = request
                self.cmds.put(request)
        else:
            self.cmds.put(request)
        return request.done

    def _drain_cmds(self, block: float = 0.0) -> bool:
        """Apply queued UI commands; returns True if the mode changed."""
        if self._pending_route is not None:
            # A stream's failed STOP may enter recovery before the deferred
            # handoff runs. Keep later requests behind its ownership barrier
            # and do not replace the original completion receipt.
            if block > 0:
                time.sleep(min(block, 0.05))
            return True
        changed = False
        try:
            while not self.stop_flag:
                request = self.cmds.get(block=block > 0, timeout=block if block > 0 else None)
                cmd, args = request
                if self.stop_flag:
                    break
                block = 0.0
                try:
                    changed |= self._apply(cmd, args)
                finally:
                    # Rejections also finish the request: the UI must then
                    # route input using the mode the engine actually kept.
                    if isinstance(request, _Command):
                        if self._pending_route is not None:
                            self._pending_route_done = request.done
                        else:
                            request.done.set()
                if self._pending_route is not None:
                    # Resolve later intent against the destination profile,
                    # after the running stream's finally block has stopped.
                    break
        except queue.Empty:
            pass
        self._refresh_airband_buffer()
        return changed

    def _resolve_control(self, key: str):
        """Resolve relative input here, after all earlier queued commands.

        The UI may read several keys before this thread runs. Sending their
        intent keeps repeats and mode changes from using the same old state.
        Only this thread changes settings, through _apply below.
        """
        s = self.state
        if s.mode == "ADSB" and key in ("LEFT", "RIGHT", "PGUP", "PGDN", "HOME", "END",
                                        "b", "r", "n", "v", "t"):
            return None
        if key in ("LEFT", "RIGHT", "PGUP", "PGDN", "HOME", "END"):
            if s.mode == "DATA":
                return "centre", packet_radio.preset(s.centre_mhz, key)
            limits = voice_limits(s.mode)
            if limits:
                low, high = limits
                if s.mode in SIDEBAND_MODES:
                    step = {"LEFT": -0.001, "RIGHT": 0.001, "PGUP": -0.1, "PGDN": 0.1}.get(key, 0)
                    value = sideband_move(s.centre_mhz, step) if step else s.centre_mhz
                else:
                    step = {"LEFT": -0.00625, "RIGHT": 0.00625, "PGUP": -1, "PGDN": 1}.get(key, 0)
                    value = max(low, min(high, s.centre_mhz + step))
                return "centre", tuned_mhz(low if key == "HOME" else high if key == "END" else value, s.profile)
            if s.mode == "FM":
                step = {"LEFT": -0.1, "RIGHT": 0.1, "PGUP": -1, "PGDN": 1}.get(key, 0)
                value = max(FM_MIN_MHZ, min(FM_MAX_MHZ, s.centre_mhz + step))
                return "centre", round(FM_MIN_MHZ if key == "HOME" else FM_MAX_MHZ if key == "END" else value, 3)
            if s.mode == "BLE" and key in ("LEFT", "RIGHT"):
                order = (37, 38, 39)
                index = order.index(s.ble_channel) if s.ble_channel in order else 0
                return "ble_channel", order[(index + (-1 if key == "LEFT" else 1)) % len(order)]
            step = {"LEFT": -s.profile.tune_step, "RIGHT": s.profile.tune_step,
                    "PGUP": -20, "PGDN": 20}.get(key, 0)
            if s.mode == "PANO":
                lo, hi = s.profile.bands[s.band]["f0"], s.profile.bands[s.band]["f1"]
                value = max(lo, min(hi, s.centre_mhz + step))
            else:
                lo, hi = rx_window(s.centre_mhz, s.profile.rx_windows)
                value = rx_clamp(s.centre_mhz + step, step, s.profile.rx_windows)
            return "centre", tuned_mhz(lo if key == "HOME" else hi if key == "END" else value, s.profile)
        if key in ("g", "G"):
            # Manual steps start from the gain automatic gain last chose, so
            # a nudge adjusts the working level instead of jumping to 30 dB.
            default_gain = (s.rf_gain_index if s.rf_gain_index is not None
                            else rfauto.default_index(s.gain_values) if s.gain_values else 60)
            gain = _clamp_gain(s.gain if s.gain is not None else default_gain, s.gain_range)
            step = s.gain_range[2]
            delta = step if s.gain_values else max(1, 2 // step) * step
            return "gain", _clamp_gain(gain + (-delta if key == "g" else delta), s.gain_range)
        if key == "b" and s.profile.key == "aiov2":
            values = aio_bandwidth_choices(s.mode)
            current = s.bandwidth if s.bandwidth in values else aio_programmed_bandwidth(s.mode, s.bandwidth)
            if current not in values:
                current = values[0]
            return "bandwidth", values[(values.index(current) + 1) % len(values)]
        cycles = {
            "TAB": ("mode", tuple(mode for mode in ("PANO", "LIVE", "BLE") if mode in s.profile.modes), "PANO"),
            "b": ("bandwidth", s.profile.bandwidths, 0),
            "r": ("rate", tuple(s.profile.rates), 0),
            "n": ("nfft", snapshot_ffts(s.profile, s.radio_caps), 1024),
            "v": ("navg", snapshot_averages(s.nfft, s.profile, s.radio_caps), 4),
        }
        if key in cycles:
            field, values, fallback = cycles[key]
            value = getattr(s, field)
            return field, values[(values.index(value) + 1) % len(values)] if value in values else fallback
        if key == "t":
            field = "ble_hop" if s.mode == "BLE" else "continuous"
            return field, not getattr(s, field)
        if key in ("SPACE", "p"):
            field = "paused" if key == "SPACE" else "peak_hold"
            return field, not getattr(s, field)
        return None

    def _apply(self, cmd: str, args) -> bool:
        wifi_command = self._wifi_command(cmd)
        if wifi_command is not None:
            if self._wifi_conflicts() and wifi_command != "control":
                return self._routed_survey(wifi_command, args)
            if wifi_command != "control" and self.release_radio is not None:
                self._radio_held = True
                try:
                    self._release_for_badge()
                    self.wifi_worker.post(wifi_command, *args)
                except HogError as exc:
                    with self.lock:
                        self.state.error = str(exc)
                    self.log(str(exc))
                finally:
                    self._radio_held = False
                return False
            self.wifi_worker.post(wifi_command, *args)
            return False  # The primary acquisition has no work to interrupt.
        if self.receivers is not None and cmd in ("tune", "centre", "band", "mode", "receiver", "receiver_next"):
            try:
                route = self._route_intent(cmd, args)
            except (ValueError, TypeError, IndexError) as exc:
                with self.lock:
                    self.state.error = str(exc)
                return False
            if (route.profile.key != self.state.profile.key or self._route_blocked or
                    (cmd in ("receiver", "receiver_next") and not self.state.connected)):
                return self._handoff(route, cmd, args)
        if cmd in ("receiver", "receiver_next"):
            if self.receivers is None:
                with self.lock:
                    self.state.error = "no receiver routes configured"
            return False
        if self.state.profile.key == "ac1200":
            # In a session with other receivers the band keys also reach this
            # one: a band it owns is the Wi-Fi band it watches, and the next
            # band may belong to another receiver (resolved below).
            if cmd == "band" and self.receivers is not None:
                return self._apply_wifi_band(args)
            if (cmd not in ("mode", "survey_control", "wifi_select", "radio_status", "quit", "bluetooth_retry")
                    and not (cmd == "band_next" and self.receivers is not None)):
                with self.lock:
                    self.state.error = "AC1200 provides Wi-Fi scans; this control needs an I/Q receiver"
                return False
            if cmd == "wifi_select":
                if self.state.profile.monitor_hop:
                    return self._apply_wifi_hold(args)
                return self._apply_wifi_scan_channel(args)
        if cmd == "bluetooth_retry":
            self._bluetooth_retry = True
            return False
        if cmd == "wifi_select" and self.state.profile.key == "mediatek":
            return self._apply_wifi_hold(args)
        if cmd == "control":
            resolved = self._resolve_control(args[0])
            if resolved is None:
                return False
            cmd, value = resolved
            return self._apply(cmd, (value,))
        s = self.state
        if cmd == "band_next":
            names = self.receivers.bands if self.receivers else tuple(s.profile.bands)
            index = names.index(s.band) if s.band in names else -1
            return self._apply("band", (names[(index + 1) % len(names)],))
        if cmd == "tune":
            if s.mode == "ADSB":
                return self._apply("centre", args)
            if s.mode == "VTX" and s.profile.video_window:
                # A video carrier need not sit on the tuning grid: the tuner
                # takes the nearest centre and the analysis the exact offset.
                mhz = float(args[0])
                if not s.profile.supports_video(mhz):
                    with self.lock:
                        s.error = "video carriers are watched from %d to %d MHz" % s.profile.video_window
                    return False
                with self.lock:
                    s.centre_mhz = round(mhz, 3)
                    s.error = ""
                    self._reset_video_scan()
                    self._clear_video()
                return True
            if not s.profile.supports_frequency(float(args[0])):
                return False
            mhz = tuned_mhz(args[0], s.profile)
            changed = False
            if s.mode == "PANO":
                plan = s.profile.bands[s.band]
                if not (plan["f0"] <= mhz <= plan["f1"]):
                    name = next((name for name, band in s.profile.bands.items()
                                 if band["f0"] <= mhz <= band["f1"]), None)
                    changed = self._apply("band", (name,)) if name else self._apply("mode", ("LIVE",))
            elif s.mode not in ("LIVE", "VTX", "TETRA", "DATA") + AUDIO_MODES:
                changed = self._apply("mode", ("LIVE",))
            return self._apply("centre", (mhz,)) or changed
        # A radio that is still being opened, or has stopped answering, takes
        # no commands; the settings are kept and restored on the next connect.
        r = self.radio if s.connected and not self._needs_sync else None
        if self._needs_sync:
            self._rx_dirty = True
        try:
            if cmd == "snapshot_lane":
                if s.profile.key != "mediatek" or s.mode not in ("PANO", "LIVE"):
                    return False
                self._floor.clear()
                self._lora = lora.Tracker()
                with self.lock:
                    s.snapshot_lane ^= 1
                    s.acquisition_generation += 1
                    self._clear_spectrum()
                    s.lora = {}
                return True
            if cmd == "capture" and not s.profile.raw_capture:
                raise HogError("raw recording is not supported by this receiver's sample format")
            if cmd == "gain" and not s.profile.gain_control:
                raise HogError("this receiver has no validated gain control")
            requested_mode = args[0] if cmd == "mode" else "VTX" if cmd.startswith("vtx_") and cmd != "vtx_close" else None
            if requested_mode and requested_mode not in s.profile.modes:
                raise HogError("%s does not support %s mode" % (s.profile.key, requested_mode))
            if cmd.startswith("fm_") and "FM" not in s.profile.modes:
                raise HogError("FM audio needs the AIO v2 RTL-SDR")
            if cmd == "voice_squelch":
                if not all(mode in s.profile.modes for mode in VOICE_MODES):
                    raise HogError("Voice audio needs the AIO v2 RTL-SDR")
                if s.mode == "TETRA":
                    return False
                delta = float(args[0])
                if not math.isfinite(delta):
                    raise HogError("Squelch change must be finite")
                with self.lock:
                    s.voice_squelch_db = round(max(0.0, min(40.0, s.voice_squelch_db + delta)), 1)
                    if s.aircraft_scan and s.voice_squelch_db <= 0:
                        # A 0 dB threshold is continuous monitoring. End even
                        # a parked scan without interrupting its audio stream.
                        self._cancel_airband_scan()
                        s.fm_status = "Scan stopped - a 0 dB squelch opens every channel"
                        s.aircraft_status = airband_listening_status(s.aircraft_comms_mhz, s.aircraft_source)
                return False
            if cmd == "aircraft_source":
                if s.mode != "ADSB" or "ADSB" not in s.profile.modes or s.aircraft_listen:
                    return False
                if not args or not isinstance(args[0], str):
                    raise HogError("Unknown aircraft source")
                name, dwell = args[0], 0
                members = tuple(aircraft_sources.SOURCES)
                if name == "all":
                    dwell = args[1] if len(args) > 1 else aircraft_sources.DEFAULT_DWELL_S
                    if type(dwell) is not int or dwell not in aircraft_sources.DWELL_SECONDS:
                        raise HogError("Unknown aircraft dwell time")
                    if len(args) > 3:
                        raise HogError("Invalid aircraft scan selection")
                    if len(args) == 3:
                        try:
                            members = aircraft_sources.scan_members(args[2])
                        except ValueError as exc:
                            raise HogError(str(exc)) from exc
                    name = s.aircraft_source if s.aircraft_source in members else members[0]
                elif name not in aircraft_sources.SOURCES or len(args) != 1:
                    raise HogError("Unknown aircraft source")
                return self._switch_aircraft_source(name, members=members, dwell=dwell)
            if cmd in ("aircraft_listen", "aircraft_comms", "aircraft_comms_step",
                       "aircraft_buffer", "aircraft_replay"):
                if "ADSB" not in s.profile.modes:
                    raise HogError("Airband listening needs the AIO v2 RTL-SDR")
                if s.mode != "ADSB":
                    return False
            if cmd == "aircraft_buffer":
                enabled = bool(args[0]) if args else not s.aircraft_buffer
                if not enabled:
                    self._cancel_airband_replay()
                    self._airband_buffer.clear()
                with self.lock:
                    s.aircraft_buffer = enabled
                self._refresh_airband_buffer()
                return False
            if cmd == "aircraft_replay":
                if s.aircraft_listen:
                    self._seek_airband_replay(args[0])
                return False
            if cmd == "aircraft_listen":
                listen = (not s.aircraft_listen) if not args else bool(args[0])
                if listen == s.aircraft_listen:
                    return False
                carrier = None
                if listen and len(args) > 1:
                    # Check the displayed assignment after earlier queued commands.
                    # Reject it without touching either the stream or the AM dial.
                    carrier = args[1].live_carrier(s)
                    if carrier is None:
                        return False
                if not listen:
                    self._cancel_airband_replay()
                # Either direction is an acquisition gap: readsb must not join
                # two RF timelines, and audio DSP must not bridge a retune.
                self._stop_streams(keep_aircraft=listen)
                with self.lock:
                    # Retrying this receiver/audio path resolves its own
                    # failure state. A capture-save or rejected control
                    # error still needs to remain visible across the handover.
                    if s.error in (s.aircraft_error, self._fm_audio_error,
                                   self._aircraft_acquisition_error, AIRBAND_SCAN_SQUELCH_ERROR):
                        s.error = ""
                    s.aircraft_listen = listen
                    self._cancel_airband_scan()
                    self._aircraft_acquisition_error = ""
                    self._airband_skip.clear()
                    s.aircraft_scan_hits = s.aircraft_scan_skipped = ()
                    self._fm_audio_error = ""
                    s.fm_snr_db = None
                    s.voice_squelch_open = False
                    s.aircraft_error = ""
                    if listen:
                        if carrier is not None:
                            s.aircraft_comms_mhz = tuned_mhz(carrier, s.profile)
                        s.fm_status = "Starting airband audio"
                        s.aircraft_status = airband_listening_status(s.aircraft_comms_mhz, s.aircraft_source)
                    else:
                        s.fm_status = ""
                        s.aircraft_status = "Starting " + aircraft_sources.SOURCES[s.aircraft_source].program
                return True
            if cmd in ("aircraft_scan", "aircraft_speech_scan"):
                if not s.aircraft_listen:
                    return False
                speech_scan = cmd == "aircraft_speech_scan"
                same_mode = s.aircraft_scan_speech == speech_scan
                scan = (not s.aircraft_scan or not same_mode) if not args else bool(args[0])
                if scan == s.aircraft_scan and (not scan or same_mode):
                    return False
                if scan and s.voice_squelch_db <= 0:
                    raise HogError(AIRBAND_SCAN_SQUELCH_ERROR)
                if scan and speech_scan:
                    # Check the optional dependency before disturbing playback
                    # or a running activity scan. Never silently substitute RF.
                    try:
                        speech.SpeechDetector()
                    except HogError as exc:
                        self._airband_speech_error = str(exc)
                        raise
                if scan:
                    self._stop_streams()
                with self.lock:
                    if scan:
                        s.aircraft_scan = True
                        s.aircraft_scan_speech = speech_scan
                        if self._airband_hit_speech != speech_scan:
                            s.aircraft_scan_hits = ()
                        self._airband_hit_speech = speech_scan
                        if s.error in (AIRBAND_SCAN_SQUELCH_ERROR, self._airband_speech_error):
                            s.error = ""
                        self._airband_speech_error = ""
                        self._airband_scan_generation += 1
                        s.aircraft_scan_position, s.aircraft_scan_total = 0, len(airband.scan_windows())
                        self._airband_scan_index = airband.window_index(s.aircraft_comms_mhz)
                        self._airband_speech_cursor.clear()
                        s.aircraft_scan_holding = False
                        s.fm_snr_db = None
                        s.voice_squelch_open = False
                        s.fm_status = self._airband_scan_status()
                        s.aircraft_status = AIRBAND_SCANNING_STATUS % aircraft_sources.SOURCES[s.aircraft_source].tuning
                    else:
                        # A parked scan keeps playing its channel; a sweep
                        # settles on the channel it last showed.
                        self._cancel_airband_scan()
                        s.fm_status = "Scan stopped at %s MHz" % airband_frequency(s.aircraft_comms_mhz)
                        s.aircraft_status = airband_listening_status(s.aircraft_comms_mhz, s.aircraft_source)
                return True
            if cmd == "aircraft_scan_delay":
                if s.mode == "ADSB" and s.aircraft_listen:
                    with self.lock:
                        delays = airband.SCAN_DELAYS_S
                        index = delays.index(s.aircraft_scan_delay_s)
                        s.aircraft_scan_delay_s = delays[(index + 1) % len(delays)]
                # Changing the quiet interval must not drop audio or reset
                # the last observed activity on the parked channel.
                return False
            if cmd == "aircraft_scan_clear":
                if s.mode == "ADSB" and s.aircraft_listen:
                    with self.lock:
                        self._airband_skip.clear()
                        s.aircraft_scan_skipped = ()
                return False
            if cmd in ("aircraft_scan_skip", "aircraft_scan_next"):
                if not (s.aircraft_listen and s.aircraft_scan and s.aircraft_scan_holding):
                    return False
                self._stop_streams()
                with self.lock:
                    if cmd == "aircraft_scan_skip":
                        self._airband_skip.add(s.aircraft_comms_mhz)
                        s.aircraft_scan_skipped = tuple(sorted(self._airband_skip))
                    s.aircraft_scan_holding = False
                    s.fm_snr_db = None
                    s.voice_squelch_open = False
                    s.fm_status = ("Skipping %s MHz for this scan" % airband_frequency(s.aircraft_comms_mhz)
                                   if cmd == "aircraft_scan_skip" else self._airband_scan_status())
                    s.aircraft_status = AIRBAND_SCANNING_STATUS % aircraft_sources.SOURCES[s.aircraft_source].tuning
                return True
            if cmd in ("aircraft_comms", "aircraft_comms_step"):
                mhz = airband_step(s.aircraft_comms_mhz, args[0]) if cmd == "aircraft_comms_step" else float(args[0])
                if not VOICE_MIN_MHZ <= mhz <= VOICE_MAX_MHZ or not rx_tunable(mhz, s.profile.rx_windows):
                    raise HogError("Airband audio tunes 29.05 to 1740 MHz")
                mhz = tuned_mhz(mhz, s.profile)
                scanning = s.aircraft_scan
                if scanning:
                    with self.lock:
                        # Manual tuning ends a scan, as it ends a broadcast seek.
                        self._cancel_airband_scan()
                        s.fm_status = "Scan stopped at %s MHz" % airband_frequency(s.aircraft_comms_mhz)
                        s.aircraft_status = airband_listening_status(s.aircraft_comms_mhz, s.aircraft_source)
                if mhz == s.aircraft_comms_mhz:
                    return scanning
                if s.aircraft_listen:
                    self._stop_streams()
                with self.lock:
                    s.aircraft_comms_mhz = mhz
                    if s.aircraft_listen:
                        s.fm_status = "Tuning %s MHz" % airband_frequency(mhz)
                        s.fm_snr_db = None
                        s.voice_squelch_open = False
                        s.aircraft_status = airband_listening_status(mhz, s.aircraft_source)
                return s.aircraft_listen
            if cmd == "fm_seek":
                if s.mode in (*VOICE_MODES, "TETRA"):
                    return False
                if s.mode != "FM":
                    self._apply("mode", ("FM",))
                direction = -1 if args and args[0] < 0 else 1
                self._stop_streams()
                origin = s.centre_mhz
                channels = [n / 10 for n in range(round(FM_MIN_MHZ * 10), round(FM_MAX_MHZ * 10) + 1)]
                cycle_mhz = len(channels) / 10
                # Skip the current channel and its immediate shoulder. Seeking
                # should find another station rather than re-detect this one.
                channels = [f for f in channels if abs(f - origin) >= 0.15]
                channels.sort(key=lambda f: ((f - origin) * direction) % cycle_mhz)
                self._fm_scan_plan = collections.deque(channels)
                self._fm_seek_origin = origin
                self._fm_candidate = False
                with self.lock:
                    s.fm_seeking = True
                    s.fm_direction = direction
                    s.fm_scan_position = 0
                    s.fm_scan_total = len(channels)
                    self._fm_next_candidate()
                return True
            if cmd == "fm_seek_stop" and s.mode == "FM":
                with self.lock:
                    if s.fm_seeking:
                        s.band_mhz["fm"] = s.centre_mhz
                    self._cancel_fm_seek()
                    s.fm_status = "Seek stopped"
                return True
            if cmd == "fm_volume":
                delta = float(args[0])
                if not math.isfinite(delta):
                    raise HogError("FM volume change must be finite")
                with self.lock:
                    s.fm_volume = round(max(0.0, min(1.0, s.fm_volume + delta)), 2)
                self._airband_replay.set_volume(s.fm_volume, s.fm_muted)
                return False
            if cmd == "fm_mute":
                with self.lock:
                    s.fm_muted = bool(args[0]) if args else not s.fm_muted
                self._airband_replay.set_volume(s.fm_volume, s.fm_muted)
                return False
            if cmd == "rf_denoise":
                if not all(mode in s.profile.modes for mode in VOICE_MODES):
                    raise HogError("Noise reduction needs the AIO v2 voice modes")
                with self.lock:
                    s.rf_denoise = bool(args[0]) if args else not s.rf_denoise
                return False
            if cmd == "audio_record":
                if not all(mode in s.profile.modes for mode in AUDIO_MODES):
                    raise HogError("Audio recording needs the AIO v2 audio modes")
                with self.lock:
                    s.audio_record = bool(args[0]) if args else not s.audio_record
                    recording = s.audio_record
                if not recording:
                    self._stop_recording()
                return False
            if cmd == "survey_control" and "WIFI" not in s.profile.modes:
                raise HogError("%s does not support Wi-Fi surveys" % s.profile.key)
            if cmd in ("ble_channel", "ble_hop") and "BLE" not in s.profile.modes:
                raise HogError("%s does not support BLE" % s.profile.key)
            if cmd == "continuous" and args[0] and not s.profile.continuous:
                raise HogError("%s does not support continuous spectrum mode" % s.profile.key)
            if cmd == "rate" and args[0] not in s.profile.rates:
                raise HogError("unsupported sample rate for %s" % s.profile.key)
            if cmd == "bandwidth" and args[0] not in s.profile.bandwidths:
                raise HogError("unsupported bandwidth for %s" % s.profile.key)
            if cmd == "nfft" and args[0] not in snapshot_ffts(s.profile, s.radio_caps):
                raise HogError("unsupported FFT size for %s" % s.profile.key)
            if cmd == "navg" and args[0] not in snapshot_averages(s.nfft, s.profile, s.radio_caps):
                raise HogError("%s snapshots at %d points take at most %d averages" % (
                    s.profile.key, s.nfft, max(snapshot_averages(s.nfft, s.profile, s.radio_caps))))
            if cmd == "trigger":
                level, key = args
                if level is not None and type(level) is not int:
                    raise HogError("Trigger level must be a whole number of dB")
                with self.lock:
                    if s.mode != "LIVE" or not s.live_history or s.live_history[-1].measurement.key != key:
                        raise HogError("LIVE settings changed. Check the trigger level again.")
                    low, high = s.live_history[-1].trigger_limits
                    if level is not None and not low <= level <= high:
                        raise HogError("Trigger level must be %d to %d dB" % (low, high))
                    s.trigger_db = level
                    if level is not None:
                        s.paused = False
                return False
            if cmd == "vtx_open":
                with self.lock:
                    if s.mode != "VTX":
                        s.reset_live_history()
                        # A C5 survey is a visit that ends by itself; the
                        # snapshot receiver's Wi-Fi table is a place to return to.
                        visit = s.mode == "WIFI" and s.profile.key != "mediatek"
                        self._vtx_return = (self._prev_mode if visit else s.mode, s.centre_mhz)
                    s.mode = "VTX"
                    s.error = ""
                    if args and rx_tunable(float(args[0]), s.profile.rx_windows):
                        s.centre_mhz = tuned_mhz(args[0], s.profile)
                    self._reset_video_scan()
                    self._clear_video()
                    if s.profile.key == "mediatek" and not args:
                        # A pass over every preset takes about a second here,
                        # so the view opens scanning instead of waiting on
                        # wherever the spectrum cursor happened to be.
                        if not 5640 <= s.centre_mhz <= 5950:
                            s.centre_mhz = 5800.0
                        self._vtx_group = self._vtx_pass = 0
                        s.vtx_scanning = True
                        s.vtx_scan_position, s.vtx_scan_total = 1, len(vtxsnap.scan_groups())
                        s.vtx_frequency = s.vtx_lo_mhz = s.centre_mhz
                    s.wf_acc = None
                return True
            if cmd == "vtx_close":
                with self.lock:
                    if s.mode != "VTX":
                        return False
                    s.mode, s.centre_mhz = self._vtx_return or ("LIVE", s.centre_mhz)
                    self._vtx_return = None
                    self._reset_video_scan()
                    self._clear_video()
                    s.wf_acc = None
                return True
            if cmd in ("vtx_scan", "vtx_seek") and s.mode == "VTX":
                with self.lock:
                    self._vtx_seek = None
                    if cmd == "vtx_scan" and s.vtx_scanning:
                        s.vtx_scanning = False
                    else:
                        self._vtx_scan_plan = video.scan_order(s.centre_mhz) if cmd == "vtx_seek" else video.CHANNELS
                        self._vtx_scan_index = 0
                        self._vtx_scan_complete = False
                        s.vtx_scanning = True
                        s.vtx_scan_best = ()
                        s.vtx_scan_position = 1
                        s.vtx_scan_total = len(self._vtx_scan_plan)
                        if s.profile.key == "mediatek":
                            # The snapshot receiver tests every preset of a
                            # tuning at once; the cursor moves when one is found.
                            groups = vtxsnap.scan_groups()
                            self._vtx_group = self._vtx_pass = 0
                            s.vtx_scan_total = len(groups)
                            if cmd == "vtx_seek":
                                # Start in the tuning that holds the carrier
                                # being left and walk upwards from it.
                                self._vtx_group = next((index for index, (_, presets) in enumerate(groups)
                                                        if presets[-1][0] >= s.centre_mhz), 0)
                                self._vtx_seek = (float(s.centre_mhz), 0)
                                s.vtx_scan_position = self._vtx_group + 1
                        else:
                            s.centre_mhz = float(self._vtx_scan_plan[0][0])
                    self._clear_video()
                return True
            if cmd == "vtx_dwell" and s.mode == "VTX":
                with self.lock:
                    index = VTX_DWELLS.index(s.vtx_dwell_s) if s.vtx_dwell_s in VTX_DWELLS else -1
                    s.vtx_dwell_s = VTX_DWELLS[(index + 1) % len(VTX_DWELLS)]
                return False
            if cmd == "vtx_step" and s.mode == "VTX":
                delta = int(args[0])
                if s.profile.key == "mediatek":
                    # Carriers are watched off-grid: the tuner takes the nearest
                    # 5 MHz centre and the analysis follows the exact offset.
                    with self.lock:
                        low, high = s.profile.video_window
                        s.centre_mhz = tuned_mhz(max(low, min(high, s.centre_mhz + delta)), s.profile)
                        self._reset_video_scan()
                        self._clear_video()
                    return True
                return self._apply("centre", (rx_clamp(s.centre_mhz + delta, delta, s.profile.rx_windows),))
            if cmd == "vtx_channel" and s.mode == "VTX":
                with self.lock:
                    s.centre_mhz = float(video.next_channel(s.centre_mhz, int(args[0])))
                    self._reset_video_scan()
                    self._clear_video()
                return True
            if cmd == "mode":
                # A preset supplies its own carrier. Validate before stopping
                # the stream, even when the previous dial was on HF.
                preset = len(args) > 1 and args[0] in ("FM", "NFM", "AM")
                dial = args[1] if preset else s.centre_mhz
                if preset:
                    if not s.profile.supports_frequency(dial):
                        raise HogError("frequency is outside the receiver")
                    if args[0] == "FM" and not FM_MIN_MHZ <= dial <= FM_MAX_MHZ:
                        raise HogError("FM audio tunes %g to %g MHz" % (FM_MIN_MHZ, FM_MAX_MHZ))
                    if s.mode == args[0]:
                        return self._apply("centre", (dial,))
                if voice_limits(args[0]) and not voice_tune_ok(args[0], dial):
                    raise HogError("%s; enter a frequency in LIVE first" % voice_tune_error(args[0]))
                if s.mode != args[0]:
                    if s.mode == "ADSB":
                        self._cancel_airband_replay()
                        self._airband_buffer.clear()
                        self._refresh_airband_buffer()
                    self._stop_streams()
                with self.lock:
                    if args[0] == "ADSB":
                        s.aircraft_failed_sources = ()
                    if s.mode == args[0]:
                        if s.profile.key == "ac1200" and s.mode == "WIFI" and not s.profile.monitor_hop:
                            s.survey_requested = True
                            return True
                        if s.mode == "DATA" and s.data_error:
                            if s.error == s.data_error:
                                s.error = ""
                            s.data_error = ""
                            return True
                        if s.mode == "TETRA" and (s.tetra_error or s.tetra_audio_error):
                            if s.tetra_error:
                                if s.error == s.tetra_error:
                                    s.error = ""
                                s.tetra_error = ""
                                s.tetra_status = "Starting TETRA decoder"
                            s.tetra_audio_error = ""
                            return True
                        if s.mode == "ADSB" and s.aircraft_error:
                            if s.error == s.aircraft_error:
                                s.error = ""
                            s.aircraft_error = ""
                            s.aircraft_status = "Starting " + aircraft_sources.SOURCES[s.aircraft_source].program
                            return True
                        return False
                    was_aircraft = s.mode == "ADSB"
                    if was_aircraft:
                        self._reset_aircraft_rotation()
                        s.aircraft_retained = None
                        s.aircraft_listen = False
                        self._cancel_airband_scan()
                        self._aircraft_acquisition_error = ""
                        self._airband_skip.clear()
                        s.aircraft_scan_hits = s.aircraft_scan_skipped = ()
                    was_audio = s.mode in AUDIO_MODES
                    if s.mode == "VTX":
                        self._reset_video_scan()
                        self._clear_video()
                    self._prev_mode = s.mode if s.mode != "WIFI" else self._prev_mode
                    s.reset_live_history()
                    if s.mode == "DATA":
                        s.reset_data()
                    s.mode = args[0]
                    if s.mode == "DATA":
                        if not packet_radio.protocol(s.centre_mhz):
                            s.centre_mhz = packet_radio.PRESETS[0]
                        s.error = ""
                        s.live = s.live_peak = s.live_measurement = None
                    if s.tetra_error and s.error == s.tetra_error:
                        s.error = ""
                    s.tetra_error = ""
                    if s.mode == "TETRA":
                        s.tetra_status = "Starting TETRA decoder"
                        s.error = ""
                        s.live = s.live_peak = s.live_measurement = None
                    if s.mode == "WIFI" and s.profile.monitor_hop:
                        s.error = ""
                        self._wifi_hop_key = None
                    elif s.mode == "WIFI" and s.profile.key == "ac1200":
                        s.survey_requested = True       # back from Bluetooth: the key asks for a scan
                    self._cancel_fm_seek()
                    self._fm_audio_error = ""
                    s.aircraft_error = ""
                    if s.mode == "ADSB":
                        s.centre_mhz = aircraft_sources.SOURCES[s.aircraft_source].mhz
                        s.aircraft_snapshot = None
                        s.aircraft_status = "Starting " + aircraft_sources.SOURCES[s.aircraft_source].program
                        s.error = ""
                        s.live = s.live_peak = s.live_measurement = None
                    elif was_aircraft:
                        s.aircraft_status = "Stopped"
                        s.error = ""
                    if s.mode == "PANO":
                        plan = s.profile.bands[s.band]
                        if not plan["f0"] <= s.centre_mhz <= plan["f1"]:
                            s.centre_mhz = s.band_mhz.get(s.band, band_default_mhz(s.band, s.profile.bands))
                            s.live = s.live_peak = s.live_measurement = None
                    if was_audio and s.mode not in AUDIO_MODES:
                        # Audio uses an offset LO and its own sample rate. Its
                        # peak bins cannot survive an exit, even via panorama.
                        s.live = s.live_peak = s.live_measurement = None
                    if s.mode in AUDIO_MODES:
                        if preset:
                            s.centre_mhz = tuned_mhz(dial, s.profile)
                        elif s.mode == "FM" and not FM_MIN_MHZ <= s.centre_mhz <= FM_MAX_MHZ:
                            s.centre_mhz = 98.0
                        s.fm_status = "Starting %s audio" % s.mode
                        s.fm_snr_db = None
                        s.voice_squelch_open = False
                        s.error = ""
                        s.live = s.live_peak = s.live_measurement = None
                    s.wf_acc = None
                return True
            if cmd == "band":
                name = args[0]
                if name not in s.profile.bands:
                    raise HogError("unsupported band for %s: %s" % (s.profile.key, name))
                centre = s.centre_mhz
                mode_changed = False
                # A band is asked for to be looked at. Views that show no
                # band (audio, aircraft, the tables and the video view) give
                # way to the panorama; with several receivers the band key
                # sends nothing else.
                if s.mode in STREAM_MODES or (
                        s.mode in ("WIFI", "BLE", "VTX") and "PANO" in s.profile.modes):
                    mode_changed = self._apply("mode", ("PANO",))
                with self.lock:
                    if name == s.band:
                        return mode_changed
                    old = s.band
                    s.reset_live_history()
                    if old in s.profile.bands and s.profile.bands[old]["f0"] <= s.centre_mhz <= s.profile.bands[old]["f1"]:
                        s.band_mhz[old] = float(s.centre_mhz)
                    s.band = name
                    plan = s.profile.bands[name]
                    s.pano = s.pano_peak = None
                    s.pano_rows = 0
                    s.pano_f0, s.pano_f1 = float(plan["f0"]), float(plan["f1"])
                    s.wf_acc = None
                    if plan["f0"] <= centre <= plan["f1"]:
                        s.centre_mhz = centre
                    if plan["f0"] <= s.centre_mhz <= plan["f1"]:
                        s.band_mhz[name] = float(s.centre_mhz)
                    else:
                        s.centre_mhz = float(s.band_mhz.get(name, band_default_mhz(name, s.profile.bands)))
                        s.live_peak = None
                return True
            if cmd == "centre":
                if s.mode == "ADSB":
                    source = aircraft_sources.SOURCES[s.aircraft_source]
                    if float(args[0]) != source.mhz:
                        raise HogError("Aircraft reception stays at %s; press 3 for live tuning" % source.tuning)
                    return False
                if not s.profile.supports_frequency(float(args[0])):
                    raise HogError("frequency is outside the receiver")
                if s.mode == "FM" and not FM_MIN_MHZ <= float(args[0]) <= FM_MAX_MHZ:
                    raise HogError("FM audio tunes %g to %g MHz" % (FM_MIN_MHZ, FM_MAX_MHZ))
                mhz = tuned_mhz(args[0], s.profile)
                if voice_limits(s.mode) and not voice_tune_ok(s.mode, mhz):
                    raise HogError(voice_tune_error(s.mode))
                if s.mode == "DATA" and not packet_radio.protocol(mhz):
                    raise HogError(packet_radio.BANDS)
                if s.mode in (*AUDIO_MODES, "TETRA", "DATA") and mhz == s.centre_mhz and not s.fm_seeking:
                    # Tuning keys clamp at the band edges. A repeated edge
                    # must not interrupt sound or discard the DSP history.
                    # Selecting a seek candidate still cancels the seek below.
                    return False
                if s.mode in (*AUDIO_MODES, "TETRA", "DATA"):
                    self._stop_streams()
                with self.lock:
                    if s.centre_mhz != mhz and s.mode in ("LIVE",) + AUDIO_MODES:
                        s.wf_acc = None
                        s.reset_live_history()
                    s.centre_mhz = mhz
                    if s.mode == "DATA":
                        s.reset_data()
                        s.error = ""
                    if s.mode == "TETRA":
                        s.tetra_status = "Tuning TETRA downlink"
                        s.tetra_error = s.error = ""
                    if s.mode == "VTX":
                        self._reset_video_scan()
                        self._clear_video()
                    if s.mode in AUDIO_MODES:
                        self._cancel_fm_seek()
                        s.fm_status = "Tuning %.*f MHz" % (s.profile.frequency_digits, s.centre_mhz)
                        s.fm_snr_db = None
                        s.voice_squelch_open = False
                    s.live_peak = None
                    if s.band in s.profile.bands and s.profile.bands[s.band]["f0"] <= s.centre_mhz <= s.profile.bands[s.band]["f1"]:
                        s.band_mhz[s.band] = float(s.centre_mhz)
                return s.mode in ("LIVE", "VTX", "TETRA", "DATA") + AUDIO_MODES
            if cmd == "gain":
                value = args[0]
                if value is not None and (type(value) is not int or _clamp_gain(value, s.gain_range) != value):
                    raise HogError("gain must be %d to %d in steps of %d" % s.gain_range)
                if s.mode in STREAM_MODES and value == s.gain:
                    # Repeated AGC or a step at the gain limit must not drop
                    # audio or erase the aircraft decoder's tracked messages.
                    return False
                self._stop_streams()
                with self.lock:
                    if s.gain != value:
                        s.reset_live_history()
                        s.wf_acc = None
                        s.live_peak = s.pano_peak = None
                    s.gain = value
                    if value is not None:
                        s.rf_gain_index = None
                if self._streaming or self._needs_sync:
                    self._rx_dirty = True
                    return True
                if r:
                    if args[0] is None:
                        r.gain_hardware()
                    else:
                        r.gain_manual(int(args[0]))
                    self._rf_gain_applied = None
                self.log("gain %s" % ("AGC" if args[0] is None else args[0]))
                return False
            if cmd == "bandwidth":
                value = int(args[0])
                if s.profile.key == "aiov2":
                    if value == s.bandwidth:
                        return False
                    previous = aio_programmed_bandwidth(s.mode, s.bandwidth)
                    nxt = aio_programmed_bandwidth(s.mode, value)
                    with self.lock:
                        s.bandwidth = value
                        s.reset_live_history()
                        if nxt != previous and s.mode in ("LIVE", *AUDIO_MODES):
                            s.wf_acc = None
                            s.live_peak = None
                    if nxt == previous:
                        # The audio floor already covers this narrower step.
                        return False
                    self._stop_streams()
                    if self._streaming or self._needs_sync:
                        self._rx_dirty = True
                        self._aio_bandwidth_hz = None
                        return True
                    if r is not None:
                        self._ensure_aio_bandwidth()
                    return False
                if s.mode in STREAM_MODES and value == s.bandwidth:
                    return False
                self._stop_streams()
                with self.lock:
                    if s.bandwidth != value:
                        s.reset_live_history()
                        s.wf_acc = None
                        s.live_peak = s.pano_peak = None
                    s.bandwidth = value
                if self._streaming or self._needs_sync:
                    self._rx_dirty = True
                    return True
                if r:
                    r.bandwidth(value)
                return False
            if cmd in ("rate", "nfft", "navg", "continuous", "peak_hold", "paused"):
                if s.mode in STREAM_MODES and cmd in ("rate", "nfft", "navg", "continuous"):
                    return False
                if cmd == "paused":
                    if s.paused == args[0]:
                        # Setting an already-current pause state is not an
                        # acquisition gap and must retain decoder/audio state.
                        return False
                    self._cancel_airband_replay()
                    self._stop_streams()
                with self.lock:
                    averaging_changed = cmd == "navg" and s.navg != args[0] and not s.continuous
                    if cmd in ("rate", "nfft", "navg", "continuous") and getattr(s, cmd) != args[0] and s.mode == "LIVE":
                        s.wf_acc = None
                        s.reset_live_history()
                    if cmd == "paused":
                        s.trigger_db = None
                    setattr(s, cmd, args[0])
                    if cmd == "nfft" and s.navg not in snapshot_averages(s.nfft, s.profile, s.radio_caps):
                        # A larger FFT keeps the capture inside the receiver's
                        # snapshot by taking fewer averages, not by failing.
                        s.navg = max(snapshot_averages(s.nfft, s.profile, s.radio_caps))
                    if cmd in ("rate", "nfft", "continuous") or averaging_changed:
                        s.live_peak = None
                return cmd in ("rate", "nfft", "navg", "continuous") and s.mode == "LIVE"
            if cmd == "ble_channel":
                with self.lock:
                    s.ble_channel = int(args[0])
                    s.ble_hop = False
                return True
            if cmd == "ble_hop":
                with self.lock:
                    s.ble_hop = bool(args[0])
                return True
            if cmd == "survey_control":
                with self.lock:
                    key = args[0]
                    if key in ("b", "LEFT", "RIGHT"):
                        self._wifi_scope_before_hold = None
                    if key == "b":
                        bands = (0, 2, 5, 6) if s.profile.key == "ac1200" else (0, 2, 5)
                        s.survey_band = bands[(bands.index(s.survey_band) + 1) % len(bands)]
                        s.survey_channel = 0
                    elif key == "d":
                        s.survey_dwell_ms = next((ms for ms in SURVEY_DWELLS if ms > s.survey_dwell_ms), SURVEY_DWELLS[0])
                    elif key in ("LEFT", "RIGHT"):
                        if s.survey_band == 0:
                            s.survey_band = 2
                        if s.profile.key in ("ac1200", "mediatek"):
                            from .ac1200 import SURVEY_CHANNELS as wifi_channels
                            available = getattr(r, "channels", ()) if r is not None else ()
                            channels = (0,) + (tuple(ch for band, ch, _ in available if band == s.survey_band)
                                               if isinstance(available, tuple) and available
                                               else wifi_channels[s.survey_band])
                        else:
                            channels = (0,) + SURVEY_CHANNELS[s.survey_band]
                        index = channels.index(s.survey_channel) if s.survey_channel in channels else 0
                        s.survey_channel = channels[(index + (-1 if key == "LEFT" else 1)) % len(channels)]
                return False
            if cmd in ("radio_status", "led_toggle"):
                if r is None:
                    with self.lock:
                        s.radio_status_error = "radio is resynchronizing" if self._needs_sync else "no radio connected"
                    return False
                if cmd == "radio_status":
                    self._status_pending = True
                else:
                    if "LED" not in s.radio_caps:
                        with self.lock:
                            s.radio_status_error = "firmware has no LED control"
                        return False
                    on = not (s.led_on if self._led_pending is None else self._led_pending)
                    self._led_pending = on
                # The serve loop owns these exchanges even outside streams,
                # so timeouts reach its resync path, including while paused.
                return self._streaming
            if cmd == "clear":
                with self.lock:
                    # Clearing the display must never restart acquisition.
                    s.live_history.clear()
                    s.trigger_db = None
                    s.pano_peak = None
                    s.live_peak = None
                    s.wf_acc = None
                return False
            if cmd == "capture":
                self._stop_streams()
                n = int(args[0]) if args else s.profile.capture_samples
                with self.lock:
                    centre = tuned_mhz(args[1] if len(args) > 1 else s.centre_mhz, s.profile)
                    rate = 0 if s.mode in ("TETRA", "DATA") else s.rate
                    if s.mode == "ADSB":
                        rate = aircraft_sources.SOURCES[s.aircraft_source].rate_key
                    if len(args) > 2:
                        rate = int(args[2])
                if self._streaming or (s.connected and self._needs_sync):
                    self._capture_pending.append((n, centre, rate, *args[3:]))
                    return True
                if r is None:
                    self.log("no radio to capture from")
                    return False
                self._capture(n, centre, rate, *args[3:])
                return True
            if cmd == "quit":
                self.stop_flag = True
                if self.wifi_worker is not None:
                    self.wifi_worker.post("quit")
                return True
        except (HogTimeout, HogProtocolError, OSError) as e:
            # A missing acknowledgement can arrive later. Keep applying UI
            # intent, but do not let another command consume that stale reply.
            self._needs_sync = True
            if cmd in ("gain", "bandwidth"):
                self._rx_dirty = True
            self.log("error: %s" % e)
            with self.lock:
                s.error = str(e)
        except HogError as e:
            self.log("error: %s" % e)
            with self.lock:
                s.error = str(e)
        return False

    def _bytes_rate(self):
        now = time.monotonic()
        t0, b0 = self._bytes_mark
        if now - t0 >= 1.0 and self.radio:
            with self.lock:
                self.state.bytes_per_s = (self.radio.bytes_in - b0) / (now - t0)
            self._bytes_mark = (now, self.radio.bytes_in)

    def _wait(self, seconds: float) -> bool:
        """Sleep, still applying queued commands. Returns False if quitting."""
        end = time.monotonic() + seconds
        radio, connected = self.radio, self.state.connected
        while time.monotonic() < end and not self.stop_flag:
            self._drain_cmds(min(0.2, max(0.0, end - time.monotonic())))
            # A successful handoff has already opened its destination. The
            # failed source's retry delay must not hold up that acquisition.
            if self.state.connected and (not connected or self.radio is not radio):
                break
        return not self.stop_flag

    def _restore_receiver(self, gain, bandwidth: int):
        if self.state.profile.key == "ac1200":
            return  # A Wi-Fi scan device has no raw-I/Q gain or bandwidth control.
        try:
            if not self.state.profile.gain_control:
                pass
            elif gain is None:
                self.radio.gain_hardware()
            else:
                self.radio.gain_manual(int(gain))
            self._rf_gain_applied = None
        except (HogTimeout, HogProtocolError, OSError):
            self._rx_dirty = True
            raise
        except HogError as e:
            self.log("gain not restored: %s" % e)
        try:
            if self.state.profile.bandwidths:
                value = int(bandwidth)
                if self.state.profile.key == "aiov2":
                    value = aio_programmed_bandwidth(self.state.mode, value)
                    self._write_aio_bandwidth(value)
                else:
                    self.radio.bandwidth(value)
        except (HogTimeout, HogProtocolError, OSError):
            self._rx_dirty = True
            if self.state.profile.key == "aiov2":
                self._aio_bandwidth_hz = None
            raise
        except HogError as e:
            self.log("bandwidth not restored: %s" % e)

    def _ensure_aio_bandwidth(self):
        """Write the IF filter this mode actually uses, once per change.

        The open device starts on automatic bandwidth. Repeating that zero
        would stop a stream that has not asked for a filter.
        """
        s = self.state
        if s.profile.key != "aiov2" or self.radio is None:
            return
        value = aio_programmed_bandwidth(s.mode, s.bandwidth)
        if value == self._aio_bandwidth_hz:
            return
        self._write_aio_bandwidth(value)

    def _write_aio_bandwidth(self, value):
        try:
            self.radio.bandwidth(value)
        except (HogTimeout, HogProtocolError):
            raise  # Preserve the requested setting for resynchronization.
        except HogError:
            if value:
                # Some librtlsdr builds support only the automatic filter.
                # Do not retry a rejected manual filter on every acquisition.
                with self.lock:
                    self.state.bandwidth = 0
                self._aio_bandwidth_hz = None
            raise
        self._aio_bandwidth_hz = value

    def _apply_deferred(self):
        """Send what arrived while a stream was running. Errors go to the
        serve loop like any other command's."""
        if self._pending_route is not None:
            route, cmd, args = self._pending_route
            self._pending_route = None
            done, self._pending_route_done = self._pending_route_done, None
            try:
                self._handoff(route, cmd, args)
            finally:
                if done is not None:
                    done.set()
            self._drain_cmds()
            return
        if self._rf_gain_applied is not None and self.state.mode not in STREAM_MODES:
            # Automatic gain left the tuner on a manual index for its
            # stream. The snapshot modes expect what the state says.
            self._rf_gain_applied = None
            with self.lock:
                self.state.rf_gain_index = None
                self.state.rf_level_dbfs = None
                gain, bandwidth = self.state.gain, self.state.bandwidth
            self._restore_receiver(gain, bandwidth)
        if self._rx_dirty:
            self._rx_dirty = False
            with self.lock:
                gain, bandwidth = self.state.gain, self.state.bandwidth
            self._restore_receiver(gain, bandwidth)
            shown = (aio_programmed_bandwidth(self.state.mode, self.state.bandwidth)
                     if self.state.profile.key == "aiov2" else bandwidth)
            label = bandwidth_text(self.state.profile, shown) if self.state.profile.key == "aiov2" else shown or "auto"
            self.log("gain %s, bw %s" % ("AGC" if gain is None else gain, label))
        while self._capture_pending and not self.stop_flag:
            self._capture(*self._capture_pending.popleft())
        if self._led_pending is not None:
            on, self._led_pending = self._led_pending, None
            self._set_led(on)
        if self._status_pending:
            self._status_pending = False
            self._refresh_radio_status()

    def _reject_pending_route(self):
        """Release waiting UI input if source recovery ended before handoff."""
        if self._pending_route is None:
            return
        route, _, _ = self._pending_route
        self._pending_route = None
        done, self._pending_route_done = self._pending_route_done, None
        if not self.stop_flag:
            self._route_blocked = True
            with self.lock:
                self.state.receiver_status = "handoff failed: %s" % route.profile.key
                self.state.error = "%s: %s" % (self.state.receiver_status,
                                               self.state.error or "source receiver disconnected")
        if done is not None:
            done.set()

    def _set_led(self, on: bool):
        try:
            self.radio.led(on)
        except HogError as exc:
            with self.lock:
                self.state.radio_status_error = str(exc)
            raise
        with self.lock:
            self.state.led_on = on
            self.state.radio_status_error = ""

    def _refresh_radio_status(self):
        s = self.state
        try:
            status = self.radio.hog_status() if "HOGSTAT" in s.radio_caps else {}
            temperature = self.radio.temperature()
        except HogError as exc:
            with self.lock:
                s.radio_status_error = str(exc)
            raise
        with self.lock:
            s.radio_status = status
            s.radio_status_time = time.time()
            s.radio_status_error = ""
            s.temperature = temperature
            if "led" in status:
                s.led_on = bool(status["led"])

    def _connect(self):
        """Open a radio, replacing one that has stopped answering."""
        with self.lock:
            self.state.reset_live_history()
        self._stop_streams()
        self._drop_radio(detach=True)
        if self.receivers is not None:
            self._prepare_route_resource(self.receivers.get(self.state.profile.key))
        self._acquisition_cancel.clear()
        self.radio = self.radio_factory()
        self.radio.cancelled = lambda: self.stop_flag or self._acquisition_cancel.is_set()
        info = self.radio.open()
        if self.stop_flag:
            raise HogCancelled()
        try:
            temp = self.radio.temperature()
        except (HogTimeout, HogProtocolError):
            raise
        except HogError:
            temp = None
        profile = getattr(self.radio, "profile", C5_PROFILE)
        if self.receivers is not None and profile != self.state.profile:
            raise HogError("opened receiver does not match the selected route")
        if (isinstance(profile, RadioProfile) and self.state.mode == "ADSB"
                and "ADSB" not in profile.modes):
            # A replacement receiver can force a mode change without passing
            # through the mode command. Release replay before that handoff.
            self._cancel_airband_replay()
            self._airband_buffer.clear()
            self._refresh_airband_buffer()
            with self.lock:
                self._reset_aircraft_rotation()
                self.state.aircraft_listen = False
        with self.lock:
            s = self.state
            if isinstance(profile, RadioProfile) and profile != s.profile:
                s.profile = profile
                band = s.band if s.band in profile.bands else profile.default_band
                mode = s.mode if s.mode in profile.modes else profile.modes[0]
                configure_start(s, band, mode)
                s.rate = s.rate if s.rate in profile.rates else next(iter(profile.rates))
                s.bandwidth = s.bandwidth if s.bandwidth in profile.bandwidths else 0
                s.continuous = s.continuous and profile.continuous
                s.pano = s.pano_peak = s.live = s.live_peak = s.wf_acc = None
                s.pano_measurement = s.live_measurement = None
                s.pano_rows = s.live_rows = 0
                s.occupancy.update(None, (), time.monotonic())
                s.span_occupancy.update(None, (), time.monotonic())
                self._shapes.clear()
                self._floor.clear()
            s.connected = False
            s.error = ""
            s.aircraft_error = s.tetra_error = ""
            s.reset_data()
            self._spectrum_acquisition_error = ""
            s.device = "%s on %s" % (info.family, getattr(self.radio, "port_name", "demo"))
            s.fw = " ".join((info.hog or info.fwopt or "esp-sdr").replace("FWOPT ", "").replace("HOG ", "hog ").split()[:3])
            s.temperature = temp
            s.radio_caps = frozenset(info.caps)
            # Apply the limits of the driver we actually opened. A handoff
            # clears capabilities, and a reconnect can change the ABI.
            if s.nfft not in snapshot_ffts(s.profile, s.radio_caps):
                s.nfft = 1024
            averages = snapshot_averages(s.nfft, s.profile, s.radio_caps)
            if s.navg not in averages:
                s.navg = max(averages)
            s.radio_status = {}
            s.radio_status_time = 0.0
            s.radio_status_error = ""
            if profile.key == "ac1200":
                # The monitor receiver is already listening. A scan request
                # here would sit forever: that radio refuses managed scans.
                s.survey_requested = not profile.monitor_hop
            s.led_on = None
            self._clear_video()
            gain_range = info.limits.get("gain") if isinstance(info.limits, dict) else None
            if (isinstance(gain_range, (list, tuple)) and len(gain_range) == 3
                    and all(type(value) is int for value in gain_range)
                    and 0 <= gain_range[0] <= gain_range[1] and gain_range[2] > 0):
                s.gain_range = tuple(gain_range)
            else:
                s.gain_range = (0, 127, 1)
            gains = info.limits.get("gain_values", ()) if isinstance(info.limits, dict) else ()
            s.gain_values = (tuple(gains) if isinstance(gains, (list, tuple))
                             and all(type(gain) is int for gain in gains) else ())
            ppm = info.limits.get("ppm") if isinstance(info.limits, dict) else None
            s.freq_correction_ppm = ppm if profile.key == "aiov2" and type(ppm) is int else None
            if s.gain is not None:
                s.gain = _clamp_gain(s.gain, s.gain_range)
            gain, bandwidth = s.gain, s.bandwidth
            s.rf_gain_index = None
            s.rf_level_dbfs = None
        # A reopened receiver starts from its driver defaults; the learned
        # reference error belongs to the same crystal and is kept.
        self._rf_gain = None
        self._rf_gain_pending = None
        self._rf_gain_applied = None
        self.log("connected: %s (%s)" % (s.device, s.fw))
        self.radio.log = lambda line: None
        self._link_failures = 0
        self._restore_receiver(gain, bandwidth)
        self._rx_dirty = False
        self._needs_sync = False
        self._bytes_mark = (time.monotonic(), self.radio.bytes_in)
        with self.lock:
            s.connected = True
            if self.receivers is not None:
                s.receiver_status = "active: %s" % s.profile.key
            watch_controller = s.profile.key == "ac1200" and s.profile.monitor_hop
        if watch_controller and self._bluetooth_factory is not None:
            # The MediaTek controller stops answering after about two idle
            # minutes, and Linux then resets the whole USB device. Waiting
            # for the Bluetooth view would let that happen during a listen.
            # A dead relay is replaced here too: an idle controller is the
            # failure this scan exists to prevent. The scan keeps running
            # after the receiver is left, so the next visit is not racing
            # a reset. A session that never selects the card starts nothing.
            self._bluetooth_retry = True
            self._ensure_bluetooth()

    # ------------------------------------------------------------ main loop
    def run(self):
        s = self.state
        try:
            if self.wifi_worker is not None and not self.stop_flag:
                self.wifi_worker.start()
            self._start_observers()
            while not self.stop_flag:
                if self._survey_active:
                    self._finish_routed_survey()
                    self._wait(0.1)
                    continue
                if self._route_blocked:
                    self._wait(0.1)
                    continue
                try:
                    # Commands handled during a recovery wait can connect a
                    # receiver themselves. Serve it without closing it again.
                    if not s.connected or self.radio is None:
                        self._connect()
                except HogCancelled:
                    if self.stop_flag:
                        break
                    self._drain_cmds()
                    continue
                except (HogError, OSError) as e:
                    with self.lock:
                        s.connected = False
                        s.error = "connect failed: %s" % e
                    self.log(s.error)
                    if not self._wait(self.retry_s):
                        break
                    continue
                serving = self._serve()
                self._reject_pending_route()
                if not serving:
                    break
                if not self._wait(0.5):
                    break
        except HogCancelled:
            pass
        finally:
            self._reject_pending_route()
            if self.wifi_worker is not None:
                self.wifi_worker.post("quit")
            self._airband_replay.close()
            self._airband_buffer.clear()
            self._refresh_airband_buffer()
            self._stop_streams()
            try:
                self._drop_radio()
            except (HogError, OSError) as exc:
                self.log("receiver close failed: %s" % exc)
            if self.wifi_worker is not None and self.wifi_worker.ident is not None:
                self.wifi_worker.join(timeout=2.0)
            self._stop_observers()
            with self.lock:
                s.connected = False

    def _serve(self) -> bool:
        """Run the current mode until quit or the link is given up.

        Returns False when the thread should stop. A dropped port, or three
        sync failures in a row, returns True so run() opens the radio again.
        A protocol ERR does not; that is the firmware refusing a command,
        and reopening would only retune it.
        """
        s = self.state
        last_temp = time.monotonic()
        while not self.stop_flag:
            aircraft_mode = s.mode == "ADSB"
            aircraft_acquisition = False
            spectrum_mode = s.mode in ("PANO", "LIVE", *AUDIO_MODES)
            spectrum_acquisition = False
            try:
                if self.receivers is not None:
                    self._drain_cmds()
                    if self.stop_flag:
                        return False
                if self._needs_sync:
                    raise HogTimeout("radio reply still needs resync")
                self._apply_deferred()
                if self._survey_active:
                    self._finish_routed_survey()
                    self._drain_cmds(0.1)
                    continue
                if self.receivers is not None and not s.connected:
                    return True
                # Pause freezes the sweeping modes. A survey is the command the
                # operator just asked for, so it still runs and then returns
                # to whatever was on screen.
                if s.paused and (s.mode != "WIFI" or s.profile.monitor_hop):
                    self._stop_streams()
                    self._drain_cmds(0.1)
                    continue
                mode = s.mode
                if mode == "PANO":
                    spectrum_acquisition = True
                    self._pano_once()
                elif mode == "LIVE":
                    spectrum_acquisition = True
                    if s.continuous:
                        self._live_continuous()
                    else:
                        self._live_once()
                elif mode == "BLE":
                    if s.profile.key == "c5":
                        self._ble_round()
                    else:
                        self._ble_host_round()
                elif mode == "VTX":
                    if s.profile.key == "mediatek":
                        self._vtx_snapshot_round()
                    else:
                        self._vtx_round()
                elif mode in AUDIO_MODES:
                    spectrum_acquisition = True
                    self._fm_once()
                elif mode == "DATA":
                    self._data_once()
                elif mode == "TETRA":
                    self._tetra_once()
                elif mode == "ADSB":
                    aircraft_acquisition = True
                    if s.aircraft_listen:
                        self._comms_once()
                    else:
                        self._aircraft_once()
                    aircraft_acquisition = False
                elif mode == "WIFI" and s.profile.monitor_hop:
                    self._wifi_hop_round()
                elif mode == "WIFI":
                    if s.profile.key == "ac1200":
                        if s.survey_requested:
                            with self.lock:
                                s.survey_requested = False
                                s.survey_running = True
                                s.error = ""
                            try:
                                self._survey()
                            finally:
                                with self.lock:
                                    s.survey_running = False
                        else:
                            self._drain_cmds(0.1)
                    else:
                        try:
                            self._survey()
                        finally:
                            with self.lock:
                                s.mode = self._prev_mode
                else:
                    time.sleep(0.05)
                spectrum_acquisition = False
                if time.monotonic() - last_temp > 10:
                    try:
                        t = self.radio.temperature()
                    except (HogTimeout, HogProtocolError):
                        raise
                    except HogError as e:
                        # A failed TEMP? is not the sweep being refused.
                        self.log("temperature: %s" % e)
                    else:
                        with self.lock:
                            s.temperature = t
                    last_temp = time.monotonic()
                self._bytes_rate()
                self._drain_cmds(0.0)
            except HogCancelled:
                self._stop_streams()
                if self.stop_flag or self.receivers is None:
                    return False
                self._drain_cmds()
                if not s.connected:
                    return True
                continue
            except (HogTimeout, HogProtocolError) as e:
                self._stop_streams()
                self._needs_sync = True
                msg = "%s: %s" % ("timeout" if isinstance(e, HogTimeout) else "protocol", e)
                self.log(msg)
                with self.lock:
                    s.error = msg
                    if aircraft_mode:
                        self._aircraft_acquisition_error = s.error
                    if spectrum_mode:
                        self._spectrum_acquisition_error = s.error
                try:
                    self.radio.sync()
                    self.radio.mhz = -1
                    self._needs_sync = False
                    if self._rx_dirty:
                        self._rx_dirty = False
                        self._restore_receiver(s.gain, s.bandwidth)
                    self._link_failures = 0
                except HogCancelled:
                    if self.stop_flag or self.receivers is None:
                        return False
                    # The old link never finished recovery. Leave through
                    # the disconnect path so any deferred stream handoff
                    # is resolved before the new selection runs.
                    with self.lock:
                        s.connected = False
                    return True
                except (HogError, OSError) as e2:
                    self._needs_sync = True
                    self._link_failures += 1
                    self.log("resync failed: %s" % e2)
                    with self.lock:
                        s.error = "resync failed: %s" % e2
                        if aircraft_mode:
                            self._aircraft_acquisition_error = s.error
                        if spectrum_mode:
                            self._spectrum_acquisition_error = s.error
                        if self._link_failures >= 3:
                            s.connected = False
                    if self._link_failures >= 3:
                        return True
                    self._wait(0.5)
            except HogError as e:
                self._stop_streams()
                with self.lock:
                    # A round that keeps failing the same way (a receiver
                    # that is gone) is logged once, not five times a second.
                    repeated = s.error == str(e)
                    s.error = str(e)
                    if aircraft_acquisition:
                        self._aircraft_acquisition_error = s.error
                    if spectrum_acquisition:
                        self._spectrum_acquisition_error = s.error
                if not repeated:
                    self.log("error: %s" % e)
                self._wait(0.2)
            except OSError as e:
                self._stop_streams()
                self.log("radio failed: %s" % e)
                with self.lock:
                    s.connected = False
                    s.error = "radio failed: %s" % e
                return True
            except Exception as e:  # noqa: BLE001 - a bug must not end the engine thread silently
                self._stop_streams()
                self.log("internal error: %s: %s" % (type(e).__name__, e))
                for line in traceback.format_exc().rstrip().splitlines()[-4:]:
                    self.log("  " + line.strip())
                with self.lock:
                    s.connected = False
                    s.error = "internal error: %s" % type(e).__name__
                return True
        self._stop_streams()
        return False

    # ------------------------------------------------------------ modes
    def _stop_streams(self, *, keep_aircraft=None):
        # Invalidate an in-flight sweep even if queued commands restore the
        # same settings, e.g. pause/resume or changing gain and changing back.
        self._airband_scan_generation += 1
        self._rf_gain_pending = None
        self._stop_fm()
        if keep_aircraft is None:
            keep_aircraft = self.state.aircraft_listen
        self._stop_aircraft(keep_snapshot=keep_aircraft)
        self._stop_tetra()
        self._stop_data()

    # ------------------------------------------------------------ automatic RF
    def _rf_stream_start(self):
        """Put the tuner on automatic gain's index before a stream starts.

        The stream is stopped here, so the ordinary setter costs nothing
        extra. Manual gain, the C5 and a receiver without a gain table keep
        the state's setting.
        """
        s = self.state
        gains = tuple(s.gain_values)
        if (s.gain is not None or s.profile.key != "aiov2" or not gains
                or list(gains) != sorted(gains)):
            # The controller keeps its index for when automatic gain
            # returns; a manual nudge is not a reason to start over at 30 dB.
            with self.lock:
                s.rf_gain_index = None
            return
        if self._rf_gain is None or self._rf_gain.gains != gains:
            previous = self._rf_gain.index if self._rf_gain is not None else self._rf_gain_applied
            self._rf_gain = rfauto.GainController(gains, previous)
        index = self._rf_gain.index
        if self._rf_gain_applied != index:
            self.radio.gain_manual(index)
            self._rf_gain_applied = index
        with self.lock:
            s.rf_gain_index = index

    def _rf_read_stream(self, n, rate=0):
        """Read one stream block, carrying a queued automatic gain change."""
        pending, self._rf_gain_pending = self._rf_gain_pending, None
        if pending is None:
            return self.radio.read_stream(n, rate)
        cap = self.radio.read_stream(n, rate, gain=pending)
        self._rf_gain_applied = pending
        return cap

    def _rf_gain_update(self, cap):
        """Feed a current block to automatic gain; queue a changed index."""
        s = self.state
        controller = self._rf_gain
        if controller is None or s.gain is not None:
            return
        report = rfauto.levels(cap.iq)
        with self.lock:
            s.rf_level_dbfs = report.peak_dbfs
        # HF bypasses the tuner. Its ADC level cannot choose a tuner gain;
        # retain the controller's history for the next tuner-path stream.
        if aio_direct_sampling(s.mode, s.centre_mhz, s.radio_caps):
            return
        index = controller.update(report, cap.n / cap.rate_hz if cap.rate_hz else 0.0)
        with self.lock:
            if index is not None:
                s.rf_gain_index = index
        if index is not None:
            self._rf_gain_pending = index

    def _rf_afc_initial(self, lo_mhz):
        """Digital fine tuning a new channel starts with, from the learned error."""
        ppm = self._rf_frequency.ppm
        return 0.0 if ppm is None else rfauto.offset_from_ppm(ppm, lo_mhz)

    def _rf_centre(self, centre_mhz):
        """Where a nominally tuned window centre actually sits, 1 Hz steps."""
        ppm = self._rf_frequency.ppm
        return centre_mhz if ppm is None else round(centre_mhz * (1 + ppm / 1e6), 6)

    def _rf_frequency_update(self, demod, channel_mhz, lo_mhz, usable=True):
        """Record a demodulator's carrier measurement and its correction."""
        carrier = getattr(demod, "carrier_hz", None)
        afc = getattr(demod, "afc_hz", None)
        s = self.state
        with self.lock:
            s.rf_afc_hz = float(afc) if isinstance(afc, (int, float)) else None
            if (usable and isinstance(carrier, (int, float))
                    and self._rf_frequency.add(channel_mhz, carrier, lo_mhz)):
                s.rf_ppm_estimate = self._rf_frequency.ppm
                s.rf_ppm_channels = self._rf_frequency.channels

    def _rf_audio(self, audio):
        """Spectral noise reduction for voice playback, when enabled."""
        if not self.state.rf_denoise:
            self._rf_denoiser = None
            return audio
        if self._rf_denoiser is None:
            self._rf_denoiser = denoise.NoiseReducer(voice.AUDIO_RATE)
        return self._rf_denoiser.process(audio)

    def _stop_data(self):
        decoder, self._data_decoder = self._data_decoder, None
        if decoder is None:
            return
        decoder.close()
        with self.lock:
            self.state.data_running = False
        if self.radio is not None:
            try:
                self.radio.stop_stream()
            except HogCancelled:
                pass
            except (HogError, OSError) as exc:
                self._needs_sync = True
                self.log("DATA stream stop failed: %s" % exc)

    def _data_failed(self, exc):
        self._stop_data()
        with self.lock:
            self.state.error = self.state.data_error = str(exc)
        self.log("DATA decoder: %s" % exc)

    def _data_once(self):
        """Own one radio stream. Never feed an old read to a new decoder."""
        s = self.state
        if s.mode != "DATA" or "DATA" not in s.profile.modes:
            raise HogError("DATA reception needs the AIO v2 RTL-SDR")
        if s.data_error:
            self._drain_cmds(0.1)
            return
        starting = self._data_decoder is None
        previous_error = s.error
        if starting:
            try:
                self._data_decoder = packet_radio.Decoder(
                    s.centre_mhz, self._rf_afc_initial(s.centre_mhz + fm.LO_OFFSET_MHZ),
                    cancelled=lambda: self.stop_flag)
            except HogCancelled:
                raise
            except (HogError, OSError) as exc:
                self._data_failed(exc)
                return
            self._rf_stream_start()
            self.radio.set_freq(self._data_decoder.lo)
            self._ensure_aio_bandwidth()
            self.radio.sync()
        decoder = self._data_decoder
        cap = self._rf_read_stream(fm.BLOCK_SAMPLES)
        if (cap.rate_hz != fm.SAMPLE_RATE or not math.isfinite(cap.mhz) or
                abs(cap.mhz - decoder.lo) > 1e-6 or cap.n != fm.BLOCK_SAMPLES or
                not isinstance(cap.iq, bytes) or len(cap.iq) != 2 * cap.n):
            raise HogError("DATA stream returned unexpected frequency, sample rate or sample count")
        self._drain_cmds()
        if self.stop_flag or s.mode != "DATA" or s.paused or self._data_decoder is not decoder:
            return
        self._rf_gain_update(cap)
        try:
            reports = decoder.feed(cap.iq)
        except HogCancelled:
            raise
        except (HogError, OSError) as exc:
            self._data_failed(exc)
            return
        with self.lock:
            if starting and s.error == previous_error:
                s.error = ""
            s.data_running = True
            if reports:
                stamp = time.strftime("%H:%M:%S")
                rows = tuple((stamp, row) for row in reversed(reports))
                s.data_reports = (rows + s.data_reports)[:64]
                s.data_count += len(reports)

    def _stop_tetra(self):
        """Discard decoder and sound buffers at every acquisition gap."""
        decoder, self._tetra_decoder = self._tetra_decoder, None
        output, self._tetra_output = self._tetra_output, None
        self._tetra_playback = None
        active, self._tetra_streaming = self._tetra_streaming, False
        if output is not None:
            output.close()
        if decoder is not None:
            decoder.close()
        if active or decoder is not None:
            with self.lock:
                self.state.tetra_snapshot = None
                self.state.tetra_status = "Reception stopped"
                self.state.tetra_audio_error = ""
        if active and self.radio is not None:
            try:
                self.radio.stop_stream()
            except HogCancelled:
                pass
            except (HogError, OSError) as exc:
                self._needs_sync = True
                self.log("TETRA stream stop failed: %s" % exc)

    def _tetra_failed(self, exc):
        self._stop_tetra()
        with self.lock:
            self.state.tetra_error = str(exc)
            self.state.tetra_status = "%s. Press T to retry." % exc
            self.state.error = str(exc)
        self.log("TETRA decoder: %s" % exc)

    def _tetra_once(self):
        """Keep radio ownership here; the decoder receives only this I/Q stream."""
        s = self.state
        if s.mode != "TETRA" or "TETRA" not in s.profile.modes:
            raise HogError("TETRA reception needs the AIO v2 RTL-SDR")
        if not VOICE_MIN_MHZ <= s.centre_mhz <= VOICE_MAX_MHZ:
            raise HogError("TETRA tunes 29.05 to 1740 MHz")
        if s.tetra_error:
            self._drain_cmds(0.1)
            return
        lo = round(s.centre_mhz + tetra.LO_OFFSET_MHZ, 6)
        starting = self._tetra_decoder is None
        previous_error = s.error
        if starting:
            decoder = tetra.Decoder(cancelled=lambda: self.stop_flag)
            try:
                decoder.start(s.centre_mhz)
            except HogCancelled:
                decoder.close()
                raise
            except (HogError, OSError) as exc:
                decoder.close()
                self._tetra_failed(exc)
                return
            self._tetra_decoder = decoder
            self._rf_stream_start()
            self.radio.set_freq(lo)
            self._ensure_aio_bandwidth()
            self.radio.sync()
            with self.lock:
                s.tetra_snapshot = None
                s.tetra_status = "Waiting for TETRA downlink"
        decoder = self._tetra_decoder
        self._tetra_streaming = True
        cap = self._rf_read_stream(tetra.BLOCK_SAMPLES)
        if (cap.rate_hz != tetra.SAMPLE_RATE or not math.isfinite(cap.mhz) or
                abs(cap.mhz - lo) > 1e-6 or cap.n != tetra.BLOCK_SAMPLES or
                not isinstance(cap.iq, bytes) or len(cap.iq) != 2 * cap.n):
            raise HogError("TETRA stream returned unexpected frequency, sample rate or sample count")
        self._drain_cmds()
        if self.stop_flag or s.mode != "TETRA" or s.paused or self._tetra_decoder is not decoder:
            return
        self._rf_gain_update(cap)
        try:
            decoder.feed(cap.iq)
            snapshot = decoder.snapshot()
            samples = decoder.read_audio()
        except HogCancelled:
            raise
        except (HogError, OSError) as exc:
            self._tetra_failed(exc)
            return
        if not s.tetra_audio_error:
            # Keep consuming decoder output even if the speaker goes away.
            # Retrying playback must not cost a cell lock or replay old PCM.
            try:
                if self._tetra_playback is None:
                    self._tetra_playback = tetra.PlaybackBuffer()
                audio = self._tetra_playback.render(samples, cap.n)
                if len(audio):
                    if self._tetra_output is None:
                        self._tetra_output = fm.AudioOutput()
                        self._tetra_output.start()
                    self._tetra_output.write(audio, s.fm_volume, s.fm_muted)
            except (HogError, OSError) as exc:
                if self._tetra_output is not None:
                    self._tetra_output.close()
                self._tetra_output = self._tetra_playback = None
                with self.lock:
                    s.tetra_audio_error = "Audio unavailable. %s. Press T to retry." % exc
                self.log(s.tetra_audio_error)
        with self.lock:
            s.tetra_snapshot = snapshot
            s.tetra_status = snapshot.status
            if starting and s.error == previous_error:
                # Clear a recovered stream fault only after a successful feed;
                # commands drained during the read can report a newer error.
                s.error = ""

    def _stop_aircraft(self, *, keep_snapshot=False):
        """End decoding at an I/Q discontinuity; never join unrelated frames."""
        s = self.state
        if s.aircraft_dwell_until or s.aircraft_snapshot is not None:
            with self.lock:
                s.aircraft_dwell_until = 0.0
                # Airband may display the last document while listening.
                # Retire it before resuming so it cannot become live again.
                if s.aircraft_snapshot is not None and not keep_snapshot:
                    self._retain_aircraft()
                    s.aircraft_snapshot = None
        decoder, self._aircraft_decoder = self._aircraft_decoder, None
        active, self._aircraft_streaming = self._aircraft_streaming, False
        if decoder is not None:
            decoder.close()
        if active and self.radio is not None:
            try:
                self.radio.stop_stream()
            except HogCancelled:
                pass
            except (HogError, OSError) as exc:
                self._needs_sync = True
                self.log("Aircraft stream stop failed: %s" % exc)

    def _retain_aircraft(self):
        """Under the state lock, save the current observations for display only."""
        s = self.state
        s.aircraft_retained = aircraft.traffic_picture(
            s.aircraft_retained, s.aircraft_snapshot, time.monotonic(), retiring=True,
            scan_period=len(s.aircraft_scan_sources) * s.aircraft_dwell_s)

    def _switch_aircraft_source(self, name, *, members=None, dwell=0):
        """Publish the dial and scan together. Keep the stream when the dial stays put."""
        s = self.state
        changed = name != s.aircraft_source or bool(s.aircraft_error)
        if changed:
            self._stop_aircraft()
        with self.lock:
            if members is not None:
                # Only a new selection resets priorities and the retention window.
                s.aircraft_scan_sources = members
                s.aircraft_dwell_s = dwell
                self._reset_aircraft_rotation()
                if s.aircraft_retained or dwell:
                    self._retain_aircraft()
            else:
                s.aircraft_dwell_until = 0.0
            if not changed:
                return False
            source = aircraft_sources.SOURCES[name]
            if s.error in (s.aircraft_error, self._aircraft_acquisition_error):
                s.error = ""
            self._aircraft_acquisition_error = s.aircraft_error = ""
            s.aircraft_source = name
            s.centre_mhz = source.mhz
            s.aircraft_status = "Starting " + source.program
        return True

    def _aircraft_position(self):
        if self.state.aircraft_receiver is not None:
            return self.state.aircraft_receiver
        fix = self._receiver_fix()
        return fix.receiver if fix else None

    def _reset_aircraft_rotation(self):
        """Under the state lock, start fresh with the selected sources and interval."""
        self._aircraft_rotation = aircraft_sources.ScanRotation()
        self.state.aircraft_dwell_until = 0.0
        self.state.aircraft_preferred = ()
        self.state.aircraft_failed_sources = ()

    def _aircraft_dwell_ready(self):
        """Check installed helpers at a dwell boundary, including the first start."""
        s = self.state
        if time.monotonic() < s.aircraft_dwell_until:
            return True
        candidates = self._aircraft_rotation.advance(
            s.aircraft_source, completed=bool(s.aircraft_dwell_until))
        with self.lock:
            s.aircraft_preferred = self._aircraft_rotation.preferred
        waiting_for_fix = False
        for name in candidates:
            if (name not in s.aircraft_scan_sources or name in s.aircraft_failed_sources
                    or not aircraft_sources.executable(aircraft_sources.SOURCES[name])):
                continue
            if name == "glider" and self._aircraft_position() is None:
                waiting_for_fix = True
                continue
            self._switch_aircraft_source(name)
            return True

        self._stop_aircraft()
        with self.lock:
            if waiting_for_fix:
                s.aircraft_status = "Glider needs GPS or manual RX coordinates"
            elif s.aircraft_failed_sources:
                s.aircraft_error = "No working decoder in this scan. See log (l)"
                s.aircraft_status = "Press 7 to retry | " + s.aircraft_error
                if not s.error:
                    s.error = s.aircraft_error
            else:
                s.aircraft_status = "Waiting for selected decoders | u sources"
        return False

    def _aircraft_failed(self, exc):
        """A missing/failed decoder does not imply a disconnected receiver."""
        self._stop_aircraft()
        if self.state.aircraft_dwell_s:
            name = self.state.aircraft_source
            with self.lock:
                self.state.aircraft_failed_sources += (name,)
            self.log("Aircraft scan skipping %s until 7: %s" % (name, exc))
            self._aircraft_dwell_ready()
            return
        with self.lock:
            self.state.aircraft_error = str(exc)
            self.state.aircraft_status = "%s; press 7 to retry" % exc
            self.state.error = str(exc)
        self.log("Aircraft decoder: %s" % exc)

    def _aircraft_once(self):
        """Feed one local decoder, retaining USB ownership here."""
        s = self.state
        if s.mode != "ADSB" or "ADSB" not in s.profile.modes:
            raise HogError("Aircraft reception needs the AIO v2 RTL-SDR")
        if s.aircraft_error:
            self._drain_cmds(0.1)
            return
        if s.aircraft_dwell_s:
            if not self._aircraft_dwell_ready():
                # Poll for a new GPS fix or a newly installed helper without
                # blocking a source selection, mode change or quit.
                self._drain_cmds(1.0)
                return
            if self._needs_sync:
                return  # A failed stream stop goes through the normal resync path.
        source = aircraft_sources.SOURCES[s.aircraft_source]
        # GPS may lock after 1090 starts. Give readsb that first reference
        # at a block boundary without retuning or restarting the scan clock.
        decoder = self._aircraft_decoder
        starting = decoder is None
        reference = None
        if s.aircraft_source == "1090" and not starting and decoder.receiver is None:
            reference = self._aircraft_position()
        previous_error = self._aircraft_acquisition_error
        if starting:
            # readsb dates file samples from process startup. Finish USB
            # tuning first so its latency does not age every decoded message.
            self._rf_stream_start()
            self.radio.set_freq(source.mhz)
            self._ensure_aio_bandwidth()
            self.radio.sync()
        if starting or reference is not None:
            if not starting:
                decoder.close()
                self._aircraft_decoder = None
            if s.aircraft_source == "1090":
                decoder = aircraft.Decoder(cancelled=lambda: self.stop_flag,
                                           receiver=reference or self._aircraft_position())
            else:
                decoder = aircraft_sources.TrafficDecoder(s.aircraft_source, cancelled=lambda: self.stop_flag)
            try:
                decoder.start()
            except HogCancelled:
                decoder.close()
                raise
            except (HogError, OSError) as exc:
                decoder.close()
                self._aircraft_failed(exc)
                return
            self._aircraft_decoder = decoder
            with self.lock:
                if s.aircraft_snapshot is not None:
                    self._retain_aircraft()
                s.aircraft_snapshot = None
                s.aircraft_status = "Receiving %s - waiting for decoded aircraft" % source.tuning
        decoder = self._aircraft_decoder
        self._aircraft_streaming = True
        cap = self._rf_read_stream(aircraft.BLOCK_SAMPLES, source.rate_key)
        # librtlsdr rounds the requested clock divisor to whole Hz.
        if (not math.isfinite(cap.rate_hz) or abs(cap.rate_hz - source.rate) > (2 if source.rate_key else 0)
                or not math.isfinite(cap.mhz) or abs(cap.mhz - source.mhz) > 1e-6 or cap.n != aircraft.BLOCK_SAMPLES or
                not isinstance(cap.iq, bytes) or len(cap.iq) != 2 * cap.n):
            raise HogError("Aircraft stream returned unexpected frequency, sample rate or sample count")
        self._drain_cmds()
        if (self.stop_flag or s.mode != "ADSB" or s.paused or s.aircraft_listen
                or self._aircraft_decoder is not decoder):
            return
        self._rf_gain_update(cap)
        try:
            if s.aircraft_source == "glider":
                receiver = self._aircraft_position()
                if s.aircraft_dwell_s and receiver is None:
                    # The fix can expire, or Scan all can be selected during this read.
                    self._stop_aircraft()
                    return
                decoder.feed(cap.iq, receiver=receiver)
            else:
                decoder.feed(cap.iq)
            snapshot = decoder.snapshot()
        except HogCancelled:
            raise
        except (HogError, OSError) as exc:
            self._aircraft_failed(exc)
            return
        with self.lock:
            if s.aircraft_dwell_s and not s.aircraft_dwell_until:
                s.aircraft_dwell_until = time.monotonic() + s.aircraft_dwell_s
            # A dwell or pause can outlast the decoder's own 60 s table.
            # Save each new document as it arrives, including the last fix
            # before a pause. Multiple I/Q blocks can share one document.
            old, retained = s.aircraft_snapshot, s.aircraft_retained
            s.aircraft_snapshot = snapshot
            if (s.aircraft_dwell_s and snapshot.aircraft
                    and (old is None or old.source_time != snapshot.source_time)):
                self._aircraft_rotation.observe(s.aircraft_source, snapshot)
                self._retain_aircraft()
            elif retained and time.monotonic() - retained.updated_at > aircraft.AIRCRAFT_TTL + retained.scan_period:
                s.aircraft_retained = None
            s.aircraft_status = "Receiving %s - %s" % (source.tuning, source.program)
            if s.aircraft_source == "glider" and receiver is None:
                s.aircraft_status = "Glider needs GPS or manual RX coordinates"
            if starting and previous_error and s.error == previous_error:
                # Recovery is confirmed by a successful feed. Preserve an
                # error from UI commands drained while this block was read.
                s.error = ""
            self._aircraft_acquisition_error = ""

    def _comms_once(self):
        """Play one block of AM voice while aircraft decoding is paused.

        The AIO's single tuner has switched to the listening channel.
        The aircraft decoder was closed when listening began; the last
        telemetry keeps aging on screen, and decoding restarts on return.
        """
        s = self.state
        if s.mode != "ADSB" or not s.aircraft_listen or "ADSB" not in s.profile.modes:
            raise HogError("Airband listening needs the AIO v2 aircraft mode")
        mhz = s.aircraft_comms_mhz
        if not VOICE_MIN_MHZ <= mhz <= VOICE_MAX_MHZ:
            raise HogError("Airband audio tunes 29.05 to 1740 MHz")
        if s.aircraft_scan_speech and self._airband_speech_error:
            # Classification failed, not playback. Keep the failure explicit
            # until the operator stops/restarts speech follow or tunes away.
            with self.lock:
                s.fm_status = self._airband_speech_error
            self._drain_cmds(0.1)
            return
        if s.aircraft_scan and not s.aircraft_scan_holding:
            self._airband_scan_window()
            return
        if self._fm_audio_error:
            # The sound device failed, not the receiver's scan. A parked
            # channel waits for next/skip; without audio samples there is no
            # observed silence with which to expire its reply wait.
            with self.lock:
                s.fm_status = self._fm_audio_error
            self._drain_cmds(0.1)
            return
        lo = (self._airband_follow_lo if self._airband_follow_lo is not None
              else round(mhz + fm.LO_OFFSET_MHZ, 6))
        key = ("AIRBAND", mhz, s.gain, s.bandwidth, lo)
        starting = key != self._fm_key
        previous_error = self._aircraft_acquisition_error
        if starting:
            self._stop_streams()
            if self._needs_sync:
                raise HogTimeout("audio stream stop needs resync")
            self._rf_stream_start()
            self.radio.set_freq(lo)
            self._ensure_aio_bandwidth()
            self.radio.sync()
            self._fm_key = key
        pending = self._airband_pending_audio
        if pending is None:
            cap = self._rf_read_stream(fm.BLOCK_SAMPLES)
            acquired_at = time.monotonic()
            if (cap.rate_hz != fm.SAMPLE_RATE or not math.isfinite(cap.mhz) or
                    abs(cap.mhz - lo) > 1e-6 or cap.n != fm.BLOCK_SAMPLES or
                    not isinstance(cap.iq, bytes) or len(cap.iq) != 2 * cap.n):
                raise HogError("Audio stream returned unexpected frequency, sample rate or sample count")
        else:
            audio, acquired_at = pending
        # A retune, pause or return to decoding must not play a tenth of a
        # second of the old channel first.
        self._drain_cmds()
        if self.stop_flag or s.mode != "ADSB" or not s.aircraft_listen or s.paused or self._fm_key != key:
            self._stop_streams()
            return
        if starting:
            with self.lock:
                if previous_error and s.error == previous_error:
                    s.error = ""
                self._aircraft_acquisition_error = ""
        if pending is None:
            self._rf_gain_update(cap)
        try:
            if self._fm_demod is None:
                self._fm_demod = voice.Demodulator("AM", fm.SAMPLE_RATE, (mhz - lo) * 1e6,
                                                   s.voice_squelch_db, speech_squelch=True,
                                                   afc=True, afc_hz=self._rf_afc_initial(lo))
            if pending is None:
                audio = self._fm_demod.process(cap.iq, squelch_db=s.voice_squelch_db)
                self._rf_frequency_update(self._fm_demod, mhz, lo)
                if s.aircraft_scan_speech:
                    try:
                        if self._airband_speech is None:
                            self._airband_speech = speech.SpeechDetector()
                        self._airband_speech.process(audio)
                    except HogError as exc:
                        self._airband_speech_failed(exc)
                        return
            self._airband_pending_audio = None
            resume = False
            with self.lock:
                s.fm_snr_db = self._fm_demod.snr_db
                detector = self._airband_speech if s.aircraft_scan_speech else None
                s.voice_squelch_open = (detector.speech_open if detector is not None
                                        else self._fm_demod.squelch_open)
                if s.aircraft_scan and s.aircraft_scan_holding:
                    # Count confirmed silence in the demodulated samples.
                    # Slow reads or processing cannot consume the reply wait;
                    # a new demodulator starts it afresh after a stream gap.
                    remaining_samples = (round(s.aircraft_scan_delay_s * voice.AUDIO_RATE)
                                         - (detector.closed_samples if detector is not None
                                            else self._fm_demod.squelch_closed_samples))
                    if s.voice_squelch_open:
                        s.fm_status = "Speech scan holding" if detector is not None else "Scan holding"
                    elif remaining_samples <= 0:
                        resume = True
                        s.aircraft_scan_holding = False
                        s.fm_status = self._airband_scan_status()
                        s.aircraft_status = AIRBAND_SCANNING_STATUS % aircraft_sources.SOURCES[s.aircraft_source].tuning
                    else:
                        remaining = remaining_samples / voice.AUDIO_RATE
                        quiet = "Speech quiet" if detector is not None else "Squelch closed"
                        s.fm_status = "%s - scan resumes in %d s" % (quiet, max(1, math.ceil(remaining)))
                else:
                    s.fm_status = "Listening" if s.voice_squelch_open else "Squelch closed"
            audio = self._rf_audio(audio)
            if s.aircraft_buffer:
                self._airband_buffer.append(audio)
            self._refresh_airband_buffer()
            if resume:
                self._stop_streams()
                return
            self._record_audio(audio, mhz, "airband", skip_silence=True)
            # The replay worker owns ALSA until its final close completes.
            # Reception, the rolling buffer and WAV recording stay live.
            if not self._airband_replay.active:
                if self._fm_output is None:
                    self._fm_output = fm.AudioOutput()
                    self._fm_output.start()
                self._fm_output.write(audio, s.fm_volume, s.fm_muted)
            self._refresh_airband_buffer()
            with self.lock:
                s.aircraft_audio_at = acquired_at
        except HogError as exc:
            self._fm_audio_error = str(exc)
            self._stop_streams()
            self.log("Airband audio: %s" % exc)
            with self.lock:
                s.error = str(exc)
                s.fm_status = str(exc)

    def _cancel_airband_scan(self):
        """Caller holds the state lock. Lock-outs survive until the panel closes."""
        s = self.state
        if self._airband_speech_error and s.error == self._airband_speech_error:
            s.error = ""
        self._airband_speech_error = ""
        s.aircraft_scan = False
        s.aircraft_scan_speech = False
        s.aircraft_scan_position = s.aircraft_scan_total = 0
        s.aircraft_scan_holding = False
        self._airband_scan_generation += 1

    def _airband_scan_status(self):
        return ("Scanning speech 118-137 MHz" if self.state.aircraft_scan_speech
                else "Scanning airband 118-137 MHz")

    def _airband_speech_failed(self, exc):
        """Stop failed classification without latching a healthy audio output."""
        self._stop_streams()
        self._airband_speech_error = str(exc)
        self.log("Airband speech: %s" % exc)
        with self.lock:
            self.state.error = str(exc)
            self.state.fm_status = str(exc)
            self.state.voice_squelch_open = False

    def _airband_scan_window(self):
        """Sweep one 2 MHz window of the airband; park on the strongest hit.

        A hit is a channel whose power exceeds its local floor by the squelch
        threshold in a 41 ms capture. Channels skipped with n stay locked out
        while the listen panel is open: steady local spurs look like hits.
        """
        s = self.state
        if s.aircraft_scan_speech:
            self._airband_speech_window()
            return
        if s.voice_squelch_db <= 0:
            with self.lock:
                self._cancel_airband_scan()
                s.fm_status = "Scan stopped - a 0 dB squelch opens every channel"
                s.aircraft_status = airband_listening_status(s.aircraft_comms_mhz, s.aircraft_source)
            return
        self._stop_streams()
        if self._needs_sync:
            raise HogTimeout("airband scan needs resync")
        windows = airband.scan_windows()
        index = self._airband_scan_index % len(windows)
        centre, carriers = windows[index]
        settings = (self._airband_scan_generation, s.gain, s.bandwidth, s.voice_squelch_db)
        previous_error = self._aircraft_acquisition_error
        self.radio.set_freq(centre)
        self._ensure_aio_bandwidth()
        cap = self.radio.capture(airband.SCAN_SAMPLES, 0)
        acquired_at = time.monotonic()
        if (cap.rate_hz != fm.SAMPLE_RATE or not math.isfinite(cap.mhz) or
                abs(cap.mhz - centre) > 1e-6 or cap.n != airband.SCAN_SAMPLES or
                not isinstance(cap.iq, bytes) or len(cap.iq) != 2 * cap.n):
            raise HogError("Airband scan returned unexpected frequency, sample rate or sample count")
        hits = airband.activity(cap.iq, cap.rate_hz, self._rf_centre(centre), carriers, s.voice_squelch_db)
        self._drain_cmds()
        if (self.stop_flag or s.mode != "ADSB" or not s.aircraft_listen or not s.aircraft_scan
                or s.paused or s.aircraft_scan_holding
                or settings != (self._airband_scan_generation, s.gain, s.bandwidth, s.voice_squelch_db)):
            return
        self._airband_scan_index = index + 1
        with self.lock:
            # A valid window confirms acquisition recovery even with no hits.
            # Command and playback errors need their own recovery evidence.
            if previous_error and s.error == previous_error:
                s.error = ""
            self._aircraft_acquisition_error = ""
            s.aircraft_scan_position, s.aircraft_scan_total = index + 1, len(windows)
            if hits:
                found = {mhz for mhz, _ in hits}
                recent = [hit for hit in s.aircraft_scan_hits if hit[0] not in found]
                s.aircraft_scan_hits = tuple([(mhz, snr, acquired_at) for mhz, snr in hits] + recent)[:8]
            candidates = [hit for hit in hits if hit[0] not in self._airband_skip]
            if candidates:
                mhz, snr = candidates[0]
                s.aircraft_comms_mhz = mhz
                s.fm_snr_db = snr
                s.voice_squelch_open = False
                s.fm_status = "Scan stopped at %s MHz - %.1f dB over the floor" % (airband_frequency(mhz), snr)
                s.aircraft_status = airband_listening_status(mhz, s.aircraft_source)
                s.aircraft_scan_holding = True
            else:
                s.fm_status = "Scanning airband 118-137 MHz - window %d/%d" % (index + 1, len(windows))

    def _airband_speech_window(self):
        """Confirm speech in a wideband stream and preserve its captured onset.

        The probe block is read without the backend's prefetch: most windows
        are misses, and stopping their stream used to wait for a second block
        that was then discarded. On a hit the backend's asynchronous reader
        has kept the following samples contiguous, so the same stream carries
        on with the usual 100 ms blocks. A selected channel uses a digital
        offset inside this same RF window, without a retune.
        """
        s = self.state
        if s.voice_squelch_db <= 0:
            with self.lock:
                self._cancel_airband_scan()
                s.fm_status = "Scan stopped - a 0 dB squelch opens every channel"
                s.aircraft_status = airband_listening_status(s.aircraft_comms_mhz, s.aircraft_source)
            return
        self._stop_streams()
        if self._needs_sync:
            raise HogTimeout("airband speech scan needs resync")
        # A hit retains this stream for playback, bypassing the ordinary
        # audio-start path. Establish automatic gain before that handoff.
        self._rf_stream_start()
        windows = airband.scan_windows()
        index = self._airband_scan_index % len(windows)
        centre, carriers = windows[index]
        settings = (self._airband_scan_generation, s.gain, s.bandwidth, s.voice_squelch_db)
        previous_error = self._aircraft_acquisition_error
        self.radio.set_freq(centre)
        self._ensure_aio_bandwidth()
        # Own the stream before the first read, including failed reads, so
        # every cancellation/error path can stop the worker and drop its tail.
        self._fm_key = ("AIRBAND_PROBE", centre, s.gain, s.bandwidth)
        cap = self.radio.read_stream(fm.BLOCK_SAMPLES, 0, prefetch=False)
        acquired_at = time.monotonic()
        if (cap.rate_hz != fm.SAMPLE_RATE or not math.isfinite(cap.mhz) or
                abs(cap.mhz - centre) > 1e-6 or cap.n != fm.BLOCK_SAMPLES or
                not isinstance(cap.iq, bytes) or len(cap.iq) != 2 * cap.n):
            raise HogError("Airband speech scan returned unexpected frequency, sample rate or sample count")

        def current():
            self._drain_cmds()
            return (not self.stop_flag and s.mode == "ADSB" and s.aircraft_listen
                    and s.aircraft_scan and s.aircraft_scan_speech and not s.paused
                    and not s.aircraft_scan_holding
                    and settings == (self._airband_scan_generation, s.gain, s.bandwidth, s.voice_squelch_db))

        if not current():
            self._stop_fm()
            return
        self._rf_gain_update(cap)
        hits = airband.activity(cap.iq, cap.rate_hz, self._rf_centre(centre), carriers, s.voice_squelch_db)
        candidates = [hit for hit in hits if hit[0] not in self._airband_skip]
        # In an unusually crowded/interfered window, examine bounded batches
        # across visits. Lower-ranked channels must not be excluded forever.
        start = self._airband_speech_cursor.get(index, 0) % max(1, len(candidates))
        ordered = candidates[start:] + candidates[:start]
        selected = None
        tested = 0
        for mhz, snr in ordered[:airband.SPEECH_MAX_CANDIDATES]:
            demod = voice.Demodulator("AM", cap.rate_hz, (mhz - centre) * 1e6,
                                      s.voice_squelch_db, speech_squelch=True,
                                      afc=True, afc_hz=self._rf_afc_initial(centre))
            audio = demod.process(cap.iq, squelch_db=s.voice_squelch_db)
            try:
                detector = speech.SpeechDetector()
                confirmed = detector.process(audio)
            except HogError as exc:
                self._airband_speech_failed(exc)
                return
            tested += 1
            if not current():
                self._stop_fm()
                return
            if confirmed:
                selected = (mhz, snr, demod, detector, audio)
                break
        if not current():
            self._stop_fm()
            return
        self._airband_speech_cursor[index] = ((start + tested) % len(candidates)
                                             if len(candidates) > airband.SPEECH_MAX_CANDIDATES else 0)
        self._airband_scan_index = index + 1
        with self.lock:
            if previous_error and s.error == previous_error:
                s.error = ""
            self._aircraft_acquisition_error = ""
            s.aircraft_scan_position, s.aircraft_scan_total = index + 1, len(windows)
            if selected is not None:
                mhz, snr, demod, detector, audio = selected
                s.aircraft_comms_mhz = mhz
                s.fm_snr_db = snr
                s.voice_squelch_open = detector.speech_open
                s.aircraft_scan_holding = True
                s.aircraft_scan_hits = ((mhz, snr, acquired_at),) + tuple(
                    hit for hit in s.aircraft_scan_hits if hit[0] != mhz)[:7]
                s.fm_status = "Speech detected at %s MHz" % airband_frequency(mhz)
                s.aircraft_status = airband_listening_status(mhz, s.aircraft_source)
                self._fm_key = ("AIRBAND", mhz, s.gain, s.bandwidth, centre)
                self._fm_demod = demod
                self._airband_speech = detector
                self._airband_follow_lo = centre
                self._airband_pending_audio = (audio, acquired_at)
            else:
                s.fm_status = "%s - window %d/%d" % (self._airband_scan_status(), index + 1, len(windows))
        if selected is None:
            self._stop_fm()

    def _refresh_airband_buffer(self):
        position = self._airband_replay.position
        with self.lock:
            self.state.aircraft_buffer_seconds = self._airband_buffer.seconds
            self.state.aircraft_replay_seconds = (
                None if position is None else max(0, self._airband_buffer.end - position) / fm.AUDIO_RATE)

    def _airband_replay_log(self, message):
        self.log(message)
        with self.lock:
            self._airband_replay_error = message
            self.state.error = message

    def _cancel_airband_replay(self):
        if not self._airband_replay.cancel(wait=True):
            raise HogError("Voice replay is still releasing audio; try again")
        self._refresh_airband_buffer()

    def _seek_airband_replay(self, key):
        """Replay a bounded snapshot without stopping live reception or saving."""
        if key not in ("[", "]", "{", "}", "\\"):
            raise HogError("Unknown voice replay control")
        if key in ("}", "\\"):
            self._cancel_airband_replay()
            return
        s = self.state
        if not s.aircraft_buffer or not self._airband_buffer.seconds:
            self.log("Voice buffer is empty; enable B and receive airband audio first")
            return
        position = self._airband_replay.position
        if position is None:
            position = self._airband_buffer.end
        start = (self._airband_buffer.start if key == "{"
                 else position + (-10 if key == "[" else 10) * fm.AUDIO_RATE)
        self._cancel_airband_replay()
        if start >= self._airband_buffer.end:
            return
        start, pcm = self._airband_buffer.snapshot(start)
        # Do not reset the demodulator or close the recorder during handoff.
        output, self._fm_output = self._fm_output, None
        if output is not None:
            output.close()
        with self.lock:
            if self._airband_replay_error and s.error == self._airband_replay_error:
                s.error = ""
            self._airband_replay_error = ""
        self._airband_replay.play(pcm, start, s.fm_volume, s.fm_muted)
        self._refresh_airband_buffer()

    def _stop_recording(self):
        """Finish the current WAV file; the next stream opens a new one."""
        recorder, self._recorder = self._recorder, None
        with self.lock:
            self.state.audio_record_path = ""
            self.state.audio_record_seconds = 0.0
        if recorder is None:
            return
        if self.state.profile.key == "aiov2":
            recorder.note = audiorec.position_text(
                self._receiver_fix(), clock="host local time, used in the filename")
        try:
            path = recorder.close()
        except HogError as exc:
            self.log("Audio recording: %s" % exc)
            with self.lock:
                self.state.error = str(exc)
            return
        if path is not None:
            self.log("recorded %s of audio to %s" % (audiorec.duration_text(recorder.seconds), path))
            with self.lock:
                self.state.last_capture = path

    def _record_audio(self, audio, mhz, label, *, skip_silence):
        """Append one block to the current recording when recording is on."""
        s = self.state
        if not s.audio_record:
            return
        try:
            if self._recorder is None:
                self._recorder = audiorec.Recorder(audiorec.file_name(mhz, label), skip_silence=skip_silence)
            self._recorder.write(audio)
        except HogError as exc:
            # Storage trouble ends the recording, not the audio. Finish the
            # file so what it holds stays playable, and say where it is.
            self.log("Audio recording: %s" % exc)
            with self.lock:
                s.audio_record = False
                s.error = str(exc)
            self._stop_recording()
            return
        with self.lock:
            s.audio_record_path = self._recorder.path
            s.audio_record_seconds = self._recorder.seconds

    def _stop_fm(self):
        """Drop queued sound and DSP history before any acquisition gap."""
        active = self._fm_key is not None
        self._stop_recording()
        output, self._fm_output = self._fm_output, None
        self._fm_demod = self._fm_key = None
        self._fm_rds = None
        self._voice_tone = None
        self._airband_follow_lo = None
        self._airband_pending_audio = None
        self._airband_speech = None
        self._fm_candidate = False
        self._rf_denoiser = None
        with self.lock:
            self.state.aircraft_audio_at = 0.0
            self.state.rf_afc_hz = None
            self.state.fm_rds = None
            self.state.voice_tone_hz = self.state.voice_tone_last_hz = None
        if output is not None:
            output.close()
        if active and self.radio is not None:
            try:
                self.radio.stop_stream()
            except HogCancelled:
                pass  # Shutdown aborts the USB worker as well.
            except (HogError, OSError) as exc:
                # Cleanup must preserve queued UI intent and any original
                # failure. The serve loop will resync/reopen before more I/O.
                self._needs_sync = True
                self.log("Audio stream stop failed: %s" % exc)

    def _cancel_fm_seek(self):
        """Caller holds the state lock."""
        self.state.fm_seeking = False
        self.state.fm_scan_position = self.state.fm_scan_total = 0
        self._fm_scan_plan.clear()
        self._fm_seek_origin = None
        self._fm_candidate = False

    def _fm_next_candidate(self):
        """Advance one channel, or restore the cursor after a full pass. Lock held."""
        s = self.state
        self._fm_candidate = False
        s.fm_snr_db = None
        s.live = s.live_peak = s.live_measurement = s.wf_acc = None
        if self._fm_scan_plan:
            s.centre_mhz = self._fm_scan_plan.popleft()
            s.fm_scan_position += 1
            s.fm_status = "Seeking %d/%d" % (s.fm_scan_position, s.fm_scan_total)
        else:
            s.fm_seeking = False
            if self._fm_seek_origin is not None:
                s.centre_mhz = self._fm_seek_origin
            self._fm_seek_origin = None
            s.fm_status = "No station found - returned to %.3f MHz" % s.centre_mhz

    def _fm_once(self):
        """Consume one contiguous I/Q block; seek, audio and plot share it."""
        s = self.state
        mode = s.mode
        if mode not in AUDIO_MODES or mode not in s.profile.modes:
            raise HogError("Audio needs an AIO v2 audio mode")
        if mode == "FM" and not FM_MIN_MHZ <= s.centre_mhz <= FM_MAX_MHZ:
            raise HogError("FM audio needs AIO v2 tuned from %g to %g MHz" % (FM_MIN_MHZ, FM_MAX_MHZ))
        if voice_limits(mode) and not voice_tune_ok(mode, s.centre_mhz):
            raise HogError(voice_tune_error(mode))
        key = (mode, s.centre_mhz, s.gain, aio_programmed_bandwidth(mode, s.bandwidth))
        lo = round(s.centre_mhz + fm.LO_OFFSET_MHZ, 6)
        starting = key != self._fm_key
        if starting:
            self._stop_streams()
            if self._needs_sync:
                raise HogTimeout("audio stream stop needs resync")
            self._rf_stream_start()
            # The HF switch follows the dial. The offset LO can sit below
            # 28.8 MHz while the channel is still on the tuner path.
            if mode in SIDEBAND_MODES:
                self.radio.set_freq(lo, path_mhz=s.centre_mhz)
            else:
                self.radio.set_freq(lo)
            self._ensure_aio_bandwidth()
            self.radio.sync()
            self._fm_key = key
        started = time.monotonic()
        cap = self._rf_read_stream(fm.BLOCK_SAMPLES)
        acquired_at = time.monotonic()
        if (cap.rate_hz != fm.SAMPLE_RATE or not math.isfinite(cap.mhz) or
                abs(cap.mhz - lo) > 1e-6 or cap.n != fm.BLOCK_SAMPLES or
                not isinstance(cap.iq, bytes) or len(cap.iq) != 2 * cap.n):
            raise HogError("Audio stream returned unexpected frequency, sample rate or sample count")
        # Apply queued intent before playing the block. A retune or pause must
        # not send another tenth of a second of the old station to the speaker.
        self._drain_cmds()
        if self.stop_flag or s.mode != mode or s.paused or self._fm_key != key:
            self._stop_streams()
            return
        self._rf_gain_update(cap)
        if mode == "FM":
            found, snr = fm.station_quality(cap.iq, cap.rate_hz, -fm.LO_OFFSET_MHZ * 1e6)
            with self.lock:
                s.fm_snr_db = snr
        self._fm_spectrum(cap, acquired_at, acquired_at - started)
        if mode == "FM" and s.fm_seeking:
            if not found:
                with self.lock:
                    self._fm_next_candidate()
                return
            if not self._fm_candidate:
                self._fm_candidate = True
                with self.lock:
                    s.fm_status = "Checking %.3f MHz" % s.centre_mhz
                return
            with self.lock:
                s.fm_seeking = False
                self._fm_scan_plan.clear()
                self._fm_seek_origin = None
                s.fm_status = "Station found at %.3f MHz" % s.centre_mhz
                s.band_mhz["fm"] = s.centre_mhz
        if self._fm_audio_error:
            with self.lock:
                s.fm_status = self._fm_audio_error
            return
        try:
            if self._fm_output is None:
                self._fm_output = fm.AudioOutput()
                self._fm_output.start()
            if self._fm_demod is None:
                self._fm_demod = (fm.Demodulator(cap.rate_hz, -fm.LO_OFFSET_MHZ * 1e6)
                                  if mode == "FM" else voice.Demodulator(
                                      mode, cap.rate_hz, -fm.LO_OFFSET_MHZ * 1e6, s.voice_squelch_db,
                                      afc=True, afc_hz=self._rf_afc_initial(lo)))
            if mode in VOICE_MODES:
                audio = self._fm_demod.process(cap.iq, squelch_db=s.voice_squelch_db)
                if mode in SIDEBAND_MODES:
                    # A suppressed carrier and the CW pitch are not a frequency
                    # vote. Keep a finite fixed offset for the status line only.
                    offset = self._fm_demod.afc_hz
                    with self.lock:
                        s.rf_afc_hz = (float(offset) if isinstance(offset, (int, float))
                                       and math.isfinite(offset) else None)
                else:
                    self._rf_frequency_update(self._fm_demod, s.centre_mhz, lo)
                tone = last_tone = None
                if mode == "NFM":
                    if self._voice_tone is None:
                        self._voice_tone = ctcss.Detector()
                    tone = self._voice_tone.process(self._fm_demod.tone_audio, self._fm_demod.squelch_open)
                    last_tone = self._voice_tone.last_tone
                with self.lock:
                    s.fm_snr_db = self._fm_demod.snr_db
                    s.voice_squelch_open = self._fm_demod.squelch_open
                    s.voice_tone_hz, s.voice_tone_last_hz = tone, last_tone
                    s.fm_status = "Listening" if s.voice_squelch_open else "Squelch closed"
                audio = self._rf_audio(audio)
            else:
                audio = self._fm_demod.process(cap.iq)
                # A broadcast carrier votes only while the station check
                # finds a centred station: the mean of noise is not a
                # frequency, and a neighbour's shoulder is not this channel.
                self._rf_frequency_update(self._fm_demod, s.centre_mhz, lo, usable=found)
                if self._fm_rds is None:
                    self._fm_rds = rds.Decoder()
                station = self._fm_rds.process(self._fm_demod.multiplex)
                with self.lock:
                    s.fm_rds = station
            self._record_audio(audio, s.centre_mhz, mode, skip_silence=mode in VOICE_MODES)
            self._fm_output.write(audio, s.fm_volume, s.fm_muted)
            with self.lock:
                if mode == "FM" and (s.fm_status.startswith(("Starting", "Tuning")) or not s.fm_status):
                    s.fm_status = "Listening"
        except HogError as exc:
            # Sound-device errors do not imply a broken radio. Report once,
            # preserve tuning/seek, and retry audio on the next mode entry.
            self._fm_audio_error = str(exc)
            self._stop_streams()
            self.log("%s audio: %s" % (mode, exc))
            with self.lock:
                s.error = str(exc)
                s.fm_status = str(exc)

    def _fm_spectrum(self, cap, acquired_at, elapsed):
        """Use the last FFT averages in the audio block; never reset USB for a plot."""
        s = self.state
        nfft, navg = s.nfft, s.navg
        raw = np.frombuffer(cap.iq, dtype=np.int8)[-2 * nfft * navg:]
        db = spectrum_db(raw, nfft, navg, 128.0)
        fs = cap.rate_hz / 1e6
        half_bin = fs / (2 * nfft)
        with self.lock:
            s.live = db
            s.live_f0, s.live_f1 = cap.mhz - fs / 2 - half_bin, cap.mhz + fs / 2 - half_bin
            s.live_rows += 1
            s.live_measurement = self._measure_spectrum(db, s.live_f0, s.live_f1, s.mode.lower(), acquired_at)
            s.frames_per_s = 1.0 / max(elapsed, 1e-3)
            if s.peak_hold:
                s.live_peak = db.copy() if s.live_peak is None or len(s.live_peak) != len(db) else np.maximum(s.live_peak, db)
            self._push_row(db, acquired_at)

    def _pano_once(self):
        s = self.state
        generation, radio, profile = s.acquisition_generation, self.radio, s.profile
        plan = s.profile.bands[s.band]
        c0, c1, step = plan["centres"]
        nfft, rate = plan["nfft"], plan["rate"]
        fs = s.profile.rates[rate] / 1e6
        keep = int(round(nfft * step / fs))          # bins inside +-step/2 of each centre
        self._ensure_aio_bandwidth()
        t = time.monotonic()
        if profile.key == "mediatek":
            self._snapshot_ring(s.band == "2.4")
            steps = self.radio.sweep(c0, c1, step, rate, nfft, plan["navg"],
                                     on_step=lambda _spectrum: self._lora_observe())
        else:
            steps = self.radio.sweep(c0, c1, step, rate, nfft, plan["navg"])
        acquired_at = time.monotonic()
        dt = acquired_at - t
        if not steps:
            return
        if (generation, radio, profile) != (s.acquisition_generation, self.radio, s.profile):
            return
        parts = []
        for st in steps:
            db = np.frombuffer(st.bins, dtype="<i2").astype(float) / 100.0
            # the residual LO spur sits in the centre bin of every step
            m = nfft // 2
            db[m - 1:m + 2] = np.minimum(db[m - 1:m + 2], (db[m - 3] + db[m + 3]) / 2.0)
            # Keep exactly one tile in MHz even when its width is not an
            # integer number of FFT bins (e.g. 1 MHz at 2.4 MS/s).
            offsets = (np.arange(nfft) - nfft / 2) * (st.rate_hz / 1e6) / nfft
            # AIO tiles are sampled at the centres of their displayed bins;
            # retain the existing C5 grid and passband correction unchanged.
            bin_offset = 0.5 if s.profile.fft_bin_centres else 0.0
            tile = ((np.arange(keep) + bin_offset) / keep - 0.5) * step
            seg = np.interp(tile, offsets, db)
            parts.append(seg)
        if len(parts) >= 8 and s.profile.key == "c5":
            # The receiver passband is not flat across each +-20 MHz window and the
            # shape repeats in every step. Estimate it as the per-position median
            # across steps (robust to signals), smooth it, track it slowly, and
            # flatten each step so the stitched panorama has no periodic humps.
            stack = np.array(parts)
            shape = np.median(stack, axis=0)
            k = max(3, keep // 12)
            shape = np.convolve(np.pad(shape, k // 2, mode="edge"), np.ones(k) / k, mode="valid")[:keep]
            prev = self._shapes.get(s.band)
            shape = shape if prev is None or len(prev) != keep else 0.8 * prev + 0.2 * shape
            self._shapes[s.band] = shape
            corr = shape - np.median(shape)
            parts = [seg - corr for seg in parts]
        pano = np.concatenate(parts)
        f0 = steps[0].mhz - step / 2.0
        f1 = steps[-1].mhz + step / 2.0
        with self.lock:
            if self.stop_flag or (generation, radio, profile) != (s.acquisition_generation, self.radio, s.profile):
                return
            s.pano = pano
            s.pano_f0, s.pano_f1 = f0, f1
            s.pano_rows += 1
            s.pano_measurement = self._measure_spectrum(pano, f0, f1, "pano", acquired_at)
            s.sweeps_per_s = 0.8 * s.sweeps_per_s + 0.2 / max(dt, 1e-3) if s.sweeps_per_s else 1.0 / max(dt, 1e-3)
            if s.peak_hold:
                s.pano_peak = pano.copy() if s.pano_peak is None or len(s.pano_peak) != len(pano) else np.maximum(s.pano_peak, pano)
            self._push_row(pano, acquired_at)

    def _live_once(self):
        s = self.state
        token = (s.acquisition_generation, self.radio, s.profile, s.centre_mhz, s.rate, s.nfft, s.navg)
        self._ensure_aio_bandwidth()
        if s.profile.key == "mediatek":
            self._snapshot_ring(s.centre_mhz < 3000 or s.nfft * s.navg > s.profile.snapshot_samples)
        self.radio.set_freq(tuned_mhz(s.centre_mhz, s.profile))
        t = time.monotonic()
        sp = self.radio.spec(s.rate, s.nfft, s.navg)
        if s.profile.key == "mediatek":
            self._lora_observe()
        acquired_at = time.monotonic()
        dt = acquired_at - t
        # The profile's period paces receivers whose snapshot returns in a few
        # milliseconds; the displayed rate is the paced one.
        period = max(dt, s.profile.live_period_s)
        db, f0, f1 = snapshot_spectrum(sp, s.profile.fft_bin_centres)
        with self.lock:
            if token != (s.acquisition_generation, self.radio, s.profile, s.centre_mhz, s.rate, s.nfft, s.navg):
                return
            if self.stop_flag:
                return
            self._publish_live(db, f0, f1, acquired_at)
            s.frames_per_s = 0.9 * s.frames_per_s + 0.1 / max(period, 1e-3) if s.frames_per_s else 1.0 / max(period, 1e-3)
        if period > dt:
            # Wait on the command queue, so queued UI intent still applies at once.
            self._drain_cmds(period - dt)

    def _publish_live(self, values, f0, f1, acquired_at):
        """Publish a snapshot or a block of CSPEC rows atomically. Lock held.

        A normal CSPEC trace is a block maximum. On a hit, freeze the exact
        first crossing and credit occupancy and peak hold only through it.
        The receiver supplies fresh arrays, so older frames need no copy.
        """
        s = self.state
        # Use NaN for every gap. fmax keeps a valid sample from another
        # row and leaves bins with no observations missing.
        finite = np.isfinite(values)
        if not finite.all():
            values = np.where(finite, values, np.nan)
        rows = values if values.ndim == 2 else None
        kind = "snap" if rows is None else "cont"
        if s.live_history and s.live_history[-1].measurement.key[:3] != (f0, f1, kind):
            # A receiver may return different bounds than were requested.
            s.reset_live_history()
        hit = False
        if s.trigger_db is not None and f1 > f0 and math.isfinite(f1 - f0):
            if rows is None:
                hit = np.fmax.reduce(values) >= s.trigger_db
            else:
                matches = np.flatnonzero(np.fmax.reduce(rows, axis=1) >= s.trigger_db)
                if matches.size:
                    hit = True
                    rows = rows[:matches[0] + 1]
        maximum = values if rows is None else np.fmax.reduce(rows, axis=0)
        db = rows[-1].copy() if hit and rows is not None else maximum
        measurement = self._measure_spectrum(db, f0, f1, kind, acquired_at, rows=rows)
        s.live = db
        s.live_f0, s.live_f1 = f0, f1
        s.live_rows += 1
        s.live_measurement = measurement
        frame = LiveFrame(db, measurement)
        s.live_history.append(frame)
        if s.peak_hold:
            s.live_peak = (maximum.copy() if s.live_peak is None or len(s.live_peak) != len(db)
                           else np.fmax(s.live_peak, maximum))
        if hit:
            s.paused = True
            mhz, level = frame.peak()
            s.log.append("%s LIVE trigger %+d dB hit at %.6f MHz, %+.2f dB" %
                         (time.strftime("%H:%M:%S"), s.trigger_db, mhz, level))
        self._push_row(maximum, acquired_at)

    def _measure_spectrum(self, db, f0, f1, kind, acquired_at, rows=None):
        """Record acquired spectra, independently of the UI clock. Lock held.

        Continuous blocks contain several retained spectra. Their pooled
        bins estimate one noise floor, but each row contributes its own busy
        sample; the max-held display must not turn quiet rows into busy ones.
        """
        s = self.state
        rx = (s.gain, s.bandwidth)
        n = len(db)
        navg = (s.profile.bands[s.band]["navg"] if kind == "pano" else
                continuous_params(s.rate, s.nfft)[2] if kind == "cont" else s.navg)
        # The wideband tuner spans unrelated HF/VHF/UHF noise environments;
        # a baseline acquired elsewhere must not turn a new span into a signal.
        # Host FFT noise per bin also changes with FFT size and averaging.
        floor_rx = rx if s.profile.key == "c5" else (*rx, f0, f1, kind, n, navg)
        if floor_rx != self._floor_rx:
            self._floor_rx = floor_rx
            self._floor.clear()
        sample = db if rows is None else rows
        if kind != "pano" and f1 - f0 > 40:
            sample = sample[..., n // 4:n - n // 4]
        floor = self._floor.estimate(sample, f0, f1, kind)
        plan = measure.band_channels(f0, f1)
        channels = tuple(measure.channel_powers(db, f0, f1, plan, floor_db=floor))
        key = (float(f0), float(f1), kind, *rx, n, navg)
        if rows is None:
            s.occupancy.update(key, [(c.number, c.power_db >= floor + measure.SNR_DB) for c in channels], acquired_at)
        else:
            s.occupancy.update_counts(key, measure.channel_busy_counts(rows, f0, f1, plan, floor), acquired_at)
        if s.profile.key == "aiov2":
            s.span_occupancy.update(key, measure.span_busy_counts(sample, floor), acquired_at)
        # A current spectrum confirms receiver recovery, including while FM
        # seek withholds playback. It says nothing about a failed capture save
        # or rejected control, which must keep their own visible error.
        if self._spectrum_acquisition_error and s.error == self._spectrum_acquisition_error:
            s.error = ""
        self._spectrum_acquisition_error = ""
        return measure.SpectrumMeasurement(key, acquired_at, floor, channels)

    def _push_row(self, db: np.ndarray, acquired_at: Optional[float] = None):
        """Max-hold one waterfall row until the UI takes it. The lock is held."""
        s = self.state
        row = np.asarray(db, dtype=float)
        if s.wf_acc is None or len(s.wf_acc) != len(row):
            s.wf_acc = row.copy()
        else:
            np.fmax(s.wf_acc, row, out=s.wf_acc)
        s.wf_acquired_at = time.monotonic() if acquired_at is None else acquired_at
        for tap in self.row_taps:
            tap(row, s.wf_acquired_at)

    def _live_continuous(self):
        """CSPEC: continuous max-hold spectra; one waterfall row per block."""
        s = self.state
        generation = s.acquisition_generation
        if not s.profile.continuous:
            raise HogError("%s does not support continuous spectrum mode" % s.profile.key)
        self.radio.set_freq(tuned_mhz(s.centre_mhz, s.profile))
        rate, nfft, navg = continuous_params(s.rate, s.nfft)
        self._streaming = True
        try:
            hdr = self.radio.cspec_start(rate, nfft, navg, 1, 1)
            fs = hdr["fs"] / 1e6
            started = time.monotonic()
            lines = 0
            for blk in self.radio.cspec_iter():
                acquired_at = time.monotonic()
                arr = np.frombuffer(blk.data, dtype=np.uint8).reshape(blk.lines, blk.nfft).astype(float)
                # 0.5 dB steps of |X|^2. The firmware's "+ 12*sh" only undoes
                # its own pre-square shift for nfft > 64; subtracting it here
                # again held a tone at the nfft-64 level while SPEC and the
                # smaller sizes rise 6 dB per doubling.
                arr /= 2.0
                m = nfft // 2
                arr[:, m - 1:m + 2] = np.minimum(arr[:, m - 1:m + 2], ((arr[:, m - 3] + arr[:, m + 3]) / 2.0)[:, None])
                lines += blk.lines
                with self.lock:
                    if self.stop_flag or generation != s.acquisition_generation:
                        break
                    self._publish_live(arr, hdr["mhz"] - fs / 2.0, hdr["mhz"] + fs / 2.0, acquired_at)
                    s.cspec_gap = blk.gap
                    el = time.monotonic() - started
                    s.frames_per_s = lines / el if el > 0 else 0.0
                self._bytes_rate()
                if self._drain_cmds(0.0) or self.stop_flag or s.paused:
                    break
        finally:
            self._streaming = False
            self.radio.cspec_stop()

    def _reset_video_scan(self):
        """Caller owns the state lock. Clear progress after manual tuning."""
        self.state.vtx_scanning = False
        self.state.vtx_scan_position = self.state.vtx_scan_total = 0
        self.state.vtx_scan_best = ()
        self._vtx_scan_index = 0
        self._vtx_scan_plan = video.CHANNELS
        self._vtx_scan_complete = False
        self._vtx_seek = None

    def _clear_video(self):
        """Caller owns the state lock. Never carry evidence across a retune."""
        s = self.state
        s.vtx_snapshot = None
        s.vtx_frequency = s.centre_mhz
        s.vtx_lo_mhz = (float(max(rx_window(s.centre_mhz, s.profile.rx_windows)[0], s.centre_mhz - 2))
                        if s.profile.rx_windows else 0.0)
        s.vtx_level_db = s.vtx_snr_db = None
        s.vtx_measured_at = s.vtx_started_at = 0.0
        s.vtx_status = "waiting for video sync"
        s.vtx_period_us = None
        self._vtx_watch = None

    def _vtx_round(self):
        """Decode one carrier until a control, or probe it during a preset scan.

        The dump source uses the existing receiver path. PARLIO drives board
        pins, so this UI deliberately selects VFMSRC 0 on capable firmware.
        """
        s, r = self.state, self.radio
        if "DEMODFM" not in s.radio_caps:
            with self.lock:
                s.vtx_snapshot = None
                self._reset_video_scan()
                s.vtx_status = "firmware has no DEMODFM video decoder"
            self._wait(0.2)
            return
        carrier = int(round(s.centre_mhz))
        lo = max(rx_window(carrier, s.profile.rx_windows)[0], carrier - 2)
        gain = s.gain if s.gain is not None else _clamp_gain(60, s.gain_range)
        with self.lock:
            self._clear_video()
            s.vtx_gain = gain
            if s.vtx_scanning:
                s.vtx_status = "scanning %d/%d - waiting for sync" % (s.vtx_scan_position, s.vtx_scan_total)
            elif self._vtx_scan_complete:
                s.vtx_status = "scan complete - no video sync detected"
        # Mark temporary receiver settings for recovery even if setup or STOP
        # fails. The serve loop restores them only after regaining framing.
        self._rx_dirty = True
        streaming = False
        advance = False
        try:
            r.set_freq(lo)
            r.gain_manual(gain)
            r.bandwidth(0)
            if "PARLIO" in s.radio_caps:
                r.vfm_source(0)
            spectrum = r.spec(0, 512, 4)
            db = np.asarray(spectrum.as_db(), dtype=float)
            freq = measure.bin_mhz(len(db), lo - 40, lo + 40)
            valid = np.isfinite(db) & (np.abs(freq - carrier) <= 10)
            # Ignore the DC bins just as the live spectrum does.
            valid[len(db) // 2 - 1:len(db) // 2 + 2] = False
            # The outer 80 MS/s bins include the receiver filter rolloff;
            # counting them as noise would inflate the estimated SNR.
            usable = np.isfinite(db) & (np.abs(freq - lo) <= 20)
            floor = measure.noise_floor_db(db[usable])
            with self.lock:
                if valid.any() and np.isfinite(floor):
                    s.vtx_level_db = float(np.max(db[valid]))
                    s.vtx_snr_db = s.vtx_level_db - floor
                    s.vtx_measured_at = time.monotonic()
                    # Keep the strongest carrier seen across the scan so a
                    # live preset is not lost when its dwell ends unsynced.
                    if s.vtx_scanning and (not s.vtx_scan_best or s.vtx_level_db > s.vtx_scan_best[1]):
                        s.vtx_scan_best = (float(carrier), s.vtx_level_db, s.vtx_snr_db)
            # A control queued during the snapshot must win before startup.
            self._streaming = True
            if self._drain_cmds() or self.stop_flag or s.paused:
                return
            # Fixed gain 60 can clip a nearby VTX before the discriminator
            # sees it. In automatic mode, check the actual input and back off
            # before starting; keep explicit operator gain settings intact.
            # Measure scan power first at the common starting gain so channel
            # ranking does not compare different receiver gain settings.
            while s.gain is None and gain > s.gain_range[0]:
                cap = r.capture(2048, 2)
                if self._drain_cmds() or self.stop_flag or s.paused:
                    return
                levels = rfauto.levels(cap.iq)
                if (levels.peak_dbfs <= rfauto.OVERLOAD_DBFS
                        and levels.clip_fraction <= rfauto.CLIP_FRACTION):
                    break
                gain = _clamp_gain(gain - max(10, s.gain_range[2]), s.gain_range)
                r.gain_manual(gain)
                with self.lock:
                    s.vtx_gain = gain
            decoder = video.VideoDecoder()
            self._streaming = streaming = True
            # The carrier sits +2 MHz from the LO. Default D=2 wraps phase
            # above +/-5 MHz, so wide modulation can turn bright pixels into
            # sync-level samples. D=1 keeps the full +/-10 MHz input range.
            r.vfm_start(rate=2, px=s.vtx_width, D=1)
            started = time.monotonic()
            with self.lock:
                s.vtx_started_at = started

            def should_stop():
                nonlocal advance
                changed = self._drain_cmds()
                if changed or self.stop_flag or s.paused or s.mode != "VTX":
                    return True
                now = time.monotonic()
                snapshot = decoder.snapshot(now)
                with self.lock:
                    s.vtx_snapshot = snapshot
                    if snapshot.locked:
                        s.vtx_status = "%s video sync detected" % snapshot.standard
                        s.vtx_scanning = False
                        self._vtx_scan_complete = False
                        s.error = ""
                    elif not s.vtx_scanning and not self._vtx_scan_complete:
                        s.vtx_status = "waiting for video sync"
                self._bytes_rate()
                advance = s.vtx_scanning and now - started >= s.vtx_dwell_s
                return advance

            for block in r.vfm_iter(timeout=0.1, on_idle=should_stop):
                decoder.update(block, time.monotonic())
                if should_stop():
                    break
        finally:
            self._streaming = False
            if streaming:
                r.vfm_stop()
            # If any setup/read failed, let _serve resynchronize first. A
            # successful end can restore immediately, including after close.
            if sys.exc_info()[0] is None:
                self._rx_dirty = False
                self._restore_receiver(s.gain, s.bandwidth)
        if advance and s.mode == "VTX" and s.vtx_scanning:
            with self.lock:
                self._vtx_scan_index += 1
                if self._vtx_scan_index < len(self._vtx_scan_plan):
                    s.centre_mhz = float(self._vtx_scan_plan[self._vtx_scan_index][0])
                    s.vtx_scan_position = self._vtx_scan_index + 1
                    self._clear_video()
                else:
                    s.vtx_scanning = False
                    self._vtx_scan_complete = True
                    s.vtx_status = "scan complete - no video sync detected"
            if not s.vtx_scanning:
                self.log("VTX scan complete: no video sync detected on %d presets" % len(self._vtx_scan_plan))

    # ------------------------------------------------- AC1200 workspace modes
    def _snapshot_ring(self, long_ring: bool):
        """Ask the snapshot receiver for 410 us captures where analysis uses them."""
        transport = getattr(self.radio, "transport", None)
        abi = getattr(transport, "abi", 1)
        self.radio.spectrum_lane = self.state.snapshot_lane
        self.radio.long_ring = bool(long_ring) and type(abi) is int and abi >= 2

    def _lora_observe(self):
        """Chirp-test the capture just taken, on 2.4 GHz only. Never raises."""
        snapshot = getattr(self.radio, "last_snapshot", None)
        if snapshot is None or snapshot.frequency_khz >= 3_000_000:
            return
        try:
            chirps = lora.detect(vtxsnap.snapshot_iq(snapshot), snapshot.sample_rate_hz,
                                 snapshot.frequency_khz / 1000.0)
        except (ValueError, FloatingPointError):
            return
        now = time.time()
        self._lora.update(chirps, now)
        summary = self._lora.summary(now)
        with self.lock:
            previous = self.state.lora
            self.state.lora = summary
        if summary["hopping"] and not previous.get("hopping"):
            self.log("2.4 GHz: " + lora.describe(summary))
        elif chirps and not previous.get("chirps"):
            self.log("2.4 GHz: LoRa chirp SF%d near %.1f MHz" % (chirps[0].sf, chirps[0].mhz))

    def _ble_host_round(self):
        """Bluetooth comes from the host controller; the tuner stays where it is."""
        self._ensure_bluetooth()
        self._drain_cmds(0.2)

    def _watch_wifi_band(self, name):
        """Make one AC1200 band the Wi-Fi scope. The caller holds the lock."""
        s = self.state
        s.band = name
        s.survey_band = {"2.4": 2, "5": 5, "6": 6}.get(name, 0)
        s.survey_channel = 0
        self._wifi_scope_before_hold = None
        if not s.profile.monitor_hop:
            s.survey_requested = True       # the scan-only card looks by scanning

    def _apply_wifi_band(self, args):
        """A band key on the selected AC1200: watch that band in the network table."""
        s = self.state
        name = args[0] if args else None
        if name not in s.profile.bands:
            with self.lock:
                s.error = "unsupported band for %s: %s" % (s.profile.key, name)
            return False
        if s.mode != "WIFI":
            self._apply("mode", ("WIFI",))
        with self.lock:
            self._watch_wifi_band(name)
        return True

    def _apply_wifi_scan_channel(self, args):
        """Scan-only card: scan one channel (0: the scope it was narrowed from again)."""
        from .ac1200 import frequency_channel
        if args and not args[0]:
            with self.lock:
                if self._wifi_scope_before_hold is not None:
                    self.state.survey_band = self._wifi_scope_before_hold
                self._wifi_scope_before_hold = None
                self.state.survey_channel = 0
                self.state.survey_requested = True
            return True
        try:
            band, channel = frequency_channel(args[0])
            if not band:
                raise ValueError("not a Wi-Fi channel")
        except (ValueError, TypeError, IndexError):
            with self.lock:
                self.state.error = "Select a supported Wi-Fi channel frequency"
            return False
        with self.lock:
            if not self.state.survey_channel:
                self._wifi_scope_before_hold = self.state.survey_band
            self.state.survey_band = band
            self.state.survey_channel = channel
            self.state.survey_requested = True
        return True

    def _apply_wifi_hold(self, args):
        """Hold the hop on one channel (0: resume hopping the chosen band).

        Shared by every monitor-hop receiver; only the snapshot driver is
        limited to 2.4 and 5 GHz, the stock monitor also holds 6 GHz.
        """
        from .ac1200 import frequency_channel
        six = self.state.profile.key == "ac1200"
        try:
            band, channel = frequency_channel(int(args[0])) if args and args[0] else (self.state.survey_band, 0)
            if args and args[0] and (not band or (band == 6 and not six)):
                raise ValueError("not a channel this receiver can tune")
        except (ValueError, TypeError):
            with self.lock:
                self.state.error = ("Select a 2.4, 5 or 6 GHz Wi-Fi channel" if six
                                    else "Select a 2.4 or 5 GHz Wi-Fi channel")
            return False
        with self.lock:
            if channel and not self.state.survey_channel:
                self._wifi_scope_before_hold = self.state.survey_band
            elif not channel:
                # Releasing a hold returns to the scope that was hopping.
                band = self._wifi_scope_before_hold if self._wifi_scope_before_hold is not None else band
                self._wifi_scope_before_hold = None
            self.state.survey_band, self.state.survey_channel = band, channel
        return True

    def _wifi_hop_plan(self):
        """[(control channel MHz, tuned centre MHz, width, control subchannel)]."""
        s = self.state
        key = (s.survey_band, s.survey_channel)
        if key != self._wifi_hop_key:
            self._wifi_hop_key = key
            self._wifi_hop_index = 0
        if s.profile.key == "ac1200":
            # The stock monitor tunes wide blocks itself and covers 6 GHz;
            # only channels the driver reports enabled are visited.
            return stock_hop_plan(s.survey_band, s.survey_channel,
                                  getattr(self.radio, "channels", ()) or ())
        return mediatek.wifi_hop_plan(s.survey_band, s.survey_channel)

    def _wifi_hop_round(self):
        """Dwell on one Wi-Fi control channel; the monitor reader takes the frames."""
        s = self.state
        self._ensure_monitor()
        plan = self._wifi_hop_plan()
        if not plan:
            with self.lock:
                s.error = ("no channel in this scope is tunable by the snapshot receiver (2.4 and 5 GHz only)"
                           if s.profile.key == "mediatek" else
                           "no enabled channel in this scope for the monitor receiver")
                s.survey_running = False
            self._drain_cmds(0.2)
            return
        control, centre, width, primary = plan[self._wifi_hop_index % len(plan)]
        try:
            self.radio.tune_wifi(centre, width, primary)
        except (HogTimeout, HogProtocolError):
            raise
        except HogError as exc:
            # A channel the driver refuses (an older build refuses them all)
            # must neither pin the hop to itself nor fill the log.
            self._channel_time_mark = None
            self._wifi_hop_index += 1
            text = "Wi-Fi channel %d MHz: %s" % (control, exc)
            with self.lock:
                repeated = s.error.endswith(str(exc))
                s.error, s.survey_running, dwell = text, False, s.survey_dwell_ms / 1000.0
            if not repeated:
                self.log("error: " + text)
            self._drain_cmds(max(dwell, 0.1))
            return
        # The stock driver's wide tuning hears each control channel in its
        # block; the snapshot driver's frame receiver hears the selected one.
        listened = covered_channels(centre, width) if s.profile.key == "ac1200" else (control,)
        observatory = getattr(self.monitor_worker, "observatory", None)
        coverage = getattr(observatory, "coverage", None)
        if coverage is not None and coverage.get(control) != frozenset(listened):
            # The frame reader counts a frame on its network's channel only
            # where this tuning listens, so no frame waits on a channel for
            # listening time that is credited to another.
            observatory.coverage = {**coverage, control: frozenset(listened)}
        tuned_at = time.monotonic()

        def credit_listening():
            with self.lock:
                s.wifi_listen = credit_listen(s.wifi_listen, listened, time.monotonic() - tuned_at)

        with self.lock:
            s.wifi_channel_mhz = control
            s.wifi_tuned = (centre, width)
            s.survey_running = True
            # The stock plan's entries are tunings: one 80 MHz block covers
            # four control channels. The snapshot plan emits one entry per
            # control channel, so its count stays a channel count.
            wide = s.profile.key == "ac1200"
            s.survey_scope = "%s, %s; %d ms per %s" % (
                {0: "2.4 and 5 GHz" if s.profile.key == "mediatek" else "2.4, 5 and 6 GHz",
                 2: "2.4 GHz", 5: "5 GHz", 6: "6 GHz"}.get(s.survey_band, "2.4 and 5 GHz"),
                "holding %d MHz" % control if len(plan) == 1 else
                "hopping %d %s" % (len(plan), "tunings" if wide else "channels"),
                s.survey_dwell_ms, "tuning" if wide else "channel")
            if s.error.startswith(("no channel in this scope", "Wi-Fi channel ")):
                s.error = ""
            dwell = s.survey_dwell_ms / 1000.0
        deadline = time.monotonic() + dwell
        while not self.stop_flag:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if self._drain_cmds(min(remaining, 0.1)) or s.mode != "WIFI" or s.paused:
                self._channel_time_mark = None
                credit_listening()
                with self.lock:
                    s.survey_running = False
                return
            if self._wifi_hop_key != (s.survey_band, s.survey_channel):
                self._channel_time_mark = None
                credit_listening()
                return
        credit_listening()
        if not self.stop_flag:
            self._note_channel_time(centre, width, dwell)
        self._wifi_hop_index += 1

    def _note_channel_time(self, centre, width, dwell):
        """Credit the chip's busy counter over the dwell that just ended to its tuning.

        The counter runs across retunes, so the change since the previous
        dwell ended belongs to this tuning: all of it but the retune itself.
        An interval that is not one dwell (a command was served in between,
        the card restarted its counters) is dropped, not guessed at.
        """
        reader = getattr(self.radio, "channel_time", None)
        if reader is None:
            return
        try:
            totals = reader()
        except (HogTimeout, HogProtocolError):
            raise
        except HogError:
            totals = None
        if not (isinstance(totals, tuple) and len(totals) == 2
                and all(type(value) is int for value in totals)):
            totals = None
        mark, self._channel_time_mark = self._channel_time_mark, totals
        if totals is None or mark is None:
            return
        active, busy = totals[0] - mark[0], totals[1] - mark[1]
        if not 0 < active <= dwell * 1500.0 + 150.0 or not 0 <= busy <= active:
            return
        with self.lock:
            self.state.wifi_busy = credit_busy(self.state.wifi_busy, centre, width, active, busy, time.time())

    def _vtx_snapshot_round(self):
        """Analog video evidence from snapshots: scan the presets, or watch one.

        A scan visits five tunings that together hold every 5.8 GHz preset
        and tests each preset whose band rises above the noise. Watching
        keeps one carrier near the centre and accumulates its captures.
        """
        s, r = self.state, self.radio
        self._snapshot_ring(True)
        with self.lock:
            s.vtx_gain = None
            scanning = s.vtx_scanning
        now_wall = time.time()
        if scanning:
            groups = vtxsnap.scan_groups()
            centre, presets = groups[self._vtx_group % len(groups)]
            r.set_freq(centre)
            snapshot = r.snapshot()
            iq = vtxsnap.snapshot_iq(snapshot)
            offsets = [(mhz - centre) * 1e6 for mhz, _ in presets]
            levels, floor = vtxsnap.band_levels(iq, snapshot.sample_rate_hz, offsets)
            found = None
            hits = {hit[0]: hit for hit in s.vtx_hits if now_wall - hit[4] <= 60.0}
            candidates = []
            for (mhz, label), offset, level in zip(presets, offsets, levels):
                if level is None or floor is None or level - floor < vtxsnap.POWER_MARGIN_DB:
                    continue
                evidence = vtxsnap.analyse(iq, snapshot.sample_rate_hz, offset)
                if evidence.timed:
                    candidates.append((mhz, label, level, evidence))
            # One carrier shows sync from every preset within a few megahertz;
            # keep the preset it actually sits on.
            kept = vtxsnap.nearest_presets(candidates)
            for mhz, label, level, evidence in kept:
                hits[mhz] = (mhz, label, evidence.standard, level, now_wall)
            seek = self._vtx_seek
            if seek is not None:
                # "Next" is the first other carrier upwards from the one being
                # left, wrapping at the top: its own tuning is visited first
                # for what lies above it and once more at the end for below.
                after, visited = seek
                kept = [item for item in kept
                        if abs(item[0] + item[3].mean_hz / 1e6 - after) >= vtxsnap.CARRIER_SEPARATION_MHZ
                        and (visited != 0 or item[0] > after) and (visited != len(groups) or item[0] < after)]
                kept = [min(kept, key=lambda item: item[0])] if kept else []
                # Nothing else on air after a full round: an ordinary scan
                # goes on and finds the carrier that was left, if it is there.
                self._vtx_seek = (after, visited + 1) if not kept and visited < len(groups) else None
            for mhz, label, level, evidence in kept:
                if found is None or level > found[3]:
                    found = (mhz, label, evidence.standard, level)
            self._vtx_group += 1
            wrapped = self._vtx_group % len(groups) == 0
            if wrapped:
                self._vtx_pass += 1
            with self.lock:
                s.vtx_hits = tuple(sorted(hits.values()))
                s.vtx_lo_mhz = centre
                s.vtx_scan_position = self._vtx_group % len(groups) + 1
                s.vtx_scan_total = len(groups)
                if found is not None and s.vtx_scanning:
                    # Two adjacent presets can both show the same carrier's
                    # sync; the stronger band is the one to watch.
                    s.vtx_scanning = False
                    s.centre_mhz = float(found[0])
                    self._clear_video()
                    s.vtx_status = "%s line sync found on %s" % (found[2], found[1] or "%d MHz" % found[0])
                    s.error = ""
                elif s.vtx_scanning and self._vtx_seek is not None:
                    s.vtx_status = "looking for the next video carrier"
                elif s.vtx_scanning:
                    s.vtx_status = "scanning pass %d - no video sync yet" % (self._vtx_pass + 1)
            if found is not None:
                self.log("VTX: %s line sync at %d MHz %s" % (found[2], found[0], found[1]))
            self._bytes_rate()
            self._drain_cmds(0.0)
            return
        carrier = float(s.centre_mhz)
        centre = vtxsnap.watch_centre(carrier)
        r.set_freq(centre)
        snapshot = r.snapshot()
        now = time.monotonic()
        iq = vtxsnap.snapshot_iq(snapshot)
        offset = (carrier - centre) * 1e6
        evidence = vtxsnap.analyse(iq, snapshot.sample_rate_hz, offset)
        levels, floor = vtxsnap.band_levels(iq, snapshot.sample_rate_hz, [offset])
        watch = self._vtx_watch
        if watch is None:
            watch = self._vtx_watch = vtxsnap.Watch()
        watch.update(evidence, now)
        view = watch.snapshot(now)
        with self.lock:
            if s.mode != "VTX" or float(s.centre_mhz) != carrier:
                return
            s.vtx_snapshot = view
            s.vtx_frequency, s.vtx_lo_mhz = carrier, centre
            s.vtx_period_us = watch.period_us
            if levels[0] is not None and floor is not None:
                s.vtx_level_db, s.vtx_snr_db = levels[0], levels[0] - floor
                s.vtx_measured_at = now
            if view.locked:
                s.vtx_status = "%s line sync detected" % view.standard
                s.error = ""
                label = video.channel_label(carrier)
                hits = {hit[0]: hit for hit in s.vtx_hits if now_wall - hit[4] <= 60.0}
                hits[carrier] = (carrier, label, view.standard, s.vtx_level_db, now_wall)
                s.vtx_hits = tuple(sorted(hits.values()))
            elif watch.captures >= watch.window:
                s.vtx_status = "no video sync on this carrier"
            else:
                s.vtx_status = "waiting for video sync"
        self._bytes_rate()
        self._drain_cmds(0.03)

    def _ble_round(self):
        """One advertising channel for ~1.2 s with a fixed gain (the AGC breaks GFSK)."""
        s = self.state
        if "BLE" not in s.profile.modes:
            raise HogError("%s does not support BLE" % s.profile.key)
        now = time.time()
        with self.lock:
            dead = [k for k, d in s.ble_devices.items() if now - d.get("last", now) > 60]
            for k in dead:
                del s.ble_devices[k]
            chan = s.ble_channel
        self.radio.set_freq(BLE_ADV[chan])
        prev_gain = s.gain
        if prev_gain is None:
            # This temporary setting must also be restored after a failed
            # stream stop, once the serve loop has resynchronised the link.
            self._rx_dirty = True
            self.radio.gain_manual(ble_default_gain(s.gain_range))
        try:
            self.radio.gfsk_start(4, 2, 1000, 0, 64, chan=chan)
            self._streaming = True
            t0 = time.monotonic()

            def should_stop():
                changed = self._drain_cmds(0.0)
                return changed or self.stop_flag or s.paused or time.monotonic() - t0 >= 1.2

            for pkt in self.radio.gfsk_iter(timeout=0.1, on_idle=should_stop):
                dev = ble.parse_advertisement(pkt.data)
                with self.lock:
                    s.ble_packets += 1
                    if dev:
                        # Public and random addresses are separate identities,
                        # even when their 48 address bits happen to match.
                        key = (dev["addr"], dev["random"])
                        d = s.ble_devices.get(key)
                        if d is None:
                            d = dict(dev, count=0, rssi=pkt.rssi_dbfs, first=time.time())
                            s.ble_devices[key] = d
                        d["count"] += 1
                        d["rssi"] = 0.7 * d["rssi"] + 0.3 * pkt.rssi_dbfs
                        d["last"] = time.time()
                        d["chan"] = chan
                        d["crc_ok"] = d.get("crc_ok", 0) + (1 if pkt.crc_ok else 0)
                        # Advertising often carries a short prefix while the
                        # scan response carries the full name. Keep that full
                        # name, but allow a different prefix or complete name
                        # to identify an actual device rename.
                        if dev.get("name") and (dev["name_complete"] or not d.get("name_complete")
                                                or not d["name"].startswith(dev["name"])):
                            d["name"] = dev["name"]
                            d["name_complete"] = dev["name_complete"]
                        if dev.get("vendor"):
                            d["vendor"] = dev["vendor"]
                        d["type"] = dev["type"]
                if should_stop():
                    break
        finally:
            self._streaming = False
            self.radio.gfsk_stop()
            if prev_gain is None:
                self._rx_dirty = False
                self._restore_receiver(s.gain, s.bandwidth)
        with self.lock:
            if s.ble_hop and s.ble_channel == chan:
                s.ble_channel = {37: 38, 38: 39, 39: 37}[chan]

    def _survey(self):
        s = self.state
        if "HOG" not in self.radio.info.caps:
            self.log("firmware has no SURVEY; Wi-Fi labels unavailable")
            with self.lock:
                s.error = "firmware has no SURVEY"
            return
        t = time.monotonic()
        with self.lock:
            dwell, band, channel = s.survey_dwell_ms, s.survey_band, s.survey_channel
        restore_now = True
        try:
            # Keep the legacy call shape for older radios and test doubles.
            res = (self.radio.survey(dwell, band, channel=channel) if channel
                   else self.radio.survey(dwell, band))
        except HogCancelled:
            restore_now = False
            raise
        except (HogTimeout, HogProtocolError, OSError):
            # The scan may still be sending. Let the serve loop resync (or
            # reconnect) before writing any receiver settings into that reply.
            restore_now = False
            self._rx_dirty = True
            raise
        finally:
            if restore_now:
                self._restore_receiver(s.gain, s.bandwidth)
        best = {}
        for ap in res["aps"]:
            identity = (ap[0], ap[1]) if s.profile.key == "ac1200" else ap[0]
            prev = best.get(identity)
            if prev is None or ap[2] > prev[2]:
                best[identity] = ap
        aps = sorted(best.values(), key=lambda a: -a[2])
        with self.lock:
            s.aps = aps
            s.wifi_details = dict(res.get("details") or {})
            s.survey_time = time.time()
            s.survey_scope = res.get("scope") or "%s, %s, %d ms/channel%s" % (
                {0: "all enabled bands" if s.profile.key == "ac1200" else "both bands",
                 2: "2.4 GHz", 5: "5 GHz", 6: "6 GHz"}[band],
                "channel %d" % channel if channel else "all channels", dwell,
                " requested" if s.profile.key == "ac1200" else "")
        self.log("survey: %d access points in %.1f s" % (len(aps), time.monotonic() - t))

    def _capture(self, n: int, centre_mhz=None, rate=None, lane=0, width=80):
        s = self.state
        if not s.profile.raw_capture:
            raise HogError("raw recording is not supported by this receiver's sample format")
        with self.lock:
            centre = tuned_mhz(s.centre_mhz if centre_mhz is None else centre_mhz, s.profile)
            rate = s.rate if rate is None else rate
            resume_mode = self._prev_mode if s.mode == "WIFI" else s.mode
            resume_centre = BLE_ADV[s.ble_channel] if resume_mode == "BLE" else tuned_mhz(s.centre_mhz, s.profile)
        restore = centre != resume_centre
        failure = None
        try:
            self.radio.set_freq(centre)
            captured_at = datetime.now(timezone.utc)
            if lane != 0 or width != 80:
                if s.profile.key != "mediatek":
                    raise HogError("capture lane and width need the AC1200 snapshot driver")
                cap = self.radio.capture(n, rate, lane=lane, width=width)
            else:
                cap = self.radio.capture(n, rate)
            try:
                self._save_capture(cap, captured_at)
            except OSError as exc:
                # The serial exchange has completed. Storage failures do not
                # require resetting a healthy radio link.
                raise HogError("cannot save capture: %s" % exc) from exc
        except (HogCancelled, HogTimeout, HogProtocolError, OSError):
            # Do not send a tune into an unfinished reply or during shutdown.
            restore = False
            raise
        except HogError as exc:
            failure = exc
            raise
        finally:
            if restore and not self.stop_flag:
                try:
                    self.radio.set_freq(resume_centre)
                except (HogError, OSError) as exc:
                    if failure is None:
                        raise
                    if isinstance(exc, (HogTimeout, HogProtocolError, OSError)):
                        self._needs_sync = True
                    self.log("capture frequency restore failed: %s" % exc)

    def _save_capture(self, cap, captured_at):
        s = self.state
        datatype = getattr(cap, "datatype", "ci8")
        if datatype not in CAPTURE_FORMATS:
            raise HogError("unsupported capture datatype %s" % datatype)
        extension, sample_bytes = CAPTURE_FORMATS[datatype]
        channels = getattr(cap, "channels", 1)
        if type(channels) is not int or channels not in (1, 2):
            raise HogError("unsupported capture channel count")
        if not s.profile.raw_capture or len(cap.iq) != cap.n * channels * sample_bytes:
            raise HogError("%s recording requires exactly %d bytes per complex sample" % (
                extension[1:].upper(), sample_bytes))
        os.makedirs("captures", exist_ok=True)
        stamp = captured_at.strftime("%Y%m%d-%H%M%S")
        stem = os.path.join("captures", "hog_%sMHz_%sMSps_%s" % (format(cap.mhz, ".9g"), format(cap.rate_hz / 1_000_000, "g"), stamp))
        suffix = 0
        while True:
            base = stem + ("_%d" % suffix if suffix else "")
            suffix += 1
            if os.path.exists(base + ".sigmf-meta"):
                continue
            try:
                data_file = open(base + extension, "xb")
                break
            except FileExistsError:
                continue
        created = [base + extension]
        saved = False
        try:
            with data_file as f:
                f.write(cap.iq)
            description = s.profile.capture_description
            fix = None
            if s.profile.key == "aiov2":
                if s.freq_correction_ppm is not None:
                    description += " Frequency correction: %+d ppm (librtlsdr)." % s.freq_correction_ppm
                fix = self._receiver_fix()
                description += " " + audiorec.position_text(fix, clock="host UTC")
            if getattr(cap, "note", ""):
                description += " " + cap.note
            meta = {"global": {"core:datatype": datatype, "core:sample_rate": cap.rate_hz, "core:version": "1.0.0",
                               "core:dataset": os.path.basename(base + extension),
                               "core:description": description,
                               "core:hw": s.device},
                    "captures": [{"core:sample_start": 0, "core:frequency": cap.mhz * 1e6,
                                  "core:datetime": captured_at.strftime("%Y-%m-%dT%H:%M:%S.%fZ")}],
                    "annotations": []}
            if channels > 1:
                meta["global"]["core:num_channels"] = channels
                meta["global"]["core:version"] = "1.2.6"
            if fix is not None:
                meta["global"]["core:geolocation"] = {
                    "type": "Point",
                    "coordinates": [round(fix.lon, 6), round(fix.lat, 6)],
                }
            with open(base + ".sigmf-meta", "x") as f:
                created.append(base + ".sigmf-meta")
                json.dump(meta, f, indent=1)
            saved = True
        finally:
            if not saved:
                # A partial dataset or JSON file is not a usable capture.
                # Only remove files this attempt created; another writer may
                # have claimed the metadata name after the initial check.
                for path in reversed(created):
                    try:
                        os.unlink(path)
                    except FileNotFoundError:
                        pass
                    except OSError as exc:
                        self.log("cannot remove incomplete capture %s: %s" % (path, exc))
        with self.lock:
            s.last_capture = base + extension
        unit = "samples per lane" if channels > 1 else "samples"
        self.log("captured %d %s to %s" % (cap.n, unit, base + extension))

    def _receiver_fix(self):
        """The current gpsd fix, if the UI subscribed to one. Never starts gpsd."""
        provider = self.gps_status
        if provider is None:
            return None
        try:
            return provider()
        except Exception as exc:
            self.log("GPS fix unavailable for this capture: %s" % exc)
            return None
