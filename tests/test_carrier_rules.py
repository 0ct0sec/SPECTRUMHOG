# SPDX-License-Identifier: GPL-3.0-or-later
"""Carrier rules label synthetic carriers by band, width, grid, shape and presence."""
from pathlib import Path
import unittest

import numpy as np

from hog import carriers, measure
from hog.carriers import RULES, classify_peak
from hog.measure import Activity, Peak, Shape, bin_mhz, find_peaks, merge_wide_peaks


def synth(centre, span, n, signals, floor=-60.0, seed=0):
    """Spectrum with carriers of a few shapes: (MHz, kind, width MHz, level dB).

    `am` is a carrier with sidebands 12 dB down, `nfm` a rounded hump,
    `wfm` a wider rounded hump, `flat` a rippled block with steep skirts and
    `video` a block dominated by its carrier.
    """
    rng = np.random.default_rng(seed)
    f0 = centre - span / 2.0
    f1 = f0 + span
    f = bin_mhz(n, f0, f1)
    bin_w = span / n
    db = np.full(n, floor) + rng.normal(0, 0.8, n)
    for mhz, kind, width, level in signals:
        d = f - mhz
        inside = np.abs(d) <= width / 2.0
        if kind == "am":
            # Sidebands 14 dB down (about 40 % modulation); the carrier fills
            # one bin and, as a Hann-windowed tone does, leaves its
            # neighbours 6 dB down.
            db[inside] = np.maximum(db[inside], level - 14)
            near = np.abs(d) <= 1.6 * bin_w
            db[near] = np.maximum(db[near], level - 6)
            db[np.abs(d) <= 0.6 * bin_w] = level
        elif kind == "nfm":
            db[inside] = np.maximum(db[inside], level - 6 * (d[inside] / (width / 2.0)) ** 2)
        elif kind == "wfm":
            wide = np.abs(d) <= width
            db[wide] = np.maximum(db[wide], level - 20 * (d[wide] / width) ** 2)
        elif kind == "flat":
            db[inside] = np.maximum(db[inside], level + rng.normal(0, 1.5, inside.sum()))
            skirt = ~inside & (np.abs(d) <= width * 0.55)
            db[skirt] = np.maximum(db[skirt], level - 10 - 30 * (np.abs(d[skirt]) - width / 2) / (width * 0.05))
        elif kind == "video":
            db[inside] = np.maximum(db[inside], level - 14 + 6 * rng.random(inside.sum()))
            db[np.abs(d) <= bin_w] = level
    return f0, f1, db


def steady_rows(db, count=10):
    return np.stack([db] * count), 100.0 - 0.2 * np.arange(count)


def bursty_rows(db, count=12, every=4):
    rows = np.stack([db if i % every == 0 else np.full_like(db, -60.0) for i in range(count)])
    return rows, 100.0 - 0.2 * np.arange(count)


def hints(centre, span, n, signals, *, profile="aiov2", history=None, now=100.0, floor=None):
    """Run the app's measurement chain on a synthetic spectrum."""
    f0, f1, db = synth(centre, span, n, signals)
    floor_db = measure.noise_floor_db(db) if floor is None else floor
    if profile == "aiov2":
        peaks = merge_wide_peaks(
            find_peaks(db, f0, f1, floor_db=floor_db, smooth_mhz=3 * (f1 - f0) / n),
            find_peaks(db, f0, f1, floor_db=floor_db, smooth_mhz=measure.WIDE_SMOOTH_MHZ),
            f0, f1, db=db, threshold_db=floor_db + measure.SNR_DB)
    else:
        peaks = find_peaks(db, f0, f1, floor_db=floor_db, smooth_mhz=measure.SMOOTH_MHZ)
    out = []
    for peak in peaks:
        shape = measure.peak_shape(db, f0, f1, peak, floor_db)
        activity = None
        if history is not None:
            rows, times = history(db)
            activity = measure.peak_activity(rows, times, f0, f1, peak, floor_db, now)
        out.append((peak, classify_peak(peak, bin_mhz=(f1 - f0) / n, f0=f0, f1=f1,
                                        shape=shape, activity=activity)))
    return out


AIO = dict(span=2.4, n=1024)
C5 = dict(span=80.0, n=1024, profile="c5")


class RuleTableTests(unittest.TestCase):
    def test_labels_fit_the_signal_list_column_and_end_in_a_question_mark(self):
        for rule in RULES:
            with self.subTest(rule=rule.key):
                self.assertLessEqual(len(rule.label), 10)
                self.assertTrue(rule.label.endswith("?"))
                self.assertTrue(rule.family.endswith("."))
                self.assertTrue(rule.caveat.endswith("."))

    def test_every_rule_is_documented(self):
        text = Path(__file__).resolve().parents[1].joinpath("README.md").read_text()
        for rule in RULES:
            with self.subTest(rule=rule.key):
                self.assertIn("`%s`" % rule.label, text)

    def test_channel_tables_match_published_centres(self):
        dab = dict(carriers._dab_centres())
        self.assertEqual(len(dab), 38)
        for name, mhz in (("DAB 5A", 174.928), ("DAB 6A", 181.936), ("DAB 8A", 196.736),
                          ("DAB 10B", 211.648), ("DAB 12C", 227.36), ("DAB 13D", 235.776),
                          ("DAB 13F", 239.2)):
            self.assertAlmostEqual(dab[name], mhz, places=3)
        self.assertEqual([mhz for _, mhz in carriers._wifi_centres(40)][:9],
                         [2422.0 + 5 * k for k in range(9)])
        self.assertIn(("Wi-Fi 80 MHz channel 42", 5210.0), carriers._wifi_centres(80))
        self.assertIn(("Wi-Fi channel 14", 2484.0), carriers._wifi_centres(20))
        self.assertIn(("VTX F8/R7", 5880.0), carriers._VTX_CENTRES)


class SubGhzRuleTests(unittest.TestCase):
    def labelled(self, result, label):
        found = [hint for _, hint in result if hint is not None and hint.label == label]
        self.assertTrue(found, [hint.label if hint else None for _, hint in result])
        return found[0]

    def test_fm_broadcast_needs_a_steady_wide_hump(self):
        hint = self.labelled(hints(98.0, signals=[(98.3, "wfm", 0.12, -20)], history=steady_rows, **AIO), "FM bcast?")
        self.assertEqual(hint.key, "fm_broadcast")
        self.assertTrue(any("steady" in line for line in hint.evidence), hint.evidence)
        self.assertTrue(any("100 kHz channel grid" in line for line in hint.evidence), hint.evidence)
        self.assertTrue(any(line.startswith("Spread over 2") for line in hint.evidence), hint.evidence)
        # Two rows cannot judge duty yet; the label stays, saying so.
        hint = self.labelled(hints(98.0, signals=[(98.3, "wfm", 0.12, -20)],
                                   history=lambda db: steady_rows(db, 2), **AIO), "FM bcast?")
        self.assertTrue(any("History too short" in line for line in hint.evidence), hint.evidence)
        # Without any history the spread is unknown and so is the station.
        result = hints(98.0, signals=[(98.3, "wfm", 0.12, -20)], **AIO)
        self.assertTrue(all(hint is None for _, hint in result))
        # Off the 100 kHz grid is still broadcast-shaped; the grid is only a bonus.
        self.labelled(hints(98.0, signals=[(98.34, "wfm", 0.12, -20)], history=steady_rows, **AIO), "FM bcast?")
        # A live station's plateau can be a 10 kHz sliver of its 50-250 kHz spread.
        self.labelled(hints(98.0, signals=[(98.3, "am", 0.08, -20)], history=steady_rows, **AIO), "FM bcast?")
        # A narrow steady carrier (a receiver spur) in the band is not a station.
        result = hints(98.0, signals=[(98.0, "am", 0.004, -30)], history=steady_rows, **AIO)
        self.assertTrue(all(hint is None for _, hint in result), [h.label for _, h in result if h])
        # A hump that keeps vanishing is not a broadcast station.
        result = hints(98.0, signals=[(98.3, "wfm", 0.12, -20)], history=bursty_rows, **AIO)
        self.assertTrue(all(hint is None for _, hint in result))

    def test_fm_station_in_a_quiet_passage_is_known_by_its_recent_excursion(self):
        def wandering(db):
            f0, f1, n = 96.8, 99.2, 1024
            freqs = bin_mhz(n, f0, f1)
            rows = []
            for index in range(8):
                row = np.full(n, -60.0)
                row[np.abs(freqs - 98.3) <= 0.006] = -20
                row[np.abs(freqs - (98.3 - 0.07 + 0.02 * index)) <= 0.013] = -20
                rows.append(row)
            return np.stack(rows), 100.0 - 0.2 * np.arange(8)
        hint = self.labelled(hints(98.0, signals=[(98.3, "nfm", 0.012, -20)], history=wandering, **AIO), "FM bcast?")
        self.assertTrue(any(line.startswith("Spread over 1") for line in hint.evidence), hint.evidence)

    def test_airband_needs_a_dominant_carrier_and_names_acars_channels(self):
        hint = self.labelled(hints(121.0, signals=[(121.5, "am", 0.016, -25)], **AIO), "Airband?")
        self.assertTrue(any("dominant carrier" in line for line in hint.evidence), hint.evidence)
        self.assertTrue(any("8.33 kHz channel grid" in line for line in hint.evidence), hint.evidence)
        # Between 8.33 kHz channels the grid line is left out; the label stays.
        hint = self.labelled(hints(121.0, signals=[(121.504, "am", 0.016, -25)], **AIO), "Airband?")
        self.assertFalse(any("channel grid" in line for line in hint.evidence), hint.evidence)
        self.labelled(hints(121.0, signals=[(121.491667, "am", 0.016, -25)], **AIO), "Airband?")
        # Narrow sidebands leave too few bins to resolve the shape; the label stays.
        hint = self.labelled(hints(121.0, signals=[(121.5, "am", 0.007, -25)], **AIO), "Airband?")
        self.assertIn("Shape of the top not resolved at this bin width.", hint.evidence)
        hint = self.labelled(hints(131.6, signals=[(131.725, "am", 0.016, -25)], **AIO), "ACARS?")
        self.assertIn("Also fits: Airband?.", hint.evidence)
        result = hints(121.0, signals=[(121.5, "nfm", 0.016, -25)], **AIO)
        self.assertTrue(all(hint is None for _, hint in result), "an NFM hump is not airband AM")
        # A 512-point FFT still resolves the 16 kHz bound; 256 points cannot.
        self.labelled(hints(121.0, span=2.4, n=512, signals=[(121.5, "am", 0.016, -25)]), "Airband?")
        result = hints(121.0, span=2.4, n=256, signals=[(121.5, "am", 0.016, -25)])
        self.assertTrue(all(hint is None for _, hint in result))

    def test_navigation_and_satellite_bands(self):
        self.labelled(hints(113.0, signals=[(113.35, "am", 0.012, -25)], history=steady_rows, **AIO), "VOR/ILS?")
        self.labelled(hints(137.5, signals=[(137.62, "flat", 0.034, -30)], **AIO), "Wx sat?")

    def test_vhf_channel_grids(self):
        self.labelled(hints(145.5, signals=[(145.5875, "nfm", 0.012, -25)], **AIO), "2m NFM?")
        hint = self.labelled(hints(144.8, signals=[(144.8, "nfm", 0.012, -25)], **AIO), "APRS?")
        self.assertIn("Also fits: 2m NFM?.", hint.evidence)
        self.labelled(hints(156.8, signals=[(156.8, "nfm", 0.012, -25)], **AIO), "Marine?")
        hint = self.labelled(hints(162.0, signals=[(161.975, "nfm", 0.014, -25)], **AIO), "AIS?")
        self.assertIn("Also fits: Marine?.", hint.evidence)
        self.labelled(hints(446.1, signals=[(446.08125, "nfm", 0.012, -25)], **AIO), "PMR446?")
        self.labelled(hints(462.6, signals=[(462.6125, "nfm", 0.012, -25)], **AIO), "FRS/GMRS?")
        self.labelled(hints(433.9, signals=[(433.925, "nfm", 0.012, -25)], **AIO), "LPD433?")
        # Between PMR446 channels there is no grid match, and the grid point
        # one step below channel 1 is not a channel.
        for centre in (446.0875, 445.99375, 446.20625):
            result = hints(446.1, signals=[(centre, "nfm", 0.012, -25)], **AIO)
            self.assertTrue(all(hint is None for _, hint in result), centre)
        result = hints(433.9, signals=[(433.0625, "nfm", 0.012, -25)], **AIO)
        self.assertTrue(all(hint is None for _, hint in result))

    def test_dab_block_is_one_peak_on_a_block_centre(self):
        result = hints(211.6, signals=[(211.648, "flat", 1.536, -25)], history=steady_rows, **AIO)
        self.assertEqual(len(result), 1)
        hint = self.labelled(result, "DAB?")
        self.assertTrue(any(line.startswith("DAB 10B centre 211.648 MHz") for line in hint.evidence), hint.evidence)
        self.assertTrue(any("flat top" in line for line in hint.evidence), hint.evidence)
        result = hints(212.4, signals=[(212.4, "flat", 1.536, -25)], history=steady_rows, **AIO)
        self.assertTrue(all(hint is None for _, hint in result), "off the block centres")
        # A faded block: a 1 MHz plateau 250 kHz off the centre is still the block.
        hint = self.labelled(hints(202.6, signals=[(202.7, "flat", 1.0, -30)], history=steady_rows, **AIO), "DAB?")
        self.assertTrue(any(line.startswith("DAB 9A centre 202.928 MHz") for line in hint.evidence), hint.evidence)

    def test_tetra_gsm_and_ism_rules(self):
        hint = self.labelled(hints(392.0, signals=[(392.0125, "flat", 0.025, -25)], history=steady_rows, **AIO), "TETRA?")
        self.assertTrue(any("25 kHz channel grid" in line for line in hint.evidence), hint.evidence)
        hint = self.labelled(hints(945.0, signals=[(945.2, "flat", 0.2, -25)], history=steady_rows, **AIO), "GSM?")
        self.assertTrue(any("200 kHz channel grid" in line for line in hint.evidence), hint.evidence)
        # Two adjacent carriers with a narrow deep gap are two labelled carriers,
        # not one 400 kHz block.
        result = hints(945.0, signals=[(945.2, "flat", 0.17, -25), (945.4, "flat", 0.17, -27)],
                       history=steady_rows, **AIO)
        self.assertEqual([hint.label for _, hint in result if hint], ["GSM?", "GSM?"])
        result = hints(945.0, signals=[(945.3, "flat", 0.2, -25)], history=steady_rows, **AIO)
        self.assertTrue(all(hint is None for _, hint in result), "100 kHz off the ARFCN grid")
        self.labelled(hints(868.0, signals=[(868.0, "flat", 0.5, -25)], **AIO), "LoRa/ELRS?")
        hint = self.labelled(hints(869.5, signals=[(869.525, "flat", 0.25, -25)], **AIO), "LoRa?")
        self.assertIn("Also fits: ISM 868?.", hint.evidence)
        self.labelled(hints(868.3, signals=[(868.3, "flat", 0.06, -25)], **AIO), "ISM 868?")
        self.labelled(hints(433.9, signals=[(433.92, "nfm", 0.06, -25)], **AIO), "ISM 433?")
        self.labelled(hints(1090.0, signals=[(1090.0, "nfm", 1.2, -25)], **AIO), "Mode S?")
        # An E-GSM carrier off the ARFCN grid is not LoRa, and a megahertz-wide
        # LTE fragment on the grid is not GSM.
        result = hints(926.0, signals=[(925.86, "flat", 0.18, -25)], history=steady_rows, **AIO)
        self.assertTrue(all(hint is None for _, hint in result), [h.label for _, h in result if h])
        peak = Peak(940.4, -33, 0.11, 15, -48)
        self.assertIsNone(classify_peak(peak, bin_mhz=0.00234, f0=939.2, f1=941.6,
                                        shape=Shape(-33, 1.03, -21.0), activity=Activity(1.0, 1.5, 8, spread_mhz=1.03)))

    def test_a_weak_block_keeps_its_grid_evidence_but_not_its_shape(self):
        hint = self.labelled(hints(945.0, signals=[(945.2, "flat", 0.2, -50)], history=steady_rows, **AIO), "GSM?")
        self.assertIn("Too weak to judge the shape of the top.", hint.evidence)
        self.assertFalse(any("flat top" in line for line in hint.evidence), hint.evidence)
        # Strong enough to judge, a carrier-dominated top of the same width is not GSM.
        peak = Peak(945.2, -25, 0.2, 35, -60)
        self.assertIsNone(classify_peak(peak, bin_mhz=0.00234, f0=944, f1=946.4, shape=Shape(-25, 0.21, 4.0)))
        hint = classify_peak(peak, bin_mhz=0.00234, f0=944, f1=946.4, shape=Shape(-25, 0.21, -12.0))
        self.assertEqual(hint.label, "GSM?")
        self.assertIn("Crest -12 dB: a flat top.", hint.evidence)


class GigahertzRuleTests(unittest.TestCase):
    def labelled(self, result, label):
        found = [hint for _, hint in result if hint is not None and hint.label == label]
        self.assertTrue(found, [hint.label if hint else None for _, hint in result])
        return found[0]

    def test_wifi_channel_widths(self):
        hint = self.labelled(hints(2437.0, signals=[(2437, "flat", 18, -25)], **C5), "Wi-Fi?")
        self.assertTrue(any("Wi-Fi channel 6 centre 2437 MHz" in line for line in hint.evidence), hint.evidence)
        self.labelled(hints(2437.0, signals=[(2442, "flat", 38, -25)], **C5), "Wi-Fi 40?")
        self.labelled(hints(5210.0, span=120.0, n=1024, signals=[(5210, "flat", 76, -25)], profile="c5"), "Wi-Fi 80?")

    def test_short_range_links_on_their_grids(self):
        self.labelled(hints(2430.0, signals=[(2425, "flat", 2.0, -25)], **C5), "Zigbee?")
        hint = self.labelled(hints(2440.0, signals=[(2426, "flat", 1.0, -25)], **C5), "BT/BLE?")
        self.assertTrue(any("1 MHz channel grid" in line for line in hint.evidence), hint.evidence)
        self.labelled(hints(2426.0, span=10.0, n=256, signals=[(2426, "flat", 1.0, -25)], profile="c5"), "BT/BLE?")
        # ELRS 2.4 centres sit 400 kHz off the integer grid, so they keep their own label.
        hint = self.labelled(hints(2440.0, signals=[(2440.4, "flat", 0.8, -25)], **C5), "LoRa/ELRS?")
        self.assertEqual(hint.key, "lora_elrs_24")
        self.assertIn("roughly 800 kHz width", hint.reason)

    def test_hopping_evidence_is_reported_for_bluetooth(self):
        def hopping(db):
            f0, f1 = 2400.0, 2480.0
            f = bin_mhz(1024, f0, f1)
            rows = []
            for i in range(12):
                row = np.full(1024, -60.0)
                if i % 3 == 0:
                    row[np.abs(f - 2426) <= 0.5] = -25
                else:
                    row[np.abs(f - (2402 + 2 * (i % 7) * 5)) <= 0.5] = -25
                rows.append(row)
            return np.stack(rows), 100.0 - 0.2 * np.arange(12)
        hint = self.labelled(hints(2440.0, signals=[(2426, "flat", 1.0, -25)], history=hopping, **C5), "BT/BLE?")
        self.assertTrue(any("other positions" in line for line in hint.evidence), hint.evidence)

    def test_video_needs_a_preset_centre_that_stays_on(self):
        hint = self.labelled(hints(5880.0, signals=[(5880, "video", 8, -20)], history=steady_rows, **C5), "VTX?")
        self.assertTrue(any("VTX F8/R7 centre 5880 MHz" in line for line in hint.evidence), hint.evidence)
        self.assertIn("digital links on the same channel fit", hint.reason)
        result = hints(5880.0, signals=[(5880, "video", 8, -20)], history=bursty_rows, **C5)
        self.assertTrue(all(hint is None for _, hint in result), "a link that keeps dropping out")
        result = hints(5880.0, signals=[(5872, "video", 8, -20)], history=steady_rows, **C5)
        self.assertTrue(all(hint is None for _, hint in result), "between presets")


class EvidenceGuardTests(unittest.TestCase):
    def test_rules_needing_shape_or_history_do_not_match_without_them(self):
        peak = Peak(121.5, -25, 0.007, 35, -60)
        self.assertIsNone(classify_peak(peak, bin_mhz=0.00234, f0=120, f1=122.4))
        shape = Shape(-25, 0.007, 12.0)
        hint = classify_peak(peak, bin_mhz=0.00234, f0=120, f1=122.4, shape=shape)
        self.assertEqual(hint.label, "Airband?")
        self.assertIn("Crest +12 dB: a dominant carrier.", hint.evidence)
        self.assertIsNone(classify_peak(peak, bin_mhz=0.00234, f0=120, f1=122.4,
                                        shape=Shape(-25, 0.007, -3.0)))
        self.assertIsNone(classify_peak(peak, bin_mhz=0.00234, f0=120, f1=122.4,
                                        shape=Shape(-25, 0.007, 12.0, clipped=True)))
        # A clipped extent gives no shape evidence to a crest rule without occupied bounds.
        self.assertIsNone(classify_peak(Peak(2425.0, -25, 2.0, 35, -60), bin_mhz=0.078, f0=2400, f1=2480,
                                        shape=Shape(-25, 2.0, -8.0, clipped=True)))
        self.assertEqual(classify_peak(Peak(2425.0, -25, 2.0, 35, -60), bin_mhz=0.078, f0=2400, f1=2480,
                                       shape=Shape(-25, 2.0, -8.0)).label, "Zigbee?")

    def test_duty_rejects_only_when_the_rule_requires_it(self):
        peak = Peak(945.2, -25, 0.2, 35, -60)
        shape = Shape(-25, 0.21, -12.0)
        quiet = Activity(presence=0.3, seconds=2.0, rows=10, spread_mhz=0.21)
        hint = classify_peak(peak, bin_mhz=0.00234, f0=944, f1=946.4, shape=shape, activity=quiet)
        self.assertEqual(hint.label, "GSM?")
        self.assertTrue(any("expects a continuous signal" in line for line in hint.evidence), hint.evidence)
        peak = Peak(98.3, -20, 0.13, 40, -60)
        self.assertIsNone(classify_peak(peak, bin_mhz=0.00234, f0=97, f1=99.4,
                                        shape=Shape(-20, 0.24, -8.0), activity=quiet))
        unknown = Activity(presence=0.0, seconds=0.4, rows=2, spread_mhz=0.24)
        self.assertIsNotNone(classify_peak(peak, bin_mhz=0.00234, f0=97, f1=99.4,
                                           shape=Shape(-20, 0.24, -8.0), activity=unknown))
        # The spread is required evidence; a sliver with no history is unknown.
        self.assertIsNone(classify_peak(peak, bin_mhz=0.00234, f0=97, f1=99.4, shape=Shape(-20, 0.24, -8.0)))
        self.assertIsNone(classify_peak(peak, bin_mhz=0.00234, f0=97, f1=99.4, shape=Shape(-20, 0.24, -8.0),
                                        activity=Activity(1.0, 2.0, 10, spread_mhz=0.02)))

    def test_coarse_bins_cannot_verify_narrow_channels_or_fine_grids(self):
        # 9.4 kHz bins: a 12.5 kHz grid tolerance would cover every frequency.
        peak = Peak(446.08125, -25, 0.0094 * 3, 35, -60)
        self.assertIsNone(classify_peak(peak, bin_mhz=0.0094, f0=445, f1=447.4, shape=Shape(-25, 0.028, 0.0)))
        # 2.3 kHz bins resolve the same channel.
        hint = classify_peak(Peak(446.08125, -25, 0.012, 35, -60), bin_mhz=0.00234, f0=445, f1=447.4,
                             shape=Shape(-25, 0.014, 0.0))
        self.assertEqual(hint.label, "PMR446?")

    def test_most_specific_rule_wins_and_others_are_listed(self):
        peak = Peak(2426.0, -25, 1.0, 35, -60)
        hint = classify_peak(peak, bin_mhz=0.078, f0=2400, f1=2480, shape=Shape(-25, 1.0, -8.0))
        self.assertEqual(hint.label, "BT/BLE?")
        self.assertIn("Also fits: LoRa/ELRS?.", hint.evidence)
        # The same width 400 kHz off the integer grid only fits ELRS.
        hint = classify_peak(Peak(2426.4, -25, 1.0, 35, -60), bin_mhz=0.078, f0=2400, f1=2480,
                             shape=Shape(-25, 1.0, -8.0))
        self.assertEqual(hint.label, "LoRa/ELRS?")
        self.assertFalse(any(line.startswith("Also fits") for line in hint.evidence))

    def test_width_formatting(self):
        self.assertEqual(carriers.fmt_width(0.0125), "12.5 kHz")
        self.assertEqual(carriers.fmt_width(0.5), "500 kHz")
        self.assertEqual(carriers.fmt_width(1.536), "1.54 MHz")
        self.assertEqual(carriers.fmt_width(20.0), "20 MHz")
        self.assertEqual(carriers.fmt_width(160.0), "160 MHz")


if __name__ == "__main__":
    unittest.main()
