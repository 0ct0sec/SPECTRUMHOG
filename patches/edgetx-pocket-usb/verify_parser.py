#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Compile the selected EdgeTX parser/decoder with a small native test harness.

Usage: python3 verify_parser.py /path/to/patched/edgetx
Requires a native C++ compiler. Does not open serial ports or fetch sources.
The generated unit compiles the actual parser, CRC implementation and channel
decoder from that tree. Only model/driver/timer surroundings are substituted.
"""
from pathlib import Path
import argparse
import re
import shutil
import subprocess
import tempfile


def function(source, signature):
    start = source.index(signature)
    brace = source.index("{", start)
    depth = 1
    end = brace + 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[start:end]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--compiler", default="c++")
    args = parser.parse_args()
    src = args.source / "radio/src"
    crossfire = (src / "telemetry/crossfire.cpp").read_text()
    decoder = function(crossfire, "void crossfireProcessChannelsFrame(")
    # The test surroundings deliberately model one Pocket target. Refuse to
    # silently test substitute constants after the selected source changes.
    for path, name, expected in (
        ("trainer.cpp", "TRAINER_IN_VALID_TIMEOUT", "100"),
        ("telemetry/crossfire.cpp", "CROSSFIRE_CH_BITS", "11"),
        ("telemetry/crossfire.cpp", "CROSSFIRE_CH_CENTER", "0x3E0"),
        ("telemetry/crossfire.cpp", "CROSSFIRE_CH_MASK", "((1 << CROSSFIRE_CH_BITS) - 1)"),
        ("telemetry/crossfire.h", "RADIO_ADDRESS", "0xEA"),
        ("telemetry/crossfire.h", "UART_SYNC", "0xC8"),
        ("telemetry/crossfire.h", "CHANNELS_ID", "0x16"),
        ("pulses/modules_helpers.h", "CROSSFIRE_CHANNELS_COUNT", "16"),
        ("dataconstants.h", "MAX_TRAINER_CHANNELS", "16"),
        ("telemetry/telemetry.h", "TELEMETRY_RX_PACKET_SIZE", "128"),
    ):
        match = re.search(r"#define\s+" + name + r"\s+([^\n]+)",
                          (src / path).read_text())
        if not match or match[1].split("//")[0].strip() != expected:
            raise ValueError(f"source constant changed: {name}; review harness")
    serial = (src / "serial.cpp").read_text()
    serial_functions = "\n".join(function(serial, signature) for signature in (
        "static void serialSetCallBacks(", "void serialInit(", "void serialStop("))
    trainer = (src / "trainer.cpp").read_text()
    timer = "\n".join(function(trainer, signature) for signature in (
        "bool isTrainerValid()", "void trainerResetTimer()", "void trainerDecTimer()"))
    with tempfile.TemporaryDirectory(prefix="pocket-parser-") as directory:
        work = Path(directory)
        (work / "telemetry").mkdir()
        (work / "hal").mkdir()
        for name in ("crsf_trainer.cpp", "crsf_trainer.h", "crc.cpp", "crc.h"):
            shutil.copyfile(src / name, work / name)
        (work / "hal/serial_driver.h").write_text('''#pragma once
#include <cstdint>
struct etx_serial_init;
struct etx_serial_driver_t {
  void* (*init)(void*, const etx_serial_init*);
  void (*deinit)(void*);
  void (*sendByte)(void*, uint8_t);
  int (*getByte)(void*, uint8_t*);
  void (*setReceiveCb)(void*, void (*)(uint8_t*, uint32_t));
  void (*setIdleCb)(void*, void (*)(void*), void*);
};
''')
        (work / "telemetry/telemetry.h").write_text(
            "#pragma once\n#define TELEMETRY_RX_PACKET_SIZE 128\n")
        (work / "telemetry/crossfire.h").write_text('''#pragma once
#include <cstdint>
#define RADIO_ADDRESS 0xEA
#define UART_SYNC 0xC8
#define CHANNELS_ID 0x16
#define CROSSFIRE_CHANNELS_COUNT 16
#define CROSSFIRE_CH_BITS 11
#define CROSSFIRE_CH_MASK 2047
#define CROSSFIRE_CH_CENTER 992
void crossfireProcessChannelsFrame(const uint8_t*);
''')
        (work / "edgetx.h").write_text('''#pragma once
#include <algorithm>
#include <cstdint>
using std::min;
#define MAX_TRAINER_CHANNELS 16
#define TRAINER_MODE_CRSF 9
#define TRAINER_IN_VALID_TIMEOUT 100
struct Model { struct { uint8_t mode; } trainerData; };
extern Model g_model;
extern int16_t trainerInput[16];
extern uint8_t trainerInputValidityTimer;
void trainerResetTimer();
''')
        (work / "test.cpp").write_text('''#include <cassert>
#include <cstdio>
#include <cstring>
#include <vector>
#include "edgetx.h"
#include "crsf_trainer.h"
#include "crc.h"
#include "telemetry/crossfire.h"
Model g_model = {{TRAINER_MODE_CRSF}};
int16_t trainerInput[16];
uint8_t trainerInputValidityTimer;
''' + decoder + "\n" + timer + r'''
static void (*receive_cb)(uint8_t*, uint32_t);
static bool context_live = true;
static void set_callback(void* ctx, void (*cb)(uint8_t*, uint32_t)) {
  assert(ctx == &context_live && context_live);
  receive_cb = cb;
}
static bool mirror_live = false;
static int deinit_calls = 0;
static void* driver_init(void*, const etx_serial_init*) {
  context_live = true; return &context_live;
}
static void driver_deinit(void*) {
  assert(context_live && !receive_cb && !mirror_live);
  context_live = false; deinit_calls++;
}
static void send_byte(void*, uint8_t) {}
static const etx_serial_driver_t driver = {
  driver_init, driver_deinit, send_byte, nullptr, set_callback, nullptr};
static void reset() {
  crsfTrainerStop();
  std::fill(trainerInput, trainerInput + 16, 777);
  trainerInputValidityTimer = 0;
  g_model.trainerData.mode = TRAINER_MODE_CRSF;
  crsfTrainerStart(&context_live, &driver);
  assert(receive_cb);
}
static std::vector<uint8_t> frame(std::vector<uint8_t> payload,
                                  uint8_t address=0xEA, uint8_t type=0x16) {
  std::vector<uint8_t> out = {address, uint8_t(payload.size()+2), type};
  out.insert(out.end(), payload.begin(), payload.end());
  out.push_back(crc8(out.data()+2, out.size()-2));
  return out;
}
static void feed(std::vector<uint8_t> data) {
  crsfTrainerReceiveData(data.data(), data.size());
}
static void check_bench() {
  for (int i=0; i<16; i++)
    assert(trainerInput[i] == ((i==0 || i==1 || i==3) ? 0 : -512));
  assert(trainerInputValidityTimer == 100);
}
#define CROSSFIRE
#define UART_MODE_NONE 0
#define UART_MODE_SBUS_TRAINER 1
#define UART_MODE_SBUS_TRAINER_INV 2
#define UART_MODE_TELEMETRY 3
#define UART_MODE_TELEMETRY_MIRROR 4
#define UART_MODE_CRSF_TRAINER 5
#define ETX_Encoding_8N1 0
#define ETX_Dir_TX 0
#define ETX_Pol_Normal 0
struct etx_serial_init { uint32_t baudrate; int encoding, direction, polarity; };
struct etx_serial_port_t {
  const etx_serial_driver_t* uart;
  void* hw_def;
  void (*set_pwr)(int);
};
struct SerialPortState {
  uint8_t mode;
  const etx_serial_port_t* port;
  void* usart_ctx;
};
static SerialPortState port_state;
static const etx_serial_port_t port = {&driver, nullptr, nullptr};
static SerialPortState* getSerialPortState(uint8_t) { return &port_state; }
static const etx_serial_port_t* serialGetPort(uint8_t) { return &port; }
static void serialSetPowerState(uint8_t) {}
static void serialSetupPort(int mode, etx_serial_init& params) {
  params.baudrate = mode ? 400000 : 0;
}
static void telemetrySetMirrorCb(void*, void (*cb)(void*, uint8_t)) {
  mirror_live = cb != nullptr;
}
static void sbusSetReceiveCtx(void*, const etx_serial_driver_t*) {}
static void sbusAuxFrameReceived(void*) {}
''' + serial_functions + r'''
int main() {
  // Golden host packet: AETR 992/992/172/992, AUX 172. CRC independent
  // of the firmware's decoder and checked using its actual CRC routine.
  std::vector<uint8_t> bench = {
    0xea,0x18,0x16,0xe0,0x03,0x1f,0x2b,0xc0,0xc7,0x0a,0x56,
    0xb0,0x82,0x15,0xac,0x60,0x05,0x2b,0x58,0xc1,0x0a,0x56,
    0xb0,0x82,0x15,0x4b};
  assert(crc8(bench.data()+2, 23) == bench.back());
  for (unsigned split=0; split<=bench.size(); split++) {
    reset();
    crsfTrainerReceiveData(bench.data(), split);
    crsfTrainerReceiveData(bench.data()+split, bench.size()-split);
    check_bench();
  }
  reset();
  auto sync = bench; sync[0] = 0xC8; feed(sync); check_bench();
  reset();
  auto module = bench; module[0] = 0xEE; feed(module);
  assert(!isTrainerValid());
  // Prime the buffer, then prove CRC-valid short channel frames neither
  // replace values nor refresh freshness from stale bytes.
  for (unsigned count=0; count<22; count++) {
    reset(); feed(bench);
    trainerInputValidityTimer = 7;
    std::vector<uint8_t> short_payload(count, 0);
    feed(frame(short_payload));
    assert(trainerInputValidityTimer == 7);
    for (int i=0; i<16; i++)
      assert(trainerInput[i] == ((i==0 || i==1 || i==3) ? 0 : -512));
  }
  reset();
  auto bad = bench; bad.back() ^= 1; feed(bad);
  assert(!isTrainerValid()); feed(bench); check_bench();
  reset(); feed(frame({0xee,0xea}, 0xea, 0x28));
  assert(!isTrainerValid());
  reset();
  feed({0x11,0x22,0xea,0xff,0x33}); feed(bench); check_bench();
  reset();
  crsfTrainerReceiveData(bench.data(), 13);
  assert(!isTrainerValid());
  crsfTrainerStop(); assert(!receive_cb);
  crsfTrainerStart(&context_live, &driver);
  feed(bench); check_bench();
  reset(); g_model.trainerData.mode = 0; feed(bench);
  assert(!isTrainerValid());
  reset(); feed(bench);
  for (int i=0; i<99; i++) trainerDecTimer();
  assert(isTrainerValid()); trainerDecTimer(); assert(!isTrainerValid());
  crsfTrainerStop(); assert(!receive_cb);
  context_live = false;
  crsfTrainerStop(); // must not use the released context again
  // Execute actual serial lifecycle code. A fake driver asserts RX and
  // telemetry mirror have both detached while its context is still alive.
  serialInit(0, UART_MODE_CRSF_TRAINER);
  assert(receive_cb && mirror_live && context_live);
  serialInit(0, UART_MODE_NONE);
  assert(deinit_calls == 1 && !receive_cb && !mirror_live && !context_live);
  serialInit(0, UART_MODE_CRSF_TRAINER);
  assert(receive_cb && mirror_live && context_live);
  serialStop(0);
  assert(deinit_calls == 2 && !receive_cb && !mirror_live && !context_live);
  puts("PASS: actual EdgeTX parser/decoder, 27 split boundaries, addresses, "
       "22 short lengths, CRC, type/mode gating, restart, 100-tick expiry and "
       "serialInit/serialStop teardown ordering");
}
''')
        subprocess.run([args.compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror",
                        "-I", str(work), str(work / "test.cpp"),
                        str(work / "crsf_trainer.cpp"), str(work / "crc.cpp"),
                        "-o", str(work / "verify")], check=True)
        subprocess.run([str(work / "verify")], check=True)


if __name__ == "__main__":
    main()
