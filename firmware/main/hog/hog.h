/* SPDX-License-Identifier: GPL-3.0-or-later
 * Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
 *
 * SPECTRUMHOG additions to the ESP32-C5 burst receiver. Included by
 * receiver.c after the ESPsoup extensions; everything is additive and
 * announced by the CAPS token "HOG".
 *
 *   HOG?                    -> "HOG <version> xiao-esp32c5 heap <free> largest <block>"
 *   HOGSTAT?                -> uptime, heap usage and current LED state
 *   SURVEY <ms> <band> [ch] -> one "SVA <bssid> <mhz> <rssi> <width> <ssid>" line per
 *                              access point found by a Wi-Fi driver scan (passive,
 *                              <ms> per channel; band 0 = both, 2 or 5), then
 *                              "END SURVEY <aps> <us>". The scan uses the normal
 *                              esp_wifi scan API; afterwards the receiver is retuned.
 *   LED <0|1>               -> drives the XIAO user LED (GPIO27, active low).
 */
#pragma once
#include <limits.h>
#include "driver/gpio.h"
#include "esp_heap_caps.h"

#define HOG_VERSION "0.2.0"
#define HOG_CAPS " HOG SURVEY SURVEYCHAN LED HOGSTAT"
#define HOG_LED_GPIO 27

static bool hog_led_ready;
static bool hog_led_on;

static void hog_led(bool on) {
    if (!hog_led_ready) {
        gpio_config_t io = {.pin_bit_mask = 1ull << HOG_LED_GPIO, .mode = GPIO_MODE_OUTPUT};
        gpio_config(&io);
        hog_led_ready = true;
    }
    gpio_set_level(HOG_LED_GPIO, on ? 0 : 1);   /* active low on the XIAO */
    hog_led_on = on;
}

static bool hog_survey_channel(unsigned band, unsigned channel) {
    if (!channel) return true;
    if (band == 2) return channel >= 1 && channel <= 14;
    if (band != 5) return false;
    return (channel >= 36 && channel <= 64 && channel % 4 == 0) ||
           (channel >= 100 && channel <= 144 && channel % 4 == 0) ||
           (channel >= 149 && channel <= 177 && (channel - 149) % 4 == 0);
}

/* SSIDs are at most 32 bytes, not trusted protocol text. Preserve UTF-8 bytes
 * but replace ASCII controls so one AP can never emit a second reply line. */
static void hog_ssid(char out[33], const uint8_t *ssid) {
    unsigned i = 0;
    while (i < 32 && ssid[i]) {
        uint8_t ch = ssid[i];
        out[i++] = ch < 32 || ch == 127 ? '?' : (char)ch;
    }
    out[i] = '\0';
}

static unsigned hog_chan_mhz(unsigned ch) {
    if (ch == 14) return 2484;
    if (ch <= 14) return 2407 + 5 * ch;
    return 5000 + 5 * ch;
}

static unsigned hog_width_mhz(const wifi_ap_record_t *r) {
    switch (r->bandwidth) {
        case WIFI_BW40: return 40;
        case WIFI_BW80: return 80;
        case WIFI_BW160: return 160;
        case WIFI_BW80_BW80: return 160;
        default: return 20;
    }
}

/* Passive scan through the Wi-Fi driver. The burst receiver leaves the driver
 * started in WIFI_MODE_NULL; a scan needs station mode, so the mode is
 * switched for the duration of the scan and restored afterwards. The SDR
 * tuning state is invalidated (rx_ready = false) so the next capture retunes. */
static bool hog_survey(unsigned dwell_ms, unsigned band, unsigned channel) {
    int64_t t0 = esp_timer_get_time();
    wifi_scan_config_t cfg = {
        .channel = channel,
        .show_hidden = true,
        .scan_type = WIFI_SCAN_TYPE_PASSIVE,
        .scan_time.passive = dwell_ms,
    };
    wifi_band_mode_t mode = band == 2 ? WIFI_BAND_MODE_2G_ONLY : band == 5 ? WIFI_BAND_MODE_5G_ONLY : WIFI_BAND_MODE_AUTO;
    bool led_before = hog_led_on;
    hog_led(true);
    esp_err_t e = esp_wifi_set_mode(WIFI_MODE_STA);
    if (e == ESP_OK) e = esp_wifi_set_band_mode(mode);
    if (e == ESP_OK) e = esp_wifi_scan_start(&cfg, true);
    uint16_t n = 0;
    if (e == ESP_OK) e = esp_wifi_scan_get_ap_num(&n);
    wifi_ap_record_t *recs = NULL;
    if (e == ESP_OK && n) {
        recs = heap_caps_calloc(n, sizeof(wifi_ap_record_t), MALLOC_CAP_8BIT);
        if (!recs) e = ESP_ERR_NO_MEM;
        else e = esp_wifi_scan_get_ap_records(&n, recs);
    }
    unsigned sent = 0;
    if (e == ESP_OK) {
        for (unsigned j = 0; j < n; j++) {
            const wifi_ap_record_t *r = &recs[j];
            char h[128], ssid[33];
            hog_ssid(ssid, r->ssid);
            snprintf(h, sizeof(h), "SVA %02x:%02x:%02x:%02x:%02x:%02x %u %d %u %s\n",
                     r->bssid[0], r->bssid[1], r->bssid[2], r->bssid[3], r->bssid[4], r->bssid[5],
                     hog_chan_mhz(r->primary), (int)r->rssi, hog_width_mhz(r),
                     ssid[0] ? ssid : "<hidden>");
            if (!send_bytes(h, strlen(h))) {
                e = ESP_FAIL;
                break;
            }
            sent++;
        }
    }
    free(recs);
    (void)esp_wifi_scan_stop();
    /* get_ap_records frees the driver's list on success. Explicitly clear it
     * as well for empty scans, allocation failures and errors retrieving it. */
    (void)esp_wifi_clear_ap_list();
    (void)esp_wifi_set_band_mode(WIFI_BAND_MODE_AUTO);
    (void)esp_wifi_set_mode(WIFI_MODE_NULL);
    (void)esp_wifi_set_promiscuous(true);
    (void)esp_wifi_set_channel(1, WIFI_SECOND_CHAN_NONE);
    rx_ready = false;
    hog_led(led_before);
    if (e != ESP_OK) {
        char h[64];
        snprintf(h, sizeof(h), "ERR survey_%s\n", esp_err_to_name(e));
        reply(h);
        return true;
    }
    char h[64];
    snprintf(h, sizeof(h), "END SURVEY %u %lld\n", sent, (long long)(esp_timer_get_time() - t0));
    reply(h);
    return true;
}

static const char *hog_space(const char *p) {
    while (*p == ' ' || *p == '\t') p++;
    return p;
}

/* Unlike scanf's %u, this rejects signs and integers that wrap on overflow. */
static bool hog_unsigned(const char **cursor, unsigned *out) {
    const char *p = hog_space(*cursor);
    if (*p < '0' || *p > '9') return false;
    unsigned value = 0;
    do {
        unsigned digit = (unsigned)(*p++ - '0');
        if (value > (UINT_MAX - digit) / 10) return false;
        value = value * 10 + digit;
    } while (*p >= '0' && *p <= '9');
    if (*p && *p != ' ' && *p != '\t') return false;
    *out = value;
    *cursor = hog_space(p);
    return true;
}

static bool hog_verb(const char *line, const char *verb, size_t n) {
    return !strncmp(line, verb, n) &&
           (!line[n] || line[n] == ' ' || line[n] == '\t');
}

static bool hog_command(const char *line) {
    unsigned a, b, channel = 0;
    if (!strcmp(line, "HOG?")) {
        char h[96];
        snprintf(h, sizeof(h), "HOG " HOG_VERSION " xiao-esp32c5 heap %u largest %u\n",
                 (unsigned)heap_caps_get_free_size(MALLOC_CAP_8BIT),
                 (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_8BIT));
        reply(h);
        return true;
    }
    if (!strcmp(line, "HOGSTAT?")) {
        char h[160];
        snprintf(h, sizeof(h), "HOGSTAT uptime_ms %llu heap %u min_heap %u largest %u led %u\n",
                 (unsigned long long)(esp_timer_get_time() / 1000),
                 (unsigned)heap_caps_get_free_size(MALLOC_CAP_8BIT),
                 (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_8BIT),
                 (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_8BIT),
                 hog_led_on ? 1u : 0u);
        reply(h);
        return true;
    }
    if (hog_verb(line, "LED", 3)) {
        const char *p = line + 3;
        if (!hog_unsigned(&p, &a) || *p || a > 1) {
            reply("ERR led_args\n");
            return true;
        }
        hog_led(a);
        reply("OK\n");
        return true;
    }
    if (hog_verb(line, "SURVEY", 6)) {
        const char *p = line + 6;
        if (!hog_unsigned(&p, &a) || !hog_unsigned(&p, &b) ||
            (*p && !hog_unsigned(&p, &channel)) || *p ||
            a < 20 || a > 1500 || (b != 0 && b != 2 && b != 5) ||
            !hog_survey_channel(b, channel)) {
            reply("ERR survey_args\n");
            return true;
        }
        return hog_survey(a, b, channel);
    }
    return false;
}
