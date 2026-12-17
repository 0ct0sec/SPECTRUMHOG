// SPDX-License-Identifier: GPL-3.0-or-later
// Host-side adapter for tools/import_sarge.py. No ESP-IDF or receiver.
#include "warhog/canvas.hpp"
#include "warhog/sarge.hpp"
#include "warhog/ui_model.hpp"
#include <array>
#include <cstdio>
#include <cstdlib>

namespace warhog::ui {
struct Sampler {
    static constexpr int W = 160, H = 80;
    using Picture = std::array<uint16_t, W * H>;

    static void frame(Sarge pig) {
        const auto p = pig.sprite(W / 2, H - 10);
        // Keep the original punctuation for a terminal with no raster graphics.
        const char face[] = {p.ears[0], p.ears[1], p.eye, p.nose[0], p.nose[1], p.tail,
                             char(p.faceRight), char(p.x), char(p.y), char(pig.biome())};
        std::fwrite(face, 1, sizeof face, stdout);
        Picture pixels;
        Canvas canvas(pixels.data(), W, H);
        std::array<uint8_t, W * H> packed{};
        // All scenery is shaded in eighths of the chosen ink. The other
        // looks only add ink, so they share the same scene and movement.
        for (int look : {0, 4, 6, 7}) {
            pig.cosmetic_ = look;
            pig.draw(canvas, 0, 0, W, H);
            for (size_t i = 0; i < pixels.size(); ++i) {
                if (!look) {
                    int shade = 0;
                    while (shade <= 8 && windowShade(Classic, Pink, shade) != pixels[i]) ++shade;
                    if (shade > 8) std::abort();
                    packed[i] = shade;
                } else if (pixels[i] == Pink && (packed[i] & 15) != 8) {
                    packed[i] |= (1 << look);
                }
            }
        }
        std::fwrite(packed.data(), 1, packed.size(), stdout);
    }

    static void sample(int index, int biome) {
        using sarge::Gag;
        Model model;
        model.ownerReady = model.radioReady = model.storageReady = true;
        model.activity = Activity::Surveying;
        Sarge pig;
        pig.seed(0x5A17C0DEu + index);
        pig.update(model, 0, W, H);
        pig.park();
        pig.still_ = false;
        pig.biomes_[2] = biome;
        const int mood = index - int(Gag::Count);
        if (mood >= 0) {
            pig.idleMs_ = 5000;
            pig.feel(Sarge::Mood(mood), 5000);
            pig.blinkInMs_ = mood == int(Sarge::Mood::Sleepy) ? 5000 : 1600;
        } else {
            pig.perform(Gag(index));
        }
        for (int ms = 100; ms <= 20000; ms += 100) {
            pig.update(model, ms, W, H);
            frame(pig);
            if (mood >= 0 ? ms == 3200 : pig.gag() == Gag::None) return;
        }
        std::abort();  // A changed script should never be silently truncated.
    }
};
}

int main(int argc, char** argv) {
    if (argc != 2) return 1;
    using namespace warhog::ui;
    const int index = std::atoi(argv[1]), biomes = int(sarge::Biome::Count);
    // Keep his surroundings when he settles back into a resting expression.
    if (index < int(sarge::Gag::Count)) Sampler::sample(index, index % biomes);
    else for (int i = 0; i < biomes; ++i) Sampler::sample(index, i);
    return std::ferror(stdout) ? 1 : 0;
}
