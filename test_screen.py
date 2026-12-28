"""What the display is told. No network, no real accounts."""

import http.client
import json
import threading
import unittest

import album
import app
from listener import History, Listener

ROWS = [
    dict(position="A1", title="Robot Stop", duration="5:22"),
    dict(position="A2", title="Big Fig Wasp", duration="4:55"),
    dict(position="B1", title="Mr. Beat", duration=""),
]
KING = "King Gizzard & The Lizard Wizard"


def song(title, artist=KING, **extra):
    return dict(
        dict(artist=artist, title=title, album="Nonagon Infinity", art="a", release=8),
        **extra,
    )


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.ctx = album.Context()
        self.ctx.tracks = []

    def confirm(self, current, tick=1):
        self.ctx.update(current, 2, tick)
        self.ctx.tracks = ROWS
        self.ctx.update(current, 2, tick)

    def test_side_and_place(self):
        self.assertIsNone(self.ctx.record(None, 0))
        self.confirm(song("Robot Stop"))
        now = self.ctx.record(song("Robot Stop"), 2)
        self.assertEqual((now["side"], now["index"], now["playing"]), ("A", 0, True))
        self.assertEqual([t["seconds"] for t in now["tracks"]], [322, 295])
        self.assertEqual(now["artist"], KING)

    def test_survives_a_gap_then_expires(self):
        self.confirm(song("Robot Stop"))
        self.ctx.update(None, 0, 100)
        gap = self.ctx.record(None, 0)
        self.assertEqual((gap["index"], gap["playing"]), (0, False))
        self.ctx.update(None, 0, 182)
        self.assertIsNone(self.ctx.record(None, 0))

    def test_provisional_title(self):
        self.confirm(song("Big Fig Wasp"))
        flipped = self.ctx.record(song("Mr. Beat"), 1)
        self.assertEqual((flipped["side"], flipped["playing"]), ("B", True))
        self.assertEqual(flipped["tracks"], [dict(title="Mr. Beat", seconds=0)])
        for wrong in (song("Mr. Beat", "Someone Else"), song("Unlisted")):
            held = self.ctx.record(wrong, 1)
            self.assertEqual((held["index"], held["playing"]), (1, False))

    def test_unlisted_song_or_plain_positions_have_no_side(self):
        self.confirm(song("Robot Stop"))
        self.confirm(song("Unlisted"))
        self.assertEqual(self.ctx.record(song("Unlisted"), 2)["tracks"], [])
        self.ctx.tracks = [dict(position="1", title="Robot Stop")]
        self.ctx.update(song("Robot Stop"), 2, 1)
        plain = self.ctx.record(song("Robot Stop"), 2)
        self.assertEqual((plain["side"], plain["index"]), (None, None))


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.history = History(":memory:")
        self.addCleanup(self.history.db.close)
        self.player = Listener(self.history)
        self.http = app.server(self.player, "127.0.0.1", 0)
        threading.Thread(
            target=self.http.serve_forever, args=(0.02,), daemon=True
        ).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def get(self, path):
        conn = http.client.HTTPConnection(*self.http.server_address, timeout=3)
        self.addCleanup(conn.close)
        conn.request("GET", path)
        return conn.getresponse().read()

    def test_recent_records_are_distinct(self):
        self.history.add(1, song("Robot Stop", art=""), False)
        self.history.add(2, song("360", "Charli xcx", album="Brat"), False)
        self.history.add(3, song("Loose", album=""), False)
        self.history.add(4, song("Gamma Knife", album="Nonagon Infinity "), False)
        rows = json.loads(self.get("/api/records"))
        self.assertEqual([r["album"] for r in rows], ["Nonagon Infinity", "Brat"])
        self.assertEqual([r["started"] for r in rows], [4, 2])
        self.assertEqual(rows[0]["art"], "a")
        self.assertEqual(len(self.history.records(1)), 1)

    def test_now_reports_the_saved_play_and_revision(self):
        self.assertNotIn("play_status", json.loads(self.get("/api/now")))
        ident = self.history.add(1, song("Robot Stop"), True)
        self.player.snapshot = dict(state="Playing", play_id=ident)
        now = json.loads(self.get("/api/now"))
        self.assertEqual(now["play_status"], "queued")
        self.assertIn(now["revision"].encode(), self.get("/"))
        self.assertNotIn(b"{{revision}}", self.get("/status"))

    def test_credit_stops_while_a_match_is_in_doubt(self):
        self.assertEqual(self.player.credit(), 0)
        self.player.song = song("Robot Stop")
        self.player.heard, self.player.active, self.player.last_active = 30, 50, 40
        self.assertEqual(self.player.credit(), 40)
        self.player.interrupted = True
        self.assertEqual(self.player.credit(), 30)


if __name__ == "__main__":
    unittest.main()
