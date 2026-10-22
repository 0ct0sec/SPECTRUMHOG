# SPECTRUMHOG: ESP32-C5 only. The receiver, tuning and DSP come from ESPsoup /
# ESP-SDR (families/, targets/esp32c5/, common/, diagnostics/); SPECTRUMHOG's
# own commands live in hog/.
if(NOT IDF_TARGET STREQUAL "esp32c5")
    message(FATAL_ERROR "SPECTRUMHOG firmware targets the ESP32-C5 only (IDF_TARGET=${IDF_TARGET}); run idf.py set-target esp32c5")
endif()

# Diagnostic builds (never for release images): volatile register probes.
option(SAMPLE_RATE_PROBE "Build volatile hardware sample-rate diagnostics" OFF)
option(FILTER_REGISTER_PROBE "Build analog filter register diagnostics" OFF)
option(C5_TUNE_PROBE "Build extended tuning diagnostics (FREQEX)" OFF)
option(C5_GAP_PROBE "Build C5 dump-bank gap diagnostics" OFF)
option(RING_PROBE "Build ring diagnostics (unused on the C5)" OFF)
set(probes SAMPLE_RATE_PROBE FILTER_REGISTER_PROBE C5_TUNE_PROBE C5_GAP_PROBE RING_PROBE)

set(sources
    "families/c5_c6_c61/receiver.c"
    "common/burst_serial.c"
    "common/spectrum.c"
    "common/spectrum_stats.c")

# esp_driver_tsens: on-chip temperature (TEMP?); esp_driver_parlio, esp_driver_gpio,
# esp_driver_dma: the gap-free PARLIO capture path and gap diagnostics.
set(dependencies
    esp_phy esp_wifi nvs_flash esp_timer esp_driver_uart esp-dsp
    esp_driver_usb_serial_jtag esp_driver_tsens esp_driver_parlio esp_driver_gpio esp_driver_dma)

idf_component_register(SRCS ${sources}
    PRIV_INCLUDE_DIRS "common" "targets/esp32c5" "families/c5_c6_c61" "diagnostics" "hog"
    REQUIRES ${dependencies})

# The modem owns SRAM bank 1 (0x40820000-0x4083ffff) while the dump engine runs;
# the linker guard keeps every static section below it.
target_link_options(${COMPONENT_LIB} INTERFACE
    "-T${CMAKE_CURRENT_LIST_DIR}/targets/esp32c5/sram_guard.ld")

foreach(probe IN LISTS probes)
    if(${probe})
        target_compile_definitions(${COMPONENT_LIB} PRIVATE "${probe}=1")
    endif()
endforeach()
