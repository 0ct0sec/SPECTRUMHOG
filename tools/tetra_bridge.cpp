// SPDX-License-Identifier: GPL-3.0-or-later
// Single-carrier receive bridge to the pinned community TETRA decoder.
// No SDR ownership, files, keys, network sockets or call following.
#include <algorithm>
#include <array>
#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <stdexcept>
#include <string>
#include <unistd.h>
#include <vector>
#include <dsp/channel/rx_vfo.h>
#include "demod_chain.h"
extern "C" {
#include "crypto/tetra_crypto.h"
#include "phy/tetra_burst_sync.h"
#include "tetra_prim.h"
int hog_original_upper_mac_prim_recv(struct osmo_prim_hdr*, void*);
void hog_original_tetra_codec_begin(struct tetra_mac_state*, int, int);
void Init_Decod_Tetra(void);
void Init_Rcpc_Decoding(void);
}

namespace {
constexpr double RATE = 2400000;
constexpr int BLOCK = 32768;
constexpr double SYNC_AGE = 3.0;
// The wide loop pulls in an unknown offset. A coarse estimate from the
// filtered channel still has some bias, so give it more bandwidth to settle
// than a CRC-locked carrier, while reducing symbol jitter during acquisition.
constexpr double ACQUIRE_FLL_BW = M_PI / 100;
constexpr double SEEDED_FLL_BW = 0.014;
constexpr double TRACK_FLL_BW = 0.006;
constexpr double MAX_COARSE_HZ = 5000;
constexpr double MAX_RESIDUAL_SEED_HZ = 4000;

// At two samples/symbol a mistuned, pulse-shaped carrier rotates the
// one-sample autocorrelation. Use this only to seed acquisition. Only the
// decoder's CRC can establish cell identity. Bound the shift well inside
// half the 25 kHz raster so a retry still targets the selected channel.
double coarse_offset(const dsp::complex_t* channel, int count, double current) {
    double re = 0, im = 0, power = 0;
    for (int i = 1; i < count; ++i) {
        const auto& a = channel[i - 1];
        const auto& b = channel[i];
        re += a.re * b.re + a.im * b.im;
        im += a.re * b.im - a.im * b.re;
        power += b.re * b.re + b.im * b.im;
    }
    if (power == 0 || std::hypot(re, im) < 0.45 * power) return 0;
    return current + std::atan2(im, re) * VFO_RATE / (2 * M_PI);
}

// Read protected state through pointers to its real base-class members. The
// upstream FllProbe instead downcasts an FLL object to a nonexistent derived
// reader, which is undefined behavior even though its layout happens to match.
struct FllStateAccess : dsp::loop::FLL {
    static float frequency(const dsp::loop::FLL& loop) {
        return (loop.*&FllStateAccess::pcl).freq;
    }
};
struct DemodStateAccess : dsp::demod::PI4DQPSK {
    static void seed_error_hz(dsp::demod::PI4DQPSK& demod, double residual) {
        (demod.*&DemodStateAccess::fll).force_set_freq(residual * (2 * M_PI) / VFO_RATE);
    }
    static double error_hz(const dsp::demod::PI4DQPSK& demod) {
        return FllStateAccess::frequency(demod.*&DemodStateAccess::fll) * VFO_RATE / (2 * M_PI);
    }
};

struct PendingGrant {
    bool valid = false;
    int usage = -1, encr = -1, speech = -1, e2ee = -1;
    uint32_t ssi = 0, issi = 0;
    double received = -100;
};
struct Monitor {
    tetra_mac_state mac{};
    tetra_display_state display{};
    tetra_crypto_state crypto{};
    tetra_rx_state rx{};
    double seconds = 0, last_sync = -100, last_voice = -100;
    std::array<double, 4> slot_seen{{-100, -100, -100, -100}};
    std::array<uint32_t, 4> grant_ssi{};
    std::array<int, 4> grant_usage{{-1, -1, -1, -1}}, grant_encr{{-1, -1, -1, -1}};
    std::array<PendingGrant, 4> pending_grants{};
    uint64_t frames = 0, crc_errors = 0, sync_bursts = 0;
    uint64_t signalling_blocks = 0, sysinfo_pdus = 0, resource_pdus = 0, allocation_pdus = 0;
    double last_sysinfo = -100;
    uint32_t sysinfo_downlink_hz = 0;
    double frequency_error_hz = 0;
    int selected = 0;
    bool good_voice = false;
    bool reset_codec = true;
    bool classified = false;
    uint16_t mcc = 0, mnc = 0;
    uint8_t cc = 0;
    int codec_slot = 0, codec_usage = -1;
    uint32_t codec_ssi = 0, codec_issi = 0, carrier_hz = 0;
    int output = -1;
} monitor;

void write_all(int fd, const void* ptr, size_t len) {
    const char* p = static_cast<const char*>(ptr);
    while (len) {
        ssize_t n = write(fd, p, len);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) throw std::runtime_error("output pipe closed");
        p += n;
        len -= n;
    }
}

// HGT1, type (J=JSON, A=PCM16LE/8000 Hz), uint32 LE byte length.
void packet(char type, const void* data, uint32_t len) {
    uint8_t header[9] = {'H', 'G', 'T', '1', uint8_t(type),
        uint8_t(len), uint8_t(len >> 8), uint8_t(len >> 16), uint8_t(len >> 24)};
    write_all(monitor.output, header, sizeof header);
    write_all(monitor.output, data, len);
}

bool synced() {
    return monitor.classified && monitor.rx.state == RX_S_LOCKED &&
        monitor.seconds - monitor.last_sync <= SYNC_AGE;
}

void clear_classification() {
    auto& m = monitor;
    m.selected = m.mac.listen_timeslot = 0;
    m.good_voice = false;
    m.reset_codec = true;
    m.classified = false;
    m.last_sync = m.last_voice = -100;
    m.last_sysinfo = -100;
    m.sysinfo_downlink_hz = 0;
    for (int i = 0; i < 4; ++i) {
        m.display.slot_encr[i] = m.display.slot_speech[i] = m.display.slot_e2ee[i] = -1;
        m.display.slot_ssi[i] = m.display.slot_issi[i] = m.display.slot_control_hz[i] = 0;
        m.mac.last_dl_usage[i] = m.mac.last_traffic_usage[i] = -1;
        m.slot_seen[i] = -100;
        m.grant_ssi[i] = 0;
        m.grant_usage[i] = m.grant_encr[i] = -1;
        m.pending_grants[i] = {};
    }
    for (int i = 0; i < FRAGSLOT_NR_SLOTS; ++i) {
        free(m.mac.fragslots[i].msgb);
        memset(&m.mac.fragslots[i], 0, sizeof(fragslot));
    }
}

void status() {
    auto& m = monitor;
    bool sync = synced();
    char json[1024];
    char cells[120] = "\"mcc\":null,\"mnc\":null,\"colour_code\":null";
    if (sync) snprintf(cells, sizeof cells, "\"mcc\":%u,\"mnc\":%u,\"colour_code\":%u",
        m.mac.cell_mcc, m.mac.cell_mnc, m.mac.cell_cc);
    std::string slots;
    for (int i = 0; i < 4; ++i) {
        if (i) slots += ',';
        int encr = m.display.slot_encr[i];
        bool recent = sync && m.seconds - m.slot_seen[i] <= SYNC_AGE;
        slots += !recent || encr < 0 ? "null" : encr ? "true" : "false";
    }
    int slot = sync ? m.selected : 0;
    char selected[20] = "null";
    if (slot) snprintf(selected, sizeof selected, "%d", slot);
    const char* encr = slot && m.display.slot_encr[slot - 1] >= 0
        ? (m.display.slot_encr[slot - 1] ? "true" : "false") : "null";
    char frequency_error[32] = "null";
    if (sync && std::isfinite(m.frequency_error_hz) && fabs(m.frequency_error_hz) <= 18000)
        snprintf(frequency_error, sizeof frequency_error, "%.1f", m.frequency_error_hz);
    char sysinfo_downlink[20] = "null";
    if (sync && m.sysinfo_downlink_hz && m.seconds - m.last_sysinfo <= SYNC_AGE)
        snprintf(sysinfo_downlink, sizeof sysinfo_downlink, "%u", m.sysinfo_downlink_hz);
    int n = snprintf(json, sizeof json,
        "{\"version\":1,\"sync\":%s,\"frames\":%llu,\"crc_errors\":%llu,%s,"
        "\"slot\":%s,\"encrypted\":%s,\"slot_encryption\":[%s],"
        "\"frequency_error_hz\":%s,\"sync_bursts\":%llu,"
        "\"signalling_blocks\":%llu,\"sysinfo_pdus\":%llu,\"resource_pdus\":%llu,"
        "\"allocation_pdus\":%llu,\"sysinfo_downlink_hz\":%s}",
        sync ? "true" : "false", (unsigned long long)m.frames,
        (unsigned long long)m.crc_errors, cells, selected, encr, slots.c_str(),
        frequency_error, (unsigned long long)m.sync_bursts,
        (unsigned long long)m.signalling_blocks, (unsigned long long)m.sysinfo_pdus,
        (unsigned long long)m.resource_pdus, (unsigned long long)m.allocation_pdus,
        sysinfo_downlink);
    packet('J', json, n);
}

void on_event(void*, const tetra_mac_event* ev) {
    auto& m = monitor;
    if (ev->tn < 1 || ev->tn > 4) return;
    int i = ev->tn - 1;
    if (ev->kind == TETRA_EV_SLOT && ev->dl_usage <= 3) {
        // An idle/control AACH ends the old traffic association even if the
        // next call reuses its usage marker. Upstream remembers that marker
        // across idle slots, which would otherwise retain clear-call state.
        // A fresh grant for a different future usage may span this transition.
        if (m.pending_grants[i].usage == m.mac.last_traffic_usage[i])
            m.pending_grants[i] = {};
        m.display.slot_encr[i] = m.display.slot_speech[i] = m.display.slot_e2ee[i] = -1;
        m.display.slot_ssi[i] = m.display.slot_issi[i] = m.display.slot_control_hz[i] = 0;
        m.mac.last_traffic_usage[i] = -1;
        m.slot_seen[i] = -100;
        m.grant_ssi[i] = 0;
        m.grant_usage[i] = m.grant_encr[i] = -1;
        if (m.selected == ev->tn) {
            m.selected = m.mac.listen_timeslot = 0;
            m.good_voice = false;
            m.reset_codec = true;
        }
    }
    if (ev->kind == TETRA_EV_SLOT && ev->dl_usage > 3) {
        // AACH clears the old classification when a traffic usage starts. A
        // grant received on another slot before that AACH still describes the
        // new call. Restore it once, only with a fresh matching usage marker.
        const auto grant = m.pending_grants[i];
        m.pending_grants[i] = {};
        if (synced() && grant.valid && grant.usage == ev->dl_usage &&
            m.seconds - grant.received <= SYNC_AGE) {
            m.display.slot_encr[i] = grant.encr;
            m.display.slot_speech[i] = grant.speech;
            m.display.slot_e2ee[i] = grant.e2ee;
            m.display.slot_ssi[i] = grant.ssi;
            m.display.slot_issi[i] = grant.issi;
            m.display.slot_control_hz[i] = m.carrier_hz;
            m.slot_seen[i] = grant.received;
            m.grant_ssi[i] = grant.ssi;
            m.grant_usage[i] = grant.usage;
            m.grant_encr[i] = grant.encr;
        }
    }
    if (ev->kind == TETRA_EV_RESOURCE) {
        // Upstream emits these for decoded, non-null/non-dummy addresses.
        // Count the PDU once, including allocations away from this carrier;
        // a bitmap covering several slots is still one allocation PDU.
        ++m.resource_pdus;
        if (ev->alloc_type >= 0 && ev->alloc_tn_mask) ++m.allocation_pdus;
        auto stamp = [&](int slot, bool allocated) {
            m.slot_seen[slot] = m.seconds;
            // The upstream no-allocation branch only stamps an unknown slot.
            // Keep our previous context separately because an allocation may
            // already have overwritten the display state before this callback.
            bool changed = (ev->ssi && m.grant_ssi[slot] && ev->ssi != m.grant_ssi[slot]) ||
                (ev->usage_marker > 3 && m.grant_usage[slot] > 3 && ev->usage_marker != m.grant_usage[slot]) ||
                (ev->encr >= 0 && m.grant_encr[slot] >= 0 && ev->encr != m.grant_encr[slot]);
            if (changed || ev->encr > 0)
                m.display.slot_speech[slot] = m.display.slot_e2ee[slot] = -1;
            if (ev->encr >= 0) {
                m.display.slot_encr[slot] = ev->encr;
                m.grant_encr[slot] = ev->encr;
            }
            // Explicit data/E2EE evidence must also revoke previous clear voice.
            if (ev->speech >= 0) m.display.slot_speech[slot] = ev->speech;
            if (ev->e2ee >= 0) m.display.slot_e2ee[slot] = ev->e2ee;
            if (ev->ssi) m.display.slot_ssi[slot] = m.grant_ssi[slot] = ev->ssi;
            if (ev->usage_marker > 3) m.grant_usage[slot] = ev->usage_marker;
            if (ev->issi) m.display.slot_issi[slot] = ev->issi;
            bool clear_speech = m.display.slot_encr[slot] == 0 &&
                m.display.slot_speech[slot] == 1 && m.display.slot_e2ee[slot] == 0;
            if (m.selected == slot + 1 && (changed || !clear_speech)) {
                m.selected = m.mac.listen_timeslot = 0;
                m.good_voice = false;
                m.reset_codec = true;
            }
            // Never infer an association from a carrier or slot number alone.
            // Missing service fields stay missing even if this slot was clear.
            m.pending_grants[slot] = {};
            if (allocated && ev->usage_marker > 3) {
                m.pending_grants[slot] = {true, ev->usage_marker, ev->encr,
                    ev->speech, ev->e2ee, ev->ssi, ev->issi, m.seconds};
            }
            if (allocated && (ev->usage_marker <= 3 ||
                              m.mac.last_dl_usage[slot] != ev->usage_marker)) {
                // Upstream has already stamped this allocation onto the slot.
                // A grant for a future usage must not authorize the currently
                // active call; wait for its matching AACH before using it.
                m.display.slot_encr[slot] = m.display.slot_speech[slot] = m.display.slot_e2ee[slot] = -1;
                m.display.slot_ssi[slot] = m.display.slot_issi[slot] = m.display.slot_control_hz[slot] = 0;
                if (m.selected == slot + 1) {
                    m.selected = m.mac.listen_timeslot = 0;
                    m.good_voice = false;
                    m.reset_codec = true;
                }
            }
        };
        if (ev->alloc_tn_mask && (!ev->alloc_hz || !m.carrier_hz || ev->alloc_hz == m.carrier_hz)) {
            for (int slot = 0; slot < 4; ++slot)
                if (ev->alloc_tn_mask & (8 >> slot)) stamp(slot, true);
        } else if (ev->alloc_type < 0) {
            stamp(i, false);
        }
    }
    if (ev->kind != TETRA_EV_VOICE) return;
    m.pending_grants[i] = {};
    m.good_voice = false;
    // Decode only speech explicitly marked clear at both layers. The native
    // callback reports voice only after the traffic frame CRC passes.
    if (!synced() || ev->encr != 0 || m.display.slot_speech[i] != 1 ||
        m.display.slot_e2ee[i] != 0 || (m.selected && m.selected != ev->tn)) return;
    m.selected = ev->tn;
    m.mac.listen_timeslot = ev->tn;
    m.slot_seen[i] = m.last_voice = m.seconds;
    m.good_voice = true;
    ++m.frames;
}

void on_voice(void*, int count, int16_t* pcm) {
    if (!monitor.good_voice) return; // Never emit failed or unclassified frames.
    monitor.good_voice = false;
    std::vector<uint8_t> bytes(count * 2);
    for (int i = 0; i < count; ++i) {
        bytes[2 * i] = uint8_t(pcm[i]);
        bytes[2 * i + 1] = uint8_t(uint16_t(pcm[i]) >> 8);
    }
    packet('A', bytes.data(), bytes.size());
}

void init_mac() {
    auto& m = monitor;
    tetra_mac_state_init(&m.mac);
    tetra_crypto_state_init(&m.crypto);
    m.mac.tcs = &m.crypto;
    m.mac.t_display_st = &m.display;
    m.mac.fragslots = static_cast<fragslot*>(calloc(FRAGSLOT_NR_SLOTS, sizeof(fragslot)));
    if (!m.mac.fragslots) throw std::bad_alloc();
    for (int i = 0; i < 4; ++i) {
        m.display.slot_encr[i] = m.display.slot_speech[i] = m.display.slot_e2ee[i] = -1;
    }
    m.mac.clear_only = true;
    m.mac.own_carrier_hz = m.carrier_hz;
    m.mac.event_cb = on_event;
    m.mac.put_voice_data = on_voice;
    m.rx.burst_cb_priv = &m.mac;
    tetra_codec_init_once();
}
}

extern "C" int upper_mac_prim_recv(struct osmo_prim_hdr* op, void* priv) {
    if (op->sap != TETRA_SAP_TMV || op->primitive != PRIM_TMV_UNITDATA ||
        op->operation != PRIM_OP_INDICATION)
        return hog_original_upper_mac_prim_recv(op, priv);
    auto* prim = reinterpret_cast<tetra_tmvsap_prim*>(op);
    const auto& u = prim->u.unitdata;
    auto* msg = op->msg;
    bool signalling = u.lchan == TETRA_LC_BNCH || u.lchan == TETRA_LC_UNKNOWN ||
        u.lchan == TETRA_LC_SCH_F;
    // The pinned lower MAC advances l1h/head for each packed PDU but keeps
    // data at the original block start. A shared CRC is one block of evidence.
    bool first_pdu = msg->l1h == msg->data;
    auto remaining = msgb_l1len(msg);
    bool broadcast = signalling && u.crc_ok && remaining >= 2 &&
        bits_to_uint(msg->l1h, 2) == TETRA_PDU_T_BROADCAST;
    bool sysinfo = broadcast && remaining >= 124 &&
        bits_to_uint(msg->l1h + 2, 2) == TETRA_MAC_BC_SYSINFO;
    // AACH uses Reed-Muller rather than this CRC; do not count it as evidence.
    if (first_pdu && u.lchan != TETRA_LC_AACH) {
        if (!u.crc_ok) ++monitor.crc_errors;
        else if (u.lchan == TETRA_LC_BSCH) {
            auto& m = monitor;
            ++m.sync_bursts;
            if (!m.classified || m.mcc != m.mac.cell_mcc || m.mnc != m.mac.cell_mnc ||
                m.cc != m.mac.cell_cc || m.seconds - m.last_sync > SYNC_AGE)
                clear_classification();
            m.mcc = m.mac.cell_mcc;
            m.mnc = m.mac.cell_mnc;
            m.cc = m.mac.cell_cc;
            m.classified = true;
            m.last_sync = m.seconds;
        }
        else if (signalling) ++monitor.signalling_blocks;
    }
    // Upstream treats every broadcast as a complete SYSINFO, overwriting the
    // frequency context used by later allocations. Unsupported subtypes and
    // truncated PDUs must not reach it; the enclosing CRC block still counts.
    if (signalling && u.crc_ok && (remaining < 2 || (broadcast && !sysinfo)))
        return -1;
    int result = hog_original_upper_mac_prim_recv(op, priv);
    if (sysinfo) {
        // The upstream SYSINFO event only reports frequency changes. Count
        // every complete CRC-valid subtype-0 PDU and refresh its lifetime.
        ++monitor.sysinfo_pdus;
        monitor.last_sysinfo = monitor.seconds;
        monitor.sysinfo_downlink_hz = monitor.display.dl_freq > 0 ? monitor.display.dl_freq : 0;
    }
    return result;
}

extern "C" void tetra_codec_begin(struct tetra_mac_state* mac, int tn, int usage) {
    // Upstream locks the global ETSI codec here; its caller unlocks after PCM.
    hog_original_tetra_codec_begin(mac, tn, usage);
    auto& m = monitor;
    uint32_t ssi = m.display.slot_ssi[tn - 1], issi = m.display.slot_issi[tn - 1];
    if (m.reset_codec || m.codec_slot != tn || m.codec_usage != usage ||
        m.codec_ssi != ssi || m.codec_issi != issi) {
        Init_Decod_Tetra();
        Init_Rcpc_Decoding();
        mac->codec_first_pass = true;
        mac->codec_tn = tn;
        mac->codec_usage = usage;
        mac->codec_frame = 0;
        m.reset_codec = false;
        m.codec_slot = tn;
        m.codec_usage = usage;
        m.codec_ssi = ssi;
        m.codec_issi = issi;
    }
}

int main(int argc, char** argv) {
    if (argc == 2 && !strcmp(argv[1], "--version")) {
        puts("hog-tetra-rx protocol 1; sdr-tetra-analyzer eb55fb187db47c96746ce7ef386f2d568cbd8cfe");
        return 0;
    }
    if ((argc != 3 && argc != 5) || strcmp(argv[1], "--offset-hz") ||
        (argc == 5 && strcmp(argv[3], "--carrier-hz"))) {
        fputs("usage: hog-tetra-rx --offset-hz HZ [--carrier-hz HZ] < signed-8-bit-iq\n", stderr);
        return 2;
    }
    char* end = nullptr;
    double offset = strtod(argv[2], &end);
    if (!end || *end || !std::isfinite(offset) || fabs(offset) > RATE / 2 - 30000) {
        fputs("invalid channel offset\n", stderr);
        return 2;
    }
    if (argc == 5) {
        unsigned long carrier = strtoul(argv[4], &end, 10);
        if (!end || *end || carrier < 29050000 || carrier > 1740000000) {
            fputs("invalid carrier frequency\n", stderr);
            return 2;
        }
        monitor.carrier_hz = uint32_t(carrier);
    }
    try {
        monitor.output = dup(STDOUT_FILENO);
        if (monitor.output < 0) throw std::runtime_error("cannot open output pipe");
        // Third-party diagnostic printf calls must never corrupt the protocol.
        if (dup2(STDERR_FILENO, STDOUT_FILENO) < 0) throw std::runtime_error("cannot redirect diagnostics");
        setenv("TETRA_EVENT_LOG", "/dev/null", 1);
        init_mac();
        dsp::channel::RxVFO vfo;
        int saved = quiet_begin();
        vfo.init(nullptr, RATE, VFO_RATE, VFO_BW, offset);
        quiet_end(saved);
        DemodChain chain;
        chain.init();
        chain.demod.setFllBandwidth(ACQUIRE_FLL_BW);
        auto* in = dsp::buffer::alloc<dsp::complex_t>(BLOCK);
        auto* channel = dsp::buffer::alloc<dsp::complex_t>(BLOCK);
        auto* syms = dsp::buffer::alloc<dsp::complex_t>(BLOCK);
        auto* dibits = dsp::buffer::alloc<uint8_t>(BLOCK);
        auto* bits = dsp::buffer::alloc<uint8_t>(2 * BLOCK);
        std::array<int8_t, 2 * BLOCK> raw{};
        status();
        uint64_t total = 0, reported = 0;
        bool silent = false;
        bool tracking = false;
        double last_locked = 0, last_dsp_reset = 0;
        double coarse_hz = 0;
        int edge_blocks = 0;
        auto reset_dsp = [&](double estimate) {
            clear_classification();
            coarse_hz = std::abs(estimate) < 3000 ? 0 :
                std::clamp(estimate, -MAX_COARSE_HZ, MAX_COARSE_HZ);
            edge_blocks = 0;
            vfo.setOffset(offset + coarse_hz);
            vfo.reset();
            chain.demod.reset();
            if (coarse_hz) {
                double residual = std::clamp(estimate - coarse_hz,
                    -MAX_RESIDUAL_SEED_HZ, MAX_RESIDUAL_SEED_HZ);
                DemodStateAccess::seed_error_hz(chain.demod, residual);
            }
            chain.demod.setFllBandwidth(coarse_hz ? SEEDED_FLL_BW : ACQUIRE_FLL_BW);
            tracking = false;
            monitor.rx = {};
            monitor.rx.burst_cb_priv = &monitor.mac;
            last_dsp_reset = monitor.seconds;
        };
        while (true) {
            size_t got = 0;
            while (got < raw.size()) {
                ssize_t n = read(STDIN_FILENO, raw.data() + got, raw.size() - got);
                if (n < 0 && errno == EINTR) continue;
                if (n < 0) throw std::runtime_error("I/Q read failed");
                if (!n) break;
                got += n;
            }
            if (!got) break;
            if (got % 2) throw std::runtime_error("incomplete I/Q sample");
            int n = got / 2;
            total += n;
            monitor.seconds = total / RATE;
            bool zero = std::all_of(raw.begin(), raw.begin() + got, [](int8_t value) { return value == 0; });
            if (zero) {
                // The upstream fast AGC can retain invalid state after a long
                // exact-zero input. Such blocks carry no RF evidence; reset
                // once and wait for real samples instead of feeding them to it.
                if (!silent) reset_dsp(0);
                silent = true;
                if (total - reported >= RATE / 10) {
                    status();
                    reported = total;
                }
                continue;
            }
            silent = false;
            // Noise can drive the timing/FLL loops to their limits too. Give
            // fresh acquisition a bounded retry interval while preserving the
            // decoder counters; an apparent training sequence is not a lock.
            if (monitor.selected && monitor.seconds - monitor.last_voice > 1.0) {
                monitor.selected = monitor.mac.listen_timeslot = 0;
                monitor.good_voice = false;
                monitor.reset_codec = true;
            }
            for (int i = 0; i < n; ++i) in[i] = {raw[2 * i] / 128.0f, raw[2 * i + 1] / 128.0f};
            int count = vfo.process(n, in, channel);
            bool retry = monitor.seconds - std::max(last_locked, last_dsp_reset) > 1.0;
            if (!synced() && (coarse_hz == 0 || retry)) {
                double estimate = coarse_offset(channel, count, coarse_hz);
                // Three consecutive blocks requesting the full VFO correction in
                // one direction justify shifting early (~41 ms at 2.4 MS/s).
                // Otherwise give the fine loop its normal acquisition time.
                if (estimate >= MAX_COARSE_HZ) edge_blocks = std::max(0, edge_blocks) + 1;
                else if (estimate <= -MAX_COARSE_HZ) edge_blocks = std::min(0, edge_blocks) - 1;
                else edge_blocks = 0;
                if (retry || std::abs(edge_blocks) >= 3) {
                    reset_dsp(estimate);
                    continue; // This block came through the previous filters.
                }
            }
            int nb = chain.process(count, channel, syms, dibits, bits);
            for (int off = 0; off < nb; off += 510) {
                tetra_burst_sync_in(&monitor.rx, bits + off, std::min(510, nb - off));
                if (monitor.classified && !synced()) clear_classification();
            }
            if (synced()) {
                last_locked = monitor.seconds;
                edge_blocks = 0;
            }
            monitor.frequency_error_hz = coarse_hz + DemodStateAccess::error_hz(chain.demod);
            if (synced() != tracking) {
                tracking = synced();
                chain.demod.setFllBandwidth(tracking ? TRACK_FLL_BW : ACQUIRE_FLL_BW);
            }
            if (total - reported >= RATE / 10) {
                status();
                reported = total;
            }
        }
        status();
        return 0;
    } catch (const std::exception& exc) {
        fprintf(stderr, "hog-tetra-rx: %s\n", exc.what());
        return 1;
    }
}
