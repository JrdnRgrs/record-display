from concurrent.futures import Future
import os
import unittest
from unittest.mock import patch, Mock

import album

LP = "A Charlie Brown Christmas"
ARTIST = "Vince Guaraldi Trio"
SONG = dict(artist=ARTIST, album=LP, title="Christmas Is Coming", art="cover")
TRACKS = [
    dict(type_="heading", title="Side B"),
    dict(position="B4", title="Christmas Is Coming"),
    dict(position="B5", title="Für Elise"),
    dict(position="B6", title="The Christmas Song"),
]


class Inline:
    def submit(self, fn, *args):
        job = Future()
        try:
            job.set_result(fn(*args))
        except Exception as exc:
            job.set_exception(exc)
        return job


class AlbumTests(unittest.TestCase):
    def setUp(self):
        self.ctx = album.Context()

    @patch.dict(os.environ, MUSICBRAINZ_CONTACT="test@example.invalid")
    @patch("services.cached", side_effect=lambda key, ttl, fetch: fetch())
    @patch("services.request")
    def test_http_failure_logs_status_without_contact(self, request, cache):
        from urllib.error import HTTPError

        request.side_effect = HTTPError(
            "https://example.invalid", 503, "unavailable", {}, None
        )
        with self.assertLogs(level="WARNING") as logs:
            self.ctx.update(SONG, 2, 30, Inline())
        self.assertIn("search HTTP 503", logs.output[0])
        self.assertNotIn("test@example.invalid", logs.output[0])
        self.assertEqual(self.ctx.retry, 60)
        with (
            patch("album._tracks", side_effect=request.side_effect),
            self.assertLogs(level="WARNING"),
        ):
            self.ctx.update(SONG, 3, 60, Inline())
        self.assertEqual(self.ctx.retry, 360)

    def test_edition_suffixes(self):
        for suffix in [
            " - 2026 Remaster",
            " -- 2026 Remaster",
            " – 2026 Remaster",
            " — 2026 Remaster",
            " 2026 Remaster",
            " (2026 Remix)",
            " [2022 Mix]",
            " [Expanded Edition]",
            " (50th Anniversary Edition)",
            " (Remastered 2022)",
        ]:
            with self.subTest(suffix=suffix):
                self.assertEqual(
                    album.base_title(LP + " (Original 1965 TV Soundtrack)" + suffix), LP
                )
        for title in [
            "The Remix",
            "Deluxe",
            "The Mix",
            "My Live Album (Vocal Version)",
        ]:
            self.assertEqual(album.base_title(title), title)

    def test_cover_is_temporary_and_owned_copy_wins(self):
        self.assertIsNone(self.ctx.update(SONG, 1, 12))
        self.ctx.update(SONG, 2, 30)
        self.ctx.update(None, 0, 60)
        again = dict(SONG, album=LP + " [2022 Mix]", art="other")
        self.assertEqual(self.ctx.update(again, 2, 100)["art"], "cover")
        self.assertEqual(
            self.ctx.update(dict(again, release=123), 2, 101)["art"], "other"
        )
        self.ctx.update(None, 0, 282)
        self.assertFalse(self.ctx.art)

    @patch("services.tracklist", return_value=TRACKS)
    def test_conflict_does_not_create_a_match(self, tracks):
        info = self.ctx.update(dict(SONG, release=42), 2, 30, Inline())
        tracks.assert_called_once_with(42)
        self.assertEqual(info["source"], "discogs")
        self.assertEqual((info["position"], info["side"]), ("B4", "B"))
        self.assertEqual(info["expected"], "Für Elise")
        suspect = dict(
            artist="Various Artists",
            title="Beethoven: Bagatelle in A Minor WoO 59 'For Elise'",
        )
        self.assertEqual(self.ctx.conflict(suspect, 52), "Für Elise")
        self.assertIsNone(self.ctx.conflict(dict(suspect, artist=ARTIST), 52))
        self.assertIsNone(self.ctx.conflict(dict(suspect, title="Other"), 52))
        self.assertIsNone(self.ctx.conflict(suspect, 95))
        self.assertEqual(suspect["artist"], "Various Artists")
        self.assertEqual(self.ctx.expected, "Für Elise")

    @patch("services.tracklist", return_value=TRACKS * 2)
    def test_ambiguous_track_position(self, tracks):
        info = self.ctx.update(dict(SONG, release=42), 2, 30, Inline())
        self.assertIsNone(info["expected"])
        self.assertIsNone(info["position"])

    @patch.dict(os.environ, MUSICBRAINZ_CONTACT="test@example.invalid")
    @patch("services.cached", side_effect=lambda key, ttl, fetch: fetch())
    @patch("album._mb")
    def test_public_tracklist_cannot_claim_ownership(self, mb, cache):
        candidate = {
            "id": "vinyl",
            "artist-credit": [dict(name=ARTIST)],
            "title": LP,
            "media": [{"format": '12" Vinyl'}],
        }
        mb.side_effect = [
            {
                "releases": [
                    dict(candidate, id="cd", media=[{"format": "CD"}]),
                    candidate,
                ]
            },
            {
                "media": [
                    {
                        "tracks": [
                            dict(title=t["title"], number=t["position"])
                            for t in TRACKS[1:]
                        ]
                    }
                ]
            },
        ]
        song = dict(SONG, album=LP + " (Original 1965 TV Soundtrack) [2022 Mix]")
        info = self.ctx.update(song, 2, 30, Inline())
        self.assertEqual(info["source"], "musicbrainz")
        self.assertEqual(info["expected"], "Für Elise")
        self.assertEqual(mb.call_args.args[0], "vinyl")
        self.assertNotIn("release", song)
        self.assertNotIn("release", info)
        self.ctx.update(song, 2, 31, Inline())
        self.assertEqual(mb.call_count, 2)

    @patch.dict(os.environ, MUSICBRAINZ_CONTACT="")
    def test_optional_public_lookup(self):
        executor = Mock()
        info = self.ctx.update(SONG, 2, 30, executor)
        self.assertEqual(info["source"], "shazam")
        executor.submit.assert_not_called()

    @patch("services.tracklist", side_effect=OSError)
    def test_tracklist_failure_backs_off(self, tracks):
        with self.assertLogs(level="WARNING"):
            info = self.ctx.update(dict(SONG, release=42), 2, 30, Inline())
        self.ctx.update(dict(SONG, release=42), 3, 60, Inline())
        tracks.assert_called_once_with(42)
        self.assertEqual(info["art"], "cover")
        self.assertIsNone(info["position"])
