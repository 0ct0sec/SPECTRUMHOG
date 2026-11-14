/* SPDX-License-Identifier: GPL-3.0-or-later */
/* The unrolled receiver loop must preserve each wrapped lag-D phase step,
 * including large excursions that cannot be replaced by one endpoint step. */
#include <stdint.h>
#include <stdio.h>
#include "demod_dsp.h"

static unsigned phase(uint32_t word, unsigned shift) {
    unsigned i = (word >> shift) & 63;
    unsigned q = (word >> (10 + shift)) & 63;
    return vf_atan_tab[i + 64 * q];
}

static int reference(const uint32_t *words, unsigned bin, unsigned B,
                     unsigned D, unsigned shift) {
    int sum = 0;
    for (unsigned j = 0; j < B; j += D) {
        unsigned pos = bin * B + j;
        int delta = (int)phase(words[pos], shift)
                  - (int)phase(words[pos >= D ? pos - D : 0], shift);
        if (delta >= 128) delta -= 256;
        if (delta < -128) delta += 256;
        sum += delta;
    }
    return B == 2 ? 2 * sum : sum;
}

int main(void) {
    uint32_t words[8192], random = 0x390aa531;
    int16_t bins[4096];
    const unsigned lengths[] = {1, 2, 17, 2048};
    for (unsigned pattern = 0; pattern < 3; pattern++) {
        for (unsigned n = 0; n < 8192; n++) {
            random ^= random << 13; random ^= random >> 17; random ^= random << 5;
            words[n] = pattern == 0 ? random : pattern == 1 ? (n & 1 ? 0x7ffff : 0x80000) : 0;
        }
        for (unsigned B = 2; B <= 4; B *= 2) {
            for (unsigned D = 1; D <= B; D *= 2) {
                for (unsigned shift = 0; shift <= 4; shift++) {
                    vf_t state = {.B = B, .D = D, .qs = shift, .tab = vf_atan_tab};
                    for (unsigned l = 0; l < sizeof(lengths) / sizeof(*lengths); l++) {
                        unsigned count = lengths[l];
                        vf_disc(&state, words, count, bins);
                        for (unsigned b = 0; b < count; b++) {
                            int expected = reference(words, b, B, D, shift);
                            if (bins[b] != expected) {
                                fprintf(stderr, "pattern %u B %u D %u shift %u bin %u: %d != %d\n",
                                        pattern, B, D, shift, b, bins[b], expected);
                                return 1;
                            }
                        }
                    }
                }
            }
        }
    }
    puts("PASS: all discriminator rates, decimations, shifts and phase wraps");
    return 0;
}
