# SPECTRUMHOG firmware for the Seeed Studio XIAO ESP32-C5.
# Derived from ESPsoup firmware / ESP-SDR (GPL-3.0); see NOTICE.
cmake_minimum_required(VERSION 3.16)

# esp-dsp is a pinned git submodule (components/esp-dsp); the component
# manager stays disabled so builds are reproducible offline.
set(ENV{IDF_COMPONENT_MANAGER} "0")
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
idf_build_set_property(MINIMAL_BUILD ON)
project(spectrumhog)
