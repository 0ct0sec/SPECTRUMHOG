/* SPDX-License-Identifier: GPL-3.0-or-later
 * Run the production C5 snapshot engine with a simulated dump peripheral. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include "rx_tuning.h"

#define IRAM_ATTR
#define ESP_OK 0
#define MALLOC_CAP_8BIT 1
#define SRAM_OWNER_REG 0x100u
#define portSET_INTERRUPT_MASK_FROM_ISR() 0
#define portCLEAR_INTERRUPT_MASK_FROM_ISR(irq) ((void)(irq))
static uint32_t dump[32768];
#define DUMP_BUF dump
static uint32_t ctrl, mode, pack, owner;
static unsigned flip_lag, restores, frequency_mhz;
static bool finish_capture, rx_ready;
static int c5_khz_offset;
static int64_t clock_us;

static uint32_t mock_read(uint32_t reg) {
    if (reg == 0x600a9004u) return ctrl;
    if (reg == 0x600a9008u) return mode;
    if (reg == 0x600a9018u) return pack;
    if (reg == SRAM_OWNER_REG) return owner;
    return 0;
}
static void mock_write(uint32_t reg, uint32_t value) {
    if (reg == 0x600a9004u) {
        bool start = !(ctrl & (1u << 31)) && (value & (1u << 31));
        ctrl = value;
        if (start && finish_capture) {
            unsigned n = value & 0x1ffffu;
            if (n == 32768) {
                for (unsigned j = 0; j < 16384; j++)
                    dump[j] = j < flip_lag ? 16384 + j : j;
                for (unsigned j = flip_lag; j < 16384; j++) dump[16384 + j] = 16384 + j;
                mode = (mode & ~0xffffu) | (16384 + flip_lag);
            } else {
                assert(n <= 16380);
                for (unsigned j = 0; j < n; j++) dump[j] = j;
            }
            ctrl |= 1u << 18;
        }
    } else if (reg == 0x600a9008u) mode = value;
    else if (reg == 0x600a9018u) pack = value;
    else if (reg == SRAM_OWNER_REG) owner = value;
}
#define REG_READ(reg) mock_read(reg)
#define REG_WRITE(reg, value) mock_write(reg, value)
#define REG_SET_BIT(reg, bits) mock_write(reg, mock_read(reg) | (bits))
#define REG_CLR_BIT(reg, bits) mock_write(reg, mock_read(reg) & ~(bits))
static uint32_t esp_cpu_get_cycle_count(void) { return (uint32_t)++clock_us; }
static int64_t esp_timer_get_time(void) { return ++clock_us; }
static void rx_analog_apply(unsigned saved[2]) { saved[0] = 12; saved[1] = 34; }
static void rx_analog_restore(const unsigned saved[2]) {
    assert(saved[0] == 12 && saved[1] == 34);
    restores++;
}
static void prepare_rx(void) {}
static bool frequency_valid(unsigned mhz) { return rx_frequency_valid(mhz); }
static void reply(const char *text) { (void)text; }
static bool send_bytes(const void *data, size_t size) { (void)data; (void)size; return true; }
static uint32_t esp_rom_crc32_le(uint32_t crc, const uint8_t *data, size_t size) {
    (void)data; (void)size; return crc;
}
static size_t heap_caps_get_free_size(unsigned caps) { (void)caps; return 32768; }
static size_t heap_caps_get_largest_free_block(unsigned caps) { (void)caps; return 32768; }
typedef int walker_heap_into_t;
typedef struct { bool used; size_t size; void *ptr; } walker_block_info_t;
static void heap_caps_walk(unsigned caps, bool (*walk)(walker_heap_into_t, walker_block_info_t, void *), void *user) {
    (void)caps; (void)walk; (void)user;
}
typedef void *temperature_sensor_handle_t;
typedef struct { int minimum, maximum; } temperature_sensor_config_t;
#define TEMPERATURE_SENSOR_CONFIG_DEFAULT(lo, hi) ((temperature_sensor_config_t){lo, hi})
static unsigned temp_installs, temp_enables, temp_reads;
static unsigned temp_install_failures, temp_enable_failures, temp_read_failures;
static bool temp_enabled;
static int temperature_sensor_install(const temperature_sensor_config_t *config, temperature_sensor_handle_t *handle) {
    assert(config->minimum == -10 && config->maximum == 80);
    temp_installs++;
    if (temp_install_failures) { temp_install_failures--; return 1; }
    *handle = &temp_enabled;
    return ESP_OK;
}
static int temperature_sensor_enable(temperature_sensor_handle_t handle) {
    assert(handle == &temp_enabled && !temp_enabled);
    temp_enables++;
    if (temp_enable_failures) { temp_enable_failures--; return 1; }
    temp_enabled = true;
    return ESP_OK;
}
static int temperature_sensor_get_celsius(temperature_sensor_handle_t handle, float *value) {
    assert(handle == &temp_enabled);
    temp_reads++;
    if (!temp_enabled) return 1;
    if (temp_read_failures) { temp_read_failures--; return 1; }
    *value = 25;
    return ESP_OK;
}
static void *checked_move(void *dest, const void *source, size_t bytes) {
    assert(bytes <= sizeof(dump));
    return memmove(dest, source, bytes);
}

/* RISC-V barriers are unnecessary in this single-threaded peripheral mock. */
#define __asm__
#define volatile(...)
#define memmove checked_move
#include "c5_engine.h"
#undef memmove
#undef volatile
#undef __asm__

static void reset(void) {
    memset(dump, 0, sizeof(dump));
    ctrl = mode = pack = 0;
    owner = 0x12345678u;
    restores = 0;
    flip_lag = 0;
    finish_capture = true;
}

static void test_capture_sizes(void) {
    const unsigned sizes[] = {256, 16380, 16381, 16382, 16383, 16384, 16385, BIG_MAX};
    const unsigned lags[] = {0, 1, FLIP_MARGIN};
    for (unsigned i = 0; i < sizeof(sizes) / sizeof(sizes[0]); i++) {
        for (unsigned j = 0; j < sizeof(lags) / sizeof(lags[0]); j++) {
            reset();
            flip_lag = lags[j];
            uint32_t elapsed;
            assert(!fast_capture(sizes[i], 5, &elapsed));
            unsigned skipped = sizes[i] > HALF_WORDS - 4 ? flip_lag : 0;
            assert(opt_last_lag == skipped);
            for (unsigned k = 0; k < sizes[i]; k++) assert(dump[k] == k + skipped);
            assert(restores == 1 && owner == 0x12345678u && ctrl == 0);
        }
    }
}

static void test_capture_failures_restore_radio(void) {
    reset();
    finish_capture = false;
    uint32_t elapsed;
    assert(!strcmp(fast_capture(256, 5, &elapsed), "ERR capture_timeout\n"));
    assert(restores == 1 && owner == 0x12345678u && ctrl == 0);
    reset();
    flip_lag = FLIP_MARGIN + 1;
    assert(!strcmp(fast_capture(BIG_MAX, 5, &elapsed), "ERR capture_flip\n"));
    assert(restores == 1 && owner == 0x12345678u && ctrl == 0);
}

static void test_temperature_retry(void) {
    float temperature;
    /* Installation, enabling and reading can fail independently. A retry
     * must resume the unfinished step and preserve a working sensor. */
    for (unsigned stage = 0; stage < 3; stage++) {
        opt_tsens = NULL;
        opt_tsens_enabled = temp_enabled = false;
        temp_installs = temp_enables = temp_reads = 0;
        temp_install_failures = stage == 0 ? 1 : 0;
        temp_enable_failures = stage == 1 ? 2 : 0;
        temp_read_failures = stage == 2 ? 1 : 0;
        assert(!opt_temp(&temperature));
        if (stage == 1) {
            assert(!opt_temp(&temperature));
            assert(temp_installs == 1 && temp_enables == 2 && temp_reads == 0);
        }
        assert(opt_temp(&temperature) && temperature == 25);
        unsigned installs = temp_installs, enables = temp_enables, reads = temp_reads;
        assert(installs == (stage == 0 ? 2u : 1u));
        assert(enables == (stage == 1 ? 3u : 1u));
        assert(opt_temp(&temperature) && temperature == 25);
        assert(temp_installs == installs && temp_enables == enables && temp_reads == reads + 1);
    }
}

int main(void) {
    test_capture_sizes();
    test_capture_failures_restore_radio();
    test_temperature_retry();
    puts("PASS C5 capture boundaries, cleanup and temperature recovery");
}
