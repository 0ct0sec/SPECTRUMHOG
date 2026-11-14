/* SPDX-License-Identifier: GPL-3.0-or-later
 * A full transport ring must suppress pixels without suspending video sync. */
static uint64_t vfm_test_sample;
static double vfm_test_phase;
static void vfm_test_video(unsigned n) {
    for (unsigned j = 0; j < n; j++, vfm_test_sample++) {
        unsigned ln = (unsigned)(vfm_test_sample / 1280 % 625) + 1;
        unsigned x = (unsigned)(vfm_test_sample % 1280), half = x % 640;
        bool broad = ln <= 2 || ln == 314 || ln == 315 ||
                     (ln == 3 && x < 640) || (ln == 313 && x >= 640);
        bool equal = ln <= 5 || (ln >= 311 && ln <= 317) || ln >= 624;
        bool sync = broad ? half < 546 : equal ? half < 47 : x < 94;
        double f = sync ? -2000000.0 : x >= 210 && !equal ? 1500000.0 : 0;
        vfm_test_phase = fmod(vfm_test_phase + f * (2 * M_PI / 20000000), 2 * M_PI);
        int i = (int)lround(180 * cos(vfm_test_phase));
        int q = (int)lround(180 * sin(vfm_test_phase));
        dump[j] = ((unsigned)i & 1023) | (((unsigned)q & 1023) << 10);
    }
}

static void test_vfm_backpressure_keeps_sync(void) {
    reset();
    cgrid_period = 0; cgrid_t0 = 0;
    block_serial = true; prefill_ring = 8192 - 16;
    generate_dump = vfm_test_video;
    vfm_test_sample = 23 * 1280; vfm_test_phase = 0;
    control_at_us = 2500;
    assert(demod_command("VFM 2 1 256 1 2 1 800"));
    /* This many RF blocks cross several vertical intervals while the full
     * ring has room for neither pixels nor an idle header. The former wait
     * loop processed zero blocks in the same situation. */
    assert(vf_last.blocks > 150 && vf_last.l_sync > 1000);
    assert(vf_last.vsyncs > 1 && vf_last.locked && vf_last.vlocked);
    assert(vf_last.l_out == 0 && vf_last.l_drop_rate > 1000);
    assert(strstr(output, "END VFM 0 ") && strstr(output, " stop\n"));
    assert(control_polls > 150 && analog_applies == 1 && analog_restores == 1);
    assert(!live_allocations && !hardware_armed);
}

static void test_vfm_backpressure_stall(void) {
    reset();
    cgrid_period = 0; cgrid_t0 = 0;
    memset(dump, 0, sizeof(dump));
    block_serial = true; prefill_ring = 8192 - 16;
    timer_step = 100000; run_control_idle = true;
    assert(demod_command("VFM 2 1 96 0 0 1 800"));
    assert(strstr(output, " stalled\n") && timer_us < 10000000);
    assert(vf_last.blocks > 1 && analog_applies == 1 && analog_restores == 1);
    assert(!live_allocations && !hardware_armed);
}

static void test_vfm_output_header_reservation(void) {
    const unsigned widths[] = {16, 96, 256};
    for (unsigned w = 0; w < sizeof(widths) / sizeof(widths[0]); w++) {
        const unsigned px = widths[w], rec = VF_REC + px;
        const unsigned room[] = {0, 159, 160, 160 + rec - 1, 160 + rec, 4096, 8192};
        for (unsigned j = 0; j < sizeof(room) / sizeof(room[0]); j++) {
            reset(); block_serial = true;
            assert(ring_open_sz(8192));
            st_head = st_ring_size - room[j];
            unsigned n = vfm_output_limit(px, 8);
            if (room[j] < 160 + rec) assert(!n);
            else assert(n > 0 && n <= 8);
            if (n) {
                char header[VFM_HEADER_BYTES]; uint8_t payload[8 * (VF_REC + 256)] = {0};
                int len = snprintf(header, sizeof(header),
                    "VFL %" PRIu32 " %" PRId64 " %u %u %" PRIu32 " %08" PRIx32 " %" PRId32 " %" PRId32 " %u\n",
                    UINT32_MAX, INT64_MIN, n, px, UINT32_MAX, UINT32_MAX, INT32_MIN, INT32_MIN, UINT32_MAX);
                assert(len > 0 && (unsigned)len < sizeof(header));
                assert(ring_frame(header, (unsigned)len, payload, n * rec));
                assert(ring_used() <= st_ring_size);
            }
            /* End the synthetic stall without a three-second drain wait. */
            block_serial = false; ring_close();
        }
    }
}
