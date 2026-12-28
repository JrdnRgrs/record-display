import http.client
import io
import os
import queue
import threading
import unittest
from unittest.mock import patch

import numpy as np

import app
from client import capture
from ingest import FRAME, Input
from listener import Listener, History

TOKEN = "ab" * 32
SIGNAL = np.full((48000, 2), [900, 300], dtype="<i2").tobytes()


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.listener = Listener(History(":memory:"))
        self.source = Input(self.listener, TOKEN)
        self.http = app.server(self.listener, "127.0.0.1", 0, self.source)
        threading.Thread(
            target=self.http.serve_forever, args=(0.02,), daemon=True
        ).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.conn = self.connect()

    def connect(self):
        conn = http.client.HTTPConnection(*self.http.server_address, timeout=3)
        self.addCleanup(conn.close)
        return conn

    def post(self, data, token=TOKEN, conn=None):
        conn = conn or self.conn
        conn.request("POST", "/api/audio", data, {"Authorization": "Bearer " + token})
        resp = conn.getresponse()
        resp.read()
        return resp.status

    def test_invalid_upload(self):
        self.assertEqual(401, self.post(b"", "bad"))
        self.assertEqual(400, self.post(b"short"))
        self.assertEqual(0, self.listener.tick)

    def test_stereo_and_exclusive_sender(self):
        self.assertEqual(204, self.post(SIGNAL))
        self.assertEqual(409, self.post(b"", conn=self.connect()))
        pcm = self.listener.window[0][0]
        self.assertEqual(len(pcm), 32000)
        self.assertEqual(int.from_bytes(pcm[-2:], "little", signed=True), 600)
        for _ in range(3):
            self.assertEqual(204, self.post(b""))
        self.assertEqual("Standby", self.listener.snapshot["state"])

    def test_timeout_and_reconnect(self):
        self.post(SIGNAL)
        self.source.last -= 6
        self.source.expire()
        self.assertEqual("Capture offline", self.listener.snapshot["state"])
        self.assertFalse(self.listener.window)
        self.assertEqual(204, self.post(SIGNAL, conn=self.connect()))
        self.assertEqual(len(self.listener.window), 1)

    @patch("services.recognize", return_value=None)
    def test_client_to_recognition(self, recognize):
        self.assertEqual(capture.FRAME, FRAME)
        self.assertEqual(capture.payload(bytes(FRAME)), b"")
        with patch("builtins.print"), self.assertRaisesRegex(OSError, "short ALSA"):
            capture.stream(io.BytesIO(SIGNAL * 12), self.conn, TOKEN)
        self.listener.job.result(timeout=2)
        recognize.assert_called_once()
        self.assertEqual(len(recognize.call_args.args[0]), 384000)

    def test_recording_continues_during_a_stalled_upload(self):
        recorder, sender = os.pipe()
        pipe = os.fdopen(recorder, "rb")
        self.addCleanup(pipe.close)
        recorded, sent, waits = threading.Event(), [], []

        class Stalled:
            status = 204

            def request(self, method, path, body, headers):
                sent.append(body[0])

            def getresponse(self):
                waits.append(recorded.wait(2))
                return self

            def read(self):
                return b""

        def play():
            with os.fdopen(sender, "wb") as out:
                for second in range(1, 6):
                    out.write(bytes([second]) * FRAME)
            recorded.set()

        conn = Stalled()
        threading.Thread(target=play, daemon=True).start()
        with patch("builtins.print"), self.assertRaisesRegex(OSError, "short ALSA"):
            capture.stream(pipe, conn, TOKEN)
        self.assertTrue(all(waits))  # recording finished during the first upload
        self.assertEqual(sent, [1, 2, 3, 4, 5])

    def test_recording_memory_is_bounded_and_always_ends(self):
        frames = queue.SimpleQueue()
        with patch("builtins.print") as log:
            capture.record(io.BytesIO(SIGNAL * (capture.WAITING + 2)), frames)
        self.assertEqual(log.call_count, 2)
        self.assertEqual(frames.qsize(), capture.WAITING + 1)
        closed = io.BytesIO()
        closed.close()
        capture.record(closed, frames)
        self.assertEqual(frames.qsize(), capture.WAITING + 2)

    @patch.dict("os.environ", CONTINUOUS="1")
    def test_continuous_preserves_quiet_stereo(self):
        quiet = np.full((48000, 2), [1, -2], dtype="<i2").tobytes()
        self.assertEqual(capture.payload(quiet), quiet)

    def test_disconnect(self):
        self.post(SIGNAL)
        with patch.object(
            self.listener, "disconnect", wraps=self.listener.disconnect
        ) as reset:
            event = threading.Event()
            reset.side_effect = event.set
            self.conn.close()
            self.assertTrue(event.wait(2))
