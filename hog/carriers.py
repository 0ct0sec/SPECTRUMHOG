# SPDX-License-Identifier: GPL-3.0-or-later
"""Conservative carrier hints from an already measured spectrum.

Band plans, measured widths, channel grids, peak shape and recent presence
can suggest a service or protocol family, never establish one. Nothing here
demodulates, decodes or identifies equipment. Every label ends in `?`.

A rule names where a service lives and what its carrier looks like. The
classifier reports the most specific rule whose verifiable evidence all
agrees with the peak, lists the other rules that also fit, and gives the
measured evidence so the reader can judge it. Width windows are tolerances
around nominal channel widths as the peak picker measures them, not occupied
bandwidth specifications.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import TYPE_CHECKING, Optional

import numpy as np

from . import measure
from . import video

if TYPE_CHECKING:
    from .measure import Activity, Peak, Shape


@dataclass(frozen=True)
class CarrierHint:
    label: str
    reason: str
    evidence: tuple = ()
    key: str = ""


@dataclass(frozen=True)
class Labelled:
    """One signal-list entry: the peak with the evidence behind its hint."""
    peak: Peak
    shape: Optional[Shape]
    activity: Optional[Activity]
    hint: Optional[CarrierHint]


@dataclass(frozen=True)
class Rule:
    """One candidate service. Unset bounds are not evidence either way.

    `width` bounds the peak picker's plateau width and `occupied` the raw
    extent within OCCUPIED_DB of the top bin, both in MHz. `raster` is a
    (origin, step) channel grid the centre has to sit on; `centres` lists
    exact (name, MHz) channel centres instead. `crest` bounds the power of
    the top bin against the rest of the occupied extent. `spread` bounds
    the occupied extent of the max-held recent rows, in MHz. `duty` expects
    the peak to be present in most or few of the recently retained rows;
    it only rejects a match when `duty_required` is set.
    """
    key: str
    label: str
    family: str
    bands: tuple
    caveat: str = "Other services fit; nothing is decoded."
    width: tuple = (None, None)
    occupied: tuple = (None, None)
    raster: Optional[tuple] = None
    raster_required: bool = True
    centres: tuple = ()
    centre_tol_mhz: float = 0.0
    crest: tuple = (None, None)
    spread: tuple = (None, None)
    duty: str = ""
    duty_required: bool = False
    hopping: bool = False


_EPS_MHZ = 1e-9  # Numerical comparison only, far below one FFT bin.
_CONTINUOUS = 0.8  # present in at least this fraction of retained rows
_CREST_MARGIN_DB = 10.0  # the top has to clear the threshold by this much to judge its shape
_CARRIER = (2.0, None)   # crest of a dominant carrier
_FLAT = (None, -2.0)     # crest of a flat block
_BURSTY = 0.7      # present in at most this fraction


_DAB_BLOCK_A = {5: 174.928, 6: 181.936, 7: 188.928, 8: 195.936, 9: 202.928,
                10: 209.936, 11: 216.928, 12: 223.936, 13: 230.784}


def _dab_centres() -> tuple:
    """Band III DAB blocks 5A-13F (ETSI TS 101 756), MHz."""
    out = []
    for block, base in _DAB_BLOCK_A.items():
        letters = "ABCDEF" if block == 13 else "ABCD"
        for index, letter in enumerate(letters):
            centre = base + 1.712 * index
            if block == 13 and index >= 3:
                centre = 235.776 + 1.712 * (index - 3)
            out.append(("DAB %d%s" % (block, letter), round(centre, 3)))
    return tuple(out)


def _wifi_centres(width: int) -> tuple:
    """Wi-Fi channel centres for one channel width, MHz."""
    if width == 20:
        return tuple(("Wi-Fi channel %d" % ch, float(mhz)) for ch, mhz, _ in measure.WIFI_24 + measure.WIFI_5)
    out = [("Wi-Fi 40 MHz centred on channel %d" % ch, 2407.0 + 5 * ch)
           for ch in (range(3, 12) if width == 40 else ())]
    five = {40: (38, 46, 54, 62, 102, 110, 118, 126, 134, 142, 151, 159, 167, 175),
            80: (42, 58, 106, 122, 138, 155, 171), 160: (50, 114, 163)}[width]
    out += [("Wi-Fi %d MHz channel %d" % (width, ch), 5000.0 + 5 * ch) for ch in five]
    return tuple(out)


_VTX_CENTRES = tuple(("VTX %s" % label, float(mhz)) for mhz, label in video.CHANNELS)

# Selected ELRS channel-centre ranges, including AU/IN subsets. This is not
# a complete catalogue of ELRS domains or modulation modes.
# https://github.com/ExpressLRS/ExpressLRS/blob/master/src/lib/FHSS/FHSS.cpp
# LoRa settings are 500 kHz below 1 GHz and 800 kHz at 2.4 GHz:
# https://github.com/ExpressLRS/ExpressLRS/blob/master/src/src/common.cpp
_ELRS_SUB_GHZ = ((433.1, 434.45), (863.275, 869.575), (903.5, 926.9))
_ELRS_24 = ((2400.4, 2479.4),)
_ELRS_CAVEAT = "Other links fit; no protocol, hopping or drone identified."

RULES = (
    # A 1.7 ms capture of a modulated station is a ragged hump whose -6 dB
    # plateau can be 10 kHz wide and whose 20 dB extent shrinks to the
    # carrier in a quiet passage; the max-hold of recent rows shows the
    # whole deviation.
    Rule("fm_broadcast", "FM bcast?",
         "Wide FM broadcast band: a carrier spread over 50-250 kHz that stays on the air.",
         ((87.5, 108.0),), caveat="Station and programme are not identified.",
         width=(None, 0.30), occupied=(None, 0.45), spread=(0.04, None), raster=(87.5, 0.1),
         raster_required=False, duty="continuous", duty_required=True),
    Rule("vor_ils", "VOR/ILS?",
         "Aeronautical navigation band (VOR, ILS localizer): a steady dominant carrier on 50 kHz channels.",
         ((108.0, 117.975),), width=(None, 0.03), occupied=(None, 0.035), raster=(108.0, 0.05),
         crest=_CARRIER, duty="continuous", duty_required=True),
    Rule("acars", "ACARS?",
         "ACARS data link frequency: short AM/MSK bursts on an airband channel.",
         ((118.0, 137.0),), caveat="Voice on the same channel and other data fit; nothing is decoded.",
         width=(None, 0.016), occupied=(None, 0.022), crest=_CARRIER,
         centres=(("ACARS", 131.525), ("ACARS", 131.725), ("ACARS", 131.825),
                  ("ACARS", 131.550), ("ACARS", 130.025), ("ACARS", 129.125)),
         centre_tol_mhz=0.004),
    Rule("airband", "Airband?",
         "Airband AM voice: a carrier with narrow sidebands on 25 or 8.33 kHz channels.",
         ((118.0, 137.0),), caveat="AM is not demodulated here; a silent carrier, a receiver spur or a data burst also fits.",
         width=(None, 0.016), occupied=(None, 0.022), crest=_CARRIER,
         raster=(118.0, 0.025 / 3.0), raster_required=False),
    Rule("wx_sat", "Wx sat?",
         "Weather satellite downlink (NOAA APT 34 kHz, Meteor LRPT 120 kHz) during a pass.",
         ((137.0, 138.0),), caveat="Pass timing is not checked; terrestrial users of 137 MHz fit.",
         width=(0.015, 0.2),
         centres=(("NOAA/Meteor", 137.1), ("NOAA", 137.5), ("NOAA", 137.62),
                  ("Meteor", 137.9), ("NOAA", 137.9125)),
         centre_tol_mhz=0.03),
    Rule("aprs", "APRS?",
         "APRS packet frequency: 1200 baud AFSK bursts on the regional calling channel.",
         ((144.0, 146.0),), caveat="Any NFM traffic on the channel fits. Try I in the signal list for AX.25.",
         width=(None, 0.016), occupied=(None, 0.03),
         centres=(("APRS Region 1", 144.800), ("APRS North America", 144.390),
                  ("APRS Japan", 144.640), ("APRS Australia", 145.175)),
         centre_tol_mhz=0.004),
    Rule("two_metre", "2m NFM?",
         "2 m amateur band on the 12.5 kHz channel grid: NFM voice, repeaters or digital voice.",
         ((144.0, 148.0),), width=(None, 0.016), occupied=(None, 0.03), raster=(144.0, 0.0125)),
    Rule("ais", "AIS?",
         "AIS ship reports: GMSK bursts on one of the two AIS channels.",
         ((161.95, 162.05),), caveat="Marine voice also fits. Try I in the signal list for both AIS channels.",
         width=(None, 0.02), occupied=(None, 0.03),
         centres=(("AIS 1", 161.975), ("AIS 2", 162.025)), centre_tol_mhz=0.005),
    Rule("marine", "Marine?",
         "Marine VHF NFM channels on the 25 kHz grid.",
         ((156.0, 162.025),), width=(None, 0.016), occupied=(None, 0.03), raster=(156.0, 0.025)),
    # Indoors a block fades selectively, so its plateau can shrink to under
    # 1 MHz and sit off the block centre; the occupied extent is then
    # limited by the threshold rather than the block.
    Rule("dab", "DAB?",
         "DAB/DAB+ ensemble: a flat 1.536 MHz OFDM block on a Band III channel centre.",
         ((174.0, 240.0),), caveat="Ensemble and services are not decoded.",
         width=(0.9, 1.8), occupied=(None, 2.0), centres=_dab_centres(), centre_tol_mhz=0.35,
         crest=_FLAT, duty="continuous", duty_required=True),
    Rule("tetra", "TETRA?",
         "TETRA 25 kHz carrier (pi/4-DQPSK) in a common TETRA band; downlinks transmit continuously.",
         ((380.0, 400.0), (410.0, 430.0), (450.0, 470.0)),
         caveat="Other 25 kHz digital and analog channels fit; no synchronisation or decoding.",
         width=(0.012, 0.035), occupied=(0.018, 0.05), raster=(380.0125, 0.025),
         crest=_FLAT, duty="continuous"),
    Rule("lora_elrs_sub_ghz", "LoRa/ELRS?",
         "Band + roughly 500 kHz width fit LoRa modes used by ELRS.",
         _ELRS_SUB_GHZ, caveat=_ELRS_CAVEAT, width=(0.35, 0.65)),
    Rule("lora", "LoRa?",
         "LoRa 125/250 kHz chirp bandwidth in a sub-GHz ISM band (LoRaWAN, Meshtastic).",
         ((433.05, 434.79), (863.0, 870.0), (902.0, 925.0)),
         caveat="A chirp slower than the capture looks narrower; FSK and other links fit; nothing is decoded.",
         width=(0.1, 0.3), crest=_FLAT),
    Rule("lpd433", "LPD433?",
         "LPD433 licence-free voice: 69 NFM channels on the 25 kHz grid.",
         ((433.072, 434.778),), width=(None, 0.016), occupied=(None, 0.03), raster=(433.075, 0.025)),
    Rule("ism433", "ISM 433?",
         "433 MHz ISM telemetry: OOK/FSK sensors, remotes and key fobs in short bursts.",
         ((433.05, 434.79),), width=(0.016, 0.4)),
    Rule("pmr446", "PMR446?",
         "PMR446 licence-free NFM/dPMR channels on the 12.5 kHz grid.",
         ((446.003, 446.197),), width=(None, 0.016), occupied=(None, 0.03), raster=(446.00625, 0.0125)),
    Rule("frs_gmrs", "FRS/GMRS?",
         "FRS/GMRS licence-free channels (Americas) on the 12.5 kHz grid.",
         ((462.547, 462.728), (467.547, 467.728)),
         width=(None, 0.016), occupied=(None, 0.03), raster=(462.55, 0.0125)),
    Rule("ism868", "ISM 868?",
         "863-870 MHz SRD band: FSK/OOK telemetry, wireless M-Bus, LoRaWAN and Meshtastic.",
         ((863.0, 870.0),), width=(0.01, 0.35)),
    # Adjacent carriers share one occupied extent, so its upper bound only
    # rejects the megahertz-wide LTE fragments that also sit on this grid;
    # a faded carrier's plateau can shrink to about 100 kHz.
    Rule("gsm", "GSM?",
         "GSM 900 downlink: a 200 kHz GMSK carrier on the ARFCN grid; a BCCH carrier never stops.",
         ((921.0, 960.0),), caveat="Operator and cell are not decoded; LTE/NR resource blocks do not fit this width.",
         width=(0.08, 0.26), occupied=(0.15, 0.8), raster=(925.0, 0.2), crest=_FLAT,
         duty="continuous"),
    Rule("mode_s", "Mode S?",
         "Secondary surveillance radar pulses: 1090 MHz Mode S/ADS-B replies or 1030 MHz interrogations.",
         ((1029.0, 1031.0), (1089.0, 1091.0)), caveat="Use ADSB mode to decode replies.",
         width=(0.4, 2.5), centres=(("Mode S interrogation", 1030.0), ("Mode S/ADS-B reply", 1090.0)),
         centre_tol_mhz=0.5),
    Rule("lora_elrs_24", "LoRa/ELRS?",
         "Band + roughly 800 kHz width fit LoRa modes used by ELRS.",
         _ELRS_24, caveat=_ELRS_CAVEAT, width=(0.55, 1.0), hopping=True),
    Rule("bt_ble", "BT/BLE?",
         "Bluetooth or BLE: a 1 MHz GFSK channel on the integer-MHz grid, hopping between channels.",
         ((2401.5, 2480.5),), caveat="ELRS 2.4 and other 1 MHz links fit; packets are not decoded here.",
         width=(0.6, 1.5), raster=(2402.0, 1.0), hopping=True),
    Rule("zigbee", "Zigbee?",
         "IEEE 802.15.4 channel (Zigbee, Thread): a 2 MHz O-QPSK block on a 5 MHz grid.",
         ((2404.0, 2481.0),), width=(1.2, 3.2), crest=_FLAT,
         centres=tuple(("802.15.4 channel %d" % ch, 2405.0 + 5 * (ch - 11)) for ch in range(11, 27)),
         centre_tol_mhz=0.5),
    Rule("wifi_20", "Wi-Fi?",
         "Wi-Fi 20 MHz OFDM channel.", ((2400.0, 2495.0), (5150.0, 5910.0)),
         caveat="Networks are named by the survey, not by this shape.",
         width=(14.0, 23.0), crest=_FLAT, centres=_wifi_centres(20), centre_tol_mhz=1.0),
    Rule("wifi_40", "Wi-Fi 40?",
         "Wi-Fi 40 MHz channel.", ((2400.0, 2495.0), (5150.0, 5910.0)),
         caveat="Networks are named by the survey, not by this shape.",
         width=(30.0, 44.0), crest=_FLAT, centres=_wifi_centres(40), centre_tol_mhz=1.5),
    Rule("wifi_80", "Wi-Fi 80?",
         "Wi-Fi 80 MHz channel.", ((5150.0, 5910.0),),
         caveat="Networks are named by the survey, not by this shape.",
         width=(60.0, 88.0), crest=_FLAT, centres=_wifi_centres(80), centre_tol_mhz=2.0),
    Rule("wifi_160", "Wi-Fi 160?",
         "Wi-Fi 160 MHz channel.", ((5150.0, 5910.0),),
         caveat="Networks are named by the survey, not by this shape.",
         width=(120.0, 170.0), crest=_FLAT, centres=_wifi_centres(160), centre_tol_mhz=2.0),
    Rule("vtx", "VTX?",
         "Analog or digital 5.8 GHz FPV video on a preset channel: a link that stays on.",
         ((5600.0, 5960.0),), caveat="Open the VTX overlay to look for sync; digital links on the same channel fit.",
         width=(0.3, 12.0), centres=_VTX_CENTRES, centre_tol_mhz=1.0,
         duty="continuous", duty_required=True),
)


def _band_of(mhz: float, bands: tuple, tolerance: float) -> Optional[tuple]:
    return next((band for band in bands if band[0] - tolerance <= mhz <= band[1] + tolerance), None)


def fmt_width(mhz: float) -> str:
    if mhz >= 1.0:
        return "%.3g MHz" % mhz if mhz < 100 else "%.0f MHz" % mhz
    return "%.3g kHz" % (mhz * 1000.0)


def _bounded(value: float, bounds: tuple, bin_mhz: float, min_bins: float, max_bins: float) -> Optional[bool]:
    """True: inside the bounds and resolved; False: outside; None: unverifiable.

    A lower bound needs `min_bins` bins of width to count as measured. An
    upper bound needs `max_bins` bins to fit under it, or a wider signal
    could not have been told apart from this one. Measured widths of
    narrow signals only ever grow with smoothing, so a measurement below a
    well-resolved lower bound is a genuine mismatch.
    """
    lo, hi = bounds
    if lo is None and hi is None:
        return None
    if lo is not None:
        if value + _EPS_MHZ < lo:
            if lo < min_bins * bin_mhz - _EPS_MHZ:
                return None
            return False
        if value + _EPS_MHZ < min_bins * bin_mhz:
            return None
    if hi is not None:
        if max_bins * bin_mhz > hi + _EPS_MHZ:
            return None
        if value > hi + _EPS_MHZ:
            return False
    return True


def _raster_offset(mhz: float, raster: tuple, bin_mhz: float) -> Optional[tuple]:
    """(offset, tolerance) from the nearest grid channel, or None when bins are too coarse.

    The plateau centre is good to about one bin; a grid whose tolerance
    would cover half its step cannot reject anything and is not evidence.
    """
    origin, step = raster
    tolerance = max(bin_mhz, step / 8.0)
    if tolerance >= step / 2.0 - _EPS_MHZ:
        return None
    offset = ((mhz - origin + step / 2.0) % step) - step / 2.0
    return offset, tolerance


def _nearest_centre(mhz: float, centres: tuple, tolerance: float) -> Optional[tuple]:
    name, centre = min(centres, key=lambda item: abs(item[1] - mhz))
    offset = mhz - centre
    if abs(offset) > tolerance + _EPS_MHZ:
        return None
    return name, centre, offset


def packet_frequency(mhz: float) -> float:
    """Use the nominal packet channel when the measured peak is within its tolerance."""
    for rule in RULES:
        if rule.key in ("aprs", "ais"):
            match = _nearest_centre(mhz, rule.centres, rule.centre_tol_mhz)
            if match:
                return match[1]
    return round(mhz, 6)


def _usable(peak: Peak, bin_mhz: float, f0: float, f1: float) -> bool:
    values = (peak.mhz, peak.width_mhz, peak.level_db, peak.snr_db, peak.floor_db, bin_mhz, f0, f1)
    if not all(math.isfinite(value) for value in values):
        return False
    if peak.edge_clipped or f1 <= f0 or bin_mhz <= 0 or peak.width_mhz <= 0 or peak.snr_db < 10.0:
        return False
    # A clipped carrier can look like a narrower protocol. Require one bin's
    # worth of room beyond both estimated edges, not just its centre.
    # The exact support flag above also catches asymmetric tops and data gaps.
    margin = peak.width_mhz / 2 + bin_mhz
    return not (peak.mhz - margin < f0 - _EPS_MHZ or peak.mhz + margin > f1 + _EPS_MHZ)


def _evaluate(rule: Rule, peak: Peak, bin_mhz: float, shape: Optional[Shape],
              activity: Optional[Activity]) -> Optional[tuple]:
    """(score, evidence lines) when every verifiable constraint agrees, else None."""
    # Half a bin accounts for the peak centre quantization at band endpoints;
    # it is not permission to extend the candidate bands by a signal's width.
    band = _band_of(peak.mhz, rule.bands, bin_mhz / 2 + _EPS_MHZ)
    if band is None:
        return None
    score = 0
    evidence = ["In %g-%g MHz." % band]
    width_line = "Width %s at -6 dB" % fmt_width(peak.width_mhz)
    verdict = _bounded(peak.width_mhz, rule.width, bin_mhz, 4.0, 3.0)
    if verdict is False or (verdict is None and rule.width != (None, None)):
        return None
    if verdict:
        score += sum(1 for bound in rule.width if bound is not None)
    if rule.occupied != (None, None):
        if shape is None or shape.clipped:
            return None
        verdict = _bounded(shape.occupied_mhz, rule.occupied, bin_mhz, 2.0, 2.0)
        if not verdict:
            return None
        score += sum(1 for bound in rule.occupied if bound is not None)
    if shape is not None and not shape.clipped:
        width_line += ", %s within %g dB of the top" % (fmt_width(shape.occupied_mhz), measure.OCCUPIED_DB)
    evidence.append(width_line + ".")
    if rule.raster is not None:
        fit = _raster_offset(peak.mhz, rule.raster, bin_mhz)
        if fit is None:
            if rule.raster_required:
                return None
        else:
            offset, tolerance = fit
            if abs(offset) <= tolerance + _EPS_MHZ:
                score += 2
                evidence.append("On the %s channel grid, %+.1f kHz off." % (
                    fmt_width(rule.raster[1]), offset * 1000.0))
            elif rule.raster_required:
                return None
    if rule.centres:
        fit = _nearest_centre(peak.mhz, rule.centres, max(rule.centre_tol_mhz, 2.0 * bin_mhz))
        if fit is None:
            return None
        name, centre, offset = fit
        score += 3
        evidence.append("%s centre %g MHz, %+.0f kHz off." % (name, centre, offset * 1000.0))
    lo, hi = rule.crest
    if lo is not None or hi is not None:
        if shape is None or shape.clipped:
            return None
        # The extent has to reach well below the top before its shape says
        # anything: near the threshold every peak is a few bins wide, and
        # three to five bins cannot resolve a shape at all.
        if shape.level_db - (peak.floor_db + measure.SNR_DB) < _CREST_MARGIN_DB:
            evidence.append("Too weak to judge the shape of the top.")
        elif math.isnan(shape.crest_db):
            evidence.append("Shape of the top not resolved at this bin width.")
        else:
            if lo is not None:
                if shape.crest_db + 1e-9 < lo:
                    return None
                score += 1
                evidence.append("Crest %+.0f dB: a dominant carrier." % shape.crest_db)
            if hi is not None:
                if shape.crest_db > hi + 1e-9:
                    return None
                score += 1
                evidence.append("Crest %+.0f dB: a flat top." % shape.crest_db)
    if rule.spread != (None, None):
        if activity is None or activity.spread_mhz <= 0.0:
            return None
        verdict = _bounded(activity.spread_mhz, rule.spread, bin_mhz, 2.0, 2.0)
        if not verdict:
            return None
        score += sum(1 for bound in rule.spread if bound is not None)
        evidence.append("Spread over %s in the last %.1f s." % (fmt_width(activity.spread_mhz), activity.seconds))
    if rule.duty:
        if activity is not None and activity.known:
            steady = activity.presence >= _CONTINUOUS
            intermittent = activity.presence <= _BURSTY
            agrees = steady if rule.duty == "continuous" else intermittent
            line = "Present in %.0f%% of %d rows over %.1f s" % (
                100.0 * activity.presence, activity.rows, activity.seconds)
            if agrees:
                score += 1
                evidence.append(line + (": steady." if steady else ": intermittent."))
            elif rule.duty_required:
                return None
            else:
                evidence.append(line + ": the rule expects a %s signal." % rule.duty)
        else:
            evidence.append("History too short to judge whether it stays on.")
    if rule.hopping and activity is not None and activity.hops >= 2:
        score += 1
        evidence.append("Similar bursts at %d other positions in the span while this one was quiet."
                        % activity.hops)
    return score, evidence


def classify_peak(peak: Peak, *, bin_mhz: float, f0: float, f1: float,
                  shape: Optional[Shape] = None, activity: Optional[Activity] = None) -> CarrierHint | None:
    """Return an explicitly uncertain type hint, or no supported candidate.

    Use the native spectrum bin width, before display resampling. A width
    lower bound needs at least four bins across the peak; an upper bound
    needs three bins to fit under it. The whole peak plus one bin has to
    sit inside the sampled span. `shape` and `activity` come from
    measure.peak_shape and measure.peak_activity; without them the rules
    that need them do not match. No result means insufficient evidence or
    no implemented match, not no signal.
    """
    if not _usable(peak, bin_mhz, f0, f1):
        return None
    matches = []
    for index, rule in enumerate(RULES):
        result = _evaluate(rule, peak, bin_mhz, shape, activity)
        if result is not None:
            matches.append((-result[0], index, rule, result[1]))
    if not matches:
        return None
    matches.sort(key=lambda item: item[:2])
    _, _, rule, evidence = matches[0]
    others = []
    for _, _, other, _ in matches[1:]:
        if other.label != rule.label and other.label not in others:
            others.append(other.label)
    if others:
        evidence.append("Also fits: %s." % ", ".join(others))
    return CarrierHint(rule.label, "%s %s" % (rule.family, rule.caveat), tuple(evidence), rule.key)


def label_peaks(db, f0: float, f1: float, floor_db: float, *, rtl: bool,
                history: Optional[measure.RowHistory] = None, now: float = 0.0) -> list:
    """The signal list's whole chain: pick the peaks, measure each, classify.

    RTL views contain narrow voice and data channels, which a Wi-Fi-sized
    median would erase, while a three-bin one lets noise dips split a flat
    DAB or GSM block; so on the RTL-SDR a coarse pass supplies the wide
    blocks and the fine pass the rest. `history` is the RowHistory of the
    same acquisition, or None before any row is retained.
    """
    work = np.asarray(db, dtype=float)
    n = len(work)
    if n < 5 or not (f1 > f0):
        return []
    bin_w = (f1 - f0) / n
    if rtl:
        peaks = measure.merge_wide_peaks(
            measure.find_peaks(work, f0, f1, floor_db=floor_db, smooth_mhz=3 * bin_w),
            measure.find_peaks(work, f0, f1, floor_db=floor_db, smooth_mhz=measure.WIDE_SMOOTH_MHZ),
            f0, f1, db=work, threshold_db=floor_db + measure.SNR_DB)
    else:
        peaks = measure.find_peaks(work, f0, f1, floor_db=floor_db, smooth_mhz=measure.SMOOTH_MHZ)
    out = []
    for peak in peaks:
        shape = measure.peak_shape(work, f0, f1, peak, floor_db)
        activity = (measure.peak_activity(history, None, f0, f1, peak, floor_db, now)
                    if history is not None else None)
        hint = classify_peak(peak, bin_mhz=bin_w, f0=f0, f1=f1, shape=shape, activity=activity)
        out.append(Labelled(peak, shape, activity, hint))
    return out
