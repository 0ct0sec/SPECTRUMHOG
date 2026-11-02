/* SPDX-License-Identifier: GPL-3.0-or-later
 * Exercise production serial control parsing without radio hardware. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define CONFIG_ESP_SDR_UART_ENABLED 1
#define CONFIG_ESP_SDR_UART_TX_PIN 11
#define CONFIG_ESP_SDR_UART_RX_PIN 12
#define IRAM_ATTR
#define ESP_OK 0
#define ESP_ERROR_CHECK(expr) assert((expr) == ESP_OK)
#define pdMS_TO_TICKS(ms) (ms)
enum { UART_NUM_0, UART_DATA_8_BITS, UART_PARITY_DISABLE, UART_STOP_BITS_1,
       UART_HW_FLOWCTRL_DISABLE, UART_SCLK_DEFAULT, UART_PIN_NO_CHANGE };
typedef struct {
    unsigned baud_rate;
    int data_bits, parity, stop_bits, flow_ctrl, source_clk;
} uart_config_t;
static const char *incoming;
static size_t incoming_size;
static bool endless_input;
static unsigned endless_reads;
static int64_t clock_us;
static int64_t esp_timer_get_time(void) { return ++clock_us; }
static int uart_read_bytes(int port, void *dest, size_t size, int ticks) {
    assert(port == UART_NUM_0 && ticks == 0);
    if (endless_input) {
        assert(++endless_reads < 50000);
        memset(dest, 'x', size);
        return (int)size;
    }
    if (size > incoming_size) size = incoming_size;
    memcpy(dest, incoming, size);
    incoming += size;
    incoming_size -= size;
    return (int)size;
}
static int uart_tx_chars(int port, const char *src, size_t size) {
    (void)src;
    assert(port == UART_NUM_0);
    return (int)size;
}
static int uart_wait_tx_done(int port, int ticks) { (void)port; (void)ticks; return ESP_OK; }
static int uart_set_baudrate(int port, unsigned baud) { (void)port; (void)baud; return ESP_OK; }
static int uart_flush_input(int port) { (void)port; incoming_size = 0; return ESP_OK; }
static int uart_param_config(int port, const uart_config_t *config) { (void)port; (void)config; return ESP_OK; }
static int uart_set_pin(int port, int tx, int rx, int rts, int cts) {
    (void)port; (void)tx; (void)rx; (void)rts; (void)cts; return ESP_OK;
}
static int uart_driver_install(int port, int rx, int tx, int events, void *queue, int flags) {
    (void)port; (void)rx; (void)tx; (void)events; (void)queue; (void)flags; return ESP_OK;
}
static void vTaskDelay(int ticks) { clock_us += ticks * 1000; }

#include "burst_serial.c"

static void feed(const char *text) {
    assert(!incoming_size);
    incoming = text;
    incoming_size = strlen(text);
}

static void test_fragmented_control(void) {
    char line[48];
    feed("CADJ ");
    assert(!burst_serial_poll_run_line(line, sizeof(line)));
    feed("-12\r\nSTOP\n");
    assert(burst_serial_poll_run_line(line, sizeof(line)));
    assert(!strcmp(line, "CADJ -12"));
    assert(burst_serial_poll_run_line(line, sizeof(line)));
    assert(!strcmp(line, "STOP"));
}

static void test_run_cleanup(void) {
    char line[48];
    feed("STOP");
    assert(!burst_serial_poll_run_line(line, sizeof(line)));
    /* A sample limit or capture error can end a run with a partial line. */
    burst_serial_drain_stop();
    feed("CADJ 12\n");
    assert(burst_serial_poll_run_line(line, sizeof(line)));
    assert(!strcmp(line, "CADJ 12"));
}

static void test_overlong_control(void) {
    char text[200], line[48];
    const unsigned lengths[] = {sizeof(line), COMMAND_SIZE, sizeof(text) - 2};
    for (unsigned j = 0; j < sizeof(lengths) / sizeof(lengths[0]); j++) {
        memset(text, ' ', lengths[j]);
        memcpy(text, "CADJ 1", 6);
        text[lengths[j] - 1] = 'x';
        text[lengths[j]] = '\n';
        text[lengths[j] + 1] = '\0';
        feed(text);
        bool complete = false;
        while (incoming_size) complete = burst_serial_poll_run_line(line, sizeof(line));
        assert(complete && !line[0]);
        feed("CADJ -2\n");
        assert(burst_serial_poll_run_line(line, sizeof(line)));
        assert(!strcmp(line, "CADJ -2"));
    }
}

static void test_zero_capacity(void) {
    char line[48];
    feed("STOP\n");
    assert(!burst_serial_poll_run_line(NULL, 0));
    assert(burst_serial_poll_run_line(line, sizeof(line)));
    assert(!strcmp(line, "STOP"));
}

static void test_embedded_nul_is_not_a_truncated_command(void) {
    char line[48];
    const char control[] = "CADJ 12\0garbage\n";
    incoming = control;
    incoming_size = sizeof(control) - 1;
    assert(burst_serial_poll_run_line(line, sizeof(line)));
    assert(!line[0]);
    feed("CADJ -2\n");
    assert(burst_serial_poll_run_line(line, sizeof(line)));
    assert(!strcmp(line, "CADJ -2"));

    const char command[] = "FREQ 2412\0garbage\n";
    incoming = command;
    incoming_size = sizeof(command) - 1;
    assert(burst_serial_poll_line(line, sizeof(line)) == -1);
    feed("INFO\n");
    assert(burst_serial_poll_line(line, sizeof(line)) == 1);
    assert(!strcmp(line, "INFO"));
}

static void test_stop_drain_is_bounded_with_continuous_input(void) {
    endless_input = true;
    endless_reads = 0;
    int64_t start = clock_us;
    burst_serial_drain_stop();
    endless_input = false;
    assert(endless_reads > 0);
    assert(clock_us - start <= 20002);
    feed("INFO\n");
    char line[48];
    assert(burst_serial_poll_line(line, sizeof(line)) == 1);
    assert(!strcmp(line, "INFO"));
}

int main(void) {
    incoming = "";
    active_port = BURST_SERIAL_UART;
    burst_serial_init();
    test_fragmented_control();
    test_run_cleanup();
    test_overlong_control();
    test_zero_capacity();
    test_embedded_nul_is_not_a_truncated_command();
    test_stop_drain_is_bounded_with_continuous_input();
    puts("PASS serial run control boundaries and cleanup");
}
