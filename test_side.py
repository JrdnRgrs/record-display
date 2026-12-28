"""Reproduce the uncatalogued record and mid-side Discogs refresh offline."""

import os
import unittest
from unittest.mock import patch

from listener import History, Listener
from test_album import ARTIST, LP, TRACKS, SONG, Inline


class Side(unittest.TestCase):
    def setUp(self):
        self.player = Listener(History(":memory:"), lastfm=True)
        self.addCleanup(self.player.history.db.close)
        self.player.lookup_tracks = True
        self.player.lookup = self.player.metadata = self.player.social = Inline()
        self.enterContext(
            patch.dict(os.environ, MUSICBRAINZ_CONTACT="test@example.invalid")
        )
        self.enterContext(
            patch("services.request", side_effect=AssertionError("unexpected network"))
        )
        self.enterContext(patch("services.duration", return_value=0))
        self.report = self.enterContext(patch("services.report", return_value="sent"))
        self.tracklist = self.enterContext(
            patch("album._tracks", return_value=TRACKS[1:])
        )
        self.match = self.enterContext(patch("services.recognize", return_value=SONG))

    def play(self, seconds, loud=True):
        for _ in range(seconds):
            self.player.feed((b"\x00\x10" if loud else b"\x00\x00") * 16000)
        return self.player.snapshot

    def start_owned_side(self, gap=4):
        self.player.records = {
            ("charlixcx", "brat"): {123: dict(album="Brat", year=2024, art="green")}
        }
        self.tracklist.return_value = [
            dict(position="A1", title="360"),
            dict(position="A2", title="Club classics"),
        ]
        self.match.return_value = dict(
            artist="Charli xcx", title="360", album="BRAT", art=""
        )
        self.assertEqual(self.play(34)["album_context"]["expected"], "Club classics")
        self.play(gap, False)
        self.report.reset_mock()
        self.match.return_value = dict(
            artist="Droopy", title="ATE", album="", art="wrong"
        )

    def test_brat_repeated_bad_intro_then_correct_track(self):
        self.start_owned_side()
        snapshot = self.play(31)
        self.assertEqual(snapshot["pending_change_hits"], 2)
        self.assertIsNone(snapshot["song"])
        self.assertEqual(snapshot["cover"], "green")
        self.report.assert_not_called()
        self.match.return_value = dict(
            artist="Charli xcx", title="Club classics", album="BRAT", art=""
        )
        now = self.play(30)
        self.assertEqual(now["song"]["title"], "Club classics")
        self.assertEqual(now["heard"], 24)
        self.assertEqual(now["pending_change_hits"], 0)
        self.assertEqual(self.report.call_count, 1)
        self.play(80)
        self.assertEqual(
            [s["title"] for s in self.player.history.recent()], ["Club classics"]
        )
        self.assertEqual(
            [call.args[0]["title"] for call in self.report.call_args_list],
            ["Club classics", "Club classics"],
        )

    def test_bad_intro_is_held_whatever_the_gap(self):
        # Gapless, a gap too short to end the listen, and a slow side flip.
        for gap in (0, 2, 50, 120):
            with self.subTest(gap=gap):
                self.player.disconnect()
                self.start_owned_side(gap)
                shown = [self.play(1)["song"] for _ in range(37)]
                self.assertNotIn("ATE", [s["title"] for s in shown if s])
                self.report.assert_not_called()
                self.match.return_value = dict(
                    artist="Charli xcx", title="Club classics", album="BRAT", art=""
                )
                self.play(150)
                self.assertEqual(
                    [call.args[0]["title"] for call in self.report.call_args_list],
                    ["Club classics", "Club classics"],
                )
                self.assertEqual(
                    self.player.history.recent()[0]["title"], "Club classics"
                )

    def test_expired_track_keeps_evidence_for_the_next_one(self):
        self.start_owned_side(gap=0)
        self.play(40)
        self.match.return_value = dict(
            artist="Charli xcx", title="Club classics", album="BRAT", art=""
        )
        with self.assertLogs(level="INFO") as logs:
            while self.player.hits != 2 or self.player.song["title"] == "360":
                now = self.play(1)
        self.assertTrue(any("reason=expired" in line for line in logs.output))
        self.assertEqual(now["heard"], 24)

    def test_pressing_length_overrides_a_wrong_lastfm_length(self):
        artist, lp = "King Gizzard & The Lizard Wizard", "Nonagon Infinity"
        self.player.records = {
            ("kinggizzardandthelizardwizard", "nonagoninfinity"): {
                8: dict(album=lp, year=2016, art="jacket")
            }
        }
        rows = [
            dict(position="B3", title="Wah Wah", duration="2:54"),
            dict(position="B4", title="Road Train", duration=""),
        ]
        self.tracklist.return_value = rows
        with patch("services.duration", return_value=425):
            self.match.return_value = dict(artist=artist, title="Wah Wah", album=lp)
            self.assertEqual(self.play(80)["threshold"], 87)
            self.assertEqual(self.player.history.recent(), [])
            self.play(20)
            self.assertEqual(self.player.history.recent()[0]["title"], "Wah Wah")
            # No printed length on this row, so Last.fm still decides.
            self.match.return_value = dict(artist=artist, title="Road Train", album=lp)
            self.assertEqual(self.play(60)["threshold"], 212.5)
        length = self.player.context.length
        song = dict(title="Wah Wah", release=8)
        self.assertEqual(length(song), 174)
        self.assertEqual(length(dict(song, release=9)), 0)
        self.assertEqual(length(dict(title="Wah Wah")), 0)
        for text, seconds in (("1:02:03", 3723), ("22:10", 1330), ("4'20", 0)):
            rows[0]["duration"] = text
            self.assertEqual(length(song), seconds)
        rows.append(dict(rows[0]))
        self.assertEqual(length(song), 0)

    def test_bad_match_cannot_replace_a_provisional_track(self):
        self.start_owned_side()
        self.match.return_value = dict(
            artist="Charli xcx", title="Club classics", album="BRAT", art=""
        )
        self.assertEqual(self.play(13)["confirmations"], 1)
        self.match.return_value = dict(artist="Droopy", title="ATE", album="", art="")
        now = self.play(30)
        self.assertEqual(now["song"]["title"], "Club classics")
        self.report.assert_not_called()

    def test_gapless_real_change_is_credited_from_its_first_match(self):
        self.start_owned_side(gap=0)
        now = self.play(60)
        self.assertEqual(now["song"]["title"], "ATE")
        self.assertGreaterEqual(now["confirmations"], 3)
        self.assertGreaterEqual(now["heard"], 48)
        self.assertEqual(self.report.call_count, 1)

    def test_change_to_a_named_album_is_not_delayed(self):
        self.start_owned_side(gap=0)
        self.match.return_value = dict(
            artist="The Beatles", title="Because", album="Abbey Road", art=""
        )
        now = self.play(33)
        self.assertEqual(now["song"]["title"], "Because")
        self.assertEqual(now["confirmations"], 2)

    def test_real_change_can_override_side_and_preserve_play_time(self):
        self.start_owned_side()
        now = self.play(49)
        self.assertEqual(now["song"]["title"], "ATE")
        self.assertEqual(now["heard"], 48)
        self.assertEqual(now["confirmations"], 3)
        self.assertEqual(self.report.call_count, 1)

    def test_silence_or_disconnect_cancels_unconfirmed_change(self):
        self.start_owned_side()
        self.play(31)
        self.assertEqual(self.play(3, False)["pending_change_hits"], 0)
        self.play(13)
        self.player.disconnect()
        self.assertFalse(self.player.pending_change)
        self.report.assert_not_called()

    def test_expected_composition_never_used_as_a_fingerprint(self):
        first = self.play(34)
        self.assertEqual(first["album_context"]["position"], "B4")
        self.play(4, False)
        self.match.return_value = dict(
            SONG, artist="Various Artists", title="Beethoven: For Elise"
        )
        with self.assertLogs(level="INFO") as logs:
            suspect = self.play(32)
        self.assertTrue(any("withholding match" in line for line in logs.output))
        self.assertIsNone(suspect["song"])
        self.assertFalse(self.player.history.recent())
        self.assertEqual(self.report.call_count, 1)
        self.match.return_value = dict(
            SONG, title=TRACKS[2]["title"], album="", art="alternate"
        )
        verified = self.play(40)
        self.assertEqual(verified["song"]["match"], "tracklist-context")
        self.assertEqual(verified["song"]["album"], LP)
        self.assertEqual(verified["cover"], "cover")
        self.assertEqual(self.report.call_count, 2)

    def test_omitted_vocal_credit_does_not_split_play(self):
        vocal = dict(
            SONG,
            title="Christmas Time Is Here (Vocal Version)",
            album=LP + " [Expanded Edition]",
        )
        bare = dict(vocal, title="Christmas Time Is Here", album="", art="kids")
        instrumental = dict(
            vocal, title="Christmas Time Is Here (Instrumental Version)"
        )
        self.assertFalse(Listener.same_recording(vocal, instrumental))
        self.assertFalse(
            Listener.same_recording(vocal, dict(bare, album="Another album"))
        )
        self.match.return_value = vocal
        self.play(13)
        self.match.return_value = bare
        partial = self.play(54)
        self.assertEqual(partial["heard"], 66)
        self.assertEqual(partial["cover"], "cover")
        self.match.return_value = vocal
        end = self.play(96)
        self.assertEqual(end["cover"], "cover")
        self.assertEqual(self.report.call_count, 2)
        self.assertEqual(self.player.history.recent()[0]["title"], vocal["title"])

    def test_richer_credit_after_initial_bare_match(self):
        self.match.return_value = dict(SONG, album="", art="kids")
        self.play(14)
        self.match.return_value = dict(SONG, title=SONG["title"] + " (Vocal Version)")
        now = self.play(18)
        self.assertEqual(now["heard"], 30)
        self.assertEqual(now["cover"], "cover")
        self.assertEqual(now["song"]["album"], LP)

    def test_remaster_credit_does_not_break_tracklist(self):
        self.match.return_value = dict(SONG, title=SONG["title"] + " (Remastered 2026)")
        now = self.play(34)
        self.assertEqual(now["song"]["title"], SONG["title"])
        self.assertEqual(now["album_context"]["position"], "B4")

    def test_restart_with_generic_credit_during_tracklist_outage(self):
        self.tracklist.side_effect = OSError
        with self.assertLogs(level="WARNING"):
            self.play(35)
        self.play(61, False)
        self.match.return_value = dict(
            SONG, artist="Various Artists", title="Bagatelle", album=""
        )
        self.assertIsNone(self.play(52)["song"])
        self.assertEqual(self.report.call_count, 1)
        self.assertEqual(self.player.history.recent(), [])
        self.match.return_value = dict(SONG, title="The Christmas Song")
        self.assertEqual(self.play(34)["song"]["title"], "The Christmas Song")

    def test_normalized_album_then_live_discogs_match(self):
        self.match.return_value = dict(
            SONG, album=LP + " (Original 1965 TV Soundtrack) [Expanded Edition]"
        )
        self.play(34)
        self.play(5, False)
        self.match.return_value = dict(
            SONG, title="Skating", album=LP + " [2022 Mix]", art="other"
        )
        second = self.play(34)
        self.assertEqual(second["cover"], "cover")
        self.match.return_value = dict(
            self.match.return_value, album=LP + " (2026 Remaster)"
        )
        self.player.records = {
            ("vinceguaralditrio", "acharliebrownchristmas"): {
                12: dict(album=LP, year=1965, art="pressing")
            }
        }
        updated = self.play(65)
        self.assertEqual(updated["cover"], "pressing")
        self.assertEqual(updated["album_context"]["source"], "discogs")
        self.assertEqual(self.player.history.recent()[0]["release"], 12)
        self.assertEqual(self.player.history.recent()[0]["artist"], ARTIST)
        self.assertEqual(len(self.player.history.recent()), 1)
