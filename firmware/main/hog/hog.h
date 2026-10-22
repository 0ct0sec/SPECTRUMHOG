/* SPDX-License-Identifier: GPL-3.0-or-later
 * Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
 *
 * SPECTRUMHOG additions to the ESP32-C5 burst receiver. Included by
 * receiver.c after the ESPsoup extensions; everything is additive and
 * announced by the CAPS token "HOG".
 *
 *   HOG?                    -> "HOG <version> xiao-esp32c5 heap <free> largest <block>"
 *   SURVEY <ms> <band>      -> one "SVA <bssid> <mhz> <rssi> <width> <ssid>" line per
 *                              access point found by a Wi-Fi driver scan (passive,
 *                              <ms> per channel; band 0 = both, 2 or 5), then
 *                              "END SURVEY <aps> <us>". The scan uses the normal
 *                              esp_wifi scan API; afterwards the receiver is retuned.
 *   LED <0|1>               -> drives the XIAO user LED (GPIO27, active low).
 */
#pragma once
#include "driver/gpio.h"
#include "esp_heap_caps.h"

#define HOG_VERSION "0.1.0"
#define HOG_CAPS " HOG SURVEY LED"
#define HOG_LED_GPIO 27

static bool hog_led_ready;

static void hog_led(bool on) {
    if (!hog_led_ready) {
        gpio_config_t io = {.pin_bit_mask = 1ull << HOG_LED_GPIO, .mode = GPIO_MODE_OUTPUT};
        gpio_config(&io);
        hog_led_ready = true;
    }
    gpio_set_level(HOG_LED_GPIO, on ? 0 : 1);   /* active low on the XIAO */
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
static bool hog_survey(unsigned dwell_ms, unsigned band) {
    int64_t t0 = esp_timer_get_time();
    wifi_scan_config_t cfg = {
        .show_hidden = true,
        .scan_type = WIFI_SCAN_TYPE_PASSIVE,
        .scan_time.passive = dwell_ms,
    };
    wifi_band_mode_t mode = band == 2 ? WIFI_BAND_MODE_2G_ONLY : band == 5 ? WIFI_BAND_MODE_5G_ONLY : WIFI_BAND_MODE_AUTO;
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
            char h[128];
            snprintf(h, sizeof(h), "SVA %02x:%02x:%02x:%02x:%02x:%02x %u %d %u %s\n",
                     r->bssid[0], r->bssid[1], r->bssid[2], r->bssid[3], r->bssid[4], r->bssid[5],
                     hog_chan_mhz(r->primary), (int)r->rssi, hog_width_mhz(r),
                     r->ssid[0] ? (const char *)r->ssid : "<hidden>");
            if (!send_bytes(h, strlen(h))) break;
            sent++;
        }
    }
    free(recs);
    (void)esp_wifi_scan_stop();
    (void)esp_wifi_set_band_mode(WIFI_BAND_MODE_AUTO);
    (void)esp_wifi_set_mode(WIFI_MODE_NULL);
    (void)esp_wifi_set_promiscuous(true);
    (void)esp_wifi_set_channel(1, WIFI_SECOND_CHAN_NONE);
    rx_ready = false;
    hog_led(false);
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

static bool hog_command(const char *line) {
    unsigned a, b;
    char extra;
    if (!strcmp(line, "HOG?")) {
        char h[96];
        snprintf(h, sizeof(h), "HOG " HOG_VERSION " xiao-esp32c5 heap %u largest %u\n",
                 (unsigned)heap_caps_get_free_size(MALLOC_CAP_8BIT),
                 (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_8BIT));
        reply(h);
        return true;
    }
    if (sscanf(line, "LED %u %c", &a, &extra) == 1 && a <= 1) {
        hog_led(a);
        reply("OK\n");
        return true;
    }
    if (sscanf(line, "SURVEY %u %u %c", &a, &b, &extra) == 2) {
        if (a < 20 || a > 1500 || (b != 0 && b != 2 && b != 5)) {
            reply("ERR survey_args\n");
            return true;
        }
        return hog_survey(a, b);
    }
    return false;
}
