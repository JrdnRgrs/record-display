"""The live stream. Synthetic audio only."""

import http.client
import io
import threading
import unittest
import wave

import app
import stream
from ingest import Input
from listener import History, Listener

TOKEN = "ab" * 32


def tone(value):
    return bytes([value, 0]) * (stream.BYTES // 2)


class Pacing(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.tap = stream.Tap(lambda: self.now)

    def test_starts_with_a_cushion_of_recent_audio(self):
        for value in (1, 2):
            self.tap.feed(tone(value))
        waiting, start = self.tap.join()
        self.assertEqual(start, [stream.SILENCE] * 2 + [tone(1), tone(2)])
        self.tap.leave(waiting)
        self.assertEqual(self.tap.listeners, set())

    def test_fills_lost_audio_then_skips_what_arrives_late(self):
        waiting, start = self.tap.join()
        chunks = self.tap.chunks(waiting, start)
        for _ in range(stream.CUSHION):
            next(chunks)
        for second in range(1, 4):  # normal: one chunk each second
            self.now = second
            self.tap.feed(tone(7))
            self.assertEqual(next(chunks), tone(7))
        self.now = 6.5  # nothing arrived for more than two seconds
        self.assertEqual(next(chunks), stream.SILENCE)
        for _ in range(8):  # a burst cannot push the speaker far behind
            self.tap.feed(tone(9))
        got = [next(chunks) for _ in range(5)]
        self.assertEqual(got, [tone(9)] * 5)
        real = waiting.get

        def get(timeout):
            if waiting.empty():
                self.now = 20  # the rest was skipped while the clock stood still
            return real(timeout=0.01)

        waiting.get = get
        self.assertEqual(next(chunks), stream.SILENCE)

    def test_a_three_second_stall_is_not_heard(self):
        waiting, start = self.tap.join()
        chunks = self.tap.chunks(waiting, start)
        for _ in range(stream.CUSHION):
            next(chunks)
        real = waiting.get

        def get(timeout):
            if waiting.empty():
                self.now += timeout
                if self.now >= 3:
                    for value in (1, 2, 3):
                        self.tap.feed(tone(value))
            return real(timeout=0.01)

        waiting.get = get
        self.assertEqual([next(chunks) for _ in range(3)], [tone(1), tone(2), tone(3)])

    def test_a_stuck_listener_does_not_block_capture(self):
        waiting, _ = self.tap.join()
        for _ in range(50):
            self.tap.feed(tone(1))
        self.assertTrue(waiting.full())
        for _ in range(stream.LIMIT):
            last, _ = self.tap.join()
        self.assertIsNone(last)


class Http(unittest.TestCase):
    def test_stereo_reaches_a_listener_unchanged(self):
        tap = stream.Tap()
        listener = Listener(History(":memory:"))
        self.addCleanup(listener.history.db.close)
        source = Input(listener, TOKEN, tap)
        server = app.server(listener, "127.0.0.1", 0, source, tap)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        sender = http.client.HTTPConnection(*server.server_address, timeout=3)
        self.addCleanup(sender.close)
        left_only = b"\x01\x02\x00\x00" * 48000
        for body in (left_only, b""):
            sender.request(
                "POST", "/api/audio", body, {"Authorization": "Bearer " + TOKEN}
            )
            self.assertEqual(sender.getresponse().read(), b"")
        player = http.client.HTTPConnection(*server.server_address, timeout=3)
        self.addCleanup(player.close)
        player.request("GET", "/listen.wav", headers={"Range": "bytes=0-"})
        reply = player.getresponse()
        self.assertEqual((reply.status, reply.headers["Content-Type"]), (200, "audio/wav"))
        head = reply.read(len(stream.HEADER))
        got = reply.read(stream.BYTES * stream.CUSHION)
        self.assertEqual(got, stream.SILENCE * 2 + left_only + stream.SILENCE)
        reply.close()
        with wave.open(io.BytesIO(head + got)) as wav:
            self.assertEqual(
                (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()),
                (2, 2, 48000),
            )


if __name__ == "__main__":
    unittest.main()
