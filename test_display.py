import base64
from concurrent.futures import Future
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import zlib

import app
from listener import Listener, History
import services

SONG = dict(
    title="Robot Stop",
    artist="King Gizzard & the Lizard Wizard",
    album="Nonagon Infinity",
    art="",
    key="123",
)


class LastfmTestCommand(unittest.TestCase):
    @patch("sys.argv", ["app.py", "test-lastfm"])
    @patch.dict(os.environ, LASTFM_KEY="key", LASTFM_SECRET="secret", LASTFM_SESSION="session")
    @patch("services.request")
    def test_only_now_playing(self, request):
        from urllib.parse import parse_qs

        request.return_value = {"nowplaying": {"ignoredMessage": {"code": "0"}}}
        with patch("sys.stdout", io.StringIO()):
            app.main()
        request.assert_called_once()
        fields = parse_qs(request.call_args.args[1].decode())
        self.assertEqual(fields["method"], ["track.updateNowPlaying"])
        self.assertEqual(fields["sk"], ["session"])
        self.assertNotIn("timestamp", fields)
        request.return_value = {"nowplaying": {"ignoredMessage": {"code": "1"}}}
        with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            app.main()


class Immediate:
    def submit(self, fn, *args):
        f = Future()
        try:
            f.set_result(fn(*args))
        except Exception as e:
            f.set_exception(e)
        return f


class TestDisplay(unittest.TestCase):
    def setUp(self):
        self.db = History(":memory:")
        self.addCleanup(self.db.db.close)
        self.l = Listener(self.db)
        self.l.lookup = self.l.social = Immediate()
        self.match = Mock(return_value=SONG)
        p = patch("services.recognize", self.match)
        p.start()
        self.addCleanup(p.stop)

    def ticks(self, n, loud=True):
        chunk = (b"\x00\x10" if loud else b"\x00\x00") * 16000
        for _ in range(n):
            self.l.feed(chunk)

    def test_idle_and_new_side(self):
        self.ticks(20, False)
        self.match.assert_not_called()
        self.ticks(13)
        self.assertEqual(self.l.snapshot["song"]["title"], SONG["title"])
        self.ticks(3, False)
        self.assertIsNone(self.l.song)
        self.assertFalse(self.db.recent())

    def test_short_gap_keeps_only_the_cover(self):
        self.match.return_value = dict(SONG, art="first")
        self.ticks(35)
        self.ticks(4, False)
        self.assertEqual(self.l.snapshot["state"], "Between tracks")
        self.assertIsNone(self.l.snapshot["song"])
        self.assertEqual(self.l.snapshot["cover"], "first")
        self.ticks(11)
        self.assertEqual(self.l.snapshot["cover"], "first")
        self.match.return_value = dict(SONG, title="Next", album="", art="alternate")
        self.ticks(25)
        self.assertEqual(self.l.snapshot["cover"], "first")
        self.assertEqual(self.l.snapshot["song"]["art"], "alternate")
        self.assertEqual(self.l.snapshot["song"]["album"], "")
        self.assertFalse(self.db.recent())
        self.ticks(10, False)
        self.assertEqual(self.l.snapshot["state"], "Standby")
        self.assertIsNone(self.l.snapshot["cover"])

    def test_cover_evidence(self):
        self.match.return_value = dict(SONG, art="first")
        self.ticks(35)
        self.l.hits = 1
        for fields, expected in [
            ({}, "first"),
            ({"artist": "Another band"}, "new"),
            ({"album": "Another LP"}, "new"),
            ({"release": 123}, "new"),
        ]:
            self.assertEqual(self.l.cover(dict(SONG, art="new", **fields)), expected)
        self.l.disconnect()
        self.assertIsNone(self.l.sleeve)

    def test_gapless_and_dedupe(self):
        self.ticks(140)
        self.assertEqual(len(self.db.recent()), 1)
        self.match.return_value = dict(SONG, title="Big Fig Wasp")
        self.ticks(120)
        self.assertEqual(
            [s["title"] for s in self.db.recent()], ["Big Fig Wasp", "Robot Stop"]
        )

    def test_miss_expires(self):
        self.ticks(15)
        self.match.return_value = None
        self.ticks(70)
        self.assertIsNone(self.l.song)
        self.assertFalse(self.db.recent())

    def test_late_reply(self):
        self.ticks(12)
        self.ticks(3, False)
        self.ticks(5)
        self.assertIsNone(self.l.song)

    @patch("services.report", return_value="sent")
    @patch("services.duration", return_value=120)
    def test_social(self, length, report):
        self.l.lastfm = True
        self.ticks(50)
        self.assertEqual(report.call_count, 1)
        self.assertFalse(self.db.recent())
        self.ticks(100)
        self.assertEqual(report.call_count, 2)
        self.assertEqual(self.db.recent()[0]["status"], "sent")
        self.assertEqual(report.call_args.args[1], self.l.started)

    @patch("services.report")
    @patch("services.duration", return_value=30)
    def test_short(self, length, report):
        self.l.lastfm = True
        self.ticks(100)
        self.assertFalse(self.db.recent())

    def test_retry_after_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "db"
            h = History(path)
            h.add(123, SONG, True)
            with (
                patch("services.report", side_effect=TimeoutError),
                self.assertRaises(TimeoutError),
            ):
                h.flush()
            h.db.close()
            h = History(path)
            with patch("services.report", return_value="ignored") as send:
                h.flush()
                h.flush()
                send.assert_called_once_with(SONG, 123)
            self.assertEqual(h.recent()[0]["status"], "ignored")
            h.db.close()

    @patch("services.time.sleep")
    @patch("services.request")
    def test_discogs(self, req, sleep):
        def page(i):
            return dict(
                pagination=dict(pages=2),
                releases=[
                    dict(
                        id=i,
                        basic_information=dict(
                            artists=[
                                dict(name=SONG["artist"].replace("&", "And") + " (2)")
                            ],
                            title=SONG["album"],
                            formats=[dict(name="Vinyl")],
                            year=2016,
                        ),
                    )
                ],
            )

        req.side_effect = [page(1), page(1), page(1), page(2)]
        one = services.collection("u")
        self.assertEqual(services.enrich(SONG, one)["release"], 1)
        self.assertEqual(services.enrich(SONG, services.collection("u"))["copies"], 2)
        self.assertNotIn("release", services.enrich(dict(SONG, album="Changes"), one))

    def test_release_count_ignores_extra_artist_entries(self):
        item = dict(
            id=7,
            basic_information=dict(
                artists=[dict(name="The Flaming Lips"), dict(name="Peaches")],
                title="The Dark Side Of The Moon",
                formats=[dict(name="Vinyl")],
            ),
        )
        records = services.index_records([item])
        self.assertEqual(len(records), 2)
        self.assertEqual(services.release_count(records), 1)

    @patch("services.tracklist", return_value=[{"title": "What's Going On"}])
    def test_soundtrack(self, tracks):
        self.l.metadata = Immediate()
        song = dict(
            SONG,
            artist="Marvin Gaye",
            title="What's Going On",
            album="The Apollo Original Motion Picture Soundtrack",
        )
        self.match.return_value = song
        self.l.records = {
            ("marvingaye", "whatsgoingon"): {
                1363823: dict(album=song["title"], year=0, art="jacket")
            }
        }
        self.ticks(110)
        self.assertEqual(self.l.snapshot["song"]["album"], song["title"])
        self.assertEqual(self.db.recent()[0]["release"], 1363823)
        tracks.assert_called_once_with(1363823)
        with (
            patch("services.catalog", return_value=self.l.records),
            patch("builtins.print") as output,
        ):
            app.identify(b"pcm", "user")
            self.assertEqual(output.call_args.args[0], self.l.snapshot["song"])

    @patch("services.tracklist", return_value=[{"title": "Robot Stop"}])
    def test_no_guess(self, tracks):
        records = {("kinggizzardandthelizardwizard", "live"): {1: {}, 2: {}}}
        self.assertEqual(services.resolve(SONG, records)["match"], "ambiguous")
        self.assertEqual(
            services.resolve(dict(SONG, title="Other"), records)["match"], "none"
        )

    @patch("services.time.sleep")
    @patch("services.request")
    def test_cached_api(self, req, sleep):
        req.side_effect = [
            dict(pagination={"pages": 1}, releases=[]),
            dict(tracklist=[]),
            dict(pagination={"pages": 1}, releases=[]),
        ]
        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict(os.environ, STATE_DIRECTORY=d, DISCOGS_TOKEN="dummy"),
        ):
            for _ in range(2):
                services.catalog("u")
                services.tracklist(1363823)
            self.assertEqual(req.call_count, 2)
            self.assertEqual(
                req.call_args_list[0].args[0],
                "https://api.discogs.com/users/u/collection/folders/0/releases?per_page=100&page=1",
            )
            self.assertEqual(
                req.call_args_list[1].args[0],
                "https://api.discogs.com/releases/1363823",
            )
            self.assertEqual(
                req.call_args.kwargs["Authorization"], "Discogs token=dummy"
            )
            services.catalog("u", force=True)
            self.assertEqual(req.call_count, 3)

    def test_api(self):
        self.ticks(13)
        with app.server(self.l, "127.0.0.1", 0) as http:
            for route, expected in [
                ("/", b"Record Display"),
                ("/api/now", b"Robot Stop"),
                ("/api/history", b"[]"),
                ("/.env", b"404"),
            ]:
                conn = Mock()
                conn.makefile.return_value = io.BytesIO(
                    f"GET {route} HTTP/1.0\r\n\r\n".encode()
                )
                http.RequestHandlerClass(conn, ("127.0.0.1", 123), http)
                self.assertIn(
                    expected, b"".join(c.args[0] for c in conn.sendall.call_args_list)
                )


class Protocol(unittest.TestCase):
    @unittest.skipUnless(services.HELPER.exists(), "build fingerprint helper first")
    def test_binary(self):
        sig = services.fingerprint(bytes(384000))
        raw = base64.b64decode(sig["uri"].split(",")[1])
        self.assertEqual(sig["samplems"], 12000)
        self.assertEqual(sig["peaks"], 0)
        self.assertEqual(int.from_bytes(raw[4:8], "little"), zlib.crc32(raw[8:]))

    @patch(
        "services.fingerprint", return_value=dict(uri="sig", samplems=12000, peaks=4)
    )
    @patch("services.request")
    def test_shazam(self, req, helper):
        req.return_value = dict(
            matches=[{}],
            track=dict(
                title=SONG["title"],
                subtitle=SONG["artist"],
                key="123",
                sections=[dict(metadata=[dict(title="Album", text=SONG["album"])])],
            ),
        )
        self.assertEqual(services.recognize(b"private"), SONG)
        self.assertEqual(
            json.loads(req.call_args.args[1])["signature"],
            dict(uri="sig", samplems=12000),
        )

    @patch.dict(
        os.environ, LASTFM_KEY="key", LASTFM_SECRET="secret", LASTFM_SESSION="sk"
    )
    @patch("services.request", return_value={"scrobbles": {"@attr": {"accepted": 1}}})
    def test_lastfm(self, req):
        self.assertEqual(services.report(SONG, 123), "sent")
        body = req.call_args.args[1]
        self.assertIn(b"timestamp=123", body)
        self.assertIn(b"api_sig=", body)
        self.assertNotIn(b"secret", body)
