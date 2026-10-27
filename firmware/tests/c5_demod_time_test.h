/* SPDX-License-Identifier: GPL-3.0-or-later
 * Exercise real VFM record generation at signed timestamp boundaries. */
static uint32_t demod_record_time(const uint8_t *record) {
    return (uint32_t)record[4] | (uint32_t)record[5] << 8 | (uint32_t)record[6] << 16 | (uint32_t)record[7] << 24;
}

static vf_t demod_timestamp_state(int16_t *bins, const uint8_t *table, int edge) {
    vf_t state = {.fin = 20000000, .D = 2, .px = 16};
    assert(vf_init(&state));
    /* A locked flywheel with a blank input still emits line records. This
     * isolates timestamp arithmetic from acquisition and signal quality. */
    state.locked = 1; state.std = 1; state.pol = 1;
    state.T16 = VF_T16[1]; state.tip16 = -1600; state.blank16 = 0;
    state.pred = (int64_t)edge * 65536; state.last_meas = INT64_MIN;
    state.bins = bins; state.tab = table;
    return state;
}

static void test_demod_timestamp_bounds(void) {
    const int64_t times[] = {0, 1, -1, INT64_MAX, INT64_MIN, INT64_MAX / 16 + 1, INT64_MIN / 16 - 1};
    uint32_t words[2048] = {0}; int16_t bins[VFP_KEEP + 1024 + 1];
    uint8_t output_record[VF_REC + 16], baseline[VF_REC + 16];
    uint32_t baseline_time = 0; int64_t baseline_prediction = 0;
    for (int edge = -10; edge <= 10; edge += 20) {
        for (unsigned j = 0; j < sizeof(times) / sizeof(times[0]); j++) {
            memset(bins, 0, sizeof(bins));
            vf_t state = demod_timestamp_state(bins, vf_atan_tab, edge);
            assert(vf_block(&state, words, 2048, 0, times[j], output_record, 1) == 1);
            if (!j) {
                memcpy(baseline, output_record, sizeof(baseline));
                baseline_time = demod_record_time(baseline); baseline_prediction = state.pred;
                assert(edge < 0 ? baseline_time > UINT32_MAX - 100 : baseline_time < 100);
            }
            assert(demod_record_time(output_record) == baseline_time + (uint32_t)times[j] * 16u);
            assert(!memcmp(output_record, baseline, 4) && !memcmp(output_record + VF_REC, baseline + VF_REC, 16));
            assert(state.pred == baseline_prediction && state.lines == 2);
        }
    }

    /* PARLIO carries part of the previous block. Subtracting its duration
     * from INT64_MIN must wrap the wire timestamp without signed overflow. */
    uint8_t samples[8192] = {0};
    for (unsigned j = 0; j < sizeof(times) / sizeof(times[0]); j++) {
        memset(bins, 0, sizeof(bins));
        vf_t state = demod_timestamp_state(bins, vf_ptab, 10); state.src = 1;
        assert(vf_block_p8(&state, samples, sizeof(samples), 0, 0, output_record, 1) == 1);
        assert(vf_block_p8(&state, samples, sizeof(samples), 0, times[j], output_record, 1) == 1);
        assert(state.cx_keepb == VFP_KEEP * 8);
        if (!j) {
            memcpy(baseline, output_record, sizeof(baseline));
            baseline_time = demod_record_time(baseline); baseline_prediction = state.pred;
        }
        assert(demod_record_time(output_record) == baseline_time + (uint32_t)times[j]);
        assert(!memcmp(output_record, baseline, 4) && !memcmp(output_record + VF_REC, baseline + VF_REC, 16));
        assert(state.pred == baseline_prediction);
    }

    reset();
    assert(demod_command("DMLOAD 0 0"));
    const char *commands[] = {"DMVFM 2 512 0 9223372036854775807 1", "DMVFM 2 512 0 -9223372036854775808 1"};
    for (unsigned j = 0; j < sizeof(commands) / sizeof(commands[0]); j++) {
        output_len = 0; output[0] = 0;
        assert(demod_command(commands[j]) && !strncmp(output, "DMV ", 4));
    }
    dm_release();
}
