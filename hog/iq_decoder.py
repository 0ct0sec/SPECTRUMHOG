# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded subprocess transport for local decoders that accept unsigned I/Q."""
import collections
import math
import os
import select
import subprocess
import threading
import time

from .proto import HogCancelled, HogError, clean_text

_SIGNED_TO_UNSIGNED = bytes(n ^ 128 for n in range(256))


class IQDecoder:
    """One private child. Drain stdout during writes to avoid a pipe deadlock."""

    label = "I/Q decoder"

    def __init__(self, cancelled, executable, write_timeout=0.5):
        if not math.isfinite(write_timeout) or write_timeout <= 0:
            raise ValueError(f"{self.label} write timeout must be finite and positive")
        self.cancelled = cancelled or (lambda: False)
        self.executable = executable
        self.write_timeout = write_timeout
        self._process = None
        self._directory = None
        self._stderr_thread = None
        self._stderr = collections.deque(maxlen=8)
        self._stdout = None
        self._partial = b""
        self._started_at = 0.0
        self._clock_origin = None

    def _check_cancelled(self):
        if self.cancelled():
            raise HogCancelled()

    def _error(self, message):
        detail = clean_text(b"".join(self._stderr).decode("utf-8", errors="replace"), 600).strip()
        return HogError("%s%s" % (message, ": " + detail if detail else ""))

    def command(self):
        raise NotImplementedError

    def consume(self, line):
        raise NotImplementedError

    def _read_output(self):
        if self._stdout is None:
            return
        try:
            chunk = os.read(self._stdout, 65536)
        except BlockingIOError:
            return
        except OSError as exc:
            raise HogError(f"{self.label} output failed: {exc}") from exc
        if not chunk:
            raise self._error(f"{self.label} stopped")
        lines = (self._partial + chunk).split(b"\n")
        self._partial = lines.pop()
        if len(self._partial) > 65536:
            raise HogError(f"{self.label} output line too long")
        for line in lines:
            self.consume(line)

    def start(self):
        self._check_cancelled()
        if self._process is not None and self._process.poll() is None:
            return
        self.close()
        self._stderr.clear()
        self._partial = b""
        self._started_at = time.monotonic()
        self._clock_origin = (self._started_at, time.time())
        try:
            self._process = subprocess.Popen(
                self.command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, bufsize=0)
            os.set_blocking(self._process.stdin.fileno(), False)
            self._stdout = self._process.stdout.fileno()
            os.set_blocking(self._stdout, False)
            error_pipe = self._process.stderr

            def collect_errors():
                try:
                    while True:
                        chunk = error_pipe.read(512)
                        if not chunk:
                            break
                        self._stderr.append(chunk)
                except (OSError, ValueError):
                    pass

            self._stderr_thread = threading.Thread(target=collect_errors,
                                                    name="hog-decoder-errors", daemon=True)
            self._stderr_thread.start()
        except OSError as exc:
            self.close()
            raise HogError(f"Cannot start {self.label.lower()}: {exc}") from exc

    def _check_running(self):
        self._check_cancelled()
        if self._process is None or self._process.poll() is not None:
            raise self._error(f"{self.label} stopped; check {self.executable} installation")

    def feed(self, iq, *, header=b""):
        """Feed complete signed 8-bit I/Q pairs, preserving arbitrary boundaries."""
        self._check_running()
        if not isinstance(iq, bytes) or len(iq) % 2:
            raise HogError(f"{self.label} needs complete signed I/Q byte pairs")
        payload = memoryview(header + iq.translate(_SIGNED_TO_UNSIGNED))
        deadline = time.monotonic() + self.write_timeout
        try:
            while payload:
                self._check_running()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self._error(f"{self.label} stalled; I/Q processing could not keep up")
                inputs = [] if self._stdout is None else [self._stdout]
                ready, writable, _ = select.select(inputs, [self._process.stdin.fileno()], [],
                                                   min(remaining, 0.05))
                if ready:
                    self._read_output()
                if not writable:
                    continue
                try:
                    written = os.write(self._process.stdin.fileno(), payload)
                except BlockingIOError:
                    continue
                if written <= 0:
                    raise self._error(f"{self.label} stopped accepting I/Q")
                payload = payload[written:]
        except OSError as exc:
            raise self._error(f"{self.label} input failed ({exc})") from exc

    def close(self):
        process, self._process = self._process, None
        if process is not None:
            if process.stdin is not None:
                try:
                    process.stdin.close()
                except (OSError, ValueError):
                    pass
            for stop in (process.terminate, process.kill):
                if process.poll() is None:
                    try:
                        stop()
                    except OSError:
                        pass
                try:
                    process.wait(timeout=0.3)
                    break
                except subprocess.TimeoutExpired:
                    continue
                except OSError:
                    break
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=0.3)
            if process.stderr is not None:
                process.stderr.close()
            if process.stdout is not None:
                process.stdout.close()
        self._stdout = None
        self._stderr_thread = None
        if self._directory is not None:
            self._directory.cleanup()
            self._directory = None
