/* SPDX-License-Identifier: GPL-3.0-or-later
 * Demodulator parser regressions, included by the mocked command harness. */
static void demod_test_args(char *out, size_t size, const char *const *fields, unsigned count, unsigned replace, const char *bad) {
    out[0] = 0;
    for (unsigned j = 0; j < count; j++) {
        size_t used = strlen(out);
        int added = snprintf(out + used, size - used, "%s%s", j ? " " : "", j == replace ? bad : fields[j]);
        assert(added >= 0 && (size_t)added < size - used);
    }
}

static void test_demod_parser_tokens(void) {
    const char *const vf_fields[] = {"2", "192", "1", "2", "3", "1000", "16", "5", "4"};
    const char *const gf_fields[] = {"2", "1000", "0", "42", "0x8e89bed6", "16", "2", "-1", "1"};
    const char *const bad_unsigned[] = {"junk", "0junk", "4294967296", "-1", "+", "++1"};
    char args[256]; vf_t vf, saved_vf; gf_t gf, saved_gf; vc_t saved_color;
    reset();
    memset(&vf, 0xa5, sizeof(vf)); saved_vf = vf;
    memset(&gf, 0xa5, sizeof(gf)); saved_gf = gf;
    memset(&vc_cfg, 0x5a, sizeof(vc_cfg)); saved_color = vc_cfg;
    for (unsigned position = 0; position < 9; position++) {
        for (unsigned bad = 0; bad < sizeof(bad_unsigned) / sizeof(bad_unsigned[0]); bad++) {
            demod_test_args(args, sizeof(args), vf_fields, position + 1, position, bad_unsigned[bad]);
            assert(!vf_parse(args, &vf));
            assert(!memcmp(&vf, &saved_vf, sizeof(vf)) && !memcmp(&vc_cfg, &saved_color, sizeof(vc_cfg)));
            if (position == 4 || position == 7) continue;  /* hex and signed fields have their own limits */
            demod_test_args(args, sizeof(args), gf_fields, position < 3 ? 3 : position + 1, position, bad_unsigned[bad]);
            assert(!gf_parse(args, 4, &gf));
            assert(!memcmp(&gf, &saved_gf, sizeof(gf)));
        }
    }
    const char *bad_hex[] = {"junk", "0x", "0X", "-1", "100000000", "18e89bed6", "8e89bed6g", "+", "++1"};
    for (unsigned j = 0; j < sizeof(bad_hex) / sizeof(bad_hex[0]); j++) {
        demod_test_args(args, sizeof(args), gf_fields, 9, 4, bad_hex[j]);
        assert(!gf_parse(args, 4, &gf) && !memcmp(&gf, &saved_gf, sizeof(gf)));
    }
    const char *bad_channel[] = {"junk", "37junk", "2147483648", "-2147483649", "4294967333", "-+1", "--1"};
    for (unsigned j = 0; j < sizeof(bad_channel) / sizeof(bad_channel[0]); j++) {
        demod_test_args(args, sizeof(args), gf_fields, 9, 7, bad_channel[j]);
        assert(!gf_parse(args, 4, &gf) && !memcmp(&gf, &saved_gf, sizeof(gf)));
    }
    assert(!vf_parse("2 128 0 0 1 536870912", &vf));
    assert(!vf_parse("2 128 0 0 1 4294968", &vf));
    assert(!vf_parse("2 128 0 0 1 850 0 0 2 extra", &vf));
    assert(!gf_parse("2 1000 0 37 8e89bed6 32 1 -1 0 extra", 4, &gf));
    assert(!gf_parse("2 1000 1", 4, &gf));
    assert(!gf_parse("2 1000 0", UINT32_MAX, &gf));
    assert(!memcmp(&vf, &saved_vf, sizeof(vf)) && !memcmp(&vc_cfg, &saved_color, sizeof(vc_cfg)));
    assert(!memcmp(&gf, &saved_gf, sizeof(gf)));

    /* Every omitted suffix retains its documented defaults. */
    for (unsigned fields = 0; fields <= 9; fields++) {
        demod_test_args(args, sizeof(args), vf_fields, fields, 9, NULL);
        assert(vf_parse(args, &vf));
        assert(vf.D == (fields >= 1 ? 2u : 0u) && vf.px == (fields >= 2 ? 192u : 128u));
        assert(vf.std_force == (fields >= 3 ? 1u : 0u) && vf.pol_force == (fields >= 4 ? 1u : 0u));
        assert(vf.sel == (fields >= 5 ? 3u : 1u) && vf.rate_Bps == (fields >= 6 ? 1000000u : 850000u));
        assert(vc_cfg.nseg == (fields >= 7 ? 16u : 0u) && vc_cfg.every == (fields >= 8 ? 5u : 0u) && vc_cfg.step == (fields >= 9 ? 4u : 2u));
        vf.fin = 20000000; assert(vf_init(&vf) && vf.D == 2);
    }
    assert(vf_parse(" \t", &vf)); vf.fin = 10000000; assert(vf_init(&vf) && vf.D == 1);
    assert(vf_parse("+2\t00128 0 1 1 4294967 0 0 2 \t", &vf));
    assert(vf.rate_Bps == 4294967000u && vf.pol_force == 2 && !vc_cfg.nseg);
    assert(vf_parse("2 128 0 0 1 0", &vf) && !vf.rate_Bps);
    for (unsigned fields = 3; fields <= 9; fields++) {
        demod_test_args(args, sizeof(args), gf_fields, fields, 9, NULL);
        assert(gf_parse(args, 4, &gf));
        assert(gf.R == 2 && gf.sps == 4 && gf.mode == 0 && gf.sync == 0x8e89bed6u);
        assert(gf.len == (fields >= 4 ? 42u : 37u) && gf.nbits == (fields >= 6 ? 16u : 32u));
        assert(gf.maxerr == (fields >= 7 ? 2u : 1u) && gf.chan == ble_chan_of(frequency_mhz) && gf.okonly == (fields >= 9 ? 1u : 0u));
    }
    assert(gf_parse("2 1000 2", 4, &gf) && gf.len == 32 && gf.nbits == 16 && !gf.sync);
    const char *hex[] = {"8e89bed6", "8E89BED6", "0x8E89bed6", "+0X8E89BED6", "+8e89bed6"};
    for (unsigned j = 0; j < sizeof(hex) / sizeof(hex[0]); j++) {
        demod_test_args(args, sizeof(args), gf_fields, 5, 4, hex[j]);
        assert(gf_parse(args, 4, &gf) && gf.sync == 0x8e89bed6u);
    }
    assert(gf_parse("+2\t01000 1 32 FFFFFFFF 32 0 +2147483647 1 \t", 4, &gf));
    assert(gf.sync == UINT32_MAX && gf.chan == INT32_MAX && gf.okonly == 1);
    assert(gf_parse("2 1000 0 37 0 32 1 -2147483648", 4, &gf) && !gf.sync && gf.chan == ble_chan_of(frequency_mhz));
    assert(gf_parse("2 1000 0 37 0 32 1 -0", 4, &gf) && gf.chan == 0);

    const char *p = "9223372036854775807"; int64_t timestamp = 0;
    assert(dm_signed(&p, INT64_MAX, &timestamp) && !*p && timestamp == INT64_MAX);
    p = "-9223372036854775808";
    assert(dm_signed(&p, INT64_MAX, &timestamp) && !*p && timestamp == INT64_MIN);
    p = "9223372036854775808"; assert(!dm_signed(&p, INT64_MAX, &timestamp));
    p = "-9223372036854775809"; assert(!dm_signed(&p, INT64_MAX, &timestamp));
    memset(&vc_cfg, 0, sizeof(vc_cfg));
}

static void test_demod_command_parse_rejections(void) {
    struct { const char *line, *error; bool vector; } cases[] = {
        {"VFM 2 junk", "vfm", false}, {"VFM 4294967298", "vfm", false}, {"VFM 2junk", "vfm", false},
        {"VFM 2 4294967298", "vfm", false}, {"VFM 2 2 4294967424", "vfm", false},
        {"VFM 2 2 128 0 0 1 536870912", "vfm", false},
        {"GFSK 4 2 1000 0 junk", "gfsk", false}, {"GFSK 4 2 1000 0junk", "gfsk", false},
        {"GFSK 4294967300 2 1000 0", "gfsk", false}, {"GFSK 4 4294967298 1000 0", "gfsk", false},
        {"GFSK 4 2 4294968296 0", "gfsk", false}, {"GFSK 4 2 1000 0 37 18e89bed6", "gfsk", false},
        {"VFMDATA 2 2048 junk", "vfmdata", false}, {"VFMDATA 4294967298 2048", "vfmdata", false},
        {"VFMDATA 2 4294969344", "vfmdata", false}, {"VFMDATA 2 2048junk", "vfmdata", false},
        {"GFDATA 4 1024 2 1000 0 junk", "gfdata", false}, {"GFDATA 4294967300 1024 2 1000 0", "gfdata", false},
        {"GFDATA 4 4294968320 2 1000 0", "gfdata", false}, {"GFDATA 4 1024junk 2 1000 0", "gfdata", false},
        {"DMVFM 4294967298 512 0 0 1", "dmvfm", true}, {"DMVFM 2 4294967808 0 0 1", "dmvfm", true},
        {"DMVFM 2 512 4294967296 0 1", "dmvfm", true}, {"DMVFM 2 512 0 9223372036854775808 1", "dmvfm", true},
        {"DMVFM 2 512 0 -9223372036854775809 1", "dmvfm", true}, {"DMVFM 2 512 0 0 4294967297", "dmvfm", true},
        {"DMVFM 2 512 0 0 1junk", "dmvfm", true}, {"DMVFM 2 512 0 0 1 junk", "dmvfm", true},
        {"DMGF 4294967300 512 1 2 1000 0", "dmgf", true}, {"DMGF 4 4294967808 1 2 1000 0", "dmgf", true},
        {"DMGF 4 512 4294967297 2 1000 0", "dmgf", true}, {"DMGF 4 512 1junk 2 1000 0", "dmgf", true},
        {"DMGF 4 512 1 2 1000 0 junk", "dmgf", true},
    };
    dc_auto = true;
    for (unsigned j = 0; j < sizeof(cases) / sizeof(cases[0]); j++) {
        reset();
        if (cases[j].vector) { assert(demod_command("DMLOAD 0 0")); output_len = 0; output[0] = 0; }
        unsigned allocations = allocation_calls, calibration_runs = dc_runs;
        vf_t saved_vf = dm_vs; gf_t saved_gf = dm_gs; vc_t saved_color = vc_cfg;
        assert(dc_run_command(cases[j].line));
        char error[40]; snprintf(error, sizeof(error), "ERR %s_args\n", cases[j].error);
        assert(!strcmp(output, error));
        assert(!capture_calls && !tune_calls && !dump_starts && allocation_calls == allocations && dc_runs == calibration_runs);
        assert(!memcmp(&dm_vs, &saved_vf, sizeof(dm_vs)) && !memcmp(&dm_gs, &saved_gf, sizeof(dm_gs)) && !memcmp(&vc_cfg, &saved_color, sizeof(vc_cfg)));
        dm_release();
    }
    dc_auto = false;
}

static void test_demod_vector_parse_continuation(void) {
    for (unsigned gf = 0; gf <= 1; gf++) {
        reset();
        assert(demod_command("DMLOAD 0 0"));
        assert(demod_command(gf ? "DMGF +4 0512 +1 +2 01000 0 37 0X8E89BED6 32 1 -1 0" : "DMVFM +2 0512 +0 -100 +1"));
        const char *bad[] = {
            gf ? "DMGF 4 512 0 junk" : "DMVFM 2 512 0 0 0 junk",
            gf ? "DMGF 4 512 0 2 1000 0 37 100000000" : "DMVFM 2 512 0 0 0 4294967298",
        };
        for (unsigned j = 0; j < sizeof(bad) / sizeof(bad[0]); j++) {
            output_len = 0; output[0] = 0;
            unsigned allocations = allocation_calls;
            vf_t saved_vf = dm_vs; gf_t saved_gf = dm_gs; vc_t saved_color = vc_cfg;
            assert(demod_command(bad[j]));
            assert(!strcmp(output, gf ? "ERR dmgf_args\n" : "ERR dmvfm_args\n") && allocation_calls == allocations);
            assert(!memcmp(&dm_vs, &saved_vf, sizeof(dm_vs)) && !memcmp(&dm_gs, &saved_gf, sizeof(dm_gs)) && !memcmp(&vc_cfg, &saved_color, sizeof(vc_cfg)));
        }
        output_len = 0; output[0] = 0;
        assert(demod_command(gf ? "DMGF 4 512 0" : "DMVFM 2 512 0 100 0"));
        assert(!strncmp(output, gf ? "DMG " : "DMV ", 4));
        output_len = 0; output[0] = 0;
        vc_t saved_color = vc_cfg;
        assert(demod_command(gf ? "DMGF 4 512 0 2 1000 2" : "DMVFM 2 512 0 200 0 2 192 0 0 1 850 16 5 2"));
        assert(!strncmp(output, gf ? "DMG " : "DMV ", 4));
        assert(gf ? dm_gs.mode == 0 : dm_vs.px == 128);
        assert(!memcmp(&vc_cfg, &saved_color, sizeof(vc_cfg)));
        dm_release();
    }
    reset();
    assert(demod_command("VFMDATA +2 02048 \t")); assert(capture_calls == 1);
    reset();
    assert(demod_command("GFDATA +4 01024 +2 01000 0 37 +0X8E89BED6 32 1 -1 0")); assert(capture_calls == 1);
}

static void test_demod_vector_reset_validation(void) {
    struct { const char *line; bool gf; } invalid[] = {
        {"DMVFM 2 512 0 0 1 3", false}, {"DMVFM 2 512 0 0 1 2 8", false},
        {"DMGF 4 512 1 8 1000 0", true}, {"DMGF 4 512 1 2 1000 3", true},
        {"DMGF 4 512 1 2 1000 0 0", true}, {"DMGF 4 512 1 2 1000 0 37 8e89bed6 32 3", true},
    };
    for (unsigned j = 0; j < sizeof(invalid) / sizeof(invalid[0]); j++) {
        reset();
        assert(demod_command("DMLOAD 0 0"));
        assert(demod_command(invalid[j].gf ? "DMGF 4 512 1 2 1000 0" : "DMVFM 2 512 0 0 1"));
        output_len = 0; output[0] = 0;
        vf_t saved_vf = dm_vs; gf_t saved_gf = dm_gs; vc_t saved_color = vc_cfg;
        unsigned allocations = allocation_calls, live = live_allocations;
        assert(demod_command(invalid[j].line));
        assert(!strcmp(output, invalid[j].gf ? "ERR dmgf_args\n" : "ERR dmvfm_args\n"));
        assert(allocation_calls == allocations && live_allocations == live);
        assert(!memcmp(&dm_vs, &saved_vf, sizeof(dm_vs)) && !memcmp(&dm_gs, &saved_gf, sizeof(dm_gs)) && !memcmp(&vc_cfg, &saved_color, sizeof(vc_cfg)));
        output_len = 0; output[0] = 0;
        assert(demod_command(invalid[j].gf ? "DMGF 4 512 0" : "DMVFM 2 512 0 100 0"));
        assert(!strncmp(output, invalid[j].gf ? "DMG " : "DMV ", 4));
        assert(invalid[j].gf ? dm_gs.blocks == saved_gf.blocks + 1 : dm_vs.blocks == saved_vf.blocks + 1);
        /* A later valid reset still replaces the old settings and restarts statistics. */
        assert(demod_command(invalid[j].gf ? "DMGF 4 512 1 2 1000 2" : "DMVFM 2 512 0 200 1 2 192"));
        assert(invalid[j].gf ? dm_gs.mode == 2 && dm_gs.blocks == 1 : dm_vs.px == 192 && dm_vs.blocks == 1);
        dm_release();
    }
}

static void test_demod_parsing(void) {
    test_demod_parser_tokens();
    test_demod_command_parse_rejections();
    test_demod_vector_parse_continuation();
    test_demod_vector_reset_validation();
}
