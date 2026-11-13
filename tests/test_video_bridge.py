# SPDX-License-Identifier: GPL-3.0-or-later
"""C5 export gates measured rows and never retains a lost source picture."""
from dataclasses import replace
import http.client
import importlib.util
import io
import json
import socket
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

from hog.proto import VfmBlock, VfmLine
from hog.video import VideoDecoder, VideoSnapshot, STALE_SECONDS
from hog.video_bridge import VideoBridge, prepare_frame


def snapshot(now=10, coverage=1.0, value=200):
    pixels = np.full((576, 256), value, dtype=np.uint8)
    rows = np.arange(576) < round(576 * coverage)
    return VideoSnapshot(locked=True, standard="PAL", native_image=pixels,
                         native_rows=rows, native_coverage=float(rows.mean()),
                         native_row_times=np.full(576, now, dtype=float),
                         coverage=1.0, updated_at=now, last_sync_at=now,
                         sync_expires_at=now + STALE_SECONDS,
                         lines=576, fields=2)


class FrameSelectionTests(unittest.TestCase):
    def test_native_mask_controls_coverage_and_missing_rows_stay_black(self):
        snap = snapshot(coverage=0.5)
        pixels, status = prepare_frame(snap, 10.1)
        self.assertTrue(status["available"])
        self.assertEqual(status["coverage"], 0.5)
        self.assertEqual(pixels.shape, (576, 256))
        self.assertTrue(np.all(pixels[:288] == 200))
        self.assertTrue(np.all(pixels[288:] == 0))
        self.assertTrue(np.all(snap.native_image == 200), "export must not mutate receiver state")
        self.assertIn("different field pairs", status["assembly"])

    def test_interpolated_preview_does_not_satisfy_native_coverage(self):
        snap = replace(snapshot(coverage=0.1), image=np.full((288, 256), 200, dtype=np.uint8))
        pixels, status = prepare_frame(snap, 10.1)
        self.assertIsNone(pixels)
        self.assertFalse(status["available"])
        self.assertIn("insufficient", status["reason"])

    def test_absent_unlock_expired_sync_and_invalid_raster_never_export(self):
        good = snapshot()
        cases = [None, replace(good, locked=False),
                 replace(good, updated_at=10 - STALE_SECONDS),
                 replace(good, last_sync_at=10 - STALE_SECONDS),
                 replace(good, updated_at=11),
                 replace(good, updated_at=float("nan")),
                 replace(good, sync_expires_at=0),
                 replace(good, sync_expires_at=float("nan")),
                 replace(good, sync_expires_at=float("inf")),
                 replace(good, native_rows=None),
                 replace(good, native_row_times=None),
                 replace(good, native_rows=np.zeros(288, dtype=bool)),
                 replace(good, native_image=np.zeros((288, 256), dtype=np.uint8))]
        for snap in cases:
            with self.subTest(snapshot=snap):
                pixels, status = prepare_frame(snap, 10.001)
                self.assertIsNone(pixels)
                self.assertFalse(status["available"])
                json.dumps(status, allow_nan=False)

    def test_valid_ntsc_keeps_native_dimensions(self):
        snap = replace(snapshot(), standard="NTSC", native_image=np.full((480, 256), 80, dtype=np.uint8),
                       native_rows=np.ones(480, dtype=bool), native_row_times=np.full(480, 10.0))
        pixels, status = prepare_frame(snap, 10.1)
        self.assertEqual(pixels.shape, (480, 256))
        self.assertEqual(status["native_height"], 480)

    def test_rows_expire_individually_even_when_recent_blocks_keep_snapshot_fresh(self):
        snap = snapshot()
        snap.native_row_times[288:] = 9.5
        pixels, status = prepare_frame(snap, 10.2)
        self.assertEqual(status["coverage"], 0.5)
        self.assertTrue(np.all(pixels[288:] == 0))
        snap.native_row_times[0] = 9.5
        pixels, status = prepare_frame(snap, 10.2)
        self.assertIsNone(pixels)
        self.assertFalse(status["available"])

    def test_held_snapshot_loses_lock_when_distinct_sync_evidence_expires(self):
        decoder = VideoDecoder()

        def measured_block(seq, now, sync_rows):
            base = int(now * 16_000_000)
            lines = tuple(VfmLine(23 + i, 9 if i < sync_rows else 8, seq * 2,
                                  base + i * 1024, bytes([213]) * 16)
                          for i in range(288))
            return VfmBlock(seq, int(now * 1_000_000), 16, 0, -1000, 0, 3, lines)

        decoder.update(measured_block(0, 1.0, 8), 1.0)
        held = decoder.update(measured_block(1, 1.5, 1), 1.5)
        self.assertTrue(held.locked)
        self.assertEqual(held.sync_rows, 8)
        self.assertEqual(held.native_coverage, 0.5)
        self.assertAlmostEqual(held.sync_expires_at, 1.6)
        self.assertTrue(prepare_frame(held, 1.59)[1]["available"])

        for now in (1.6, 1.7):
            with self.subTest(now=now):
                self.assertFalse(decoder.snapshot(now).locked)
                pixels, status = prepare_frame(held, now)
                self.assertIsNone(pixels)
                self.assertFalse(status["available"])
                self.assertEqual(status["reason"], "video sync expired")
                self.assertLess(status["age_s"], STALE_SECONDS)
                self.assertLess(status["sync_age_s"], STALE_SECONDS)

        reacquired = decoder.update(measured_block(2, 1.7, 8), 1.7)
        self.assertTrue(reacquired.locked)
        self.assertTrue(prepare_frame(reacquired, 1.7)[1]["available"])

    def test_options_are_bounded(self):
        for kwargs in ({"port": -1}, {"port": True}, {"port": 65536}, {"min_coverage": 0},
                       {"min_coverage": float("nan")}, {"min_coverage": 1.1},
                       {"fps": 0}, {"fps": 31}, {"fps": float("inf")}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                VideoBridge(lambda: None, **kwargs)

    def test_missing_optional_encoder_fails_before_binding_a_socket(self):
        bridge = VideoBridge(lambda: None)
        with patch.dict("sys.modules", {"PIL": None}):
            with self.assertRaisesRegex(OSError, "Pillow"):
                bridge.start()
        self.assertIsNone(bridge._server)


@unittest.skipUnless(importlib.util.find_spec("PIL"), "optional Pillow JPEG encoder is not installed")
class BridgeTests(unittest.TestCase):
    def bridge(self, supplier):
        bridge = VideoBridge(supplier, port=0, fps=5).start()
        self.addCleanup(bridge.close)
        return bridge

    def test_http_stream_is_loopback_mjpeg_usable_by_an_image_decoder(self):
        from PIL import Image

        bridge = self.bridge(lambda: snapshot(time.monotonic()))
        self.assertEqual(bridge._server.server_address[0], "127.0.0.1")
        connection = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=2)
        self.addCleanup(connection.close)
        connection.request("GET", "/video.mjpg")
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertIn("multipart/x-mixed-replace", response.getheader("Content-Type"))
        self.assertEqual(response.readline(), b"--hogframe\r\n")
        headers = {}
        while True:
            line = response.readline()
            if line == b"\r\n":
                break
            name, value = line.decode("ascii").strip().split(": ", 1)
            headers[name] = value
        image = np.asarray(Image.open(io.BytesIO(response.read(int(headers["Content-Length"])))))
        self.assertEqual(image.shape, (576, 768))
        self.assertGreater(image.mean(), 190)
        self.assertEqual(headers["X-Hog-Signal"], "video")

    def test_stale_picture_becomes_blank_and_status_explains_expiry(self):
        from PIL import Image

        current = snapshot(time.monotonic())
        bridge = self.bridge(lambda: current)
        with patch("hog.video_bridge.time.monotonic", return_value=current.updated_at + STALE_SECONDS + 0.01):
            bridge._publish()
        self.assertFalse(bridge._status["available"])
        self.assertEqual(bridge._status["reason"], "video expired")
        image = np.asarray(Image.open(io.BytesIO(bridge._jpeg)))
        self.assertEqual(image.max(), 0)
        connection = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=2)
        self.addCleanup(connection.close)
        connection.request("GET", "/status.json")
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        metadata = json.loads(response.read())
        self.assertFalse(metadata["available"])
        self.assertEqual(metadata["native_width"], 0)

    def test_one_held_raster_is_not_republished_as_fresh_observations(self):
        current = snapshot(time.monotonic())
        bridge = self.bridge(lambda: current)
        sequence = bridge._sequence
        bridge._publish()
        self.assertEqual(bridge._sequence, sequence)
        current = replace(current, lines=current.lines + 1)
        bridge._publish()
        self.assertEqual(bridge._sequence, sequence)

    def test_source_failure_and_leaving_video_clear_previous_pixels(self):
        from PIL import Image

        bridge = self.bridge(lambda: snapshot(time.monotonic()))
        bridge.supplier = lambda: None
        bridge._publish()
        self.assertFalse(bridge._status["available"])
        self.assertEqual(np.asarray(Image.open(io.BytesIO(bridge._jpeg))).max(), 0)
        def failure():
            raise RuntimeError("private device details")
        bridge.supplier = failure
        bridge._publish()
        self.assertIn("RuntimeError", bridge._status["reason"])
        self.assertNotIn("private", bridge._status["reason"])

    def test_close_stops_workers_and_refuses_reuse(self):
        bridge = self.bridge(lambda: None)
        bridge.close()
        self.assertFalse(bridge._producer.is_alive())
        self.assertFalse(bridge._serving.is_alive())
        with self.assertRaises(RuntimeError):
            bridge.start()

    def test_close_disconnects_idle_clients_and_incomplete_request_headers(self):
        for request in (b"", b"GET /status.json HTTP/1.0\r\n"):
            with self.subTest(request=request):
                bridge = self.bridge(lambda: None)
                accepted = threading.Event()
                finish_request = bridge._server.finish_request
                client_timeouts = []

                def handle_request(*args, finish=finish_request):
                    client_timeouts.append(args[0].gettimeout())
                    accepted.set()
                    finish(*args)

                with patch.object(bridge._server, "finish_request", side_effect=handle_request):
                    client = socket.create_connection(("127.0.0.1", bridge.port), timeout=2)
                    self.addCleanup(client.close)
                    client.sendall(request)
                    self.assertTrue(accepted.wait(timeout=2))
                    self.assertEqual(client_timeouts, [2.0], "timeout must precede header reads")
                    bridge.close()
                    self.assertEqual(client.recv(4096), b"", "shutdown must close accepted clients too")

    def test_incomplete_request_times_out_while_server_keeps_running(self):
        bridge = self.bridge(lambda: None)
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=3) as client:
            client.sendall(b"GET /status.json HTTP/1.0\r\n")
            self.assertEqual(client.recv(4096), b"")
        connection = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=2)
        self.addCleanup(connection.close)
        connection.request("GET", "/status.json")
        self.assertEqual(connection.getresponse().status, 200)
        self.assertTrue(bridge._serving.is_alive())

    def test_close_disconnects_streaming_consumer(self):
        current = snapshot(time.monotonic())
        bridge = self.bridge(lambda: current)
        connection = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=2)
        self.addCleanup(connection.close)
        connection.request("GET", "/video.mjpg")
        response = connection.getresponse()
        self.assertEqual(response.readline(), b"--hogframe\r\n")
        bridge.close()
        response.read()  # Buffered bytes drain, then the closed socket supplies EOF.
        self.assertTrue(response.isclosed())

    def test_worker_start_failure_closes_socket_and_any_started_worker(self):
        start = threading.Thread.start
        for worker_name in ("hog-video-export", "hog-video-http"):
            with self.subTest(worker=worker_name):
                bridge = VideoBridge(lambda: None, port=0)
                self.addCleanup(bridge.close)

                def start_worker(worker):
                    if worker.name == worker_name:
                        raise RuntimeError("thread start failed")
                    start(worker)

                with patch.object(threading.Thread, "start", start_worker):
                    with self.assertRaisesRegex(RuntimeError, "thread start failed"):
                        bridge.start()
                self.assertFalse(bridge._producer.is_alive())
                self.assertFalse(bridge._serving.is_alive())
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", bridge.port))

    def test_unknown_endpoint_is_not_a_file_server(self):
        bridge = self.bridge(lambda: None)
        connection = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=2)
        self.addCleanup(connection.close)
        connection.request("GET", "/etc/passwd")
        self.assertEqual(connection.getresponse().status, 404)

    def test_unavailable_frame_encoding_failure_stops_before_binding_a_socket(self):
        from PIL import Image

        for error in (OSError, ValueError):
            with self.subTest(error=error):
                bridge = VideoBridge(lambda: None, port=0)
                with patch.object(Image.Image, "save", side_effect=error("encoder detail")), \
                        patch("hog.video_bridge._VideoHTTPServer") as server:
                    with self.assertRaisesRegex(OSError, "cannot encode unavailable frames: " + error.__name__):
                        bridge.start()
                server.assert_not_called()
                self.assertIsNone(bridge._producer)
                self.assertIsNone(bridge._serving)

    def test_encoder_failure_serves_unavailable_pixels_and_producer_recovers(self):
        from PIL import Image

        bridge = self.bridge(lambda: snapshot(time.monotonic()))
        connection = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=2)
        self.addCleanup(connection.close)
        with patch.object(bridge, "_encode", side_effect=OSError("private encoder detail")):
            with bridge._condition:
                self.assertTrue(bridge._condition.wait_for(
                    lambda: bridge._status["reason"] == "video encoder failed: OSError", timeout=2))
            self.assertTrue(bridge._producer.is_alive())
            connection.request("GET", "/status.json")
            status = json.loads(connection.getresponse().read())
            self.assertFalse(status["available"])
            self.assertEqual(status["reason"], "video encoder failed: OSError")

            connection.request("GET", "/video.mjpg")
            response = connection.getresponse()
            self.assertEqual(response.readline(), b"--hogframe\r\n")
            headers = {}
            while True:
                line = response.readline()
                if line == b"\r\n":
                    break
                name, value = line.decode("ascii").strip().split(": ", 1)
                headers[name] = value
            image = np.asarray(Image.open(io.BytesIO(response.read(int(headers["Content-Length"])))))
            self.assertEqual(headers["X-Hog-Signal"], "unavailable")
            self.assertEqual(image.max(), 0)
            connection.close()
        with bridge._condition:
            self.assertTrue(bridge._condition.wait_for(lambda: bridge._status["available"], timeout=2))
        self.assertTrue(bridge._producer.is_alive())


@unittest.skipUnless(importlib.util.find_spec("PIL"), "optional Pillow JPEG encoder is not installed")
class RasterPublicationTests(unittest.TestCase):
    """Exercise decoder/export timing without a concurrent producer thread."""

    def setUp(self):
        self.bridge = VideoBridge(lambda: None)
        self.bridge._load_encoder()

    @staticmethod
    def block(seq=0, value=64):
        lines = tuple(VfmLine(23 + i, 9, seq * 2,
                              100000 + seq * 500000 + i * 1024, bytes([value]) * 16)
                      for i in range(288))
        return VfmBlock(seq, 1000, 16, 0, -1000, 0, 3, lines)

    def publish(self, snap, now):
        from PIL import Image

        self.bridge.supplier = lambda: snap
        with patch("hog.video_bridge.time.monotonic", return_value=now):
            self.bridge._publish()
        return np.asarray(Image.open(io.BytesIO(self.bridge._jpeg)))

    def test_cached_pixels_wait_for_render_before_becoming_a_new_observation(self):
        decoder = VideoDecoder()
        first = decoder.update(self.block(), 10)
        self.assertEqual(self.publish(first, 10).max(), 0)
        sequence = self.bridge._sequence

        cached = decoder.update(self.block(1, value=213), 10.001)
        self.assertGreater(cached.lines, first.lines)
        self.assertIs(cached.native_image, first.native_image)
        self.assertEqual(self.publish(cached, 10.001).max(), 0)
        self.assertEqual(self.bridge._sequence, sequence)

        rendered = decoder.snapshot(10.04)
        self.assertEqual(rendered.lines, cached.lines)
        self.assertGreater(self.publish(rendered, 10.04)[::2].mean(), 245)
        self.assertEqual(self.bridge._sequence, sequence + 1)

    def test_retune_with_same_counters_and_coverage_publishes_new_pixels(self):
        first = VideoDecoder().update(self.block(), 10)
        second = VideoDecoder().update(self.block(value=213), 10.1)
        self.assertEqual((first.lines, first.fields, first.native_coverage),
                         (second.lines, second.fields, second.native_coverage))
        self.assertEqual(self.publish(first, 10).max(), 0)
        sequence = self.bridge._sequence
        self.assertGreater(self.publish(second, 10.1)[::2].mean(), 245)
        self.assertEqual(self.bridge._sequence, sequence + 1)

    def test_empty_blocks_and_new_snapshot_objects_do_not_repeat_held_pixels(self):
        decoder = VideoDecoder()
        first = decoder.update(self.block(value=213), 10)
        self.publish(first, 10)
        sequence = self.bridge._sequence
        empty = decoder.update(replace(self.block(1), lines=()), 10.2)
        self.assertIsNot(empty.native_image, first.native_image)
        self.assertGreater(empty.updated_at, first.updated_at)
        self.assertGreater(self.publish(empty, 10.2)[::2].mean(), 245)
        self.assertEqual(self.bridge._sequence, sequence)

    def test_new_measurement_of_same_pixels_is_a_new_observation(self):
        decoder = VideoDecoder()
        first = decoder.update(self.block(value=213), 10)
        second = decoder.update(self.block(1, value=213), 10.2)
        np.testing.assert_array_equal(first.native_image, second.native_image)
        self.publish(first, 10)
        sequence = self.bridge._sequence
        self.assertGreater(self.publish(second, 10.2)[::2].mean(), 245)
        self.assertEqual(self.bridge._sequence, sequence + 1)

    def test_expiring_rows_publish_black_rows_while_coverage_stays_usable(self):
        current = snapshot(now=10)
        current.native_row_times[288:] = 9.5
        self.assertGreater(self.publish(current, 10).mean(), 190)
        sequence = self.bridge._sequence
        image = self.publish(current, 10.2)
        self.assertGreater(image[:288].mean(), 190)
        self.assertEqual(image[288:].max(), 0)
        self.assertTrue(self.bridge._status["available"])
        self.assertEqual(self.bridge._sequence, sequence + 1)

    def test_equal_coverage_of_different_black_rows_is_a_new_observation(self):
        first = snapshot(now=10, coverage=0.5, value=0)
        second = replace(first, native_rows=~first.native_rows)
        self.assertEqual(self.publish(first, 10).max(), 0)
        sequence = self.bridge._sequence
        self.assertEqual(self.publish(second, 10).max(), 0)
        self.assertEqual(self.bridge._sequence, sequence + 1)

    def test_failed_raster_replaces_previous_pixels_and_retries_without_source_change(self):
        from PIL import Image

        for height, standard, error in ((576, "PAL", OSError), (480, "NTSC", ValueError)):
            with self.subTest(standard=standard, error=error):
                first = replace(snapshot(), standard=standard,
                                native_image=np.full((height, 256), 200, dtype=np.uint8),
                                native_rows=np.ones(height, dtype=bool),
                                native_row_times=np.full(height, 10.0))
                self.assertGreater(self.publish(first, 10).mean(), 190)
                sequence = self.bridge._sequence
                second = replace(first, native_image=np.full((height, 256), 80, dtype=np.uint8))
                with patch.object(Image.Image, "save", side_effect=error("encoder detail")):
                    failed = self.publish(second, 10)
                self.assertEqual(failed.shape, (height, height * 4 // 3))
                self.assertEqual(failed.max(), 0)
                self.assertFalse(self.bridge._status["available"])
                self.assertEqual(self.bridge._sequence, sequence + 1)

                retried = self.publish(second, 10)
                self.assertAlmostEqual(retried.mean(), 80, delta=1)
                self.assertTrue(self.bridge._status["available"])
                self.assertEqual(self.bridge._sequence, sequence + 2)
                self.publish(second, 10)
                self.assertEqual(self.bridge._sequence, sequence + 2)

    def test_source_loss_uses_prepared_black_frame_even_if_encoder_has_failed(self):
        from PIL import Image

        self.publish(snapshot(), 10)
        with patch.object(Image.Image, "save", side_effect=OSError("encoder unavailable")) as save:
            image = self.publish(None, 10.1)
        save.assert_not_called()
        self.assertEqual(image.max(), 0)
        self.assertFalse(self.bridge._status["available"])
        self.assertEqual(self.bridge._status["reason"], "no C5 video")


if __name__ == "__main__":
    unittest.main()
