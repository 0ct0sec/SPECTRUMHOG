# SPDX-License-Identifier: GPL-3.0-or-later
"""Receiver-specific tuning plans shared by the engine and terminal UI."""
from dataclasses import dataclass, replace
import math
from typing import Callable

from .proto import RATE_HZ


@dataclass(frozen=True)
class RadioProfile:
    key: str
    bands: dict
    rates: dict
    rx_windows: tuple
    bandwidths: tuple
    default_band: str
    tune_step: float
    frequency_digits: int
    modes: tuple
    continuous: bool
    capture_description: str
    # Shortest time between LIVE snapshot spectra. Zero lets the receiver's
    # round trip set the rate. A receiver on the host's own USB bus answers in
    # a few milliseconds and needs a limit, or the engine spins at hundreds of
    # spectra per second for a terminal that draws twelve frames.
    live_period_s: float = 0.0
    # Largest nfft * navg one snapshot spectrum may take; zero is unlimited.
    # The C5's three-argument SPEC captures at most 16380 samples and does
    # not advertise that in LIMITS?; it answers ERR spec_args beyond it.
    snapshot_samples: int = 0
    # Host FFTs put a bin centre at -fs/2; the display consumes bin edges.
    fft_bin_centres: bool = False
    level_reference: str = "relative dB"
    raw_capture: bool = True
    # Complex samples in one saved I/Q capture.
    capture_samples: int = 16384
    gain_control: bool = True
    tune_grid_mhz: float = 0.0
    # (low, high, offset) spans whose tuning grid is offset + n * tune_grid_mhz.
    tune_grid_offsets: tuple = ()
    # Bands the two panorama keys select, when they are not the default band
    # and "5" (the C5 layout).
    band_keys: tuple = ()
    # (low, high) MHz in which a video carrier is watched at its exact offset
    # inside a capture, so it need not sit on the tuning grid. Empty: video
    # tunes like everything else.
    video_window: tuple = ()
    # The receiver hops Wi-Fi control channels in monitor mode while a
    # frame reader fills the network/station tables (the snapshot session,
    # or the stock driver taken into monitor mode). Its WIFI view is live,
    # not a scan that is requested and then goes stale.
    monitor_hop: bool = False

    def grid_snap(self, mhz):
        """The nearest tunable grid frequency (the value itself without a grid)."""
        if not self.tune_grid_mhz:
            return mhz
        offset = next((offset for low, high, offset in self.tune_grid_offsets if low <= mhz <= high), 0.0)
        return round((mhz - offset) / self.tune_grid_mhz) * self.tune_grid_mhz + offset

    def nearest_centre(self, mhz):
        """The tunable frequency closest to one outside the tuning windows."""
        if not math.isfinite(mhz) or not self.rx_windows:
            return None
        low, high = min(self.rx_windows, key=lambda window: max(window[0] - mhz, mhz - window[1], 0.0))
        centre = self.grid_snap(min(max(mhz, low), high))
        return centre if self.supports_frequency(centre) else None

    def supports_video(self, mhz):
        """A frequency the video view can watch."""
        if self.video_window:
            return math.isfinite(mhz) and self.video_window[0] <= mhz <= self.video_window[1]
        return self.supports_frequency(mhz)

    def supports_frequency(self, mhz):
        return (math.isfinite(mhz) and any(low <= mhz <= high for low, high in self.rx_windows)
                and (not self.tune_grid_mhz or math.isclose(mhz, self.grid_snap(mhz), abs_tol=1e-9, rel_tol=0)))


C5_BANDS = {
    "2.4": {"name": "2.4 GHz", "f0": 2400, "f1": 2520, "centres": (2420, 2500, 40), "rate": 0, "nfft": 512, "navg": 4},
    "5":   {"name": "5 GHz", "f0": 5150, "f1": 5910, "centres": (5170, 5890, 40), "rate": 0, "nfft": 512, "navg": 4},
    "5lo": {"name": "5 GHz low", "f0": 5150, "f1": 5350, "centres": (5170, 5330, 40), "rate": 0, "nfft": 512, "navg": 4},
    "5hi": {"name": "5 GHz high", "f0": 5470, "f1": 5910, "centres": (5490, 5890, 40), "rate": 0, "nfft": 512, "navg": 4},
}
C5_PROFILE = RadioProfile(
    key="c5", bands=C5_BANDS, rates=RATE_HZ,
    rx_windows=((2130, 2730), (4790, 5990)), bandwidths=(0, 11, 16, 24, 32, 40),
    default_band="2.4", tune_step=1.0, frequency_digits=0,
    modes=("PANO", "LIVE", "BLE", "WIFI", "VTX"), continuous=True,
    capture_description="SPECTRUMHOG capture from XIAO ESP32-C5 (device I/Q orientation: negate Q)",
    snapshot_samples=16380,
)


def _rtl_band(name, low, high):
    return {"name": name, "f0": low, "f1": high, "centres": (low + 0.5, high - 0.5, 1),
            "rate": 0, "nfft": 512, "navg": 4}


# Nominal R820T/R860 IF widths in the rtl-sdr-blog driver. Each request is
# one distinct filter step: the driver selects the narrowest step that is
# still at least the request, and the comparison is strict. Zero asks
# librtlsdr to follow the sample rate. These are analog filter names, not
# calibrated occupied bandwidth.
AIO_IF_BANDWIDTHS = (0, 350_000, 700_000, 1_200_000, 1_700_000, 2_430_000)
# Audio parks the LO 250 kHz below the channel. Half of 1.2 MHz is 600 kHz,
# which still clears that offset plus broadcast deviation and the tuner's
# loose skirts. Narrower steps are for the live spectrum only.
AIO_AUDIO_MIN_HZ = 1_200_000
# The HF ADC replaces the tuner below this dial frequency. LIVE tunes that
# centre. USB, LSB and CW tune the dial and park the LO 250 kHz below it,
# so the switch follows the dial, not the offset centre.
HF_SWITCH_MHZ = 28.8
_DIRECT_DIAL_MODES = ("LIVE", "USB", "LSB", "CW")


def aio_direct_sampling(mode, mhz, caps) -> bool:
    """True when this tune is on the HF ADC.

    Tuner gain and the IF filter are bypassed there. The selection is kept
    and written again when the tuner path returns. A panorama cursor below
    the switch is not itself a direct-sampling tune.
    """
    if caps is None or mode not in _DIRECT_DIAL_MODES or "HF_DIRECT" not in caps:
        return False
    try:
        frequency = float(mhz)
    except (TypeError, ValueError):
        return False
    return math.isfinite(frequency) and frequency < HF_SWITCH_MHZ


def aio_programmed_bandwidth(mode, selected):
    """Hz to write to the tuner for this mode. Zero follows the sample rate.

    Panorama keeps the middle 1 MHz of each 2.4 MS/s step. Aircraft decoding
    and the airband scan need that same wide capture, including the speech
    scan's digital offset inside one window. Audio modes widen a narrower
    selection so the offset channel is not sitting on the analog skirt.
    """
    if mode in ("PANO", "ADSB", "TETRA", "DATA"):
        return 0
    if mode in ("FM", "NFM", "AM", "USB", "LSB", "CW") and selected and selected < AIO_AUDIO_MIN_HZ:
        return AIO_AUDIO_MIN_HZ
    return selected


def aio_bandwidth_choices(mode):
    """Steps the bandwidth key offers. Audio skips filters it would widen."""
    if mode in ("FM", "NFM", "AM", "USB", "LSB", "CW"):
        return tuple(hz for hz in AIO_IF_BANDWIDTHS if hz == 0 or hz >= AIO_AUDIO_MIN_HZ)
    return AIO_IF_BANDWIDTHS


def bandwidth_text(profile, bandwidth):
    """Status-bar label for the bandwidth the receiver is actually using."""
    if getattr(profile, "key", None) == "aiov2":
        if not bandwidth:
            return "auto"
        if bandwidth >= 1_000_000:
            return "%g MHz" % (bandwidth / 1_000_000)
        return "%d kHz" % (bandwidth // 1000)
    if not bandwidth:
        return "wide"
    return "%d MHz" % bandwidth


def _aio_filter_name(hz):
    return "automatic" if not hz else bandwidth_text(AIOV2_PROFILE, hz)


def aio_filter_label(mode, selected, *, bypass=False):
    """Menu name. A missing selection names the control, not a default step."""
    if bypass:
        return "IF filter: bypass"
    if selected is None:
        return "IF filter"
    return "IF filter: " + bandwidth_text(AIOV2_PROFILE, aio_programmed_bandwidth(mode, selected))


def aio_filter_diagnostics(mode, selected, *, bypass=False):
    """One diagnostics line for the filter the tuner is actually applying."""
    programmed = aio_programmed_bandwidth(mode, selected)
    if bypass:
        # The receiver line already names HF direct sampling. Keep this one
        # inside a diagnostics row so it does not leave a single word over.
        if not programmed:
            return "IF filter: bypassed until the tuner path returns"
        return "IF filter: bypassed; %s returns with the tuner" % bandwidth_text(AIOV2_PROFILE, programmed)
    if mode in ("PANO", "ADSB", "TETRA", "DATA"):
        return "IF filter: automatic; this mode uses the sample-rate width"
    if mode in ("FM", "NFM", "AM", "USB", "LSB", "CW") and selected and programmed != selected:
        return "IF filter: %s; %s stays for live spectrum" % (
            bandwidth_text(AIOV2_PROFILE, programmed), bandwidth_text(AIOV2_PROFILE, selected))
    if not programmed:
        return "IF filter: automatic, following the sample rate"
    return "IF filter: %s, a nominal tuner step" % bandwidth_text(AIOV2_PROFILE, programmed)


def aio_filter_detail(mode, selected, *, bypass=False):
    """What b will do. The reference has no selected step, so it states the rule."""
    if mode == "ADSB":
        return "Aircraft decoding and the airband scan stay on the sample-rate filter."
    programmed = aio_programmed_bandwidth(mode, selected)
    if bypass:
        if not selected:
            return "Bypassed in HF direct sampling. Automatic returns with the tuner."
        if programmed != selected:
            return "Bypassed in HF direct sampling. %s returns with the tuner; %s stays for live spectrum." % (
                bandwidth_text(AIOV2_PROFILE, programmed), bandwidth_text(AIOV2_PROFILE, selected))
        return "Bypassed in HF direct sampling. Stored %s returns with the tuner." % bandwidth_text(
            AIOV2_PROFILE, selected)
    if selected is None:
        return "Auto follows the sample rate. Audio stays at 1.2 MHz or wider."
    choices = aio_bandwidth_choices(mode)
    current = programmed if programmed in choices else choices[0]
    nxt = _aio_filter_name(choices[(choices.index(current) + 1) % len(choices)])
    if mode in ("FM", "NFM", "AM", "USB", "LSB", "CW") and selected and programmed != selected:
        kept = bandwidth_text(AIOV2_PROFILE, selected)
        return "%s in use. %s stays for live spectrum; next is %s." % (
            _aio_filter_name(programmed), kept, nxt)
    if not programmed:
        return "Following the sample rate. Next is %s." % nxt
    return "%s, a nominal tuner step. Next is %s." % (_aio_filter_name(programmed), nxt)


# Audio covers the full European broadcast band. The panorama still sweeps
# twenty whole MHz and keeps its 98 MHz starting cursor.
FM_MIN_MHZ, FM_MAX_MHZ = 87.5, 108.0


AIOV2_PROFILE = RadioProfile(
    key="aiov2",
    bands={"fm": _rtl_band("FM broadcast", 88, 108),
           "air": _rtl_band("Airband", 118, 138),
           "2m": _rtl_band("2 m", 144, 148),
           "70cm": _rtl_band("70 cm", 430, 440),
           "ism": _rtl_band("ISM 868 MHz", 863, 870)},
    rates={0: 2_400_000, 1: 2_048_000, 2: 1_024_000},
    rx_windows=((0.1, 1740),), bandwidths=AIO_IF_BANDWIDTHS, default_band="fm",
    tune_step=0.01, frequency_digits=6,
    modes=("PANO", "LIVE", "FM", "NFM", "AM", "USB", "LSB", "CW", "ADSB", "TETRA", "DATA"), continuous=False,
    capture_description="SPECTRUMHOG capture from AIO v2 RTL-SDR (signed I/Q, standard orientation)",
    live_period_s=0.04,
    fft_bin_centres=True, level_reference="uncalibrated dBFS (CS8)",
)


# Linux exposes decoded Wi-Fi observations from this adapter, not raw I/Q.
# The zero sample rate is a sentinel for shared state, never an FFT input.
AC1200_PROFILE = RadioProfile(
    key="ac1200",
    bands={"2.4": {"name": "2.4 GHz", "f0": 2400, "f1": 2500},
           "5": {"name": "5 GHz", "f0": 5150, "f1": 5895},
           "6": {"name": "6 GHz", "f0": 5925, "f1": 7125}},
    rates={0: 0}, rx_windows=(), bandwidths=(), default_band="2.4",
    tune_step=0, frequency_digits=0, modes=("WIFI", "BLE"), continuous=False,
    capture_description="",
    raw_capture=False, gain_control=False,
)

# Same card, same views, but taken into monitor mode for the session: the
# WIFI view listens and hops continuously instead of requesting scans.
# The key stays "ac1200"; only the acquisition contract changes.
AC1200_MONITOR_PROFILE = replace(AC1200_PROFILE, monitor_hop=True)


@dataclass(frozen=True)
class ReceiverRoute:
    """One independently configured receiver, admitted only after validation.

    A resource identifies shared hardware (e.g. AC1200 survey and I/Q). It
    does not broaden the profile's tuning windows or imply RF validation.
    """
    profile: RadioProfile
    factory: Callable
    validated: bool = False
    resource: str = ""


class ReceiverRegistry:
    """Session catalogue, separate from the active hardware profile."""

    def __init__(self, routes):
        self.routes = tuple(routes)
        keys = [route.profile.key for route in self.routes]
        if not keys or len(keys) != len(set(keys)):
            raise ValueError("receiver routes need distinct profile keys")
        if any(not route.validated for route in self.routes):
            raise ValueError("unvalidated receiver routes cannot be selected automatically")

    @property
    def profiles(self):
        return tuple(route.profile for route in self.routes)

    @property
    def bands(self):
        return tuple(dict.fromkeys(name for profile in self.profiles for name in profile.bands))

    def get(self, key):
        return next(route for route in self.routes if route.profile.key == key)

    def resolve(self, *, frequency=None, band=None, mode=None, current=None):
        """Resolve intent without touching hardware; prefer the current receiver."""
        candidates = []
        for route in self.routes:
            profile = route.profile
            if mode is not None and mode not in profile.modes:
                continue
            if band is not None and band not in profile.bands:
                continue
            if frequency is not None and not profile.supports_frequency(frequency):
                continue
            candidates.append(route)
        if not candidates:
            raise ValueError("no validated receiver route supports this frequency, band and mode")
        return next((route for route in candidates if route.profile.key == current), candidates[0])
