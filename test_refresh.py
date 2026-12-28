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

    def test_cache_ready_before_network_and_retained_after_bad_response(self):
        old = services.catalog("test")
        path = services._cache_path(services._catalog_name("test"))
        os.utime(path, (1000000000, 1000000000))

        observed = []

        def malformed(user):
            observed.append((self.listener.records, self.listener.last_sync))
            return [{"missing": "basic_information"}]

        self.inventory.side_effect = malformed
        self.sleep.side_effect = StopSync
        with self.assertLogs(level="WARNING"), self.assertRaises(StopSync):
            self.listener.sync("test")
        self.assertEqual(observed, [(old, 1000000000)])
        self.sleep.assert_called_once_with(600)
        self.assertEqual(self.listener.sync_status, "stale")
        self.assertEqual(self.listener.records, old)
        self.assertEqual(services.saved_catalog("test"), (old, 1000000000))

    def test_missing_cache_and_network_failure(self):
        self.inventory.side_effect = OSError
        self.sleep.side_effect = StopSync
        with self.assertLogs(level="WARNING"), self.assertRaises(StopSync):
            self.listener.sync("test")
        self.assertIsNone(self.listener.last_sync)
        self.assertEqual(self.listener.sync_status, "unavailable")

    def test_fresh_cache_still_refreshed_and_periodic_wait_is_30_minutes(self):
        services.catalog("test")
        self.inventory.return_value = []
        with patch.object(self.listener.sync_wake, "wait", side_effect=StopSync) as wait:
            with self.assertRaises(StopSync):
                self.listener.sync("test")
        self.assertEqual(self.inventory.call_count, 2)
        self.assertEqual(self.listener.records, {})
        self.assertIsInstance(self.listener.last_sync, int)
        self.assertEqual(self.listener.sync_status, "0 releases")
        self.sleep.assert_called_once_with(600)
        wait.assert_called_once_with(1200)

    def test_misses_coalesce_during_cooldown(self):
        def simulated_sleep(seconds):
            if self.sleep.call_count == 2:
                raise StopSync
            self.listener.sync_wake.set()
            self.listener.sync_wake.set()

        self.sleep.side_effect = simulated_sleep
        with patch.object(self.listener.sync_wake, "wait", return_value=True):
            with self.assertRaises(StopSync):
                self.listener.sync("test")
        self.assertEqual(self.inventory.call_count, 2)
        self.assertFalse(self.listener.sync_wake.is_set())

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
