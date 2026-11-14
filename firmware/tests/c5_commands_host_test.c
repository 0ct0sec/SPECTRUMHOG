/* SPDX-License-Identifier: GPL-3.0-or-later
 * Run the production C5 DSP commands with bounded capture/transport mocks. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "rx_tuning.h"

#define IRAM_ATTR
#define CONFIG_IDF_TARGET_ESP32C5 1
#define HALF_WORDS 16384u
#define BIG_MAX 32704u
#define MALLOC_CAP_8BIT 1
#define MALLOC_CAP_INTERNAL 2
#define MALLOC_CAP_DMA 4
#define MALLOC_CAP_RTCRAM 8
#define DUMP_CTRL 0
#define REG_READ(reg) ((reg) == DUMP_CTRL ? (1u << 18) : (60u << 8))
#define portSET_INTERRUPT_MASK_FROM_ISR() 0
#define portCLEAR_INTERRUPT_MASK_FROM_ISR(irq) ((void)(irq))
static uint32_t dump[2 * HALF_WORDS];
#define DUMP_BUF dump
static unsigned frequency_mhz, capture_calls, allocation_calls, tune_calls;
static int c5_khz_offset;
static bool rx_ready, stop_sweep, preserve_capture, fail_allocations;
static int64_t opt_last_t0;
static char output[65536];
static size_t output_len;
static int64_t timer_us;
static const char *run_control;
static bool run_control_idle;
static int64_t control_at_us;
static unsigned control_polls, dump_starts, dump_halts, analog_applies, analog_restores, live_allocations;
static bool hardware_armed;
static unsigned gain_calls, forced_gain, workmode_calls;
static bool forced_manual;
static bool block_serial;
static unsigned prefill_ring, timer_step = 1, dump_words;
static void (*generate_dump)(unsigned n);

static bool send_bytes(const void *p, size_t n) {
    assert(output_len + n < sizeof(output));
    memcpy(output + output_len, p, n);
    output_len += n;
    output[output_len] = 0;
    return true;
}
static void reply(const char *p) { (void)send_bytes(p, strlen(p)); }
static void *heap_caps_malloc(size_t n, unsigned caps) {
    (void)caps;
    allocation_calls++;
    assert(n > 0 && n <= sizeof(dump));
    if (fail_allocations) return NULL;
    void *p = calloc(1, n);
    if (p) live_allocations++;
    return p;
}
static void tracked_free(void *p) {
    if (p) { assert(live_allocations); live_allocations--; }
    free(p);
}
static size_t heap_caps_get_largest_free_block(unsigned caps) { (void)caps; return sizeof(dump); }
static uint32_t esp_cpu_get_cycle_count(void) { static uint32_t t; return ++t; }
static int64_t esp_timer_get_time(void) { timer_us += timer_step; return timer_us; }
static uint32_t esp_rom_crc32_le(uint32_t c, const uint8_t *p, size_t n) { (void)p; (void)n; return c; }
static bool frequency_valid(unsigned f) { return rx_frequency_valid(f); }
static void prepare_rx(void) { assert(frequency_valid(frequency_mhz)); tune_calls++; }
static const char *fast_capture(unsigned n, unsigned div, uint32_t *elapsed) {
    assert(n && n <= BIG_MAX && div <= 5);
    assert(++capture_calls < 16);
    if (!preserve_capture) memset(dump, 0, sizeof(dump));
    *elapsed = 1;
    return NULL;
}
static bool opt_send_frame(const void *p, size_t bytes, unsigned n, uint32_t elapsed, bool stamped) {
    (void)n; (void)elapsed; (void)stamped;
    return send_bytes(p, bytes);
}
static void opt_pack(uint32_t *p, unsigned n, unsigned format) { (void)p; (void)n; (void)format; }
static size_t opt_wire(unsigned n, unsigned format) { return (n * format + 7) / 8; }
static bool burst_serial_stop_requested(void) { return stop_sweep; }
static void burst_serial_drain_stop(void) {}
static void burst_serial_ring_kick(void) {}
static int burst_serial_try_send(const void *p, unsigned n) { (void)p; return block_serial ? 0 : (int)n; }
static bool burst_serial_ring_start(uint8_t *p, unsigned n, volatile unsigned *head, volatile unsigned *tail) {
    assert(prefill_ring <= n);
    memset(p, 0, prefill_ring); *head = prefill_ring; *tail = 0;
    return false;
}
static void burst_serial_ring_stop(void) {}
static int burst_serial_poll_run_line(char *line, size_t n) {
    control_polls++;
    if (timer_us < control_at_us) return 0;
    const char *control = run_control;
    if (!control && run_control_idle) return 0;
    if (!control) control = "STOP";
    assert(strlen(control) < n);
    strcpy(line, control);
    run_control = NULL;
    return 1;
}
static void rx_analog_apply(unsigned *p) { p[0] = 12; p[1] = 34; analog_applies++; }
static void rx_analog_restore(const unsigned *p) { assert(p[0] == 12 && p[1] == 34); analog_restores++; }
static void dump_arm(unsigned div, unsigned n, bool upper, uint32_t *owner) {
    assert(div <= 5 && n <= HALF_WORDS && !upper && !hardware_armed);
    *owner = 0xfaceu;
    dump_words = n;
    hardware_armed = true;
}
static void dump_go(void) { assert(hardware_armed); dump_starts++; if (generate_dump) generate_dump(dump_words); }
static void dump_halt(uint32_t owner) { assert(hardware_armed && owner == 0xfaceu); hardware_armed = false; dump_halts++; }

#define free tracked_free
#include "c5_dsp.h"
/* The ring's RISC-V memory barrier is unnecessary for this single-threaded
 * mock. Keep volatile declarations intact while omitting only inline asm. */
#define __asm__
#define volatile(...)
#include "c5_cont.h"
#undef volatile
#undef __asm__
#include "c5_demod.h"

static void force_rx_gain(unsigned manual, unsigned code, unsigned unused) {
    assert(!unused);
    gain_calls++;
    forced_manual = manual != 0;
    forced_gain = code;
}
#include "burst_gain.h"
static void phy_pbus_debugmode(void) {}
static void phy_pbus_workmode(void) { workmode_calls++; }
static void phy_pbus_force_test(unsigned block, unsigned bank, unsigned value) {
    (void)block; (void)bank; (void)value;
}
static unsigned phy_pbus_rd(unsigned block, unsigned bank) { (void)block; (void)bank; return 256; }
static void vTaskDelay(unsigned ticks) { (void)ticks; }
#define pdMS_TO_TICKS(ms) (ms)
#include "dc_cal.h"
#undef free

static void reset(void) {
    assert(!live_allocations && !hardware_armed);
    output_len = 0;
    output[0] = 0;
    capture_calls = allocation_calls = tune_calls = 0;
    frequency_mhz = 2412;
    stop_sweep = false;
    preserve_capture = false;
    fail_allocations = false;
    timer_us = 0;
    run_control = NULL;
    run_control_idle = false;
    control_at_us = 0;
    control_polls = dump_starts = dump_halts = analog_applies = analog_restores = 0;
    gain_mode = GAIN_MANUAL;
    gain_code = 40;
    gain_calls = forced_gain = workmode_calls = 0;
    forced_manual = false;
    dc_forced = false;
    block_serial = false; prefill_ring = 0; timer_step = 1; generate_dump = NULL;
}

static void test_invalid_dimensions(void) {
    struct { const char *command, *error; bool continuous; } cases[] = {
        {"SPEC 0 1024 4194305", "ERR spec_args\n", false},
        {"SPEC 0 1024 4194304", "ERR spec_args\n", false},
        {"SPEC 0 1024 16", "ERR spec_args\n", false},
        {"SWEEP 2400 2500 20 0 512 8388610", "ERR sweep_args\n", false},
        {"CSPEC 4 256 16777216", "ERR cspec_args\n", true},
        {"CSPEC 4 256 1 1 16777216", "ERR cspec_args\n", true},
        {"CSBENCH 256 16777216 1", "ERR csbench_args\n", true},
        {"CSDATA 4 256 16777216 1", "ERR csdata_args\n", true},
    };
    for (unsigned j = 0; j < sizeof(cases) / sizeof(cases[0]); j++) {
        reset();
        bool handled = cases[j].continuous ? cont_command(cases[j].command) : dsp_command(cases[j].command);
        assert(handled);
        assert(!strcmp(output, cases[j].error));
        assert(!capture_calls && !allocation_calls && !tune_calls);
    }
}

static void test_valid_dimensions(void) {
    reset();
    assert(dsp_command("SPEC 0 1024 15"));
    assert(!strncmp(output, "SPEC 1024 ", 10));
    assert(capture_calls == 1);
    reset();
    assert(cont_command("CSPEC 4 256 16 2 1"));
    assert(!strncmp(output, "OK CSPEC ", 9));
    reset();
    assert(cont_command("CSPEC 4 16 1 1 256"));
    assert(!strncmp(output, "OK CSPEC ", 9));
    reset();
    assert(cont_command("CSDATA 4 256 16 1"));
    assert(capture_calls == 1);
}

static void test_sweep_step_wrap(void) {
    reset();
    assert(dsp_command("SWEEP 2400 2500 4294967295 0 64 1"));
    assert(capture_calls == 1 && tune_calls == 1);
    assert(frequency_mhz == 2400);
    assert(strstr(output + output_len - 32, "END SWEEP 1 "));
    reset();
    assert(dsp_command("SWEEP 2400 2500 40 0 64 1"));
    assert(capture_calls == 3 && frequency_mhz == 2480);
    reset();
    stop_sweep = true;
    assert(dsp_command("SWEEP 2400 2500 20 0 64 1"));
    assert(capture_calls == 1);
}

static void test_cic_wrap(void) {
    /* Constant I/Q has a known settled response, even after all three CIC
     * integrators wrap repeatedly. Exercise partial decimation blocks too. */
    const unsigned ratios[] = {4, 20, 128};
    uint32_t input[257];
    int32_t out[2 * 65];
    for (unsigned j = 0; j < 257; j++) input[j] = 511u | (512u << 10);
    for (unsigned r = 0; r < sizeof(ratios) / sizeof(ratios[0]); r++) {
        cic3_t c = {0};
        c.R = ratios[r];
        c.sh = 10;
        unsigned produced = 0;
        for (unsigned block = 0; block < 80; block++) {
            unsigned n = cic3_run(&c, input, 257, out);
            for (unsigned j = 0; j < n; j++, produced++) {
                if (produced < 3) continue;
                int32_t scale = c.R * c.R * c.R;
                assert(out[2 * j] == (511 * scale) >> c.sh);
                assert(out[2 * j + 1] == (-512 * scale) >> c.sh);
            }
        }
    }
}

static void test_stream_negative_samples(void) {
    reset();
    for (unsigned j = 0; j < 2 * HALF_WORDS; j++) dump[j] = 768u | (128u << 10);
    assert(cont_command("STREAM16 500000"));
    assert(!strncmp(output, "OK STREAM ", 10));
}

static void test_gfsk_rate_overflow(void) {
    reset();
    assert(demod_command("GFSK 4 1 536870912 0"));
    assert(!strcmp(output, "ERR gfsk_args\n"));
    assert(!allocation_calls && !tune_calls);
    reset();
    assert(demod_command("GFDATA 4 1024 1 536871912 0"));
    assert(!strcmp(output, "ERR gfdata_args\n"));
    assert(!allocation_calls && !tune_calls);
    gf_t g;
    frequency_mhz = 2402;
    assert(gf_parse("1 1000 0", 4, &g));
    assert(g.sps == 8 && g.R == 1 && g.chan == 37);
}

static void test_ddc_saturates(void) {
    /* A full-scale transient can overshoot in the FIR. It must clip at the
     * output word size, rather than wrapping to the opposite polarity. */
    for (unsigned bits = 8; bits <= 16; bits += 8) {
        reset();
        preserve_capture = true;
        fir_design(33, 0.25f, 7.0f);
        for (unsigned j = 0; j < 65; j++) {
            bool positive = j < 33 ? fir_h[j] >= 0 : (j & 1);
            unsigned i = positive ? 511 : 512, q = positive ? 512 : 511;
            dump[j] = i | (q << 10);
        }
        uint32_t elapsed; unsigned got;
        assert(ddc_snapshot(bits, 16, 2, 2, 0, &elapsed, &got));
        assert(got == 16);
        if (bits == 16) {
            assert(((int16_t *)dump)[0] == 32767);
            assert(((int16_t *)dump)[1] == -32768);
        } else {
            assert(((int8_t *)dump)[0] == 127);
            assert(((int8_t *)dump)[1] == -128);
        }
    }
}

static void test_ddc_arguments(void) {
    const char *invalid[] = {
        "16 1000000 junk", "16 1000000 0 junk", "16 1000000 0 2 junk",
        "16 1000000junk", "16 1000000 0junk", "16 1000000 0 2junk",
        "16 1000000 2147483648", "16 1000000 -2147483649", "16 1000000 -+1",
        "16 1000000 -", "16 1000000 +", "16 1000000 - ", "16 1000000 0 +",
        "16 1000000 0 -1", "16 1000000 0 6", "16 1000000 0 4294967296",
        "4294967312 1000000", "16 4295967296", "-4294967280 1000000", "16",
    };
    const char *valid[] = {"16 1000000", "16 1000000 -1000", "16 1000000 +1000 2", "16\t1000000\t0\t5  "};
    for (unsigned bits = 8; bits <= 16; bits += 8) {
        for (unsigned j = 0; j < sizeof(invalid) / sizeof(invalid[0]); j++) {
            reset();
            char command[128];
            snprintf(command, sizeof(command), "DDC%u %s", bits, invalid[j]);
            assert(dsp_command(command));
            assert(!strcmp(output, "ERR ddc_args\n"));
            assert(!capture_calls && !tune_calls && !allocation_calls);
        }
        for (unsigned j = 0; j < sizeof(valid) / sizeof(valid[0]); j++) {
            reset();
            char command[128];
            snprintf(command, sizeof(command), "DDC%u %s", bits, valid[j]);
            assert(dsp_command(command));
            assert(capture_calls == 1 && tune_calls == 1);
            assert(output_len == 16 * (bits / 4));
        }
    }
    reset();
    assert(!dsp_command("DDC160 16 1000000"));
    assert(!capture_calls && !tune_calls);
}

static void test_demod_stats_length(void) {
    reset();
    memset(&vf_last, 0, sizeof(vf_last));
    memset(&vc_last, 0, sizeof(vc_last));
    memset(&gf_last, 0, sizeof(gf_last));
    vf_have = vc_have = gf_have = true;
    vf_last.vc = &vc_last;
    vf_last.pol = 1;
    vf_last.fin = 20000000;
    vf_last.T16 = VF_T16[1];
    vf_last.blocks = vf_last.lines = vf_last.l_sync = vf_last.l_fly = UINT32_MAX;
    vf_last.l_out = vf_last.l_drop_rate = vf_last.l_drop_cut = vf_last.l_vbi = UINT32_MAX;
    vf_last.vsyncs = vf_last.relocks = vf_last.acq = UINT32_MAX;
    vc_last.lines = vc_last.ref2 = vc_last.weak = vc_last.drop_rate = UINT32_MAX;
    vc_last.drop_full = vc_last.drop_cut = vc_last.pre = UINT32_MAX;
    gf_last.blocks = gf_last.hits = gf_last.hit_ovf = gf_last.pkts = UINT32_MAX;
    gf_last.crc_ok = gf_last.trunc = gf_last.rejected = gf_last.pool_ovf = UINT32_MAX;
    assert(demod_command("DSTAT?"));
    assert(output_len > 600);
    assert(!strncmp(output, "DSTAT vfm blocks 4294967295", strlen("DSTAT vfm blocks 4294967295")));
    assert(strstr(output, " color lines 4294967295"));
    assert(strstr(output, " gfsk blocks 4294967295"));
    assert(strstr(output, " pool_ovf 4294967295 cps_scan 0.00 cps_dec 0.00\n"));
    assert(strchr(output, '\n') == output + output_len - 1);
    vf_have = vc_have = gf_have = false;
}

/* Preserve the production dispatch order: calibration commands run before
 * the continuous and demodulator handlers validate their start requests. */
static bool dc_run_command(const char *line) {
    return dccal_command(line) || cont_command(line) || demod_command(line);
}

static void test_dc_auto_flag_bounds(void) {
    const char *invalid[] = {
        "DCAUTO", "DCAUTO ", "DCAUTO1", "DCAUTO 2", "DCAUTO 9", "DCAUTO -1", "DCAUTO -0",
        "DCAUTO 4294967295", "DCAUTO 4294967296", "DCAUTO 4294967297", "DCAUTO -4294967295",
        "DCAUTO 18446744073709551616", "DCAUTO 1junk", "DCAUTO 1 0", "DCAUTO +", "DCAUTO ++1",
    };
    for (unsigned enabled = 0; enabled <= 1; enabled++) {
        for (unsigned j = 0; j < sizeof(invalid) / sizeof(invalid[0]); j++) {
            reset();
            dc_auto = enabled; dc_forced = true;
            unsigned runs = dc_runs;
            assert(!dc_run_command(invalid[j]));
            assert(dc_auto == (enabled != 0) && dc_forced && dc_runs == runs);
            assert(!capture_calls && !tune_calls && !allocation_calls && !workmode_calls && !output_len);
        }
    }
    struct { const char *line; bool enabled; } valid[] = {
        {"DCAUTO 0", false}, {"DCAUTO 1", true}, {"DCAUTO\t+1  ", true}, {"DCAUTO 000", false},
    };
    for (unsigned j = 0; j < sizeof(valid) / sizeof(valid[0]); j++) {
        reset();
        dc_auto = !valid[j].enabled; dc_forced = true;
        unsigned runs = dc_runs;
        assert(dc_run_command(valid[j].line));
        assert(dc_auto == valid[j].enabled && dc_forced && dc_runs == runs);
        assert(!capture_calls && !tune_calls && !allocation_calls && !workmode_calls);
        assert(!strcmp(output, "OK\n"));
    }
    dc_auto = false;
}

static void test_dc_auto_only_on_stream_starts(void) {
    const char *queries[] = {"DCCAL?", "STREAMSTAT?", "CSTAT?", "DSTAT?"};
    dc_auto = true;
    for (unsigned j = 0; j < sizeof(queries) / sizeof(queries[0]); j++) {
        reset();
        dc_forced = true;
        unsigned runs = dc_runs;
        assert(dc_run_command(queries[j]));
        assert(!capture_calls && !tune_calls && !allocation_calls && dc_runs == runs && dc_forced);
    }
    const char *unknown[] = {"STREAM", "STREAM8X 500000", "STREAM160 500000"};
    for (unsigned j = 0; j < sizeof(unknown) / sizeof(unknown[0]); j++) {
        reset();
        unsigned runs = dc_runs;
        assert(!dc_run_command(unknown[j]));
        assert(!capture_calls && !tune_calls && !allocation_calls && dc_runs == runs);
    }
    struct { const char *line, *error; } invalid[] = {
        {"STREAM8", "ERR stream_args\n"}, {"STREAM16", "ERR stream_args\n"},
        {"STREAM8 4 junk", "ERR stream_args\n"}, {"STREAM8 500000 junk", "ERR stream_args\n"},
        {"STREAM16 500000 0 4294967296", "ERR stream_args\n"}, {"STREAM8 999", "ERR stream_args\n"},
        {"CSPEC 4 256 16 junk", "ERR cspec_args\n"}, {"CSPEC 4 256 16 99", "ERR cspec_args\n"},
        {"VFM 1", "ERR vfm_args\n"}, {"VFM 2 3", "ERR vfm_args\n"}, {"VFM 2 2 8", "ERR vfm_args\n"},
        {"VFM 2 2 128 0 0 1 850 4 16 2", "ERR vfm_color_needs_parlio\n"},
        {"GFSK 6 2 1000 0", "ERR gfsk_args\n"}, {"GFSK 4 2 1000 3", "ERR gfsk_args\n"},
        {"GFSK 4 2 1000 0 0", "ERR gfsk_args\n"},
    };
    for (unsigned j = 0; j < sizeof(invalid) / sizeof(invalid[0]); j++) {
        reset();
        dc_forced = true;
        unsigned runs = dc_runs;
        assert(dc_run_command(invalid[j].line));
        assert(!strcmp(output, invalid[j].error));
        assert(!capture_calls && !tune_calls && !allocation_calls && !dump_starts && dc_runs == runs && dc_forced);
    }
    memset(&vc_cfg, 0, sizeof(vc_cfg));
    struct { const char *line, *mode; } starts[] = {
        {"STREAM8 500000", "STREAM"}, {"STREAM16 500000", "STREAM"},
        {"STREAM8\t500000", "STREAM"}, {"STREAM16\t500000", "STREAM"},
        {"CSPEC 4 256 16", "CSPEC"}, {"CSPEC\t4\t256\t16", "CSPEC"},
        {"VFM 2", "VFM"}, {"GFSK 4 2 1000 0", "GFSK"},
    };
    for (unsigned enabled = 0; enabled <= 1; enabled++) {
        dc_auto = enabled;
        for (unsigned j = 0; j < sizeof(starts) / sizeof(starts[0]); j++) {
            reset();
            unsigned runs = dc_runs;
            assert(dc_run_command(starts[j].line));
            char ack[32], end[32];
            snprintf(ack, sizeof(ack), "OK %s ", starts[j].mode);
            snprintf(end, sizeof(end), "END %s ", starts[j].mode);
            assert(!strncmp(output, ack, strlen(ack)) && strstr(output, end) && dump_starts);
            assert(capture_calls == enabled && tune_calls == 1 + enabled && dc_runs == runs + enabled);

            reset();
            fail_allocations = true; dc_forced = true;
            runs = dc_runs;
            assert(dc_run_command(starts[j].line));
            assert(!strncmp(output, "ERR ", 4) && strstr(output, "_memory"));
            assert(allocation_calls && !capture_calls && !tune_calls && !dump_starts && dc_runs == runs && dc_forced);
        }
    }
    reset();
    unsigned runs = dc_runs;
    assert(dc_run_command("CPKT 4 4 40 16 256"));
    assert(strstr(output, "END CPKT ") && dump_starts && !capture_calls && dc_runs == runs);

    dc_auto = false;
    reset();
    runs = dc_runs;
    assert(dc_run_command("DCCAL"));
    assert(capture_calls == 1 && tune_calls == 1 && dc_runs == runs + 1);
    assert(!strncmp(output, "DCCAL before ", 13));
    reset();
    assert(dc_run_command("DCCAL?"));
    assert(!capture_calls && !tune_calls && dc_runs == runs + 1);
}

static void test_continuous_stats_totals(void) {
    reset();
    memset(st_cyc, 0, sizeof(st_cyc));
    memset(cs_cyc, 0, sizeof(cs_cyc));
    memset(&cont_last, 0, sizeof(cont_last));
    st_blocks = cont_last.blocks = 5;
    cont_last.n = CONT_WORDS;
    /* Individual block timings fit the 32-bit hardware counter, but their
     * sum must survive longer than 2^32 cycles (about 18 seconds at 240 MHz). */
    for (unsigned block = 0; block < 5; block++) {
        for (unsigned stage = 0; stage < 5; stage++) st_cyc[stage] += 1000000000u;
        for (unsigned stage = 0; stage < 3; stage++) cs_cyc[stage] += 1000000000u;
    }
    assert(cont_command("STREAMSTAT?"));
    assert(!strcmp(output, "STREAMSTAT 5 capture 1000000000 cic 1000000000 fir 1000000000 frame 1000000000 total 1000000000\n"));
    reset();
    assert(cont_command("CSTAT?"));
    assert(strstr(output, " fft 1000000000 lines 1000000000\n"));
}

static void test_continuous_stats_follow_latest_run(void) {
    reset();
    assert(cont_command("CSPEC 4 256 16 1 1"));
    assert(cs_cyc[0] > 0);
    reset();
    assert(cont_command("STREAM16 500000"));
    reset();
    assert(cont_command("CSTAT?"));
    assert(strstr(output, "CSTAT blocks 1 "));
    assert(strstr(output, " fft 0 lines 0\n"));
}

static void test_continuous_stats_output_bounds(void) {
    const uint32_t counts[] = {0, 1, UINT32_MAX};
    for (unsigned j = 0; j < sizeof(counts) / sizeof(counts[0]); j++) {
        reset();
        for (unsigned stage = 0; stage < 5; stage++) st_cyc[stage] = UINT64_MAX;
        for (unsigned stage = 0; stage < 3; stage++) cs_cyc[stage] = UINT64_MAX;
        st_blocks = cont_last.blocks = counts[j];
        cont_last.n = cont_last.maxgap = cont_last.slips = cont_last.late = UINT32_MAX;
        cont_last.lost = cont_last.copy_cyc = cont_last.wait_cyc = cont_last.work_cyc = UINT64_MAX;
        uint64_t average = UINT64_MAX / (counts[j] ? counts[j] : 1);
        char tail[80];
        assert(cont_command("STREAMSTAT?"));
        snprintf(tail, sizeof(tail), " total %" PRIu64 "\n", average);
        assert(strstr(output, tail));
        assert(strchr(output, '\n') == output + output_len - 1);
        reset();
        assert(cont_command("CSTAT?"));
        snprintf(tail, sizeof(tail), " fft %" PRIu64 " lines %" PRIu64 "\n", average, average);
        assert(strstr(output, tail));
        assert(strchr(output, '\n') == output + output_len - 1);
    }
}

static void test_cgrid_argument_bounds(void) {
    reset();
    assert(cont_command("CGRID 1000 200"));
    const char *invalid[] = {
        "CGRID", "CGRID 0", "CGRID 0 200 extra", "CGRID 1000x 200",
        "CGRID -1 200", "CGRID -9223372036854775808 200", "CGRID -18446744073709551615 200",
        "CGRID 9223372036854775808 200", "CGRID 18446744073709551616 200",
        "CGRID 9223372036854775807 200", "CGRID 9223372036854775608 200",
        "CGRID 0 -200", "CGRID 0 4294967296", "CGRID 0 18446744073709551616",
        "CGRID 0 1", "CGRID 0 199", "CGRID 0 200x",
    };
    for (unsigned j = 0; j < sizeof(invalid) / sizeof(invalid[0]); j++) {
        reset();
        assert(cont_command(invalid[j]));
        assert(!strcmp(output, "ERR cgrid_args\n"));
        assert(cgrid_t0 == 1000 && cgrid_period == 200);
        assert(!capture_calls && !tune_calls);
    }
    struct { const char *line; int64_t start; uint32_t period; } valid[] = {
        {"CGRID 0 0", 0, 0}, {"CGRID 1000 0", 0, 0}, {"CGRID 0 200", 0, 200},
        {"CGRID\t+1000\t+200  ", 1000, 200},
        {"CGRID 9223372036854775607 200", INT64_MAX - 200, 200},
        {"CGRID 9223372032559808512 4294967295", INT64_MAX - UINT32_MAX, UINT32_MAX},
    };
    for (unsigned j = 0; j < sizeof(valid) / sizeof(valid[0]); j++) {
        reset();
        assert(cont_command(valid[j].line));
        assert(!strcmp(output, "OK\n"));
        assert(cgrid_t0 == valid[j].start && cgrid_period == valid[j].period);
    }
    assert(cont_command("CGRID 0 0"));
}

static void test_cgrid_scheduling(void) {
    struct { const char *line; int64_t now, next, earliest; unsigned slips, late; } cases[] = {
        {"CGRID 0 200", 1000, 3201, 3001, 0, 0},
        {"CGRID 2000 200", 1000, 2200, 2000, 0, 0},
        {"CGRID 100 200", 1000, 1300, 1100, 5, 0},
        {"CGRID 1000 200", 1009, 1200, 1010, 0, 1},
    };
    uint32_t buffer[256];
    cont_t c;
    for (unsigned j = 0; j < sizeof(cases) / sizeof(cases[0]); j++) {
        reset();
        assert(cont_command(cases[j].line));
        timer_us = cases[j].now;
        run_control_idle = true;
        assert(cont_start(&c, 4, buffer, 256));
        assert(c.grid_next == cases[j].next);
        assert(c.t_go >= cases[j].earliest && c.t_go < cases[j].earliest + 10);
        assert(c.slips == cases[j].slips && c.late == cases[j].late);
        cont_stop(&c);
    }
    reset();
    assert(cont_command("CGRID 0 0"));
    timer_us = 1000;
    assert(cont_start(&c, 4, buffer, 256));
    assert(c.grid_period == 0 && c.t_go < 1010);
    cont_stop(&c);
}

static void test_cgrid_adjustment_bounds(void) {
    struct { const char *line; int64_t start, expected; bool stop; } cases[] = {
        {"CADJ +50", 1000, 1050, false}, {"CADJ -1000", 1000, 0, false},
        {"CADJ -1001", 1000, 1000, true},
        {"CADJ 2147483647", 0, INT32_MAX, false},
        {"CADJ -2147483648", 2147483648LL, 0, false},
        {"CADJ 1", INT64_MAX - 201, INT64_MAX - 200, false},
        {"CADJ 0", INT64_MAX - 200, INT64_MAX - 200, false},
        {"CADJ 1", INT64_MAX - 200, INT64_MAX - 200, true},
        {"CADJ 2147483647", INT64_MAX - 200, INT64_MAX - 200, true},
        {"CADJ 2147483648", 1000, 1000, true},
        {"CADJ -2147483649", 1000, 1000, true},
        {"CADJ 4294967296", 1000, 1000, true},
        {"CADJ 18446744073709551616", 1000, 1000, true},
        {"CADJ -+1", 1000, 1000, true}, {"CADJ 1 extra", 1000, 1000, true},
    };
    for (unsigned j = 0; j < sizeof(cases) / sizeof(cases[0]); j++) {
        reset();
        cont_t c = {.grid_next = cases[j].start, .grid_period = 200};
        run_control = cases[j].line;
        run_control_idle = true;
        assert(cont_poll(&c) == cases[j].stop);
        assert(c.grid_next == cases[j].expected);
    }
    reset();
    cont_t c = {.grid_next = 1000, .grid_period = 0};
    run_control = "CADJ -2147483648";
    run_control_idle = true;
    assert(!cont_poll(&c) && c.grid_next == 1000);
}

static void test_cgrid_wait_cancellation(void) {
    struct { const char *command, *kind, *before, *after; bool demod; } cases[] = {
        {"STREAM16 500000 0 0 1 5", "STREAM", "END STREAM 0 0 0 0 stop\n", "END STREAM 2 1006 0 0 stop\n", false},
        {"CSPEC 4 256 16", "CSPEC", "END CSPEC 0 0 0 0 stop\n", "END CSPEC 1 1 0 0 stop\n", false},
        {"CPKT 4 4 40 16 256", "CPKT", "END CPKT 0 0 0 0 0 stop\n", "END CPKT 0 1 0 0 0 stop\n", false},
        {"VFM 2", "VFM", "END VFM 0 0 0 0 0 0 0 stop\n", "END VFM 0 1 0 0 0 0 0 stop\n", true},
        {"GFSK 4 2 1000 0", "GFSK", "END GFSK 0 0 0 0 0 0 0 stop\n", "END GFSK 0 1 0 0 0 0 0 stop\n", true},
    };
    for (unsigned j = 0; j < sizeof(cases) / sizeof(cases[0]); j++) {
        for (unsigned rearm = 0; rearm < 2; rearm++) {
            reset();
            memset(dump, 0, sizeof(dump));
            assert(cont_command(rearm ? "CGRID 1000 60000000" : "CGRID 60000000 200"));
            output_len = 0; output[0] = 0;
            control_at_us = rearm ? 1500 : 0;
            assert(cases[j].demod ? demod_command(cases[j].command) : cont_command(cases[j].command));
            char ack[32]; snprintf(ack, sizeof(ack), "OK %s ", cases[j].kind);
            assert(!strncmp(output, ack, strlen(ack)));
            assert(strstr(output, rearm ? cases[j].after : cases[j].before));
            assert(timer_us < 10000 && control_polls > 0);
            assert(dump_starts == rearm && dump_halts == rearm && !hardware_armed);
            assert(analog_applies == 1 && analog_restores == 1 && !live_allocations);
            assert(cont_last.blocks == rearm && cont_last.cancelled);
            /* The cancelled schedule must not poison a later free-running run. */
            reset();
            assert(cont_command("CGRID 0 0"));
            output_len = 0; output[0] = 0;
            assert(cont_command("CSPEC 4 256 16"));
            assert(strstr(output, "END CSPEC 1 1 0 0 stop\n"));
            assert(dump_starts == 2 && dump_halts == 2 && !live_allocations);
        }
    }
}

static void test_cgrid_completed_copy_on_rearm_stop(void) {
    reset();
    assert(cont_command("CGRID 1000 60000000"));
    uint32_t buffer[256];
    cont_t c;
    run_control_idle = true;
    assert(cont_start(&c, 4, buffer, 256));
    for (unsigned j = 0; j < 256; j++) dump[j] = 0x1000u + j;
    run_control_idle = false;
    assert(cont_next(&c));
    for (unsigned j = 0; j < 256; j++) assert(buffer[j] == 0x1000u + j);
    assert(c.blocks == 1 && c.cancelled && !c.armed && cont_poll(&c));
    assert(!cont_next(&c));
    cont_stop(&c);
    assert(dump_starts == 1 && dump_halts == 1 && analog_restores == 1);
    assert(cont_command("CGRID 0 0"));
}

static void test_cgrid_wait_adjustment_and_limits(void) {
    uint32_t buffer[256];
    cont_t c;
    reset();
    assert(cont_command("CGRID 60000000 200"));
    run_control = "CADJ -59999000";
    run_control_idle = true;
    assert(cont_start(&c, 4, buffer, 256));
    assert(c.t_go >= 1000 && c.t_go < 1010 && c.grid_next == 1200);
    cont_stop(&c);
    reset();
    assert(cont_command("CGRID 60000000 200"));
    control_at_us = 5000;
    assert(!cont_start(&c, 4, buffer, 256));
    assert(timer_us >= 5000 && timer_us < 6100 && !dump_starts);
    cont_stop(&c);
    /* Neither auto-epoch addition nor late-slot rounding may wrap the clock. */
    const char *limits[] = {"CGRID 0 200", "CGRID 1 200"};
    for (unsigned j = 0; j < sizeof(limits) / sizeof(limits[0]); j++) {
        reset();
        assert(cont_command(limits[j]));
        timer_us = INT64_MAX - 100;
        run_control_idle = true;
        assert(!cont_start(&c, 4, buffer, 256));
        assert(c.cancelled && !dump_starts);
        cont_stop(&c);
        assert(analog_restores == 1 && !dump_halts);
    }
    /* The final representable slot may capture once; its successor cannot. */
    reset();
    assert(cont_command("CGRID 9223372036854775607 200"));
    timer_us = INT64_MAX - 300;
    run_control_idle = true;
    assert(cont_start(&c, 4, buffer, 256));
    assert(c.grid_next == INT64_MAX);
    assert(cont_next(&c) && c.cancelled && c.blocks == 1);
    cont_stop(&c);
    assert(dump_starts == 1 && dump_halts == 1 && analog_restores == 1);
    assert(cont_command("CGRID 0 0"));
}

static void test_gain_requests_validate_before_state_changes(void) {
    const char *invalid[] = {
        "GAIN MANUAL", "GAIN MANUAL -1", "GAIN MANUAL -0", "GAIN MANUAL 61", "GAIN MANUAL 999",
        "GAIN MANUAL 4294967296", "GAIN MANUAL 4294967356", "GAIN MANUAL -4294967296",
        "GAIN MANUAL 18446744073709551616", "GAIN MANUAL 999999999999999999999999999999",
        "GAIN MANUAL 40junk", "GAIN MANUAL 40 extra", "GAIN HARDWARE extra", "GAIN OTHER",
    };
    for (unsigned j = 0; j < sizeof(invalid) / sizeof(invalid[0]); j++) {
        reset();
        dc_forced = true;
        assert(!dccal_command(invalid[j]));
        assert(!gain_command(invalid[j]));
        assert(gain_mode == GAIN_MANUAL && gain_code == 40 && dc_forced);
        assert(!gain_calls && !workmode_calls && !output_len);
    }
    struct { const char *line; unsigned code; bool manual; } valid[] = {
        {"GAIN MANUAL 0", 0, true}, {"GAIN MANUAL 60", 60, true},
        {"GAIN\tMANUAL\t+060  ", 60, true},
        {"GAIN MANUAL 00000000000000000000000000000000000000000000000000000000060", 60, true},
        {"GAIN HARDWARE", 40, false},
    };
    for (unsigned j = 0; j < sizeof(valid) / sizeof(valid[0]); j++) {
        reset();
        dc_forced = true;
        assert(!dccal_command(valid[j].line));
        assert(gain_command(valid[j].line));
        assert(!strcmp(output, "OK\n"));
        assert(!dc_forced && workmode_calls == 1 && gain_calls == 1);
        assert(forced_gain == valid[j].code && forced_manual == valid[j].manual);
        assert(gain_mode == (valid[j].manual ? GAIN_MANUAL : GAIN_HARDWARE));
    }
    reset();
    dc_forced = true;
    assert(!dccal_command("GAIN?"));
    assert(gain_command("GAIN?"));
    assert(!strcmp(output, "GAIN MANUAL 40 0 60 0\n"));
    assert(dc_forced && !gain_calls && !workmode_calls);
}

static void test_stream_optional_argument_rejections(void) {
    const char *suffixes[] = {
        "junk", "0 junk", "0 0 junk", "0 0 1 junk", "0 0 1 5 junk",
        "0junk", "0 0junk", "0 0 1junk", "0 0 1 5junk",
        "+", "-+1", "--1", "2147483648", "-2147483649", "4294967296",
        "0 4294967296", "0 -1", "0 0 4294967296", "0 0 -1",
        "0 0 1 4294967296", "0 0 1 -1", "0 0 1 18446744073709551616",
    };
    dc_auto = false;  /* Calibration dispatch is covered separately. */
    for (unsigned bits = 8; bits <= 16; bits += 8) {
        for (unsigned j = 0; j < sizeof(suffixes) / sizeof(suffixes[0]); j++) {
            reset();
            char command[128];
            snprintf(command, sizeof(command), "STREAM%u 500000 %s", bits, suffixes[j]);
            assert(cont_command(command));
            assert(!strcmp(output, "ERR stream_args\n"));
            assert(!capture_calls && !dump_starts && !tune_calls && !allocation_calls);
        }
        reset();
        char command[64];
        snprintf(command, sizeof(command), "STREAM%u 4295467296", bits);
        assert(cont_command(command));
        assert(!strcmp(output, "ERR stream_args\n"));
        assert(!dump_starts && !allocation_calls);
    }
    stream_args_t stream;
    assert(!stream_parse("STREAMSTAT?", &stream));
    assert(!stream_parse("STREAM160 500000", &stream));
    assert(stream_parse("STREAM16", &stream) == -1);
}

static void test_stream_optional_defaults_and_limits(void) {
    struct { const char *args; int32_t offset; uint32_t samples; unsigned dcblock, hw_rate; } cases[] = {
        {"500000", 0, 0, 1, 99}, {"500000 -1000", -1000, 0, 1, 99},
        {"500000 +1000 4294967295", 1000, UINT32_MAX, 1, 99},
        {"500000 0 0 0", 0, 0, 0, 99}, {"500000 0 0 1 5", 0, 0, 1, 5},
        {"+0500000\t-01000\t0\t1\t5  ", -1000, 0, 1, 5},
    };
    for (unsigned bits = 8; bits <= 16; bits += 8) {
        for (unsigned j = 0; j < sizeof(cases) / sizeof(cases[0]); j++) {
            reset();
            char command[128], ack[48];
            snprintf(command, sizeof(command), "STREAM%u %s", bits, cases[j].args);
            stream_args_t stream;
            assert(stream_parse(command, &stream) == 1);
            assert(stream.bits == bits && stream.rate == 500000 && stream.offset == cases[j].offset);
            assert(stream.samples == cases[j].samples && stream.dcblock == cases[j].dcblock && stream.hw_rate == cases[j].hw_rate);
            assert(cont_command(command));
            snprintf(ack, sizeof(ack), "OK STREAM 500000 %u ", bits);
            assert(!strncmp(output, ack, strlen(ack)) && dump_starts > 0);
        }
    }
    /* Offset syntax accepts both int32 boundaries; profile range validation
     * remains responsible for whether an offset fits the selected rate. */
    stream_args_t stream;
    assert(stream_parse("STREAM8 500000 -2147483648", &stream) == 1 && stream.offset == INT32_MIN);
    assert(stream_parse("STREAM8 500000 +2147483647", &stream) == 1 && stream.offset == INT32_MAX);
    assert(stream_parse("STREAM8 500000 0 0 4294967295 4294967295", &stream) == 1);
    assert(stream.dcblock == UINT32_MAX && stream.hw_rate == UINT32_MAX);
}

static void test_cspec_optional_argument_rejections(void) {
    const char *invalid[] = {
        "CSPEC", "CSPEC 4 256", "CSPEC 4 256 4 junk", "CSPEC 4 256 4 1 junk",
        "CSPEC 4 256 4 1 1 junk", "CSPEC 4 256 4 1junk", "CSPEC 4 256 4 1 1junk",
        "CSPEC 4294967300 256 4", "CSPEC 4 4294967552 4", "CSPEC 4 256 4294967300",
        "CSPEC 4 256 4 4294967297", "CSPEC 4 256 4 1 4294967297",
        "CSPEC 4 256 4 -4294967295", "CSPEC 4 256 4 1 -4294967295",
        "CSPEC 4 256 4 +", "CSPEC 4 256 4 1 18446744073709551616",
    };
    for (unsigned j = 0; j < sizeof(invalid) / sizeof(invalid[0]); j++) {
        reset();
        assert(cont_command(invalid[j]));
        assert(!strcmp(output, "ERR cspec_args\n"));
        assert(!capture_calls && !dump_starts && !tune_calls && !allocation_calls);
    }
    struct { const char *line; unsigned mode, lines; } valid[] = {
        {"CSPEC 4 256 4", 1, 8}, {"CSPEC 4 256 4 0", 0, 8},
        {"CSPEC 4 256 4 2 2", 2, 4}, {"CSPEC\t+4\t0256\t4\t1\t1  ", 1, 8},
    };
    for (unsigned j = 0; j < sizeof(valid) / sizeof(valid[0]); j++) {
        reset();
        assert(cont_command(valid[j].line));
        char ack[80];
        snprintf(ack, sizeof(ack), "OK CSPEC 8000000 256 4 %u 8192 %u\n", valid[j].mode, valid[j].lines);
        assert(!strncmp(output, ack, strlen(ack)) && dump_starts > 0);
    }
}

#include "c5_demod_parse_test.h"
#include "c5_demod_time_test.h"
#include "c5_vfm_backpressure_test.h"

int main(void) {
    test_invalid_dimensions();
    test_valid_dimensions();
    test_sweep_step_wrap();
    test_cic_wrap();
    test_stream_negative_samples();
    test_gfsk_rate_overflow();
    test_ddc_saturates();
    test_ddc_arguments();
    test_demod_stats_length();
    test_dc_auto_flag_bounds();
    test_dc_auto_only_on_stream_starts();
    test_continuous_stats_totals();
    test_continuous_stats_follow_latest_run();
    test_continuous_stats_output_bounds();
    test_cgrid_argument_bounds();
    test_cgrid_scheduling();
    test_cgrid_adjustment_bounds();
    test_cgrid_wait_cancellation();
    test_cgrid_completed_copy_on_rearm_stop();
    test_cgrid_wait_adjustment_and_limits();
    test_gain_requests_validate_before_state_changes();
    test_stream_optional_argument_rejections();
    test_stream_optional_defaults_and_limits();
    test_cspec_optional_argument_rejections();
    test_demod_parsing();
    test_demod_timestamp_bounds();
    test_vfm_backpressure_keeps_sync();
    test_vfm_backpressure_stall();
    test_vfm_output_header_reservation();
    puts("PASS C5 command bounds, sweep steps and CIC wrap");
    return 0;
}
