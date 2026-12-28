import os
import unittest
from concurrent.futures import Future
from unittest.mock import patch

import services
from listener import History, Listener
from test_display import Immediate, SONG


class Reliability(unittest.TestCase):
    def setUp(self):
        history = History(":memory:")
        self.addCleanup(history.db.close)
        self.listener = Listener(history, lastfm=True)
        self.listener.lookup = self.listener.social = Immediate()
        self.recognize = self.enterContext(
            patch("services.recognize", return_value=SONG)
        )
        self.duration = self.enterContext(patch("services.duration", return_value=0))
        self.report = self.enterContext(patch("services.report", return_value="sent"))

    def ticks(self, seconds):
        for _ in range(seconds):
            self.listener.feed(b"\x00\x10" * 16000)

    def test_threshold_match_before_song_ends(self):
        self.ticks(89)
        self.assertFalse(self.listener.history.recent())
        self.ticks(4)
        self.assertEqual(self.listener.heard, 90)
        self.assertEqual(self.listener.history.recent()[0]["status"], "sent")
        self.assertEqual(self.report.call_count, 2)

    def test_conflict_and_missing_windows_do_not_earn_time(self):
        self.ticks(85)
        self.assertEqual(self.listener.heard, 84)
        self.recognize.return_value = dict(SONG, title="Different")
        self.ticks(10)
        self.assertEqual(self.listener.song, SONG)
        self.assertFalse(self.listener.history.recent())
        self.recognize.return_value = None
        self.ticks(12)
        self.assertFalse(self.listener.history.recent())
        self.recognize.return_value = SONG
        self.ticks(12)
        self.assertEqual(self.listener.heard, 96)
        self.assertEqual(self.listener.history.recent()[0]["title"], SONG["title"])
        self.assertEqual(self.report.call_count, 2)

    def test_late_duration_qualifies_without_more_credit(self):
        self.ticks(31)
        job = Future()
        self.listener.length_job = job
        self.ticks(5)
        self.assertFalse(self.listener.history.recent())
        job.set_result(58)
        self.ticks(1)
        self.assertEqual(self.listener.heard, 30)
        self.assertEqual(self.listener.history.recent()[0]["status"], "sent")

    def test_silence_clears_conflict(self):
        self.ticks(32)
        self.recognize.return_value = dict(SONG, title="Another")
        self.ticks(18)
        self.assertTrue(self.listener.pending_change)
        for _ in range(3):
            self.listener.feed(bytes(32000))
        self.ticks(13)
        self.assertEqual(self.listener.hits, 1)
        self.assertEqual(self.listener.heard, 12)
        self.assertEqual(self.report.call_count, 1)


class TrackDuration(unittest.TestCase):
    @patch.dict(os.environ, LASTFM_KEY="test-key")
    @patch("services.request")
    def test_mismatched_version(self, request):
        song = dict(SONG, title="Christmas Time Is Here (Vocal Version)")
        track = dict(name="Christmas Time Is Here", duration="360000")
        request.return_value = {"track": track}
        self.assertEqual(services.duration(song), 0)
        track.update(name=song["title"], duration="150000")
        self.assertEqual(services.duration(song), 150)
