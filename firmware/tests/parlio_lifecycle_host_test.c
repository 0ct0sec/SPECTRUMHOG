/* SPDX-License-Identifier: GPL-3.0-or-later
 * Execute the production PARLIO lifecycle against a stateful mocked radio.
 * The Python runner extracts the real lifecycle declarations/functions;
 * the rest of the hardware-specific PARLIO implementation is not compiled. */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(test) do { if (!(test)) { \
    fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #test); exit(1); \
} } while (0)

typedef int esp_err_t;
typedef struct { uint32_t filter_mask; } wifi_promiscuous_filter_t;
#define ESP_OK 0
#define ESP_ERR_NO_MEM 0x101
#define ESP_FAIL (-1)
#define MALLOC_CAP_DMA 1
#define MALLOC_CAP_8BIT 2
#define ORIGINAL_FILTER UINT32_C(0xa5a55a5a)

static uint8_t bank1[65536];
#define PC_BANK1 bank1
static bool use_bank1, allocation_fails, filter_read_fails;
static bool modem_on, pins_routed, receiver_open;
static esp_err_t open_error, receive_error;
static wifi_promiscuous_filter_t active_filter;
static unsigned allocations, frees, receive_calls, filter_writes;
static void *live_allocation;
static int pc_lsb;
static unsigned pc_last_lsb, pc_last_peak;

static esp_err_t esp_wifi_get_promiscuous_filter(wifi_promiscuous_filter_t *out) {
    if (filter_read_fails) return ESP_FAIL;
    *out = active_filter;
    return ESP_OK;
}
static esp_err_t esp_wifi_set_promiscuous_filter(const wifi_promiscuous_filter_t *filter) {
    active_filter = *filter;
    filter_writes++;
    return ESP_OK;
}
static void dc_calibrate(void) {}
static unsigned pc_level(unsigned *peak) { *peak = 120; return 4; }
static bool pc_use_bank1(void) { return use_bank1; }
static void *heap_caps_aligned_alloc(size_t alignment, size_t n, unsigned caps) {
    CHECK(alignment == 64 && n > 0 && n <= sizeof(bank1));
    CHECK(caps == (MALLOC_CAP_DMA | MALLOC_CAP_8BIT));
    CHECK(!live_allocation);
    allocations++;
    if (allocation_fails) return NULL;
    live_allocation = malloc(n);
    CHECK(live_allocation);
    return live_allocation;
}
static void tracked_free(void *memory) {
    if (!memory) return;
    CHECK(memory == live_allocation && memory != bank1);
    free(memory);
    live_allocation = NULL;
    frees++;
}
static void pc_map_window(uint8_t *map, unsigned lsb) { memset(map, (int)lsb, 8); }
static void pc_modem_start(unsigned div) { CHECK(div == 0); modem_on = true; }
static void pc_route(const uint8_t *map) { CHECK(modem_on && map); pins_routed = true; }
static esp_err_t pc_open(unsigned rate, unsigned ring_size) {
    CHECK(modem_on && pins_routed && rate == 40000000 && ring_size <= sizeof(bank1));
    if (open_error) return open_error;
    receiver_open = true;
    return ESP_OK;
}
static esp_err_t pc_receive(uint8_t *ring, unsigned ring_size, bool continuous) {
    CHECK(receiver_open && ring && ring_size <= sizeof(bank1) && continuous);
    receive_calls++;
    return receive_error;
}
static void pc_close(void) { receiver_open = false; }
static void pc_unroute(void) { pins_routed = false; }
static void pc_modem_stop(void) { modem_on = false; }
static int64_t esp_timer_get_time(void) { static int64_t now; return ++now; }

#define free tracked_free
#include "parlio_lifecycle.inc"
#undef free

static void reset_fixture(void) {
    CHECK(!live_allocation && !modem_on && !pins_routed && !receiver_open);
    use_bank1 = allocation_fails = filter_read_fails = false;
    open_error = receive_error = ESP_OK;
    active_filter.filter_mask = ORIGINAL_FILTER;
    allocations = frees = receive_calls = filter_writes = 0;
    pc_lsb = -1;
}

static void check_idle(const pe_t *capture) {
    CHECK(active_filter.filter_mask == ORIGINAL_FILTER);
    CHECK(!capture->ring && !live_allocation);
    CHECK(!modem_on && !pins_routed && !receiver_open);
}

static void allocation_failure(void) {
    reset_fixture();
    allocation_fails = true;
    pe_t capture;
    CHECK(pe_start(&capture) == ESP_ERR_NO_MEM);
    check_idle(&capture);
    CHECK(allocations == 1 && frees == 0 && receive_calls == 0);

    /* A subsequent request on the same running firmware must still save and
     * restore the original driver filter, rather than permanently saving 0. */
    allocation_fails = false;
    CHECK(pe_start(&capture) == ESP_OK);
    CHECK(active_filter.filter_mask == 0);
    pe_stop(&capture);
    check_idle(&capture);
}

static void filter_read_failure(void) {
    reset_fixture();
    filter_read_fails = true;
    pe_t capture;
    CHECK(pe_start(&capture) == ESP_OK);
    CHECK(active_filter.filter_mask == ORIGINAL_FILTER);
    pe_stop(&capture);
    check_idle(&capture);
    CHECK(filter_writes == 0);

    filter_read_fails = false;
    CHECK(pe_start(&capture) == ESP_OK);
    CHECK(active_filter.filter_mask == 0);
    pe_stop(&capture);
    check_idle(&capture);
}

static void start_failure(bool fail_receive) {
    for (unsigned bank = 0; bank < 2; bank++) {
        reset_fixture();
        use_bank1 = bank != 0;
        if (fail_receive) receive_error = 0x205;
        else open_error = 0x204;
        pe_t capture;
        CHECK(pe_start(&capture) == (fail_receive ? 0x205 : 0x204));
        check_idle(&capture);
        CHECK(allocations == (bank ? 0u : 1u));
        CHECK(frees == allocations);
        CHECK(receive_calls == (fail_receive ? 1u : 0u));
    }
}

static void successful_lifecycle(void) {
    for (unsigned bank = 0; bank < 2; bank++) {
        reset_fixture();
        use_bank1 = bank != 0;
        pe_t capture;
        CHECK(pe_start(&capture) == ESP_OK);
        CHECK(active_filter.filter_mask == 0);
        CHECK(modem_on && pins_routed && receiver_open);
        CHECK(capture.ring == (bank ? bank1 : live_allocation));
        CHECK(allocations == (bank ? 0u : 1u));
        CHECK(receive_calls == 1);
        pe_stop(&capture);
        check_idle(&capture);
        CHECK(frees == allocations);
    }
}

int main(int argc, char **argv) {
    CHECK(argc == 2);
    if (!strcmp(argv[1], "allocation_failure")) allocation_failure();
    else if (!strcmp(argv[1], "filter_read_failure")) filter_read_failure();
    else if (!strcmp(argv[1], "open_failure")) start_failure(false);
    else if (!strcmp(argv[1], "receive_failure")) start_failure(true);
    else if (!strcmp(argv[1], "success")) successful_lifecycle();
    else CHECK(false);
    puts("PASS");
    return 0;
}
