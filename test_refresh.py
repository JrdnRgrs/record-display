"""Exercise Discogs refresh timing and cache behavior without network or delays."""

import os
import tempfile
import unittest
from unittest.mock import patch

from listener import Listener
import services


class StopSync(Exception):
    """End the normally long-running sync worker at a chosen wait point."""


class CollectionRefreshTests(unittest.TestCase):
    def setUp(self):
        state = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, STATE_DIRECTORY=state))
        self.inventory = self.enterContext(patch("services.inventory"))
        self.newest = self.enterContext(
            patch("services.newest", return_value=(1, [1]), __name__="newest")
        )
        self.sleep = self.enterContext(patch("listener.time.sleep"))
        self.listener = Listener(None)
        self.inventory.return_value = [
            dict(
                id=12,
                basic_information=dict(
                    title="Christmas",
                    artists=[dict(name="Trio")],
                    formats=[dict(name="Vinyl")],
                ),
            )
        ]

    def sync(self):
        with self.assertRaises(StopSync):
            self.listener.sync("test")

    def stop_waiting(self):
        return self.enterContext(
            patch.object(self.listener, "wait_for_change", side_effect=StopSync)
        )

    def test_cache_ready_before_network_and_retained_after_bad_response(self):
        old = services.catalog("test")
        path = services._cache_path(services._catalog_name("test"))
        os.utime(path, (1000000000, 1000000000))

        observed = []

        def malformed(user):
            observed.append((self.listener.records, self.listener.last_sync))
            return [{"missing": "basic_information"}]

        self.inventory.side_effect = malformed
        wait = self.stop_waiting()
        with self.assertLogs(level="WARNING"):
            self.sync()
        self.assertEqual(observed, [(old, 1000000000)])
        wait.assert_called_once_with("test", (1, [1]), False)
        self.assertEqual(self.listener.sync_status, "stale")
        self.assertEqual(self.listener.records, old)
        self.assertEqual(services.saved_catalog("test"), (old, 1000000000))

    def test_missing_cache_and_network_failure(self):
        self.inventory.side_effect = OSError
        self.stop_waiting()
        with self.assertLogs(level="WARNING"):
            self.sync()
        self.assertIsNone(self.listener.last_sync)
        self.assertEqual(self.listener.sync_status, "unavailable")

    def test_fresh_cache_still_refreshed(self):
        services.catalog("test")
        self.inventory.return_value = []
        wait = self.stop_waiting()
        self.sync()
        self.assertEqual(self.inventory.call_count, 2)
        self.assertEqual(self.listener.records, {})
        self.assertIsInstance(self.listener.last_sync, int)
        self.assertEqual(self.listener.sync_status, "0 releases")
        wait.assert_called_once_with("test", (1, [1]), True)

    def wait(self, answers, synced=True, missed=False):
        """Run the wait on a fake clock. Returns (seconds passed, small checks made)."""
        now = [0.0]

        def advance(seconds):
            now[0] += seconds
            return missed

        self.sleep.side_effect = advance
        self.newest.reset_mock()
        self.newest.side_effect = answers
        with (
            patch("listener.time.monotonic", lambda: now[0]),
            patch.object(self.listener.sync_wake, "wait", side_effect=advance),
        ):
            self.listener.wait_for_change("test", (1, [1]), synced)
        return now[0], self.newest.call_count

    def test_an_addition_or_removal_is_noticed_within_two_minutes(self):
        same = 1, [1]
        self.assertEqual(self.wait([same, same, (2, [2])]), (360, 3))
        self.assertEqual(self.wait([(0, [])]), (120, 1))

    def test_everything_is_downloaded_every_half_hour_or_retried_after_ten_minutes(self):
        self.assertEqual(self.wait([(1, [1])] * 99), (1800, 15))
        self.assertEqual(self.wait([(1, [1])] * 99, synced=False), (600, 5))

    def test_failed_checks_do_not_trigger_a_download(self):
        with self.assertLogs(level="WARNING"):
            self.assertEqual(self.wait(OSError)[0], 1800)

    def test_repeated_misses_are_spaced_out(self):
        listener = self.listener
        self.newest.side_effect = [(1, [1]), (2, [2])]
        listener.sync_wake.set()

        def another_miss(seconds):
            self.assertEqual(seconds, 20)
            listener.sync_wake.set()

        self.sleep.side_effect = another_miss
        listener.wait_for_change("test", (1, [1]), True)
        self.assertEqual(self.newest.call_count, 2)
        self.sleep.assert_called_once()
        self.assertFalse(listener.sync_wake.is_set())

    def test_only_confirmed_miss_wakes_worker_and_refresh_updates_current_song(self):
        listener = self.listener
        listener.last_sync = 1
        song = dict(artist="Trio", title="Skating", album="Christmas", art="art")
        chunk = b"\x00\x10" * 16000
        with patch("services.request", side_effect=AssertionError("unexpected network")):
            listener.observe(song, 0, 0, 100, 12)
            listener.feed(chunk)
            self.assertFalse(listener.sync_wake.is_set())
            listener.observe(song, 1, 1, 101, 1)
            listener.feed(chunk)
            self.assertTrue(listener.sync_wake.is_set())
            listener.sync_wake.clear()
            listener.feed(chunk)
            self.assertFalse(listener.sync_wake.is_set())
            listener.records = services.catalog("test", force=True)
            listener.feed(chunk)
            self.assertEqual(listener.snapshot["song"]["release"], 12)
