"""Home Assistant messages and screen switches. No broker, no devices."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import home
from listener import History

SIDE = dict(
    artist="King Gizzard",
    album="Nonagon Infinity",
    art="https://example.invalid/a.jpg",
    release=8,
    side="A",
    index=0,
    playing=True,
    tracks=[dict(title="Robot Stop"), dict(title="Big Fig Wasp")],
)
SONG = dict(title="Robot Stop", artist="King Gizzard", album="Nonagon Infinity")


class Describe(unittest.TestCase):
    def status(self, **now):
        return home.describe(now)["status"]

    def test_status(self):
        gap = dict(SIDE, playing=False)
        cases = [
            ("Offline", dict(state="Capture offline")),
            ("Idle", dict(state="Standby")),
            ("Idle", dict(state="Standby", record=gap)),
            ("Identifying", dict(state="Listening")),
            ("Between songs", dict(state="Listening", record=gap)),
            ("Between songs", dict(state="Between tracks", record=gap)),
            ("Identifying", dict(state="Checking match", song=SONG, confirmations=1)),
            ("Playing", dict(state="Playing", song=SONG, confirmations=2, record=SIDE)),
        ]
        for expected, now in cases:
            self.assertEqual(self.status(**now), expected, now)

    def test_details_and_unlikely_title(self):
        now = dict(state="Playing", song=SONG, confirmations=2, record=SIDE)
        said = home.describe(dict(now, play_status="sent"))
        self.assertEqual((said["track"], said["tracks"]), (1, 2))
        self.assertEqual((said["next"], said["last_fm"]), ("Big Fig Wasp", "sent"))
        wrong = dict(
            state="Checking match",
            song=dict(title="ATE", artist="Droopy"),
            confirmations=1,
            record=dict(SIDE, playing=False),
        )
        said = home.describe(wrong)
        self.assertIsNone(said["title"])
        self.assertEqual(said["artist"], "King Gizzard")

    def test_long_names_fit_a_home_assistant_state(self):
        long, fits = "The Black Hawk War, Or, " * 12, "x" * 255
        song = dict(title=long, artist=long, album=long)
        side = dict(SIDE, artist=long, album=long, tracks=[SONG, dict(title=long)])
        now = dict(state="Playing", song=song, confirmations=2, record=side)
        said = home.describe(now)
        for key in ("title", "artist", "album", "next"):
            self.assertLessEqual(len(said[key]), 255, key)
            self.assertTrue(said[key].endswith("\u2026"), key)
        self.assertEqual(home.describe(dict(now, song=dict(title=fits)))["title"], fits)

    def test_discovery_has_a_switch_per_screen(self):
        screens = home.screens_from("Nest Hub=192.0.2.3, Living Room TV=192.0.2.2")
        self.assertEqual(screens[1], ("Living Room TV", "192.0.2.2"))
        parts = home.discovery([name for name, _ in screens])["components"]
        self.assertEqual(
            parts["screen_nest_hub"]["command_topic"],
            "record-display/screen/nest_hub/set",
        )
        ids = [part["unique_id"] for part in parts.values()]
        self.assertEqual(len(ids), len(set(ids)))


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.now, self.rest = 1000, 0
        self.device = Mock()
        self.device.name = "Hub"
        self.device.open.return_value = True
        self.device.check.return_value = "ours"
        self.device.dropped = lambda state, age: home.Device.dropped(None, state, age)
        self.screen = home.Screen(
            self.device, "http://x/", lambda: self.rest, 900, lambda: self.now
        )

    def turn_on(self):
        self.screen.ask(True)
        self.screen.step()
        self.assertTrue(self.screen.on)

    def test_switch(self):
        self.turn_on()
        self.device.open.assert_called_once_with("http://x/")
        self.screen.ask(False)
        self.screen.step()
        self.device.close.assert_called_once_with()
        self.assertFalse(self.screen.on)

    def test_closes_only_after_music_and_page_are_both_old(self):
        self.rest = 5000
        self.turn_on()
        self.now += 899
        self.screen.step()
        self.assertTrue(self.screen.on)
        self.now += 1
        self.screen.step()
        self.assertFalse(self.screen.on)

    def test_reopens_after_the_tv_timeout_only_with_music(self):
        for age, rest, reopened in ((601, 0, True), (601, 300, False), (200, 0, False)):
            self.device.open.reset_mock()
            self.rest = 0
            self.turn_on()
            self.now += age
            self.rest = rest
            self.device.check.return_value = "free"
            self.screen.step()
            self.assertEqual(self.screen.on, reopened, (age, rest))
            self.assertEqual(self.device.open.call_count, 2 if reopened else 1)

    def test_never_interrupts_another_app(self):
        self.turn_on()
        self.now += 601
        self.device.check.return_value = "busy"
        self.screen.step()
        self.assertFalse(self.screen.on)
        self.assertEqual(self.device.open.call_count, 1)

    def test_restart_adopts_a_showing_page(self):
        self.screen.adopt()
        self.assertTrue(self.screen.on)
        self.device.open.assert_not_called()

    def loop(self, waits=1):
        """Run the thread's loop until it has waited this often."""
        wait = Mock(side_effect=[None] * (waits - 1) + [SystemExit])
        with patch.object(self.screen.wake, "wait", wait), self.assertRaises(SystemExit):
            self.screen.run()

    def test_restart_leaves_a_screen_that_was_off_alone(self):
        self.loop(waits=3)
        self.device.check.assert_not_called()
        self.device.open.assert_not_called()
        self.device.close.assert_not_called()

    def test_restart_looks_once_at_a_screen_that_was_on(self):
        self.screen.was_on()
        self.assertTrue(self.screen.reported)
        self.loop()
        self.assertTrue(self.screen.on)
        self.device.open.assert_not_called()

    def test_restart_with_the_page_gone_turns_the_switch_off(self):
        self.device.check.return_value = "free"
        self.screen.was_on()
        self.loop(waits=3)
        self.device.check.assert_called_once_with()
        self.assertFalse(self.screen.reported)
        self.device.open.assert_not_called()


    def test_silence_is_logged_once_with_its_length(self):
        self.turn_on()
        self.device.check.side_effect = OSError
        with self.assertLogs(level="INFO") as log:
            for _ in range(3):
                self.screen.attempt()
                self.now += 60
            self.assertTrue(self.screen.on)
            self.device.check.side_effect = None
            self.screen.attempt()
            self.screen.attempt()
        self.assertEqual(
            [r.getMessage() for r in log.records],
            ["Screen 'Hub' unreachable (OSError)", "Screen 'Hub' answers again after 180s"],
        )

    def test_every_failed_tap_is_logged(self):
        self.device.open.side_effect = OSError
        with self.assertLogs(level="WARNING") as log:
            for _ in range(2):
                self.screen.ask(True)
                self.screen.attempt()
        self.assertEqual(len(log.records), 2)
        self.assertFalse(self.screen.on)

    def test_gives_up_on_a_silent_screen_without_music(self):
        self.turn_on()
        self.device.check.side_effect = OSError
        self.rest = 900
        with self.assertLogs(level="INFO"):
            self.screen.attempt()
        self.assertFalse(self.screen.on)

    def test_connection_is_kept_while_on_and_released_when_off(self):
        self.screen.ask(True)
        self.loop(waits=3)
        self.device.release.assert_not_called()
        self.screen.ask(False)
        self.loop()
        self.device.release.assert_called_once_with()


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.casts = []
        self.answer = True

        def connect(host, tries, timeout):
            cast = Mock(app_id=home.DASHCAST)
            cast.socket_client.is_stopped = False
            cast.socket_client.is_connected = True
            cast.socket_client.receiver_controller.update_status = (
                lambda callback: callback(None) if self.answer else self.fail_send()
            )
            self.casts.append(cast)
            return cast

        library = Mock(get_chromecast_from_host=connect)
        self.enterContext(patch.dict("sys.modules", pychromecast=library))
        self.device = home.Device("Hub", "192.0.2.3")

    def fail_send(self):
        raise OSError

    def test_checks_share_one_connection(self):
        for _ in range(5):
            self.assertEqual(self.device.check(), "ours")
        self.assertEqual(len(self.casts), 1)
        self.device.release()
        self.device.release()
        self.casts[0].disconnect.assert_called_once_with(timeout=3)

    def test_a_dead_connection_is_replaced(self):
        self.device.check()
        self.answer = False
        self.assertEqual(self.device.check(), "ours")
        self.answer = True
        self.casts[1].socket_client.is_stopped = True
        self.device.check()
        self.assertEqual(len(self.casts), 3)
        self.casts[0].disconnect.assert_called_once()
        self.casts[1].disconnect.assert_called_once()

    def test_a_failed_action_closes_the_connection(self):
        def broken(cast):
            raise OSError

        with self.assertRaises(OSError):
            self.device._use(broken)
        self.casts[0].disconnect.assert_called_once()
        self.assertIsNone(self.device.cast)


class SpeakerTests(unittest.TestCase):
    def state(self, app=home.PLAYER, url="http://x/listen.wav", player="PLAYING", why=None):
        cast = Mock(app_id=app)
        media = cast.media_controller
        media.update_status = lambda callback_function_param: callback_function_param(0)
        media.status = SimpleNamespace(
            content_id=url, player_state=player, idle_reason=why
        )
        return home.Speaker("Mini", [])._state(cast)

    def test_state(self):
        self.assertEqual(self.state(), "ours")
        self.assertEqual(self.state(player="PAUSED"), "ours")
        self.assertEqual(self.state(app=None), "free")
        self.assertEqual(self.state(app="SPOTIFY"), "busy")
        self.assertEqual(self.state(url="http://x/other.mp3"), "busy")
        self.assertEqual(self.state(player="IDLE", why="FINISHED"), "ended")
        self.assertEqual(self.state(player="IDLE", why="CANCELLED"), "free")

    def test_open_tries_again_when_a_group_closes_at_once(self):
        cast = Mock(app_id=None)
        cast.media_controller.status.player_state = "UNKNOWN"
        speaker = home.Speaker("Group", [])
        speaker._use = lambda action: action(cast)
        with patch("home.time.sleep"):
            self.assertFalse(speaker.open("http://x/listen.wav"))
            self.assertEqual(cast.media_controller.play_media.call_count, 2)
            cast.media_controller.status.player_state = "PLAYING"
            self.assertTrue(speaker.open("http://x/listen.wav"))
        self.assertEqual(cast.media_controller.play_media.call_count, 3)

    def test_only_a_lost_stream_restarts(self):
        speaker = home.Speaker("Mini", [])
        self.assertTrue(speaker.dropped("ended", 60))
        self.assertFalse(speaker.dropped("ended", 5))
        self.assertFalse(speaker.dropped("free", 600))


class HomeTests(unittest.TestCase):
    def setUp(self):
        self.history = History(":memory:")
        self.addCleanup(self.history.db.close)
        self.listener = SimpleNamespace(
            snapshot=dict(state="Standby"), history=self.history
        )
        self.client = Mock()
        self.home = home.Home(
            self.listener,
            self.client,
            [("Nest Hub", "192.0.2.3")],
            "http://x/",
            speakers=["All Speakers"],
        )

    def sent(self):
        calls, self.client.publish.call_args_list = self.client.publish.call_args_list, []
        self.assertTrue(all(call.kwargs["retain"] for call in calls))
        return {call.args[0]: call.args[1] for call in calls}

    def test_publishes_changes_once(self):
        self.home.connected(self.client, None, None, 0)
        self.assertIn(home.DISCOVERY, self.sent())
        self.home.update()
        self.assertEqual(
            json.loads(self.sent()["record-display/state"])["status"], "Idle"
        )
        self.home.update()
        self.assertEqual(self.sent(), {})
        ident = self.history.add(1, SONG, True)
        self.listener.snapshot = dict(
            state="Playing", song=SONG, confirmations=2, record=SIDE, play_id=ident
        )
        self.home.update()
        sent = self.sent()
        self.assertEqual(sent["record-display/cover"], SIDE["art"])
        last = json.loads(sent["record-display/last_play"])
        self.assertEqual(last["name"], "Robot Stop by King Gizzard")
        self.assertEqual(last["status"], "queued")
        self.listener.snapshot = dict(self.listener.snapshot, credit=99, db=-20)
        self.home.update()
        self.assertEqual(self.sent(), {})

    def test_cover_after_a_restart_comes_from_history(self):
        self.history.add(1, dict(SONG, art=SIDE["art"]), True)
        self.home.update()
        self.assertEqual(self.sent()["record-display/cover"], SIDE["art"])

    def test_commands(self):
        screen = self.home.screens["screen/nest_hub"]
        speaker = self.home.screens["speaker/all_speakers"]
        self.assertEqual(speaker.url, "http://x/listen.wav")

        def send(payload, topic="record-display/screen/nest_hub/set", retain=False):
            self.home.message(
                None, None, SimpleNamespace(topic=topic, payload=payload, retain=retain)
            )

        send(b"ON", retain=True)
        send(b"junk")
        send(b"ON", "record-display/screen/other/set")
        self.assertIsNone(screen.request)
        send(b"ON")
        self.assertIs(screen.request, True)
        self.home.connected(self.client, None, None, 0)
        self.home.update()
        self.assertEqual(self.sent()["record-display/screen/nest_hub/state"], "ON")
        send(b"OFF")
        self.assertIs(screen.request, False)
        self.assertIsNone(speaker.request)
        send(b"ON", "record-display/speaker/all_speakers/set")
        self.assertIs(speaker.request, True)

    def test_only_the_state_from_before_a_restart_counts(self):
        screen = self.home.screens["screen/nest_hub"]
        topic = "record-display/screen/nest_hub/state"
        self.home.update()
        self.assertNotIn(topic, self.sent())  # would replace the old state
        for payload, retain, expected in (
            (b"OFF", True, False),
            (b"ON", False, False),
            (b"ON", True, True),
        ):
            self.home.message(
                None, None, SimpleNamespace(topic=topic, payload=payload, retain=retain)
            )
            self.assertIs(screen.resume, expected)
            self.assertIsNone(screen.request)
        self.home.connected(self.client, None, None, 0)
        self.assertIn(("record-display/screen/+/state", 1), self.client.subscribe.call_args.args[0])
        self.home.update()
        self.assertEqual(self.sent()[topic], "ON")


if __name__ == "__main__":
    unittest.main()
