# SPDX-License-Identifier: GPL-3.0-or-later
"""Conservative carrier hints from an already measured spectrum.

Band and measured width can suggest a protocol family, never establish one.
These hints do not demodulate packets, observe hopping, or identify equipment.
The width windows below are heuristics, not occupied-bandwidth specifications.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .measure import Peak


@dataclass(frozen=True)
class CarrierHint:
    label: str
    reason: str


# Common TETRA bands: ETSI TS 100 392-15, section 5, table 1.
# https://www.etsi.org/deliver/etsi_ts/100300_100399/10039215/01.04.01_60/ts_10039215v010401p.pdf
# The 18-30 kHz window allows for the peak picker's plateau measurement and
# FFT bins around a 25 kHz channel; analog and other digital signals also fit.
_TETRA_BANDS = ((380.0, 400.0), (410.0, 430.0), (450.0, 470.0))

# Selected ELRS channel-centre ranges, including AU/IN subsets. This is not
# a complete catalogue of ELRS domains or modulation modes.
# https://github.com/ExpressLRS/ExpressLRS/blob/master/src/lib/FHSS/FHSS.cpp
# LoRa settings are 500 kHz below 1 GHz and 800 kHz at 2.4 GHz:
# https://github.com/ExpressLRS/ExpressLRS/blob/master/src/src/common.cpp
_ELRS_SUB_GHZ = ((433.1, 434.45), (863.275, 869.575), (903.5, 926.9))
_ELRS_24 = ((2400.4, 2479.4),)
_EPS_MHZ = 1e-9  # Numerical comparison only, far below one FFT bin.


def _in_bands(mhz: float, bands: tuple, tolerance: float = 0.0) -> bool:
    return any(lo - tolerance <= mhz <= hi + tolerance for lo, hi in bands)


def classify_peak(peak: Peak, *, bin_mhz: float, f0: float, f1: float) -> CarrierHint | None:
    """Return an explicitly uncertain type hint, or no supported candidate.

    Use the native spectrum bin width, before display resampling. At least four
    bins and a complete peak inside the sampled span are needed to use its width.
    No result means insufficient evidence or no implemented match, not no signal.
    """
    values = (peak.mhz, peak.width_mhz, peak.level_db, peak.snr_db,
              peak.floor_db, bin_mhz, f0, f1)
    if not all(math.isfinite(value) for value in values):
        return None
    width = peak.width_mhz
    if (peak.edge_clipped or f1 <= f0 or bin_mhz <= 0 or width <= 0 or peak.snr_db < 10.0
            or width + _EPS_MHZ < 4 * bin_mhz):
        return None
    # A clipped carrier can look like a narrower protocol. Require one bin's
    # worth of room beyond both estimated edges, not just its centre.
    # The exact support flag above also catches asymmetric tops and data gaps.
    margin = width / 2 + bin_mhz
    if peak.mhz - margin < f0 - _EPS_MHZ or peak.mhz + margin > f1 + _EPS_MHZ:
        return None
    if (0.018 - _EPS_MHZ <= width <= 0.030 + _EPS_MHZ
            and _in_bands(peak.mhz, _TETRA_BANDS)):
        return CarrierHint(
            "TETRA?",
            "Common TETRA band + roughly 25 kHz width. Other narrowband signals fit; "
            "protocol and voice are unconfirmed.",
        )
    # Half a bin accounts for the peak centre quantization at band endpoints;
    # it is not permission to extend the candidate bands by a signal's width.
    tolerance = bin_mhz / 2 + _EPS_MHZ
    sub_ghz = (0.35 - _EPS_MHZ <= width <= 0.65 + _EPS_MHZ
               and _in_bands(peak.mhz, _ELRS_SUB_GHZ, tolerance))
    band_24 = (0.55 - _EPS_MHZ <= width <= 1.0 + _EPS_MHZ
               and _in_bands(peak.mhz, _ELRS_24, tolerance))
    if sub_ghz or band_24:
        return CarrierHint(
            "LoRa/ELRS?",
            "Band + roughly %d kHz width fit LoRa modes used by ELRS. Other links fit; "
            "no protocol, hopping or drone identified." % (500 if sub_ghz else 800),
        )
    return None
