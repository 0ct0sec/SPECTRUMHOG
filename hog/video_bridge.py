# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional loopback MJPEG source for inspecting C5 video in Fusion Console.

The source is a sparse monochrome raster, not an instantaneous camera frame.
Only measured rows are exported; absent rows stay black. Loss of usable video
replaces the source image with black. Consumers own their tracking timeouts.
"""
from __future__ import annotations

import io
import json
import math
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import socket
import threading
import time

import numpy as np

from .video import STALE_SECONDS


def _fresh_rows(rows, row_times, now):
    ages = now - row_times
    return rows & np.isfinite(ages) & (ages >= 0) & (ages < STALE_SECONDS)


def prepare_frame(snapshot, now, min_coverage=0.5):
    """Select measured pixels without importing a JPEG or inference runtime."""
    status = {
        "available": False, "reason": "no C5 video", "coverage": 0.0,
        "minimum_coverage": min_coverage, "monochrome": True,
        "missing_rows": "black", "row_window_s": STALE_SECONDS,
        "display_aspect": "4:3 assumed; source aspect is not signalled",
        "assembly": "sparse interlaced raster; rows can belong to different field pairs",
        "native_width": 0, "native_height": 0, "standard": "",
        "age_s": None, "sync_age_s": None,
    }
    if snapshot is None:
        return None, status
    status["standard"] = snapshot.standard
    if not snapshot.locked:
        status["reason"] = "video sync not locked"
        return None, status
    age = now - snapshot.updated_at
    sync_age = now - snapshot.last_sync_at
    if (not math.isfinite(age) or not math.isfinite(sync_age)
            or not math.isfinite(snapshot.sync_expires_at)):
        status["reason"] = "invalid video timestamps"
        return None, status
    status.update(age_s=max(0.0, age), sync_age_s=max(0.0, sync_age))
    if not 0 <= age < STALE_SECONDS or not 0 <= sync_age < STALE_SECONDS:
        status["reason"] = "video expired"
        return None, status
    if now >= snapshot.sync_expires_at:
        status["reason"] = "video sync expired"
        return None, status
    image = getattr(snapshot, "native_image", None)
    rows = getattr(snapshot, "native_rows", None)
    row_times = getattr(snapshot, "native_row_times", None)
    if (not isinstance(image, np.ndarray) or image.dtype != np.uint8 or image.ndim != 2
            or image.shape[0] not in (480, 576) or not 16 <= image.shape[1] <= 256
            or not isinstance(rows, np.ndarray) or rows.dtype != np.bool_
            or rows.shape != (image.shape[0],)
            or not isinstance(row_times, np.ndarray) or row_times.shape != rows.shape
            or not np.issubdtype(row_times.dtype, np.floating)):
        status["reason"] = "measured raster unavailable"
        return None, status
    rows = _fresh_rows(rows, row_times, now)
    coverage = float(rows.mean())
    status.update(coverage=coverage, native_width=image.shape[1], native_height=image.shape[0])
    if coverage < min_coverage:
        status["reason"] = "insufficient measured rows"
        return None, status
    # Do not depend on a caller retaining the decoder's missing-row convention.
    measured = image.copy()
    measured[~rows] = 0
    status.update(available=True, reason="measured C5 video")
    return measured, status


class _VideoHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args):
        self._clients = set()
        self._clients_lock = threading.Lock()
        super().__init__(*args)

    def get_request(self):
        client, address = super().get_request()
        # Bound header reads as well as writes to slow video consumers.
        client.settimeout(2.0)
        with self._clients_lock:
            self._clients.add(client)
        return client, address

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            with self._clients_lock:
                self._clients.discard(request)

    def server_close(self):
        super().server_close()
        # ThreadingHTTPServer leaves daemon request sockets open. Wake any
        # header read or stream write before the bridge's shutdown returns.
        with self._clients_lock:
            clients = tuple(self._clients)
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            client.close()


class VideoBridge:
    """One bounded-rate producer shared by local MJPEG consumers.

    ``supplier`` returns the current C5 VideoSnapshot, or None outside C5 VTX.
    It must return promptly; the caller owns radio state and synchronization.
    Pillow is loaded only by start(). No radio or model is opened here.
    """

    def __init__(self, supplier, port=8767, *, min_coverage=0.5, fps=5):
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("video port must be an integer from 0 to 65535")
        if not math.isfinite(min_coverage) or not 0 < min_coverage <= 1:
            raise ValueError("video coverage must be greater than zero and at most one")
        if not math.isfinite(fps) or not 0 < fps <= 30:
            raise ValueError("video frame rate must be greater than zero and at most 30")
        self.supplier, self.port = supplier, port
        self.min_coverage, self.fps = float(min_coverage), float(fps)
        self._stop = threading.Event()
        self._condition = threading.Condition()
        self._server = self._producer = self._serving = None
        self._image_module = None
        self._unavailable_jpegs = {}
        self._sequence, self._jpeg = 0, b""
        self._status = prepare_frame(None, 0, self.min_coverage)[1]
        self._shape = (576, 256)
        self._source_token = None

    @property
    def url(self):
        return "http://127.0.0.1:%d/video.mjpg" % self.port

    def start(self):
        if self._server is not None or self._stop.is_set():
            raise RuntimeError("video bridge cannot be started twice")
        self._load_encoder()
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def handle(self):
                try:
                    super().handle()
                except OSError:
                    pass  # Client disconnect or bridge shutdown during a request.

            def do_GET(self):
                if self.path == "/status.json":
                    with bridge._condition:
                        data = json.dumps(bridge._status, allow_nan=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if self.path != "/video.mjpg":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=hogframe")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                sequence = 0
                try:
                    while not bridge._stop.is_set():
                        with bridge._condition:
                            bridge._condition.wait_for(
                                lambda: bridge._sequence != sequence or bridge._stop.is_set(), timeout=1.0)
                            if bridge._stop.is_set():
                                break
                            if bridge._sequence == sequence:
                                continue
                            sequence, jpeg = bridge._sequence, bridge._jpeg
                            available = bridge._status["available"]
                        self.wfile.write(("--hogframe\r\nContent-Type: image/jpeg\r\n"
                                          "Content-Length: %d\r\nX-Hog-Signal: %s\r\n\r\n" %
                                          (len(jpeg), "video" if available else "unavailable")).encode("ascii"))
                        self.wfile.write(jpeg + b"\r\n")
                        self.wfile.flush()
                except OSError:
                    pass  # Disconnected or slow consumer; acquisition is independent.

        self._server = _VideoHTTPServer(("127.0.0.1", self.port), Handler)
        self.port = self._server.server_address[1]
        try:
            self._publish()
            self._producer = threading.Thread(target=self._run, name="hog-video-export", daemon=True)
            self._serving = threading.Thread(target=self._serve, name="hog-video-http", daemon=True)
            self._producer.start()
            self._serving.start()
        except BaseException:
            self.close()
            raise
        return self

    def _serve(self):
        self._server.serve_forever(poll_interval=0.1)

    def _load_encoder(self):
        try:
            from PIL import Image
        except ImportError as exc:
            raise OSError("video bridge needs Pillow (python3-pil)") from exc
        self._image_module = Image
        # A failed encoder must still be able to replace a published picture.
        # Prepare both output formats before accepting any HTTP consumers.
        try:
            self._unavailable_jpegs = {
                height: self._encode(np.zeros((height, 16), dtype=np.uint8))
                for height in (480, 576)
            }
        except (OSError, ValueError) as exc:
            raise OSError("video bridge cannot encode unavailable frames: " + type(exc).__name__) from exc

    def _encode(self, pixels):
        # Composite raster pixels are not square. Expand the horizontal axis
        # to a 4:3 picture without adding vertical detail or filling absent rows.
        height = pixels.shape[0]
        picture = self._image_module.fromarray(pixels).resize(
            (height * 4 // 3, height), self._image_module.Resampling.BILINEAR)
        encoded = io.BytesIO()
        picture.save(encoded, format="JPEG", quality=95)
        return encoded.getvalue()

    def _publish(self):
        try:
            snapshot = self.supplier()
            now = time.monotonic()
            pixels, status = prepare_frame(snapshot, now, self.min_coverage)
        except Exception as exc:
            pixels, status = prepare_frame(None, 0, self.min_coverage)
            status["reason"] = "video supplier failed: " + type(exc).__name__
        token = None
        if pixels is not None:
            self._shape = pixels.shape
            # Counters describe the latest block, but the decoder can still
            # be returning a cached raster. Compare the measured pixels and
            # their receipt times instead, including the fresh-row mask.
            # This also distinguishes a new stream with restarted counters.
            rows = _fresh_rows(snapshot.native_rows, snapshot.native_row_times, now)
            row_times = np.where(rows, snapshot.native_row_times, -np.inf).astype(np.float64)
            token = (pixels.shape, pixels.tobytes(), row_times.tobytes())
            if token == self._source_token:
                # A consumer should not count one held source raster as several
                # fresh observations. Expiry below still publishes a blank.
                with self._condition:
                    self._status.update(status)
                return
            try:
                jpeg = self._encode(pixels)
            except (OSError, ValueError) as exc:
                jpeg = self._unavailable_jpegs[self._shape[0]]
                status.update(available=False, reason="video encoder failed: " + type(exc).__name__)
                token = None  # Retry this raster after the encoder recovers.
        else:
            jpeg = self._unavailable_jpegs[self._shape[0]]
        height = self._shape[0]
        status.update(output_width=height * 4 // 3, output_height=height)
        with self._condition:
            self._jpeg, self._status = jpeg, status
            self._source_token = token
            self._sequence += 1
            self._condition.notify_all()

    def _run(self):
        while not self._stop.wait(1 / self.fps):
            self._publish()

    def close(self):
        self._stop.set()
        with self._condition:
            self._condition.notify_all()
        if self._server is not None:
            if self._serving is not None and self._serving.is_alive():
                self._server.shutdown()
            self._server.server_close()
        for worker in (self._producer, self._serving):
            if worker is not None and worker.ident is not None:
                worker.join(timeout=2.0)
