cmake_minimum_required(VERSION 3.16)
project(hog_tetra_bridge C CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_C_STANDARD 11)
if(NOT TETRA_SOURCE)
  message(FATAL_ERROR "Pass -DTETRA_SOURCE=/path/to/pinned/sdr-tetra-analyzer")
endif()
set(SRC "${TETRA_SOURCE}/sdrpp-tetra-demodulator/src")
set(DEC "${SRC}/decoder")
set(CORE "${TETRA_SOURCE}/third_party/sdrpp/core/src")
file(GLOB DEC_SRC "${SRC}/dsp/*.cpp" "${DEC}/src/*.c"
     "${DEC}/src/crypto/*.c" "${DEC}/src/lower_mac/*.c" "${DEC}/src/phy/*.c")
foreach(f cdec_tet sub_cd tetra_op sdec_tet sub_sc_d sub_dsp fbas_tet fexp_tet fmat_tet)
  list(APPEND DEC_SRC "${DEC}/codec/c-code/${f}.c")
endforeach()
# Intercept received signalling primitives for CRC counts and freshness.
# Only the defining translation unit is renamed; the decoder stays unchanged.
set_source_files_properties("${DEC}/src/tetra_upper_mac.c" PROPERTIES
  COMPILE_DEFINITIONS "upper_mac_prim_recv=hog_original_upper_mac_prim_recv")
set_source_files_properties("${DEC}/src/tetra_common.c" PROPERTIES
  COMPILE_DEFINITIONS "tetra_codec_begin=hog_original_tetra_codec_begin")
# The recorder assumes traffic always moves off the control carrier. A
# single-carrier listener must also accept clear traffic on the other slots of
# that carrier. Keep the strict service/E2EE gate and remove only that assumption.
file(READ "${DEC}/src/lower_mac/tetra_lower_mac.c" LOWER)
set(GATE "if (play && tms->clear_only && tms->own_carrier_hz &&")
set(MCCH "if (play && tms->own_carrier_hz && tms->t_display_st->dl_freq\n\t\t\t    && tms->t_display_st->dl_freq == (int)tms->own_carrier_hz)\n\t\t\t\tplay = false;")
string(FIND "${LOWER}" "${GATE}" GATE_AT)
string(FIND "${LOWER}" "${MCCH}" MCCH_AT)
if(GATE_AT EQUAL -1 OR MCCH_AT EQUAL -1)
  message(FATAL_ERROR "Pinned lower MAC source changed; review clear-speech gates")
endif()
string(REPLACE "${GATE}" "if (play && tms->clear_only &&" LOWER "${LOWER}")
string(REPLACE "${MCCH}" "/* Clear speech may share the MCCH carrier. */" LOWER "${LOWER}")
file(WRITE "${CMAKE_CURRENT_BINARY_DIR}/hog_lower_mac.c" "${LOWER}")
list(REMOVE_ITEM DEC_SRC "${DEC}/src/lower_mac/tetra_lower_mac.c")
list(APPEND DEC_SRC "${CMAKE_CURRENT_BINARY_DIR}/hog_lower_mac.c")
find_path(VOLK_INCLUDE_DIR volk/volk.h REQUIRED)
find_library(VOLK_LIBRARY volk REQUIRED)
find_package(Threads REQUIRED)
add_executable(hog-tetra-rx ../tetra_bridge.cpp ${DEC_SRC})
target_include_directories(hog-tetra-rx PRIVATE "${TETRA_SOURCE}/src" "${SRC}"
  "${DEC}/src" "${DEC}/codec" "${CORE}" "${VOLK_INCLUDE_DIR}")
target_compile_options(hog-tetra-rx PRIVATE $<$<COMPILE_LANGUAGE:C>:-fwrapv>)
target_link_libraries(hog-tetra-rx PRIVATE "${VOLK_LIBRARY}" Threads::Threads m)
install(TARGETS hog-tetra-rx RUNTIME DESTINATION bin)
