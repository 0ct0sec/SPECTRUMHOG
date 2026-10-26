/* SPDX-License-Identifier: GPL-3.0-or-later
 * Exercise the production HOG command header against a small driver mock. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef int esp_err_t;
typedef int wifi_band_mode_t;
enum { ESP_OK, ESP_FAIL, ESP_ERR_NO_MEM };
enum { WIFI_MODE_NULL, WIFI_MODE_STA };
enum { WIFI_BAND_MODE_2G_ONLY = 1, WIFI_BAND_MODE_5G_ONLY, WIFI_BAND_MODE_AUTO };
enum { WIFI_BW20, WIFI_BW40, WIFI_BW80, WIFI_BW160, WIFI_BW80_BW80 };
enum { WIFI_SCAN_TYPE_PASSIVE = 1, WIFI_SECOND_CHAN_NONE, GPIO_MODE_OUTPUT, MALLOC_CAP_8BIT };
typedef struct { uint64_t pin_bit_mask; int mode; } gpio_config_t;
typedef struct {
    uint8_t channel;
    bool show_hidden;
    int scan_type;
    struct { unsigned passive; } scan_time;
} wifi_scan_config_t;
typedef struct {
    uint8_t bssid[6];
    uint8_t primary;
    int8_t rssi;
    int bandwidth;
    uint8_t ssid[33];
} wifi_ap_record_t;

static bool rx_ready;
static int failure, scan_calls, clear_calls, stop_calls, gpio_level;
static int last_mode, last_band, scan_band, last_channel;
static bool promiscuous;
static wifi_scan_config_t last_scan;
static wifi_ap_record_t records[3];
static uint16_t record_count;
static char output[4096];
static int64_t clock_us;

static esp_err_t gpio_config(const gpio_config_t *cfg) {
    assert(cfg->pin_bit_mask == (1ull << 27));
    assert(cfg->mode == GPIO_MODE_OUTPUT);
    return ESP_OK;
}
static esp_err_t gpio_set_level(unsigned gpio, int level) {
    assert(gpio == 27);
    gpio_level = level;
    return ESP_OK;
}
static size_t heap_caps_get_free_size(unsigned caps) { assert(caps == MALLOC_CAP_8BIT); return 123456; }
static size_t heap_caps_get_minimum_free_size(unsigned caps) { assert(caps == MALLOC_CAP_8BIT); return 98765; }
static size_t heap_caps_get_largest_free_block(unsigned caps) { assert(caps == MALLOC_CAP_8BIT); return 65536; }
static void *heap_caps_calloc(size_t n, size_t size, unsigned caps) {
    assert(caps == MALLOC_CAP_8BIT);
    return failure == 5 ? NULL : calloc(n, size);
}
static int64_t esp_timer_get_time(void) { clock_us += 1000; return clock_us; }
static const char *esp_err_to_name(esp_err_t err) { return err == ESP_ERR_NO_MEM ? "ESP_ERR_NO_MEM" : "ESP_FAIL"; }
static esp_err_t esp_wifi_set_mode(int mode) {
    last_mode = mode;
    return failure == 1 && mode == WIFI_MODE_STA ? ESP_FAIL : ESP_OK;
}
static esp_err_t esp_wifi_set_band_mode(wifi_band_mode_t band) {
    last_band = band;
    return failure == 2 && band != WIFI_BAND_MODE_AUTO ? ESP_FAIL : ESP_OK;
}
static esp_err_t esp_wifi_scan_start(const wifi_scan_config_t *cfg, bool block) {
    assert(block);
    last_scan = *cfg;
    scan_band = last_band;
    scan_calls++;
    return failure == 3 ? ESP_FAIL : ESP_OK;
}
static esp_err_t esp_wifi_scan_get_ap_num(uint16_t *n) { *n = record_count; return failure == 4 ? ESP_FAIL : ESP_OK; }
static esp_err_t esp_wifi_scan_get_ap_records(uint16_t *n, wifi_ap_record_t *dest) {
    assert(*n == record_count);
    memcpy(dest, records, *n * sizeof(*dest));
    return failure == 6 ? ESP_FAIL : ESP_OK;
}
static esp_err_t esp_wifi_scan_stop(void) { stop_calls++; return ESP_OK; }
static esp_err_t esp_wifi_clear_ap_list(void) { clear_calls++; return ESP_OK; }
static esp_err_t esp_wifi_set_promiscuous(bool value) { promiscuous = value; return ESP_OK; }
static esp_err_t esp_wifi_set_channel(unsigned channel, int second) {
    assert(second == WIFI_SECOND_CHAN_NONE);
    last_channel = channel;
    return ESP_OK;
}
static bool send_bytes(const char *data, size_t n) {
    if (failure == 7 && !strncmp(data, "SVA ", 4)) return false;
    size_t used = strlen(output);
    assert(used + n < sizeof(output));
    memcpy(output + used, data, n);
    output[used + n] = '\0';
    return true;
}
static void reply(const char *text) { (void)send_bytes(text, strlen(text)); }

#include "hog.h"

static void reset(void) {
    failure = scan_calls = clear_calls = stop_calls = 0;
    last_mode = last_band = scan_band = last_channel = -1;
    promiscuous = false;
    memset(&last_scan, 0, sizeof(last_scan));
    memset(records, 0, sizeof(records));
    record_count = 1;
    records[0].primary = 6;
    records[0].rssi = -42;
    records[0].bandwidth = WIFI_BW20;
    strcpy((char *)records[0].ssid, "test AP");
    output[0] = '\0';
    rx_ready = true;
    hog_led(false);
    clock_us = 123456789000LL;
}

static void assert_cleanup(bool led) {
    assert(stop_calls == 1);
    assert(clear_calls == 1);
    assert(last_mode == WIFI_MODE_NULL);
    assert(last_band == WIFI_BAND_MODE_AUTO);
    assert(promiscuous);
    assert(last_channel == 1);
    assert(!rx_ready);
    assert(hog_led_on == led);
    assert(gpio_level == (led ? 0 : 1));
}

static void test_survey_targets(void) {
    struct { const char *command; unsigned dwell, band, channel; } cases[] = {
        {"SURVEY 120 0", 120, WIFI_BAND_MODE_AUTO, 0},
        {"SURVEY 20 2 0", 20, WIFI_BAND_MODE_2G_ONLY, 0},
        {"SURVEY 1500 2 14", 1500, WIFI_BAND_MODE_2G_ONLY, 14},
        {"SURVEY 120 2 1", 120, WIFI_BAND_MODE_2G_ONLY, 1},
        {"SURVEY\t120 5 36  ", 120, WIFI_BAND_MODE_5G_ONLY, 36},
        {"SURVEY 120 5 64", 120, WIFI_BAND_MODE_5G_ONLY, 64},
        {"SURVEY 120 5 100", 120, WIFI_BAND_MODE_5G_ONLY, 100},
        {"SURVEY 120 5 144", 120, WIFI_BAND_MODE_5G_ONLY, 144},
        {"SURVEY 120 5 149", 120, WIFI_BAND_MODE_5G_ONLY, 149},
        {"SURVEY 120 5 177", 120, WIFI_BAND_MODE_5G_ONLY, 177},
    };
    for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        reset();
        hog_led(i % 2);
        assert(hog_command(cases[i].command));
        assert(scan_calls == 1);
        assert(last_scan.channel == cases[i].channel);
        assert(scan_band == (int)cases[i].band);
        assert(last_scan.scan_time.passive == cases[i].dwell);
        assert(last_scan.scan_type == WIFI_SCAN_TYPE_PASSIVE);
        assert(last_scan.show_hidden);
        assert(strstr(output, "SVA 00:00:00:00:00:00 2437 -42 20 test AP\n"));
        assert(strstr(output, "END SURVEY 1 1000\n"));
        assert_cleanup(i % 2);
    }
}

static void test_invalid_arguments(void) {
    const char *commands[] = {
        "SURVEY", "SURVEY 120", "SURVEY 120 2 6 extra", "SURVEY 120 2 6 0",
        "SURVEY 19 0", "SURVEY 1501 0", "SURVEY 120 3", "SURVEY -20 2",
        "SURVEY +20 2", "SURVEY 120x 2", "SURVEY 120 2junk", "SURVEY 120 2 -1",
        "SURVEY 4294967316 2", "SURVEY 99999999999999999999999999999 2",
        "SURVEY 120 0 6", "SURVEY 120 2 15", "SURVEY 120 5 14", "SURVEY 120 5 35",
        "SURVEY 120 5 37", "SURVEY 120 5 68", "SURVEY 120 5 96", "SURVEY 120 5 148",
        "SURVEY 120 5 150", "SURVEY 120 5 181", "SURVEY 120 2 256",
    };
    for (unsigned i = 0; i < sizeof(commands) / sizeof(commands[0]); i++) {
        reset();
        assert(hog_command(commands[i]));
        assert(!strcmp(output, "ERR survey_args\n"));
        assert(!scan_calls && !clear_calls && rx_ready);
    }
    assert(!hog_command("SURVEYOR 120 2"));
    assert(!hog_command("OTHER"));
}

static void test_failure_cleanup(void) {
    for (int stage = 1; stage <= 7; stage++) {
        for (int led = 0; led <= 1; led++) {
            reset();
            failure = stage;
            hog_led(led);
            assert(hog_command("SURVEY 120 2 6"));
            assert(strstr(output, "ERR survey_"));
            assert(!strstr(output, "END SURVEY"));
            assert_cleanup(led);
        }
    }
    reset();
    record_count = 0;
    assert(hog_command("SURVEY 120 2"));
    assert(!strcmp(output, "END SURVEY 0 1000\n"));
    assert_cleanup(false);
}

static void test_ssid_line_safety(void) {
    reset();
    record_count = 3;
    memcpy(records[0].ssid, "hello\nEND SURVEY\r\t\x1b\x7f", 21);
    memset(records[1].ssid, 'X', sizeof(records[1].ssid));
    assert(hog_command("SURVEY 120 2"));
    assert(strstr(output, "hello?END SURVEY????\n"));
    char full_name[34];
    memset(full_name, 'X', 32);
    full_name[32] = '\n';
    full_name[33] = '\0';
    assert(strstr(output, full_name));
    assert(strstr(output, "<hidden>\n"));
    unsigned lines = 0;
    for (const char *p = output; *p; p++) lines += *p == '\n';
    assert(lines == 4);
}

static void test_status_and_led(void) {
    reset();
    assert(hog_command("HOG?"));
    assert(!strcmp(output, "HOG 0.2.0 xiao-esp32c5 heap 123456 largest 65536\n"));
    output[0] = '\0';
    assert(hog_command("HOGSTAT?"));
    assert(!strcmp(output, "HOGSTAT uptime_ms 123456790 heap 123456 min_heap 98765 largest 65536 led 0\n"));
    output[0] = '\0';
    assert(hog_command("LED 1"));
    assert(!strcmp(output, "OK\n"));
    assert(hog_led_on && gpio_level == 0);
    output[0] = '\0';
    assert(hog_command("HOGSTAT?"));
    assert(strstr(output, " led 1\n"));
    const char *bad[] = {"LED", "LED 2", "LED -1", "LED +1", "LED 4294967297", "LED 1 extra"};
    for (unsigned i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        output[0] = '\0';
        assert(hog_command(bad[i]));
        assert(!strcmp(output, "ERR led_args\n"));
        assert(hog_led_on);
    }
    assert(hog_command("LED 0"));
    assert(!hog_led_on && gpio_level == 1);
    assert(strstr(HOG_CAPS, " SURVEYCHAN"));
    assert(strstr(HOG_CAPS, " HOGSTAT"));
}

int main(void) {
    test_survey_targets();
    test_invalid_arguments();
    test_failure_cleanup();
    test_ssid_line_safety();
    test_status_and_led();
    puts("PASS HOG survey, cleanup, SSID and diagnostics");
    return 0;
}
