import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import services
import stats
from listener import History


def item(rid, artist, album, added="2020-01-02T10:00:00-07:00", kind="Vinyl"):
    return dict(
        id=rid,
        date_added=added,
        basic_information=dict(
            title=album,
            year=0,
            cover_image=f"https://x/{rid}",
            thumb=f"https://t/{rid}",
            formats=[dict(name=kind)],
            artists=[dict(name=n) for n in artist.split("+")],
        ),
    )


ITEMS = [
    item(1, "Ann (2)", "First"),
    item(1, "Ann (2)", "First", "2019-01-02T10:00:00-07:00"),
    item(2, "Ann (2)", "Second"),
    item(3, "Bob", "Twice"),
    item(4, "Bob", "Twice"),
    item(5, "Cat+Dan", "Duets"),
    item(6, "Eve", "Disc", kind="CD"),
]


def song(artist, title, album="", **extra):
    return dict(artist=artist, title=title, album=album, art="https://a/x", **extra)


class StatsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, STATE_DIRECTORY=folder.name)
        env.start()
        self.addCleanup(env.stop)
        self.path = services._cache_path(services._catalog_name("u"))
        self.path.parent.mkdir()
        self.path.write_text(json.dumps(ITEMS))
        self.noon = int(time.mktime((2026, 3, 10, 12, 0, 0, 0, 0, -1)))
        network = patch("services.request", side_effect=AssertionError("network"))
        network.start()
        self.addCleanup(network.stop)

    def summary(self, *plays, user="u", now=None):
        rows = [(self.noon + offset, s) for offset, s in plays]
        return stats.summary(rows, user, now or self.noon + 3600)

    def test_counts_each_release_once(self):
        found = self.summary((0, song("Ann", "One", "First", release=1)))
        self.assertEqual(found["collection"]["total"], 5)
        self.assertEqual(found["collection"]["played"], 1)
        self.assertEqual([r["release"] for r in found["unplayed"]], [2, 3, 4, 5])
        self.assertEqual(found["unplayed"][3]["artist"], "Cat / Dan")
        record = found["records"][0]
        self.assertEqual((record["artist"], record["added"]), ("Ann", "2019-01-02"))

    def test_repeats_midnight_and_days(self):
        one = song("Ann", "One", "First", release=1)
        found = self.summary((0, one), (600, one), (12 * 3600 + 60, one))
        record = found["records"][0]
        self.assertEqual((record["songs"], record["days"]), (3, 2))
        self.assertEqual(record["last"], "2026-03-11 00:01")
        self.assertEqual(found["artists"][0]["songs"], 3)

    def test_older_play_joins_the_record_catalogued_later(self):
        found = self.summary(
            (0, song("Ann", "One", "Second (Expanded Edition)")),
            (300, song("Ann", "Two", "Second", release=2)),
        )
        self.assertEqual(len(found["records"]), 1)
        self.assertEqual(found["records"][0]["matched"], 1)

    def tracks(self, rid, *titles):
        rows = [dict(title=t, position=f"A{n}") for n, t in enumerate(titles, 1)]
        path = services._cache_path(f"tracks-{rid}.json")
        path.write_text(json.dumps(rows))

    def test_box_set_named_as_other_albums_joins_by_song(self):
        self.tracks(1, "Silent Night", "Clear (Voyage Version)", "Clear (Unicorn Version)")
        self.tracks(2, "Sister")
        found = self.summary(
            (0, song("Ann", "Silent night", "Gold")),
            (300, song("Ann", "Clear", "Songs")),
            (600, song("Ann", "Sister")),
            (900, song("Ann", "Elsewhere", "Gold")),
        )
        self.assertEqual([r["release"] for r in found["records"]], [1, 2, None])
        self.assertEqual(found["records"][0]["matched"], 2)

    def test_song_on_two_records_stays_unattributed(self):
        self.tracks(1, "Same")
        self.tracks(2, "Same")
        found = self.summary((0, song("Ann", "Same", "Gold")))
        self.assertFalse(found["records"][0]["owned"])

    def test_prepare_fetches_only_the_tracklists_it_needs(self):
        plays = [
            (0, song("Ann", "One", "First")),
            (1, song("Bob", "One", "Other", release=3)),
            (2, song("Cat", "One", "Other")),
        ]
        with patch("services.tracklist") as tracklist:
            stats.prepare(plays, "u")
            self.assertEqual([c.args for c in tracklist.call_args_list], [(5,)])
            stats.prepare(plays, None)
            self.assertEqual(tracklist.call_count, 1)

    def test_several_editions_stay_unattributed(self):
        found = self.summary((0, song("Bob", "One", "Twice", copies=2)))
        record = found["records"][0]
        self.assertEqual((record["owned"], record["editions"]), (False, 2))
        self.assertEqual(found["collection"]["played"], 0)
        self.assertEqual(found["collection"]["unsure"], 2)
        self.assertNotIn("Twice", [r["album"] for r in found["unplayed"]])

    def test_unowned_missing_album_and_sold_record(self):
        found = self.summary(
            (0, song("Zed", "One")),
            (300, song("Zed", "Two", "Elsewhere")),
            (600, song("Zed", "Three", "Sold", release=99)),
        )
        self.assertEqual([r["owned"] for r in found["records"]], [False] * 3)
        self.assertEqual([p[1] for p in found["plays"]], [0, 1, 2])
        self.assertEqual(found["artists"][0]["records"], 3)

    def test_dormant_after_six_months(self):
        play = 0, song("Ann", "One", "First", release=1)
        self.assertFalse(self.summary(play)["records"][0]["dormant"])
        later = self.summary(play, now=self.noon + 190 * 86400)
        self.assertTrue(later["records"][0]["dormant"])

    def test_without_a_collection(self):
        for user in (None, "nobody"):
            found = self.summary((0, song("Ann", "One", "First")), user=user)
            self.assertIsNone(found["collection"])
            self.assertEqual(found["unplayed"], [])
        self.assertIsNone(stats.summary([])["since"])

    def test_reads_a_new_sync(self):
        self.assertEqual(self.summary()["collection"]["total"], 5)
        self.path.write_text(json.dumps(ITEMS[:1]))
        os.utime(self.path, (2000000000, 2000000000))
        self.assertEqual(self.summary()["collection"]["total"], 1)

    def test_history_returns_every_play_whatever_its_status(self):
        history = History(":memory:")
        self.addCleanup(history.db.close)
        for n in range(20):
            history.add(1000 - n, song("Ann", str(n)), n % 2)
        rows = history.all()
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[0][0], 981)


if __name__ == "__main__":
    unittest.main()
