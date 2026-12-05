#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline native TETRA smoke check; no receiver or transmitter is opened.

Synthesizes downlink I/Q around telive's public "Hello Tetra" channel-coded
speech fixture, downloaded only on this explicit check. Validates the recovered
PCM against a standalone ETSI cdecoder/sdecoder reference, then verifies that
encrypted, E2EE, unknown and stale call classifications produce no audio.

FEC, training sequences and frame construction follow ETSI EN 300 392-2 and
Osmocom TETRA's conv_enc_test.c, tetra_burst.c and lower_mac implementations
(C) 2011 Harald Welte and contributors, AGPL-3.0-or-later. This generator emits
files/pipes only. It is not a live-network simulator or an RF transmitter.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import urllib.request

import numpy as np

HELLO_URL = "https://raw.githubusercontent.com/sq5bpf/telive/ea873b55a786abee0de756e850c07555e4ffe734/testfile.acelp"
HELLO_SHA256 = "83473499f59f95efdeacae6cd6b87fa6139b0c8982e24b952d512ece8d439348"
PCM_SHA256 = "d816a513c0bb759f8bf07f6ce5284b91050724fbb8b6184276f0905502831b90"


def bits_of(v, n):
    return [v >> i & 1 for i in range(n - 1, -1, -1)]


def crc16(b):
    c = 0xFFFF
    for x in b:
        c ^= x << 15
        c = (c << 1 ^ (0x1021 if c & 0x8000 else 0)) & 0xFFFF
    return c


def scramble(b, state):
    out = []
    for x in b:
        bit = 0
        for p in (32, 26, 23, 22, 16, 12, 11, 10, 8, 7, 5, 4, 2, 1):
            bit ^= state >> 32 - p
        bit &= 1
        state = state >> 1 | bit << 31
        out.append(x ^ bit)
    return out


def encode_block(b, k, a, state, corrupt_crc=False):
    """CRC, rate-2/3 convolutional coding, block interleaving and scrambling."""
    b = list(b) + bits_of(crc16(b) ^ 65535 ^ int(corrupt_crc), 16) + [0] * 4
    assert len(b) * 3 // 2 == k, (len(b), k)
    d = [0] * 4
    mother = []
    for x in b:
        mother.extend(
            (
                x ^ d[0] ^ d[3],
                x ^ d[1] ^ d[2] ^ d[3],
                x ^ d[0] ^ d[1] ^ d[3],
                x ^ d[0] ^ d[2] ^ d[3],
            )
        )
        d = [x] + d[:3]
    pun = [mother[8 * (j // 3) + (0, 1, 4)[j % 3]] for j in range(k)]
    out = [0] * k
    for i, x in enumerate(pun, 1):
        out[a * i % k] = x
    return scramble(out, state)


SYNC_TRAINING = bits_of(int("11000001100111001110100111000001100111", 2), 38)
NORMAL_TRAINING = bits_of(int("1101000011101001110100", 2), 22)
SPLIT_TRAINING = bits_of(int("0111101001000011011110", 2), 22)
EDGE_TRAINING = bits_of(int("1011011100000110101101", 2), 22)
RM_PARITY_ROWS = [
    39776,
    11744,
    64544,
    57404,
    38970,
    21558,
    11310,
    65503,
    33593,
    17077,
    8621,
    4723,
    2411,
    1255,
]
SCRAMBLER_STATE = (262 << 20 | 42 << 6 | 7) << 2 | 3


def aach(usage):
    v = 1 << 12 | usage << 6
    parity = 0
    for i, row in enumerate(RM_PARITY_ROWS):
        if v & 1 << 13 - i:
            parity ^= row
    return scramble(bits_of(v << 16 | parity, 30), SCRAMBLER_STATE)


def adjust_phase(b, start, end, pos):
    steps = (1, 3, -1, -3)
    total = sum((steps[b[2 * i] << 1 | b[2 * i + 1]] for i in range(start - 1, end)))
    adj = -total % 8
    if adj > 3:
        adj -= 8
    b[pos : pos + 2] = bits_of({1: 0, 3: 1, -1: 2, -3: 3}[adj], 2)
    return b


def sync(fn, mn, corrupt_signalling=False):
    sb = (
        bits_of(0, 4)
        + bits_of(7, 6)
        + bits_of(0, 2)
        + bits_of(fn, 5)
        + bits_of(mn, 6)
        + bits_of(0, 8)
        + bits_of(262, 10)
        + bits_of(42, 14)
        + bits_of(0, 5)
    )
    assert len(sb) == 60
    b = (
        EDGE_TRAINING[10:]
        + [0, 0]
        + [1] * 8
        + [0] * 64
        + [1] * 8
        + encode_block(sb, 120, 11, 3)
        + SYNC_TRAINING
        + aach(0)
        + encode_block([0] * 124, 216, 101, SCRAMBLER_STATE, corrupt_signalling)
        + [0, 0]
        + EDGE_TRAINING[:10]
    )
    assert len(b) == 510
    adjust_phase(b, 8, 108, 12)
    adjust_phase(b, 109, 249, 498)
    return b


def normal(payload, usage=0, two=False):
    bb = aach(usage)
    b = (
        EDGE_TRAINING[10:]
        + [0, 0]
        + payload[:216]
        + bb[:14]
        + (SPLIT_TRAINING if two else NORMAL_TRAINING)
        + bb[14:]
        + payload[216:]
        + [0, 0]
        + EDGE_TRAINING[:10]
    )
    assert len(b) == 510
    adjust_phase(b, 8, 122, 12)
    adjust_phase(b, 123, 249, 498)
    return b


def setup(encr=0, e2ee=0, speech=True, ssi=1001, service=True):
    """A clear or encrypted MAC-RESOURCE carrying a minimal CMCE D-SETUP."""
    if encr is None:
        return normal(encode_block([0] * 124, 216, 101, SCRAMBLER_STATE) * 2, 4, True)
    b = (
        bits_of(0, 2)
        + bits_of(0, 1)
        + bits_of(0, 1)
        + bits_of(encr, 2)
        + bits_of(0, 1)
        + bits_of(12, 6)
        + bits_of(1, 3)
        + bits_of(ssi, 24)
        + [0, 0, 0]
    )
    b += (
        bits_of(2, 4)
        + bits_of(2, 3)
        + bits_of(7, 5)
        + bits_of(1, 14)
        + bits_of(0, 4)
        + [0, 0]
        + bits_of(0 if speech else 1, 3)
        + bits_of(e2ee, 1)
        + bits_of(0, 2)
        + bits_of(0, 2)
        + bits_of(0, 2)
        + bits_of(0, 1)
        + bits_of(0, 4)
        + [0]
    )
    if not service:
        b = b[:43] + bits_of(15, 4)  # Unknown LLC service on a different call.
    assert len(b) <= 96, len(b)
    b += [0] * (124 - len(b))
    return normal(
        encode_block(b, 216, 101, SCRAMBLER_STATE)
        + encode_block([0] * 124, 216, 101, SCRAMBLER_STATE),
        4,
        True,
    )


def frames(hello, encr=0, e2ee=0, speech=True, ssi=1001, service=True):
    """Synthetic sync on slot 1, setup/voice on slot 2, idle slots 3 and 4."""
    rows = np.frombuffer(hello, dtype="<i2").reshape(-1, 690)
    voice = [
        list(map(int, np.concatenate((r[1:115], r[116:230], r[231:345], r[346:436])) & 128 != 0))
        for r in rows
    ]
    idle = normal(encode_block([0] * 124, 216, 101, SCRAMBLER_STATE) * 2, 0, True)
    out = []
    for n in range(45 + len(voice)):
        fn = n % 17 + 1
        mn = n // 17 + 1
        out += sync(fn, mn)
        if n < 45:
            out += setup(encr, e2ee, speech, ssi, service)
        else:
            out += normal(scramble(voice[n - 45], SCRAMBLER_STATE), 4)
        out += idle * 2
    return np.asarray(out, dtype=np.uint8)


def allocated_frames(hello, granted_usage=4, traffic_usage=4, delay=0, prior_usage=0,
                     idle_transition=False, extended_carrier=True):
    """Setup on TN3 allocates the same carrier's TN2 before its first traffic.

    Unlike frames(), the destination carries no local setup. Its first AACH
    must associate the fresh allocation with the advertised usage marker.
    Without extended carrier fields, its band and offset come from SYSINFO.
    """
    b = (
        bits_of(0, 2) + [0, 0] + bits_of(0, 2) + [0] + bits_of(31, 6)
        + bits_of(6, 3) + bits_of(1001, 24) + bits_of(granted_usage, 6) + [0, 0, 1]
    )
    # Replace allocation, TN2 bitmap, downlink, 145.5 MHz (band 1 + 1820*25k).
    b += (
        bits_of(0, 2) + bits_of(4, 4) + bits_of(1, 2) + [0, 0]
        + bits_of(1820, 12) + [int(extended_carrier)]
    )
    if extended_carrier:
        b += bits_of(1, 4) + bits_of(0, 2) + bits_of(0, 3) + [0]
    b += bits_of(1, 2)
    # LLC BL-UDATA, CMCE D-SETUP: clear speech without E2EE.
    b += (
        bits_of(2, 4) + bits_of(2, 3) + bits_of(7, 5) + bits_of(1, 14)
        + bits_of(0, 4) + [0, 0] + bits_of(0, 3) + [0]
        + bits_of(0, 2) * 3 + [0] + bits_of(0, 4) + [0]
    )
    b += [0] * (268 - len(b))
    grant = normal(encode_block(b, 432, 103, SCRAMBLER_STATE), 0)
    idle = normal(encode_block([0] * 124, 216, 101, SCRAMBLER_STATE) * 2, 0, True)
    prior = normal(encode_block([0] * 124, 216, 101, SCRAMBLER_STATE) * 2, prior_usage, True)
    rows = np.frombuffer(hello, dtype="<i2").reshape(-1, 690)
    voice = [
        list(map(int, np.concatenate((r[1:115], r[116:230], r[231:345], r[346:436])) & 128 != 0))
        for r in rows
    ]
    start = 45 + delay
    out = []
    for n in range(start + len(voice)):
        out += sync(n % 17 + 1, n // 17 + 1)
        if idle_transition and n == 44:
            out += idle
        else:
            out += prior if n < start else normal(scramble(voice[n - start], SCRAMBLER_STATE), traffic_usage)
        out += grant if n < (44 if idle_transition else 45) else idle
        out += idle
    return np.asarray(out, dtype=np.uint8)


def diagnostic_frames(count=60, corrupt_crc=False, subtype=0, band=1, truncated=False):
    """Repeat packed addressed resources and a broadcast sharing one CRC."""
    # Six-byte RESOURCE, SSI 1001, no allocation, unknown LLC service.
    resource = (bits_of(0, 2) + [0, 0] + bits_of(0, 2) + [0] + bits_of(6, 6)
                + bits_of(1, 3) + bits_of(1001, 24) + [0, 0, 0] + bits_of(15, 4) + [0])
    assert len(resource) == 48
    # Default SYSINFO: 145.5 MHz (band 1, carrier 1820, offset 0), other fields zero.
    system = bits_of(2, 2) + bits_of(subtype, 2) + bits_of(1820, 12) + bits_of(band, 4)
    system += [0] * (124 - len(system))
    # Four preceding resources leave only 76 bits for a truncated broadcast.
    payload = resource * 4 + system[:76] if truncated else resource * 2 + system + [0] * 48
    assert len(payload) == 268
    burst = normal(encode_block(payload, 432, 103, SCRAMBLER_STATE, corrupt_crc))
    return np.asarray([
        bit for n in range(count)
        for bit in sync(n % 17 + 1, n // 17 + 1, corrupt_crc) + burst * 3
    ], dtype=np.uint8)


def iq(bits, offset=250000, noise=0, clock_ppm=0, dc=0j):
    """RRC to 2.4 MS/s CS8, with reproducible receiver-clock/RF impairments.

    Noise is standard deviation per I/Q component in signed-byte units. Clock
    error changes the symbol timing independently of the RF carrier offset.
    """
    L = 16
    b = 0.35
    t = (np.arange(8 * L + 1) - 4 * L) / L
    h = np.empty(len(t))
    for i, x in enumerate(t):
        if abs(x) < 1e-09:
            h[i] = 1 - b + 4 * b / math.pi
        elif abs(abs(x) - 1 / (4 * b)) < 1e-09:
            h[i] = (
                b
                / math.sqrt(2)
                * (
                    (1 + 2 / math.pi) * math.sin(math.pi / (4 * b))
                    + (1 - 2 / math.pi) * math.cos(math.pi / (4 * b))
                )
            )
        else:
            h[i] = (
                math.sin(math.pi * x * (1 - b)) + 4 * b * x * math.cos(math.pi * x * (1 + b))
            ) / (math.pi * x * (1 - (4 * b * x) ** 2))
    phase = np.cumsum(np.asarray((1, 3, -1, -3))[bits[0::2] * 2 + bits[1::2]]) * math.pi / 4
    impulses = np.zeros(len(phase) * L, dtype=np.complex64)
    impulses[::L] = np.exp(1j * phase)
    base = np.convolve(impulses, h).astype(np.complex64)
    sample_positions = np.arange(len(base))
    step = (288000 / 2400000) * (1 + clock_ppm / 1e6)
    sample_count = int(len(base) / step)
    rng = np.random.default_rng(867)
    for start in range(0, sample_count, 131072):
        n = np.arange(start, min(start + 131072, sample_count))
        x = n * step
        z = (
            (
                np.interp(x, sample_positions, base.real)
                + 1j * np.interp(x, sample_positions, base.imag)
            )
            * np.exp(2j * math.pi * offset * n / 2400000)
            * 65
        )
        if noise:
            z += noise * (rng.standard_normal(len(n)) + 1j * rng.standard_normal(len(n)))
        z += dc
        r = np.empty(len(n) * 2, dtype=np.int8)
        r[::2] = np.clip(z.real, -127, 127).astype(np.int8)
        r[1::2] = np.clip(z.imag, -127, 127).astype(np.int8)
        yield r.tobytes()


def download_hello(cache):
    path = cache / "hello-tetra.acelp"
    if path.exists():
        data = path.read_bytes()
    else:
        with urllib.request.urlopen(HELLO_URL, timeout=30) as response:
            data = response.read(100000)
        if hashlib.sha256(data).hexdigest() != HELLO_SHA256:
            raise RuntimeError("telive speech fixture checksum mismatch")
        cache.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if hashlib.sha256(data).hexdigest() != HELLO_SHA256:
        raise RuntimeError("cached telive speech fixture checksum mismatch")
    return data


def decode(helper, chunks):
    result = subprocess.run(
        [str(helper), "--offset-hz", "250000", "--carrier-hz", "145500000"],
        input=b"".join(chunks),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
        check=True,
    )
    data, pos, states, pcm = (result.stdout, 0, [], bytearray())
    while pos < len(data):
        if data[pos : pos + 4] != b"HGT1" or pos + 9 > len(data):
            raise RuntimeError("invalid native packet header")
        size = struct.unpack_from("<I", data, pos + 5)[0]
        end = pos + 9 + size
        if size > 65536 or end > len(data):
            raise RuntimeError("invalid native packet length")
        body = data[pos + 9 : end]
        if data[pos + 4 : pos + 5] == b"J":
            states.append(json.loads(body))
        elif data[pos + 4 : pos + 5] == b"A":
            pcm.extend(body)
        else:
            raise RuntimeError("unknown native packet type")
        pos = end
    if not states:
        raise RuntimeError("native helper emitted no status")
    return (states, bytes(pcm))


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--helper",
        type=Path,
        default=Path(shutil.which("hog-tetra-rx") or Path.home() / ".local/bin/hog-tetra-rx"),
    )
    ap.add_argument("--cache", type=Path, default=Path.home() / ".cache/spectrumhog/tetra")
    args = ap.parse_args(argv)
    hello = download_hello(args.cache.expanduser())
    helper = args.helper.expanduser()
    clear_bits = frames(hello)
    clear = list(iq(clear_bits))
    states, pcm = decode(helper, clear)
    require(
        hashlib.sha256(pcm).hexdigest() == PCM_SHA256,
        "clear speech differs from the standalone ETSI reference PCM",
    )
    require(
        any((s["sync"] and (s["mcc"], s["mnc"], s["colour_code"]) == (262, 42, 7) for s in states)),
        "synthetic network identity did not decode",
    )
    require(
        states[-1]["frames"] == 30 and states[-1]["slot"] == 2,
        "expected 30 clear voice frames on slot 2",
    )
    reference_pcm = pcm
    print("PASS: Hello Tetra I/Q -> 14,400 PCM samples, bit-exact ETSI reference")
    require(states[-1].get("sync_bursts", 0) > 0,
            "CRC-valid sync bursts were not counted; rebuild tools/build_tetra.py")
    require(states[-1].get("signalling_blocks", 0) > 0 and states[-1].get("resource_pdus", 0) > 0,
            "valid signalling/resource PDUs were not counted; rebuild tools/build_tetra.py")
    require(states[-1]["sysinfo_pdus"] == states[-1]["allocation_pdus"] == 0
            and states[-1]["sysinfo_downlink_hz"] is None,
            "ordinary setup invented SYSINFO or channel allocations")
    diagnostics = diagnostic_frames()
    states, pcm = decode(helper, iq(diagnostics))
    last = states[-1]
    require(not pcm and last["sync"] and last["sysinfo_downlink_hz"] == 145500000,
            "SYSINFO downlink did not decode without authorizing speech")
    require(last["sysinfo_pdus"] > 20 and last["resource_pdus"] == 2 * last["sysinfo_pdus"]
            and last["signalling_blocks"] < last["resource_pdus"] and last["allocation_pdus"] == 0,
            "packed PDUs/repeated SYSINFO were not counted separately from CRC-valid blocks")
    print("PASS: repeated SYSINFO and packed resources count PDUs separately from CRC blocks")
    states, pcm = decode(helper, iq(diagnostic_frames(corrupt_crc=True)))
    require(not pcm and states[-1]["sync"] and states[-1]["sync_bursts"] > 20
            and states[-1]["crc_errors"] > 20
            and all(states[-1][key] == 0 for key in
                    ("signalling_blocks", "sysinfo_pdus", "resource_pdus", "allocation_pdus"))
            and states[-1]["sysinfo_downlink_hz"] is None,
            "valid BSCH with bad signalling CRCs invented valid signalling or system information")
    print("PASS: valid sync with failing signalling CRCs keeps signalling counters at zero")
    idle = normal(encode_block([0] * 124, 216, 101, SCRAMBLER_STATE) * 2, 0, True)
    no_sysinfo = np.asarray([
        bit for n in range(70) for bit in sync(n % 17 + 1, n // 17 + 1) + idle * 3
    ], dtype=np.uint8)
    states, pcm = decode(helper, iq(np.concatenate((diagnostics, no_sysinfo))))
    require(not pcm and states[-1]["sync"] and states[-1]["sysinfo_pdus"] > 20
            and states[-1]["sysinfo_downlink_hz"] is None
            and any(s["sysinfo_downlink_hz"] == 145500000 for s in states),
            "SYSINFO frequency did not expire while synchronization continued")
    print("PASS: SYSINFO downlink expires without new SYSINFO while sync remains valid")
    states, pcm = decode(helper, iq(diagnostic_frames(subtype=1)))
    require(not pcm and states[-1]["sync"] and states[-1]["resource_pdus"] > 20
            and states[-1]["sysinfo_pdus"] == 0 and states[-1]["sysinfo_downlink_hz"] is None,
            "a different broadcast subtype was reported as SYSINFO")
    print("PASS: non-SYSINFO broadcast subtype does not report system information")
    implicit_allocation = allocated_frames(hello, extended_carrier=False)
    system_prefix = diagnostic_frames(count=30)
    states, pcm = decode(helper, iq(np.concatenate((system_prefix, implicit_allocation))))
    require(pcm == reference_pcm and states[-1]["frames"] == 30,
            "allocation without extended carrier fields did not use valid SYSINFO")
    valid_sysinfo_pdus = states[-1]["sysinfo_pdus"]
    print("PASS: allocation without extended carrier fields uses valid SYSINFO")
    for label, kwargs in (
        ("unsupported broadcast subtype 1", dict(subtype=1)),
        ("unsupported broadcast subtype 2", dict(subtype=2)),
        ("unsupported broadcast subtype 3", dict(subtype=3)),
        ("truncated SYSINFO", dict(truncated=True)),
    ):
        # The invalid broadcast resembles a different band's SYSINFO. Passing
        # it upstream used to overwrite last_sid and misroute later grants,
        # even though the exported SYSINFO counter correctly ignored it.
        invalid_system = diagnostic_frames(count=2, band=2, **kwargs)
        sequence = np.concatenate((system_prefix, invalid_system, implicit_allocation))
        states, pcm = decode(helper, iq(sequence))
        require(pcm == reference_pcm and states[-1]["frames"] == 30
                and states[-1]["sysinfo_pdus"] == valid_sysinfo_pdus,
                label + " changed the valid SYSINFO used by a later allocation")
        print("PASS: " + label + " preserves valid SYSINFO and bit-exact clear speech")
    for error in (-4000, 4000):
        states, pcm = decode(helper, iq(clear_bits, offset=250000 + error))
        require(
            hashlib.sha256(pcm).hexdigest() == PCM_SHA256 and states[-1]["frames"] == 30,
            "%+d Hz carrier error did not recover the reference speech" % error,
        )
        require(
            states[-1]["frequency_error_hz"] is not None
            and abs(states[-1]["frequency_error_hz"] - error) < 800,
            "FLL diagnostic does not represent the injected frequency error",
        )
        print("PASS: %+d Hz mistuning -> bit-exact reference speech" % error)
    # Twelve TDMA frames give the helper only 680 ms of I/Q. Waiting a full
    # second before coarse acquisition missed every sync at these offsets.
    short_downlink = diagnostic_frames(count=12)
    acquisition_bits = np.concatenate((short_downlink, clear_bits))
    for error in (-8000, 8000):
        short_iq = b"".join(iq(short_downlink, offset=250000 + error, noise=10))
        # Exclude the pulse-shaping filter tail from the acquisition deadline.
        states, pcm = decode(helper, [short_iq[:2 * 2_400_000 * 680 // 1000]])
        last = states[-1]
        require(not pcm and last["sync"] and last["sync_bursts"] >= 2
                and (last["mcc"], last["mnc"], last["colour_code"]) == (262, 42, 7)
                and last["sysinfo_downlink_hz"] == 145500000
                and last["frequency_error_hz"] is not None
                and abs(last["frequency_error_hz"] - error) < 800,
                "%+d Hz short downlink did not acquire the expected cell and SYSINFO" % error)
        print("PASS: %+d Hz mistuning -> cell identity and SYSINFO within 680 ms of I/Q" % error)
        states, pcm = decode(helper, iq(acquisition_bits, offset=250000 + error, noise=10))
        last = states[-1]
        require(last["sync"] and last["sysinfo_pdus"] > 0 and last["frames"] == 30
                and pcm == reference_pcm and abs(last["frequency_error_hz"] - error) < 800,
                "%+d Hz acquisition lost signalling, speech or dial-relative offset" % error)
        print("PASS: %+d Hz mistuning -> SYSINFO and bit-exact reference speech" % error)
    for error in (-25000, 25000):
        states, pcm = decode(helper, iq(diagnostics, offset=250000 + error))
        require(not pcm and states[-1]["sync_bursts"] == 0 and not any(s["sync"] for s in states),
                "acquisition locked to a carrier one channel away")
        print("PASS: %+d Hz neighbouring channel stays unselected" % error)
    for clock_error in (-75, 75):
        states, pcm = decode(helper, iq(clear_bits, offset=252500, noise=12,
                                        clock_ppm=clock_error, dc=10 + 8j))
        require(
            hashlib.sha256(pcm).hexdigest() == PCM_SHA256 and states[-1]["frames"] == 30,
            "noise/DC/clock impairment changed reference speech at %+d ppm" % clock_error,
        )
        print("PASS: noise, DC, +2500 Hz mistuning and %+d ppm clock -> reference speech" % clock_error)
    for label, kwargs in (
        ("idle slot", {}),
        ("new usage on an active slot", dict(granted_usage=5, traffic_usage=5, prior_usage=4)),
        ("future usage after an idle transition",
         dict(granted_usage=5, traffic_usage=5, prior_usage=4, idle_transition=True)),
    ):
        states, pcm = decode(helper, iq(allocated_frames(hello, **kwargs)))
        require(
            hashlib.sha256(pcm).hexdigest() == PCM_SHA256 and states[-1]["frames"] == 30,
            label + " allocation was lost at the matching traffic AACH",
        )
        require(0 < states[-1]["allocation_pdus"] <= states[-1]["resource_pdus"],
                label + " did not count visible channel-allocation PDUs")
        print("PASS: another slot's setup authorizes " + label + " at matching AACH")
    for label, kwargs in (
        ("mismatched", dict(traffic_usage=5)),
        ("expired", dict(delay=60)),
        ("future usage on an active slot", dict(granted_usage=5, prior_usage=4)),
    ):
        states, pcm = decode(helper, iq(allocated_frames(hello, **kwargs)))
        require(not pcm and states[-1]["sync"], label + " allocation authorized traffic")
        print("PASS: " + label + " slot allocation remains silent")
    unknown = None
    revoked = {}
    for label, encr, e2ee in (("encrypted", 1, 0), ("E2EE", 0, 1), ("unknown", None, 0)):
        bits = frames(hello, encr=encr, e2ee=e2ee)
        chunks = list(iq(bits))
        states, pcm = decode(helper, chunks)
        require(not pcm, label + " speech produced audio")
        require(any((s["sync"] for s in states)), label + " test never acquired sync")
        print("PASS: " + label + " speech remains muted")
        if encr is None:
            unknown = chunks
        else:
            revoked[label] = bits
    revoked["data"] = frames(hello, speech=False)
    revoked["new unknown call"] = frames(hello, ssi=1002, service=False)
    for label, bits in revoked.items():
        continuous = iq(np.concatenate((clear_bits, bits)))
        states, pcm = decode(helper, continuous)
        require(
            hashlib.sha256(pcm).hexdigest() == PCM_SHA256,
            label + " RESOURCE failed to revoke the earlier clear call",
        )
        print("PASS: " + label + " signalling revokes an earlier clear call")
    idle = normal(encode_block([0] * 124, 216, 101, SCRAMBLER_STATE) * 2, 0, True)
    for idle_count in (1, 60):
        idle_bits = np.asarray([
            bit
            for n in range(idle_count)
            for bit in sync(n % 17 + 1, n // 17 + 1) + idle * 3
        ], dtype=np.uint8)
        continuous = iq(np.concatenate((clear_bits, idle_bits, frames(hello, encr=None))))
        states, pcm = decode(helper, continuous)
        require(
            pcm == reference_pcm and states[-1]["frames"] == 30 and states[-1]["sync"]
            and states[-1]["slot_encryption"][1] is None,
            "an unclassified call reused clear state after %d idle frames" % idle_count,
        )
        print("PASS: %d idle frames revoke clear state before reuse of the usage marker" % idle_count)
    states, pcm = decode(helper, iq(np.concatenate((clear_bits, idle_bits, clear_bits))))
    require(
        pcm == reference_pcm * 2 and states[-1]["frames"] == 60,
        "fresh clear setup after idle did not restart bit-exact speech",
    )
    print("PASS: fresh clear setup after idle restarts the reference speech")
    gap = np.random.default_rng(867).integers(-2, 3, 4 * 2400000 * 2, dtype=np.int8).tobytes()
    states, pcm = decode(helper, clear + [gap] + unknown)
    require(
        hashlib.sha256(pcm).hexdigest() == PCM_SHA256,
        "old clear classification authorized audio after sync loss",
    )
    require(
        any((not s["sync"] and s["mcc"] is None for s in states[2:])),
        "network identity did not expire after sync loss",
    )
    require(states[-1]["sync"], "decoder did not reacquire after the noise gap")
    require(
        states[-1]["slot_encryption"][1] is None,
        "unknown call inherited classification on reacquisition",
    )
    print("PASS: sync loss expires identity and clear classification before reacquisition")
    states, pcm = decode(helper, clear + [gap] + list(iq(clear_bits, offset=246000)))
    require(
        pcm == reference_pcm * 2 and states[-1]["frames"] == 60,
        "FLL did not reopen acquisition after sync loss and -4000 Hz frequency change",
    )
    require(
        all(s["frequency_error_hz"] is None for s in states if not s["sync"]),
        "unsynchronized FLL state was reported as a measured carrier offset",
    )
    print("PASS: sync loss reopens FLL acquisition for a mistuned clear carrier")
    states, pcm = decode(helper, [gap])
    require(
        not pcm and (not any((s["sync"] for s in states))), "no-signal input produced a detection"
    )
    require(all(states[-1][key] == 0 for key in
                ("signalling_blocks", "sysinfo_pdus", "resource_pdus", "allocation_pdus"))
            and states[-1]["sysinfo_downlink_hz"] is None,
            "no-signal input invented signalling evidence")
    print("PASS: no-signal input stays unsynchronized and silent")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print("TETRA smoke failed: %s" % exc, file=sys.stderr)
        sys.exit(1)
