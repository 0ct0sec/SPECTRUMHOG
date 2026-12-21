# SPDX-License-Identifier: GPL-3.0-or-later
"""AIO v2 RTL-SDR snapshots and continuous I/Q through system librtlsdr.

The USB handle lives in a separate process. librtlsdr's synchronous USB reads
have no timeout; terminating that process bounds a stalled read without closing
a handle another thread is still using. Continuous I/Q uses native asynchronous
USB reads with a bounded callback queue, stopped before changing the handle's
settings. The one exception is a manual tuner gain sent with a stream read:
SDR applications write the tuner gain while asynchronous reads run, since
librtlsdr's control transfers are independent of the bulk stream, and
automatic gain steps the gain on a playing stream without a gap.
Native driver messages stay out of the terminal UI. No GPIO power rails or
bias tee are enabled here. The Blog driver turns offset tuning into the bias
tee on R820T/R828D, so this backend never calls it. Tuner IF bandwidth is a
separate control and does not enable that rail.
"""
from __future__ import annotations

import ctypes as ct
import ctypes.util
from dataclasses import dataclass
import math
import multiprocessing
import os
import queue
import threading
import time

from .proto import Capture, DeviceInfo, HogCancelled, HogError, Spectrum, clean_text
from .radios import AIO_IF_BANDWIDTHS, AIOV2_PROFILE

MAX_SAMPLES = 262144
STREAM_BUFFER_BYTES = 32768
STREAM_USB_BUFFERS = 12
STREAM_QUEUE_SECONDS = 1.0
_RTLReadCallback = ct.CFUNCTYPE(None, ct.POINTER(ct.c_ubyte), ct.c_uint32, ct.c_void_p)


def _library():
    path = ctypes.util.find_library("rtlsdr")
    try:
        lib = ct.CDLL(path or "librtlsdr.so.0")
        signatures = {
            "get_device_count": (ct.c_uint32, []),
            "get_device_usb_strings": (ct.c_int, [ct.c_uint32, ct.c_void_p, ct.c_void_p, ct.c_void_p]),
            "get_usb_strings": (ct.c_int, [ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_void_p]),
            "open": (ct.c_int, [ct.POINTER(ct.c_void_p), ct.c_uint32]),
            "close": (ct.c_int, [ct.c_void_p]),
            "get_tuner_type": (ct.c_int, [ct.c_void_p]),
            "get_tuner_gains": (ct.c_int, [ct.c_void_p, ct.POINTER(ct.c_int)]),
            "set_tuner_gain_mode": (ct.c_int, [ct.c_void_p, ct.c_int]),
            "set_tuner_gain": (ct.c_int, [ct.c_void_p, ct.c_int]),
            "set_agc_mode": (ct.c_int, [ct.c_void_p, ct.c_int]),
            "set_testmode": (ct.c_int, [ct.c_void_p, ct.c_int]),
            "set_direct_sampling": (ct.c_int, [ct.c_void_p, ct.c_int]),
            "get_direct_sampling": (ct.c_int, [ct.c_void_p]),
            "set_center_freq": (ct.c_int, [ct.c_void_p, ct.c_uint32]),
            "set_freq_correction": (ct.c_int, [ct.c_void_p, ct.c_int]),
            "get_freq_correction": (ct.c_int, [ct.c_void_p]),
            "set_sample_rate": (ct.c_int, [ct.c_void_p, ct.c_uint32]),
            "get_sample_rate": (ct.c_uint32, [ct.c_void_p]),
            "reset_buffer": (ct.c_int, [ct.c_void_p]),
            "read_sync": (ct.c_int, [ct.c_void_p, ct.c_void_p, ct.c_int, ct.POINTER(ct.c_int)]),
            "read_async": (ct.c_int, [ct.c_void_p, _RTLReadCallback, ct.c_void_p, ct.c_uint32, ct.c_uint32]),
            "cancel_async": (ct.c_int, [ct.c_void_p]),
        }
        for name, (result, args) in signatures.items():
            fn = getattr(lib, "rtlsdr_" + name)
            fn.restype, fn.argtypes = result, args
        if hasattr(lib, "rtlsdr_set_tuner_bandwidth"):
            lib.rtlsdr_set_tuner_bandwidth.restype = ct.c_int
            lib.rtlsdr_set_tuner_bandwidth.argtypes = [ct.c_void_p, ct.c_uint32]
        return lib
    except (OSError, AttributeError) as exc:
        raise HogError("AIO v2 needs librtlsdr; install rtl-sdr and librtlsdr0 (%s)" % exc) from exc


def device_count() -> int:
    """Enumerate RTL USB devices without claiming one."""
    return int(_library().rtlsdr_get_device_count())


@dataclass(frozen=True)
class RTLDeviceInfo:
    """USB identity as reported by the driver, without claiming the receiver."""

    index: int
    manufacturer: str
    product: str
    serial: str
    error: str = ""


def _device_info(lib, index, dev=None):
    buffers = [ct.create_string_buffer(256) for _ in range(3)]
    result = (lib.rtlsdr_get_device_usb_strings(index, *buffers) if dev is None
              else lib.rtlsdr_get_usb_strings(dev, *buffers))
    if result != 0:
        return RTLDeviceInfo(index, "", "", "", "USB identity unavailable (code %d)" % result)
    return RTLDeviceInfo(index, *(buffer.value.decode("utf-8", "replace") for buffer in buffers))


def list_devices() -> list[RTLDeviceInfo]:
    """List receiver identities without opening a streaming USB handle.

    Unreadable identities retain their index and an error, with empty identity
    fields. Callers must not mistake an inaccessible serial for a usable one.
    Strings stay unmodified so serial selection can match the exact USB value.
    """
    lib = _library()
    return [_device_info(lib, index) for index in range(int(lib.rtlsdr_get_device_count()))]


def _validate_options(serial, ppm):
    if serial is not None and (not isinstance(serial, str) or not serial):
        raise HogError("RTL-SDR serial must be a non-empty string")
    if type(ppm) is not int or not -1000 <= ppm <= 1000:
        raise HogError("RTL-SDR frequency correction must be a whole number from -1000 to 1000 ppm")


class _RTLDevice:
    """Worker-only native handle; never shared between processes or threads."""

    def __init__(self, device=0, lib=None, *, serial=None, ppm=0):
        _validate_options(serial, ppm)
        self.lib = _library() if lib is None else lib
        self.index = device
        self.serial = serial
        self.ppm = ppm
        self.dev = ct.c_void_p()
        self.bytes_in = 0
        self.mhz = -1.0
        self.rate_hz = 0
        self.rate = None
        self.direct = 0
        self.blog_v4 = False
        self.gains = ()
        self.gain = None
        self.bw_hz = 0
        self._bw_applied = False
        self.settle = True
        self._stream_active = False
        self._read_tail = b""
        self._async_thread = None
        self._async_callback = None
        self._async_queue = None
        self._async_error = None
        self._async_done = threading.Event()
        self._async_stopping = False
        self.t0 = time.monotonic()

    def _call(self, name, *args):
        result = getattr(self.lib, "rtlsdr_" + name)(self.dev, *args)
        if result < 0:
            raise OSError("RTL-SDR %s failed (%d); check USB power and device access" % (name, result))
        return result

    def open(self):
        count = int(self.lib.rtlsdr_get_device_count())
        if self.serial is not None:
            devices = [_device_info(self.lib, index) for index in range(count)]
            matches = [item for item in devices if not item.error and item.serial == self.serial]
            if not matches:
                detail = "; some USB identities could not be read" if any(item.error for item in devices) else ""
                raise HogError("no RTL-SDR with serial %s%s" % (clean_text(self.serial), detail))
            if len(matches) > 1:
                raise HogError("multiple RTL-SDR devices have serial %s; select a device index" % clean_text(self.serial))
            identity = matches[0]
            self.index = identity.index
        else:
            if not 0 <= self.index < count:
                raise HogError("no RTL-SDR at index %d; enable the AIO v2 SDR with aiov2_ctl SDR on" % self.index)
            identity = _device_info(self.lib, self.index)
        if identity.error:
            raise HogError("RTL-SDR %d: %s; check USB permissions and device access" % (self.index, identity.error))
        result = self.lib.rtlsdr_open(ct.byref(self.dev), self.index)
        if result < 0:
            raise OSError("cannot open RTL-SDR %d (%d); close SDR++/readsb/other SDR clients and check USB permissions" %
                          (self.index, result))
        try:
            # USB indices can reorder between enumeration and open. Verify the
            # actual handle before sending any receiver configuration commands.
            identity = _device_info(self.lib, self.index, self.dev)
            if identity.error:
                raise HogError("RTL-SDR %d: %s" % (self.index, identity.error))
            if self.serial is not None and identity.serial != self.serial:
                raise HogError("RTL-SDR devices changed while opening serial %s; retry the connection" %
                               clean_text(self.serial))
            self.blog_v4 = identity.manufacturer == "RTLSDRBlog" and identity.product in ("Blog V4", "Blog V4L")
            tuner = self._call("get_tuner_type")
            if tuner not in (5, 6):
                raise HogError("AIO v2 needs an R820T/R860 or R828D tuner (reported type %d)" % tuner)
            count = self._call("get_tuner_gains", None)
            if not 0 < count <= 256:
                raise OSError("RTL-SDR returned no usable tuner gain table")
            gains = (ct.c_int * count)()
            actual = self._call("get_tuner_gains", gains)
            if actual != count:
                raise OSError("RTL-SDR tuner gain table changed while opening")
            self.gains = tuple(sorted(set(gains)))
            self._call("set_testmode", 0)
            self.direct = self._call("get_direct_sampling")
            if self.direct not in (0, 1, 2):
                raise OSError("RTL-SDR returned an invalid direct-sampling mode")
            # Establish a valid frequency before other driver calls that may
            # internally re-tune the previous frequency during initialization.
            self.set_freq(98.0)
            # Negative getter values are valid corrections, not driver errors.
            # librtlsdr rejects setting an unchanged correction with -2.
            if self.lib.rtlsdr_get_freq_correction(self.dev) != self.ppm:
                self._call("set_freq_correction", self.ppm)
            if self.lib.rtlsdr_get_freq_correction(self.dev) != self.ppm:
                raise OSError("RTL-SDR did not apply the requested frequency correction")
            self.gain_hardware()
            self._set_rate(0)
            # A disconnected receiver gets a fresh worker every two seconds.
            # Pay NumPy startup only on a successful open, before the parent
            # starts any decoder clock or requests the first stream block.
            import numpy as np
            self._np = np
            name = "R828D" if tuner == 6 else "R820T/R860"
            info = DeviceInfo(family="AIO v2 RTL-SDR " + name, mode="snapshot", max_samples=MAX_SAMPLES,
                              caps={"SPEC", "SPECDB", "SWEEP", "CAPT", "CAPT16"} |
                                   ({"HF_DIRECT"} if not self.blog_v4 else set()),
                              limits={"gain": (0, len(self.gains) - 1, 1), "gain_values": self.gains,
                                      "ppm": self.ppm,
                                      "rates": list(AIOV2_PROFILE.rates.values()), "lockMHz": [[0.1, 1740]]},
                              fwopt="librtlsdr")
            port_name = "USB %d%s" % (self.index, " / " + clean_text(identity.serial) if identity.serial else "")
            return info, port_name
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.dev.value:
            self._stop_stream()
            dev, self.dev = self.dev, ct.c_void_p()
            self.lib.rtlsdr_close(dev)

    def sync(self):
        self._stop_stream()
        self._call("reset_buffer")
        self.settle = True
        self._stream_active = False
        self._read_tail = b""

    def set_freq(self, mhz, path_mhz=None):
        if not math.isfinite(mhz) or not 0.1 <= mhz <= 1740:
            raise HogError("AIO v2 frequency must be 0.1 to 1740 MHz")
        # Audio parks the LO 250 kHz below the dial. The HF switch follows
        # the dial, so a tuner-path channel does not enter direct sampling
        # just because that offset is below 28.8 MHz. Q-branch stays the
        # direct-sampling choice; this only decides when it is used.
        decision = mhz if path_mhz is None else path_mhz
        if not math.isfinite(decision) or not 0.1 <= decision <= 1740:
            raise HogError("AIO v2 path frequency must be 0.1 to 1740 MHz")
        hz = int(round(mhz * 1e6))
        direct = 2 if int(round(decision * 1e6)) < 28_800_000 and not self.blog_v4 else 0
        if hz == round(self.mhz * 1e6) and direct == self.direct:
            return
        self._stop_stream()
        # AIO's R860 HF path uses the Q ADC. Blog V4/V4L uses an upconverter,
        # which the Blog driver selects automatically from the USB identity.
        if direct != self.direct:
            if direct == 0:
                # The mode setter re-tunes the previous frequency. Stage the
                # new frequency in the direct DDC first, so reinitializing the
                # tuner does not ask it to lock at an unsupported HF frequency.
                self._call("set_center_freq", hz)
            self._call("set_direct_sampling", direct)
            self.direct = direct
            if direct == 0:
                self._apply_gain()
                # The tuner was reinitialized. Rewrite the selected filter;
                # direct sampling had been bypassing it.
                self._commit_bandwidth()
            else:
                self._bw_applied = False
        self._call("set_center_freq", hz)
        self.mhz = hz / 1e6
        self.settle = True

    def gain_hardware(self):
        self.gain = None
        self._apply_gain()

    def gain_manual(self, index):
        if type(index) is not int or not 0 <= index < len(self.gains):
            raise HogError("RTL-SDR gain index must be 0 to %d" % (len(self.gains) - 1))
        self.gain = index
        self._apply_gain()

    def gain_live(self, index):
        """Write a manual tuner gain without stopping the stream or discarding samples."""
        if type(index) is not int or not 0 <= index < len(self.gains):
            raise HogError("RTL-SDR gain index must be 0 to %d" % (len(self.gains) - 1))
        if self.direct != 0:
            # The tuner is bypassed in HF direct sampling; keep the request
            # for the tuner path, as the stopped-stream setter does.
            self.gain = index
            return
        if self.gain is None:
            self._call("set_agc_mode", 0)
            self._call("set_tuner_gain_mode", 1)
        if self.gain != index:
            self._call("set_tuner_gain", self.gains[index])
        self.gain = index

    def _apply_gain(self):
        self._stop_stream()
        self._call("set_agc_mode", int(self.gain is None))
        # The tuner is bypassed/powered down in HF direct sampling. Retain its
        # requested gain and restore it when returning to the tuner path.
        if self.direct == 0:
            self._call("set_tuner_gain_mode", int(self.gain is not None))
            if self.gain is not None:
                self._call("set_tuner_gain", self.gains[self.gain])
        self.settle = True

    def bandwidth(self, value):
        """Select an R820T/R860 IF filter. Zero follows the sample rate.

        An unchanged filter that is already written does not stop the stream.
        HF direct sampling remembers the selection and applies it when the
        tuner path returns. A librtlsdr build without the bandwidth call can
        stay on automatic; it cannot pretend to honor a narrower filter.
        """
        if type(value) is not int or value not in AIO_IF_BANDWIDTHS:
            names = ", ".join("auto" if hz == 0 else "%g MHz" % (hz / 1e6) if hz >= 1_000_000
                              else "%d kHz" % (hz // 1000) for hz in AIO_IF_BANDWIDTHS)
            raise HogError("AIO v2 IF bandwidth must be one of: %s" % names)
        if value and not hasattr(self.lib, "rtlsdr_set_tuner_bandwidth"):
            raise HogError("this librtlsdr has no tuner-bandwidth control; AIO v2 bandwidth stays automatic")
        if value == self.bw_hz and self._bw_applied:
            return
        self.bw_hz = value
        self._commit_bandwidth()

    def _commit_bandwidth(self):
        self._stop_stream()
        if self.direct != 0:
            self._bw_applied = False
            return
        if not hasattr(self.lib, "rtlsdr_set_tuner_bandwidth"):
            if self.bw_hz:
                self._bw_applied = False
                raise HogError("this librtlsdr has no tuner-bandwidth control; AIO v2 bandwidth stays automatic")
            self._bw_applied = True
            self.settle = True
            return
        self._call("set_tuner_bandwidth", self.bw_hz)
        self._bw_applied = True
        self.settle = True

    def _set_rate(self, rate):
        from .aircraft_sources import DECODER_RATES

        if type(rate) is not int or (rate not in AIOV2_PROFILE.rates and rate not in DECODER_RATES):
            raise HogError("unsupported AIO v2 sample rate")
        if self.rate != rate:
            self._stop_stream()
            self._call("set_sample_rate", AIOV2_PROFILE.rates.get(rate, rate))
            actual = self._call("get_sample_rate")
            if actual <= 0:
                raise OSError("RTL-SDR returned an invalid sample rate")
            self.rate_hz, self.rate = actual, rate
            self.settle = True

    def _start_stream(self):
        """Keep USB transfers queued while the parent demodulates/plays a block."""
        # Budget in RF time, not callback count. The old 32-buffer queue held
        # only 218 ms at 2.4 MS/s, less than the bounded decoder/audio writes
        # in the consumer. A one-second reserve absorbs transient stalls;
        # sustained overload still fails explicitly rather than dropping I/Q.
        blocks = math.ceil(self.rate_hz * 2 * STREAM_QUEUE_SECONDS / STREAM_BUFFER_BYTES)
        self._async_queue = queue.Queue(maxsize=max(1, blocks))
        self._async_done.clear()
        self._async_error = None
        self._async_stopping = False
        self._read_tail = b""

        def receive(buffer, length, context):
            if self._async_stopping or self._async_error is not None:
                return
            if length <= 0 or length > STREAM_BUFFER_BYTES or length % 2:
                self._async_error = OSError("RTL-SDR returned a malformed asynchronous I/Q block")
            else:
                self.bytes_in += length
                try:
                    self._async_queue.put_nowait(ct.string_at(buffer, length))
                except queue.Full:
                    self._async_error = OSError("RTL-SDR I/Q queue overflowed; acquisition could not keep up")
            if self._async_error is not None:
                # This API is designed to be called from a read callback.
                self.lib.rtlsdr_cancel_async(self.dev)

        self._async_callback = _RTLReadCallback(receive)

        def acquire():
            try:
                result = self.lib.rtlsdr_read_async(self.dev, self._async_callback, None,
                                                   STREAM_USB_BUFFERS, STREAM_BUFFER_BYTES)
                if result < 0 and not self._async_stopping and self._async_error is None:
                    self._async_error = OSError("RTL-SDR asynchronous USB read failed (%d)" % result)
            except Exception as exc:
                self._async_error = OSError("RTL-SDR asynchronous USB read failed: %s" % exc)
            finally:
                self._async_done.set()

        self._async_thread = threading.Thread(target=acquire, name="hog-rtl-iq", daemon=True)
        self._stream_active = True
        self._async_thread.start()

    def _stop_stream(self):
        """Cancel/join before touching the handle; a stuck owner must be killed."""
        thread = self._async_thread
        if thread is not None:
            self._async_stopping = True
            deadline = time.monotonic() + 0.4
            while thread.is_alive() and time.monotonic() < deadline:
                # Repeat to cover cancellation racing the native reader's
                # startup (cancel_async can report not-running at that point).
                self.lib.rtlsdr_cancel_async(self.dev)
                thread.join(0.02)
            if thread.is_alive():
                # Do not close a handle still used by the native reader. The
                # parent transport aborts this worker process on OSError.
                raise OSError("RTL-SDR asynchronous reader did not stop")
        self._async_thread = self._async_callback = self._async_queue = None
        self._stream_active = False
        self._read_tail = b""

    def _read_async(self, size):
        # Keep the unused end of a USB buffer for the next audio block.
        data = bytearray(self._read_tail)
        self._read_tail = b""
        deadline = time.monotonic() + max(1.0, 2 * size / self.rate_hz)
        while len(data) < size:
            if self._async_error is not None:
                raise self._async_error
            if self._async_done.is_set():
                raise OSError("RTL-SDR asynchronous reader stopped")
            if time.monotonic() >= deadline:
                raise OSError("RTL-SDR asynchronous reader returned no I/Q data")
            try:
                data.extend(self._async_queue.get(timeout=0.05))
            except queue.Empty:
                continue
        if self._async_error is not None:
            raise self._async_error
        if self._async_done.is_set():
            # A short request may fit entirely in the previous USB tail and
            # skip the loop above. Do not serve that tail as a live stream
            # after the native producer has unexpectedly exited.
            raise OSError("RTL-SDR asynchronous reader stopped")
        # Detach the short unsigned tail before converting this block in place.
        self._read_tail = data[size:]
        return memoryview(data)[:size]

    def _read(self, size):
        data = bytearray()
        while len(data) < size:
            # RTL2832 bulk transfers must be multiples of a 512-byte packet.
            length = ((size - len(data) + 511) // 512) * 512
            buf, received = ct.create_string_buffer(length), ct.c_int()
            self._call("read_sync", buf, length, ct.byref(received))
            if received.value <= 0 or received.value > length or received.value % 2:
                raise OSError("RTL-SDR returned an empty or malformed I/Q transfer")
            self.bytes_in += received.value
            chunk = memoryview(buf).cast("B")[:received.value]
            if not data and len(chunk) >= size:
                return chunk[:size]
            data.extend(chunk)
        return memoryview(data)[:size]

    def capture(self, n, rate):
        return self._capture(n, rate, stream=False)

    def read_stream(self, n, rate, gain=None):
        """Read contiguous I/Q, resetting only after configuration or a snapshot.

        A gain index is written to the tuner live, before the block is taken
        from the running stream.
        """
        if gain is not None:
            self.gain_live(gain)
        return self._capture(n, rate, stream=True)

    def stop_stream(self):
        self._stop_stream()

    def _capture(self, n, rate, stream):
        if type(n) is not int or not 1 <= n <= MAX_SAMPLES:
            raise HogError("RTL-SDR capture needs 1 to %d samples" % MAX_SAMPLES)
        self._set_rate(rate)
        started = time.monotonic()
        if not stream or not self._stream_active or self.settle:
            self._stop_stream()
            self._call("reset_buffer")
            self._read_tail = b""
            if stream:
                self._start_stream()
        reader = self._read_async if stream else self._read
        if self.settle:
            # Discard the first 16384 complex samples after a tuning/settings
            # change, including the tuner/filter settling interval.
            reader(32768)
            self.settle = False
        raw = reader(n * 2)
        self._stream_active = stream
        # Both readers return private writable storage. Flip the sign bit
        # there and make just one immutable copy for the caller.
        samples = self._np.frombuffer(raw, dtype=self._np.uint8)
        samples ^= 128
        return Capture(n, self.rate_hz, self.mhz, samples.tobytes(), int((time.monotonic() - started) * 1e6),
                       int((started - self.t0) * 1e6))


def _worker(connection, device, serial, ppm):
    # librtlsdr writes tuner and USB diagnostics directly to C stderr.
    # Redirect only this child, never the process drawing the terminal.
    with open(os.devnull, "wb", buffering=0) as sink:
        os.dup2(sink.fileno(), 1)
        os.dup2(sink.fileno(), 2)
    radio = None
    try:
        radio = _RTLDevice(device, serial=serial, ppm=ppm)
        connection.send(("ok", radio.open(), radio.bytes_in))
        while True:
            operation, args = connection.recv()
            if operation == "close":
                radio.close()
                connection.send(("ok", None, radio.bytes_in))
                return
            try:
                if operation not in ("sync", "set_freq", "gain_hardware", "gain_manual", "gain_live", "bandwidth",
                                     "capture", "read_stream", "stop_stream"):
                    raise HogError("unknown RTL-SDR operation")
                result = getattr(radio, operation)(*args)
                connection.send(("ok", result, radio.bytes_in))
            except HogError as exc:
                connection.send(("hog", str(exc), radio.bytes_in))
    except (EOFError, BrokenPipeError):
        pass
    except Exception as exc:
        try:
            connection.send(("hog" if isinstance(exc, HogError) else "os", str(exc),
                             radio.bytes_in if radio else 0))
        except (OSError, EOFError):
            pass
    finally:
        if radio is not None:
            radio.close()
        connection.close()


class AIOV2Radio:
    """Synchronous spectrum interface with interruptible native USB requests."""

    profile = AIOV2_PROFILE

    def __init__(self, device=0, timeout=3.0, *, serial=None, ppm=0):
        if type(device) is not int or device < 0:
            raise HogError("RTL-SDR device index must be a non-negative whole number")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("RTL-SDR timeout must be finite and positive")
        _validate_options(serial, ppm)
        self.device = device
        self.serial = serial
        self.ppm = ppm
        self.timeout = timeout
        self.port_name = "USB %d" % device
        self.info = DeviceInfo()
        self.mhz = 98.0
        self.bytes_in = 0
        self.log = lambda text: None
        self.cancelled = lambda: False
        self._process = None
        self._connection = None
        self._stream_pending = None
        self._stop_unconfirmed = False

    def _check_cancelled(self):
        if self._stop_unconfirmed:
            if self._process.is_alive():
                raise HogError("RTL-SDR worker stop unconfirmed; USB ownership has not been released")
            # A stalled USB operation can finish after the kill deadline.
            # Reap the owner and let the engine reopen the disconnected link.
            self._abort()
            raise OSError("RTL-SDR worker exited after a delayed stop")
        if self.cancelled():
            self._abort()
            raise HogCancelled()

    def _abort(self):
        self._stream_pending = None
        connection, self._connection = self._connection, None
        # Keep the owner reachable until process death is confirmed. A child
        # stuck in the kernel can survive SIGKILL; losing its reference would
        # let a second close/open falsely report that USB ownership is free.
        process = self._process
        if connection is not None:
            connection.close()
        if process is not None:
            if process.is_alive():
                process.terminate()
            process.join(0.25)
            if process.is_alive():
                process.kill()
                process.join(0.25)
            if process.is_alive():
                self._stop_unconfirmed = True
                raise HogError("RTL-SDR worker stop unconfirmed after terminate/kill; USB ownership has not been released")
            self._process = None
            process.close()
        self._stop_unconfirmed = False

    def _reply(self, timeout=None, cancellable=True):
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        try:
            while True:
                if cancellable:
                    self._check_cancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise OSError("RTL-SDR did not answer before the USB timeout")
                if self._connection.poll(min(0.05, remaining)):
                    kind, result, count = self._receive_reply(deadline, cancellable)
                    self.bytes_in = count
                    if kind == "hog":
                        raise HogError(result)
                    if kind != "ok":
                        raise OSError(result)
                    return result
                if not self._process.is_alive():
                    raise OSError("RTL-SDR worker exited; check USB power and device access")
        except (EOFError, BrokenPipeError, OSError) as exc:
            self._abort()
            raise OSError("RTL-SDR disconnected: %s" % exc) from exc

    def _receive_reply(self, deadline, cancellable):
        # poll() only promises that some bytes are readable. Captures are much
        # larger than a pipe buffer, so recv() can still block on a partial
        # message. Keep that read off the caller so a stalled worker can be
        # cancelled or killed at the same deadline as a stalled USB read.
        connection = self._connection
        ready = threading.Event()
        reply = []
        error = []

        def receive():
            try:
                reply.append(connection.recv())
            except Exception as exc:
                error.append(exc)
            finally:
                ready.set()

        threading.Thread(target=receive, name="hog-rtl-reply", daemon=True).start()
        while True:
            if cancellable:
                self._check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OSError("RTL-SDR did not answer before the USB timeout")
            if ready.wait(min(0.05, remaining)):
                if error:
                    raise error[0]
                return reply[0]

    def _send(self, operation, *args):
        self._check_cancelled()
        if self._connection is None:
            raise OSError("RTL-SDR is not open")
        try:
            self._connection.send((operation, args))
        except (OSError, EOFError) as exc:
            self._abort()
            raise OSError("RTL-SDR disconnected: %s" % exc) from exc

    def _drain_stream(self, **kwargs):
        """Consume a prefetched block before another command can own its reply."""
        self._stream_pending = None
        return self._reply(**kwargs)

    def _request(self, operation, *args):
        self._check_cancelled()
        if self._stream_pending is not None:
            self._drain_stream()
        self._send(operation, *args)
        return self._reply()

    def open(self):
        self.close()
        self._check_cancelled()
        context = multiprocessing.get_context("spawn")
        connection, child = context.Pipe()
        process = context.Process(target=_worker, args=(child, self.device, self.serial, self.ppm),
                                  name="hog-rtl-sdr", daemon=True)
        self._connection, self._process = connection, process
        try:
            process.start()
        except BaseException:
            self._connection, self._process = None, None
            connection.close()
            process.close()
            raise
        finally:
            child.close()
        try:
            self.info, self.port_name = self._reply(timeout=max(8.0, self.timeout))
        except BaseException:
            self._abort()
            raise
        self.mhz = 98.0
        return self.info

    def close(self):
        try:
            if self._connection is not None and self._process is not None and self._process.is_alive():
                deadline = time.monotonic() + 0.3
                if self._stream_pending is not None:
                    self._drain_stream(timeout=0.3, cancellable=False)
                self._connection.send(("close", ()))
                self._reply(timeout=max(0.001, deadline - time.monotonic()), cancellable=False)
        except (HogError, OSError, EOFError):
            pass
        finally:
            self._abort()

    def sync(self):
        self._request("sync")

    def temperature(self):
        return None

    def set_freq(self, mhz, path_mhz=None):
        # path_mhz is the dial. mhz is the centre written, which audio offsets
        # by 250 kHz. The worker uses the dial to choose direct sampling.
        if not math.isfinite(mhz) or not 0.1 <= mhz <= 1740:
            raise HogError("AIO v2 frequency must be 0.1 to 1740 MHz")
        if path_mhz is not None and (not math.isfinite(path_mhz) or not 0.1 <= path_mhz <= 1740):
            raise HogError("AIO v2 path frequency must be 0.1 to 1740 MHz")
        args = (float(mhz),) if path_mhz is None else (float(mhz), float(path_mhz))
        self._request("set_freq", *args)
        self.mhz = round(mhz * 1e6) / 1e6

    def gain_hardware(self):
        self._request("gain_hardware")

    def gain_manual(self, index):
        self._request("gain_manual", index)

    def bandwidth(self, value):
        self._request("bandwidth", value)

    def capture(self, n, rate):
        return self._request("capture", n, rate)

    def read_stream(self, n, rate, *, prefetch=True, gain=None):
        # Prepare the following block while the parent demodulates this one.
        # Native asynchronous USB acquisition also continues between requests,
        # so a caller that may stop the stream after one block, such as a
        # speech-scan probe, skips the prefetch: the stop that follows a miss
        # would otherwise wait for a whole block it then throws away, while a
        # hit still reads on contiguously from the worker's queue.
        # A gain index travels with the requests sent here: the worker writes
        # it to the tuner live, so with a block already prefetched the change
        # reaches the samples one block later, without a stream restart.
        self._check_cancelled()
        args = (n, rate) if gain is None else (n, rate, gain)
        if self._stream_pending == (n, rate):
            result = self._drain_stream()
            if not prefetch and gain is not None:
                # No following read will carry this gain request. Apply it
                # explicitly while preserving the block already acquired and
                # the native stream's continuity.
                self._request("gain_live", gain)
        else:
            result = self._request("read_stream", *args)
        if prefetch:
            self._send("read_stream", *args)
            self._stream_pending = (n, rate)
        return result

    def stop_stream(self):
        self._request("stop_stream")

    def spec(self, rate, nfft, navg):
        import numpy as np
        from .fft import spectrum_db

        if type(nfft) is not int or nfft not in (256, 512, 1024):
            raise HogError("RTL-SDR FFT size must be 256, 512 or 1024")
        if type(navg) is not int or not 1 <= navg <= 16:
            raise HogError("RTL-SDR averages must be 1 to 16")
        cap = self.capture(nfft * navg, rate)
        db = spectrum_db(np.frombuffer(cap.iq, dtype=np.int8), nfft, navg, 128.0)
        bins = np.clip(np.rint(db * 100), -32768, 32767).astype("<i2").tobytes()
        return Spectrum(cap.mhz, nfft, cap.rate_hz, bins, cap.elapsed_us, cap.t0_us)

    def sweep(self, f0, f1, step, rate, nfft, navg, on_step=None):
        if not all(math.isfinite(value) for value in (f0, f1, step)) or step <= 0 or f1 < f0:
            raise HogError("invalid RTL-SDR sweep span")
        count = int(math.floor((f1 - f0) / step + 1e-9)) + 1
        if count > 4096:
            raise HogError("RTL-SDR sweep has too many steps")
        out = []
        for index in range(count):
            self._check_cancelled()
            self.set_freq(f0 + index * step)
            spectrum = self.spec(rate, nfft, navg)
            out.append(spectrum)
            if on_step:
                on_step(spectrum)
        return out
