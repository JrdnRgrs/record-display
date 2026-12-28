"""Printed titles that are longer than the ones recognition returns."""

import unittest
from unittest.mock import patch

import services
from album import Context

SUITE = "Feel It! Part I: The Fair Part II: A Visit In A Dream"


def rows(*titles):
    return [
        dict(title=t, position=f"A{n}", duration="6:49") for n, t in enumerate(titles, 1)
    ]


class TitleTests(unittest.TestCase):
    def test_subtitles(self):
        for printed, short in (
            ("Clear (Infinity Voyage Version)", "Clear"),
            (SUITE, "Feel It"),
            ("Broad Shoulders Part 1: Frontier Part 2: Playthings", "Broad Shoulders"),
        ):
            self.assertEqual(
                services.track_key(services.short_title(printed)),
                services.track_key(short),
            )
        for printed in (
            "Clear",
            "Clear (Instrumental Version)",
            "Clear (Vocal Version)",
            "Clear (Live Version)",
            "Clear (Reprise)",
            "Brick, Part 1",
            "Brick, Part 2",
            "Diamond (Parts 1-5)",
            "Department Of Party",
        ):
            self.assertIsNone(services.short_title(printed), printed)

    def test_exact_title_wins(self):
        tracks = rows("Clear (Voyage Version)", "Clear", "Clear (Unicorn Version)")
        self.assertEqual(services.listed(tracks, "Clear"), [1])
        self.assertEqual(services.listed(tracks[::2], "Clear"), [0, 1])
        self.assertEqual(services.listed(tracks, ""), [])
        self.assertEqual(services.listed(tracks, "Other"), [])
        self.assertEqual(services.containing({1: tracks[:1], 2: tracks[1:2]}, "Clear"), [2])

    def test_resolves_to_the_owned_record(self):
        records = {
            ("ann", "worst"): {7: dict(album="Worst", year=0, art="w")},
            ("ann", "swans"): {8: dict(album="Swans", year=0, art="s")},
        }
        lists = {7: rows("Clear (Voyage Version)", "Clear (Unicorn Version)"), 8: rows("Sister")}
        song = dict(artist="Ann", title="Clear", album="Gold", art="g")
        with patch("services.tracklist", lists.get):
            found = services.resolve(song, records)
        self.assertEqual((found["release"], found["album"]), (7, "Worst"))

    def test_suite_has_a_place_a_length_and_a_next_song(self):
        context = Context()
        song = dict(artist="Ann", title="Feel It!", album="State", art="", release=9)
        context.update(song, 2, 10)
        context.tracks = rows("First", SUITE, "Third")
        info = context.update(song, 2, 11)
        self.assertEqual((info["position"], context.expected), ("A2", "Third"))
        self.assertEqual(context.length(song), 409)
        self.assertEqual(context.record(song, 2)["index"], 1)


if __name__ == "__main__":
    unittest.main()
