// SPDX-License-Identifier: GPL-3.0-or-later
// Pipe-only bridge to dump1090-gg's European traffic demodulators.
// Each block starts with the latest local reference (two native doubles).
// It never opens a radio, a configuration file or a network connection.
#include <array>
#include <cmath>
#include <set>
#include <cstdio>
#include <cstring>
#include "flarm_demod.h"
#include "p3i_demod.h"

// dump1090-gg supplies the sync and LDPC checks. Its position parser assumes
// unwhitened bytes. OGN1 whitens the four position words in pairs before FEC.
// Layout and units follow pjalocha/esp32-ogn-tracker, ogn1.h and ognconv.h.
static void dewhiten(uint32_t &a, uint32_t &b) {
    constexpr uint32_t delta = 0x9e3779b9;
    for (uint32_t round = 8; round; --round) {
        const uint32_t sum = delta * round;
        b -= (a << 4) ^ (a + sum) ^ (a >> 5);
        a -= (b << 4) ^ (b + sum) ^ (b >> 5);
    }
}

static unsigned expand(unsigned code, unsigned bits) {
    const unsigned step = 1u << bits;
    const unsigned factor = 1u << (code >> bits);
    return (factor - 1) * step + factor * (code % step) + factor / 2;
}

static double coordinate(uint32_t word, int scale) {
    const int value = static_cast<int>((word & 0xffffff) ^ 0x800000) - 0x800000;
    return (value + 0.5) * scale / 600000.0;
}

// Both sync detectors can deliver the same codeword within one input block.
static std::set<std::array<uint32_t, 5>> seen;

bool ogntp_decode_packet(const uint8_t *data, double lat, double lon, ogntp_message_t *msg) {
    std::array<uint32_t, 5> words{};
    for (unsigned i = 0; i < 20; ++i)
        words[i / 4] |= static_cast<uint32_t>(data[i]) << (8 * (i % 4));
    auto &[header, north, east, motion, heading] = words;
    // Ignore encrypted, non-position and bad parity packets.
    if ((header & 0x44000000) || __builtin_parity(header & 0x0fffffff)) return false;
    dewhiten(north, east);
    dewhiten(motion, heading);
    if ((heading & (1u << 19)) || !(north >> 30)) return false;  // stealth or no fix
    *msg = {};
    msg->latitude = coordinate(north, 8);
    msg->longitude = coordinate(east, 16);
    if (std::abs(msg->latitude - lat) > 3 || std::abs(msg->longitude - lon) > 6 ||
        !seen.insert(words).second) return false;
    msg->addr = header & 0xffffff;
    msg->addr_type = (header >> 24) & 3;
    msg->altitude = expand(motion & 0x3fff, 12);
    msg->speed = expand((motion >> 14) & 0x3ff, 8) * 0.1f;
    msg->course = (heading & 0x3ff) * (360.0f / 1024);
    msg->position_valid = msg->valid = 1;
    return true;
}

static void report(const char *source, unsigned addr, bool icao, double lat, double lon,
                   int metres, double knots, double course) {
    if (!addr || addr >= 0xffffff || !std::isfinite(lat) || !std::isfinite(lon) ||
        std::abs(lat) > 90 || std::abs(lon) > 180 || knots < 0 || knots > 900 ||
        course < 0 || course > 360) return;
    std::printf(R"({"hex":"%s%06X","type":"%s","lat":%.7f,"lon":%.7f,"alt_geom":%.0f,"gs":%.1f,"track":%.1f})" "\n",
                icao ? "" : "~", addr, source, lat, lon, metres / 0.3048, knots, course);
    std::fflush(stdout);
}

template <class Message>
static void position(const char *source, const Message *m) {
    report(source, m->addr, m->addr_type == 1, m->latitude, m->longitude,
           m->altitude, m->speed * 3600.0 / 1852, m->course);
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    flarm_state *glider = nullptr;
    p3i_demod_state *pilot = nullptr;
    if (std::strcmp(argv[1], "glider") == 0) {
        flarm_demod_config_t cfg{};
        cfg.center_freq = 868300000;
        cfg.sample_rate = 1000000;
        cfg.callback = [](const flarm_message_t *m, void *) {
            if (m->valid && !m->header_only && !m->stealth && !m->no_track)
                position("flarm", m);
        };
        cfg.ogntp_callback = [](const ogntp_message_t *m, void *) {
            if (m->valid && m->position_valid && !m->stealth && !m->encrypted)
                position("ogntp", m);
        };
        cfg.adsl_callback = [](const adsl_message_t *m, void *) {
            if (m->valid) position("adsl", m);
        };
        glider = flarm_demod_create(&cfg);
    } else if (std::strcmp(argv[1], "p3i") == 0) {
        p3i_demod_config_t cfg{};
        cfg.center_freq = 869400000;
        cfg.sample_rate = 1152000;  // 30 samples per bit
        cfg.callback = [](const p3i_message_t *m, void *) {
            if (m->valid) report("p3i", m->addr, false, m->latitude, m->longitude,
                                 m->altitude, m->speed, m->course);
        };
        pilot = p3i_demod_create(&cfg);
    }
    if (!glider && !pilot) return 2;
    uint8_t iq[2 * 131072];
    double rx[2];
    while (std::fread(rx, sizeof rx, 1, stdin) && std::fread(iq, sizeof iq, 1, stdin)) {
        if (pilot) p3i_demod_process(pilot, iq, sizeof iq);
        if (glider && std::abs(rx[0]) <= 90 && std::abs(rx[1]) <= 180) {
            seen.clear();
            flarm_demod_set_position(glider, rx[0], rx[1], 0);
            flarm_demod_process(glider, iq, sizeof iq);
        }
    }
    if (pilot) p3i_demod_destroy(pilot);
    if (glider) flarm_demod_destroy(glider);
    return std::ferror(stdin) ? 1 : 0;
}
