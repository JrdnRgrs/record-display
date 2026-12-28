"""One second per tick. Only matching windows can advance a listen."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import array
import json
import logging
import re
import math
import threading
import sqlite3
import time

import services
import album
import stats


def level(pcm):
    samples = array.array("h", pcm)
    rms = math.sqrt(sum(x * x for x in samples) / len(samples))
    return round(20 * math.log10(max(1, rms) / 32768), 1)


class History:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS plays(
            id INTEGER PRIMARY KEY, started INTEGER, song TEXT, status TEXT)""")

    def add(self, started, song, enabled):
        with self.lock, self.db:
            cur = self.db.execute(
                "INSERT INTO plays(started,song,status) VALUES(?,?,?)",
                (started, json.dumps(song), "queued" if enabled else "local"),
            )
        return cur.lastrowid

    def recent(self):
        with self.lock:
            return [
                dict(json.loads(song), started=start, status=status)
                for start, song, status in self.db.execute(
                    "SELECT started,song,status FROM plays ORDER BY id DESC LIMIT 8"
                )
            ]

    def all(self):
        """Every qualifying play, oldest first."""
        with self.lock:
            rows = self.db.execute(
                "SELECT started,song FROM plays ORDER BY started,id"
            ).fetchall()
        return [(started, json.loads(song)) for started, song in rows]

    def status(self, ident):
        with self.lock:
            row = self.db.execute(
                "SELECT status FROM plays WHERE id=?", (ident,)
            ).fetchone()
        return row and row[0]

    def records(self, limit=8):
        """The latest different records, newest first."""
        with self.lock:
            rows = self.db.execute(
                "SELECT started,song FROM plays ORDER BY id DESC LIMIT 300"
            ).fetchall()
        found = {}
        for started, song in rows:
            song = json.loads(song)
            key = (
                services.normalize(song["artist"]),
                services.album_key(song.get("album") or ""),
            )
            if not key[1]:
                continue
            if key not in found:
                if len(found) == limit:
                    break
                found[key] = dict(
                    artist=song["artist"],
                    album=song["album"].strip(),
                    art="",
                    started=started,
                )
            found[key]["art"] = found[key]["art"] or song.get("art") or ""
        return list(found.values())

    def flush(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT id,started,song FROM plays WHERE status='queued' ORDER BY id LIMIT 10"
            ).fetchall()
        for ident, start, song in rows:
            try:
                status = services.report(json.loads(song), start)
            except Exception as exc:
                logging.warning(
                    "Scrobble id=%d still queued (%s)", ident, type(exc).__name__
                )
                raise
            with self.lock, self.db:
                self.db.execute("UPDATE plays SET status=? WHERE id=?", (status, ident))
            logging.info("Scrobble id=%d status=%s", ident, status)


def background(fn, *args):
    try:
        return fn(*args)
    except Exception as exc:
        logging.warning("%s failed (%s)", fn.__name__, type(exc).__name__)
        return None


class Listener:
    def __init__(self, history, gate=-48, lastfm=False):
        self.history, self.gate, self.lastfm = history, gate, lastfm
        self.lookup = ThreadPoolExecutor(1)
        self.social = ThreadPoolExecutor(1)
        self.metadata = ThreadPoolExecutor(1)
        self.records = {}
        self.sync_status = "off"
        self.sync_wake = threading.Event()
        self.last_sync = None
        self.tick = self.quiet = self.active = self.next_check = 0
        self.retry = 0
        self.job = self.flush_job = None
        self.window = deque(maxlen=12)
        self.fault = ""
        self.sleeve = None
        self.context = album.Context()
        self.lookup_tracks = False
        self.snapshot = {"state": "Starting"}
        self.clear()

    def clear(self):
        if getattr(self, "album_job", None):
            self.album_job.cancel()
        self.album_job = self.album_index = None
        self.requested_sync = False
        self.song = self.length_job = self.play_id = None
        self.hits = self.heard = self.length = 0
        self.interrupted = False
        self.pending_change = []
        self.last_hit = self.tick

    @staticmethod
    def same_recording(a, b):
        if services.normalize(a["artist"]) != services.normalize(b["artist"]):
            return False
        if services.track_key(a["title"]) == services.track_key(b["title"]):
            return True
        # A bare, albumless recognition can corroborate a richer one during
        # continuous playback. Never equate two explicit performances.
        for rich, bare in ((a, b), (b, a)):
            if not rich.get("album") or bare.get("album"):
                continue
            base = re.sub(
                r"\s*[\[(](?:vocal|instrumental)(?: version)?[\])]$",
                "",
                services.clean_title(rich["title"]),
                flags=re.I,
            )
            if base and services.track_key(base) == services.track_key(bare["title"]):
                return True
        return False

    def missed(self):
        self.pending_change.clear()
        self.interrupted = True

    def observe(self, song, end, active, timestamp, loud_seconds):
        if not song:
            logging.info("Recognition tick=%d no match", end)
            self.missed()
            return
        logging.info(
            "Recognition tick=%d artist=%r title=%r album=%r",
            end,
            song["artist"],
            song["title"],
            song["album"],
        )
        song = dict(song, title=services.clean_title(song["title"]))
        sample = (song, end, active, timestamp, loud_seconds)
        if self.song and self.same_recording(self.song, song):
            self.accept(*sample)
            return
        # Collect consistent evidence for a different track. The LP stays
        # evidence with or without a quiet gap, and through a side flip.
        pending = self.pending_change
        if not all(self.same_recording(held[0], song) for held in pending):
            pending.clear()
        pending.append(sample)
        off_album = not song.get("album") and self.context.unlikely_change(song, end)
        # A false match can span a long intro, so an unrelated title needs three.
        needed = 3 if off_album else 2 if self.hits >= 2 else 1
        if len(pending) < needed:
            self.interrupted = True
            if off_album:
                # Keep the normal interval. Faster checks would sample the
                # same misleading passage three times.
                logging.info(
                    "Holding off-album match artist=%r title=%r expected=%r hits=%d/3",
                    song["artist"],
                    song["title"],
                    self.context.expected,
                    len(pending),
                )
            else:
                self.next_check = end + 12
                logging.info(
                    "Conflict with %r, waiting for another match", self.song["title"]
                )
            return
        # Every observation belongs to the new track. Preserve its actual
        # first window, including its start and active time.
        observations = list(pending)
        if self.song:
            self.finish("confirmed track change" if self.hits >= 2 else "replacement")
        for observation in observations:
            self.accept(*observation)
        if self.hits == 1 and self.context.supports(song, end):
            self.next_check = min(self.next_check, end + 12)

    def accept(self, song, end, active, timestamp, loud_seconds):
        if not self.song:
            self.song = song
            self.started = timestamp - 12
            self.heard = loud_seconds
            if self.lastfm:
                self.length_job = self.social.submit(
                    background, services.duration, song
                )
        else:
            if not self.song.get("album") and song.get("album"):
                changed = services.track_key(self.song["title"]) != services.track_key(
                    song["title"]
                )
                self.song = song
                self.album_index = None
                if changed and self.lastfm and not self.play_id:
                    self.length = 0
                    self.length_job = self.social.submit(
                        background, services.duration, song
                    )
            delta = active - self.last_active
            self.heard += min(loud_seconds, delta) if self.interrupted else delta
        self.pending_change.clear()
        self.interrupted = False
        self.hits += 1
        self.last_active, self.last_hit = active, end
        if self.hits == 2 and self.lastfm:
            self.social.submit(background, services.report, self.display())
        logging.info(
            "Match title=%r hits=%d heard=%ds",
            self.song["title"],
            self.hits,
            self.heard,
        )

    def threshold(self):
        return min(240, self.length / 2) if self.length else 90

    def credit(self):
        """Estimated listening time so far. Only a match makes it count."""
        if not self.song:
            return 0
        return self.heard + (0 if self.interrupted else self.active - self.last_active)

    def finish(self, reason):
        if self.song:
            logging.info(
                "End title=%r reason=%s hits=%d heard=%ds threshold=%gs play_id=%s",
                self.song["title"],
                reason,
                self.hits,
                self.heard,
                self.threshold(),
                self.play_id,
            )
        self.clear()

    def qualify(self):
        if not self.song or self.play_id:
            return
        # Last.fm lengths can belong to a live or extended version. The matched
        # pressing is what is actually on the platter.
        pressing = self.context.length(self.display())
        if pressing:
            if pressing != self.length:
                logging.info(
                    "Duration title=%r seconds=%s threshold=%gs rule=pressing lastfm=%s",
                    self.song["title"],
                    pressing,
                    min(240, pressing / 2),
                    self.length or "pending",
                )
            self.length, self.length_job = pressing, None
        elif self.length_job:
            if not self.length_job.done():
                return
            self.length = self.length_job.result() or 0
            self.length_job = None
            logging.info(
                "Duration title=%r seconds=%s threshold=%gs rule=%s",
                self.song["title"],
                self.length or "unknown",
                self.threshold(),
                "too short"
                if 0 < self.length <= 30
                else "duration"
                if self.length
                else "fallback",
            )
        if 0 < self.length <= 30 or self.interrupted:
            return
        threshold = self.threshold()
        if self.hits >= 2 and self.heard >= threshold:
            song = self.display()
            self.play_id = self.history.add(self.started, song, self.lastfm)
            logging.info(
                "Play id=%d title=%r heard=%ds threshold=%gs album=%r source=%s status=%s",
                self.play_id,
                song["title"],
                self.heard,
                threshold,
                song["album"],
                song.get("match"),
                "queued" if self.lastfm else "local",
            )
            self.retry = 0
        elif not self.job:
            # Look again at the threshold instead of waiting for another
            # 18-second poll. Only a successful match earns extra time.
            remaining = math.ceil(threshold) - self.heard
            due = self.tick + remaining - (self.active - self.last_active)
            earliest = self.last_hit + (12 if self.hits == 1 else 1)
            self.next_check = min(self.next_check, max(earliest, due))

    def display(self):
        song = self.resolve_current()
        if (
            song
            and self.hits >= 2
            and not song.get("album")
            and not song.get("copies")
            and self.context.supports(song, self.tick)
        ):
            # This fingerprint already identified the title and artist. Never
            # substitute the predicted next track or claim an unverified pressing.
            return dict(song, album=self.context.album, match="tracklist-context")
        return song

    def resolve_current(self):
        if not self.song:
            return None
        records = self.records
        direct = services.enrich(self.song, records)
        if direct["copies"] or not records:
            return direct
        if self.album_index is not records:
            self.album_index = records
            self.album_job = self.metadata.submit(
                background, services.resolve, self.song, records
            )
            self.album_retry = self.tick + 60
        if self.album_job.done():
            result = self.album_job.result()
            if result:
                return result
            if self.tick >= self.album_retry:
                self.album_index = None
        return direct

    def cover(self, song):
        """Display only. Never carry a previous title or album into a listen."""
        if self.quiet >= 10 or self.tick - self.last_hit > 60:
            self.sleeve = None
        if not song:
            return self.sleeve and self.sleeve["art"]

        previous = self.sleeve
        artist = services.normalize(song["artist"])
        album = services.album_key(song["album"])
        art = song.get("art")
        if previous and artist and artist == previous["artist"]:
            # A fresh Discogs match wins. Shazam may omit the album entirely
            # or choose a different image for another track from the same LP.
            if not song.get("release") and (not album or album == previous["album"]):
                art = previous["art"]
                album = album or previous["album"]
        if self.hits >= 2:
            self.sleeve = dict(artist=artist, album=album, art=art) if art else None
        return art

    def disconnect(self):
        self.context.clear()
        self.sleeve = None
        if self.job:
            self.job.cancel()
        self.job = None
        self.window.clear()
        self.clear()
        self.next_check = self.tick
        self.quiet = 0
        self.fault = ""
        self.snapshot = dict(
            state="Capture offline",
            song=None,
            lastfm=self.lastfm,
            collection=self.sync_status,
        )

    def flush_pending(self):
        if (
            self.lastfm
            and time.monotonic() >= self.retry
            and (not self.flush_job or self.flush_job.done())
        ):
            self.flush_job = self.social.submit(background, self.history.flush)
            self.retry = time.monotonic() + 60

    def feed(self, pcm):
        self.tick += 1
        db = level(pcm)
        loud = db >= self.gate
        self.quiet = 0 if loud else self.quiet + 1
        self.active += loud
        if self.quiet == 3:
            self.window.clear()
            self.next_check = self.tick
            self.fault = ""
            if self.job:
                self.job.cancel()
            self.job = None  # a late response belongs to the previous groove
            self.finish("silence")
        if self.quiet < 3 and (loud or self.window):
            self.window.append((pcm, loud))
        if self.job and self.job.done():
            try:
                result = self.job.result()
                self.fault = ""
                if not result:
                    self.next_check = self.tick + 10
            except Exception as exc:
                logging.warning(
                    "Recognition tick=%d failed (%s), retry in 25s",
                    self.sample[0],
                    type(exc).__name__,
                )
                self.fault = "Recognition unavailable"
                self.next_check = self.tick + 25
                self.missed()
            else:
                expected = self.context.conflict(result, self.tick)
                weak_credit = (
                    result
                    and not result.get("album")
                    and services.normalize(result["artist"]) == "variousartists"
                    and self.context.artist not in ("", "variousartists")
                    and self.tick - self.context.last <= 180
                )
                if expected or weak_credit:
                    logging.info(
                        "Conflicting artist=%r title=%r expected=%r, withholding match",
                        result["artist"],
                        result["title"],
                        expected,
                    )
                    self.missed()
                    self.next_check = self.tick + 10
                else:
                    self.observe(result, *self.sample)
            self.job = None
        if self.song and self.tick - self.last_hit > 65:
            # The old title timed out, but evidence for the next one stands.
            pending = self.pending_change
            self.finish("expired")
            self.pending_change = pending
        self.qualify()
        if (
            loud
            and not self.job
            and len(self.window) == 12
            and self.tick >= self.next_check
        ):
            self.sample = (
                self.tick,
                self.active,
                int(time.time()),
                sum(flag for _, flag in self.window),
            )
            logging.info(
                "Recognition tick=%d submitted active=%ds", self.tick, self.sample[-1]
            )
            self.job = self.lookup.submit(
                services.recognize, b"".join(p for p, _ in self.window)
            )
            self.next_check = self.tick + 18
        self.flush_pending()
        state = "Playing" if self.song else ("Listening" if self.window else "Standby")
        if self.song and self.hits == 1:
            state = "Checking match"
        song = self.display()
        if (
            self.hits >= 2
            and song
            and song.get("match") in ("none", "tracklist-context")
            and not self.requested_sync
        ):
            if self.last_sync and (
                not self.records or (self.album_job and self.album_job.done())
            ):
                self.sync_wake.set()
                self.requested_sync = True
        context = self.context.update(
            song, self.hits, self.tick, self.metadata if self.lookup_tracks else None
        )
        cover = self.cover(song)
        if context and context.get("art") and not song.get("release"):
            cover = context["art"]
        if state == "Standby" and cover:
            state = "Between tracks"
        self.snapshot = dict(
            state=state,
            song=song,
            cover=cover,
            album_context=context,
            record=self.context.record(song, self.hits),
            threshold=self.threshold() if self.song else None,
            confirmations=self.hits,
            pending_change_hits=len(self.pending_change),
            db=db,
            gate=self.gate,
            heard=self.heard,
            credit=self.credit(),
            length_pending=bool(self.length_job),
            duration=self.length,
            error=self.fault,
            collection=self.sync_status,
            lastfm=self.lastfm,
            play_id=self.play_id,
        )

    def sync(self, user):
        saved = background(services.saved_catalog, user)
        if saved is not None:
            self.records, self.last_sync = saved
        while True:
            self.sync_wake.clear()
            self.sync_status = "syncing"
            seen = background(services.newest, user)
            records = background(services.catalog, user, True)
            if records is not None:
                # Identical refreshes shouldn't restart active tracklist lookups.
                if self.records != records:
                    self.records = records
                self.last_sync = int(time.time())
                self.sync_status = f"{services.release_count(records)} releases"
                logging.info("Discogs synced %s", self.sync_status)
            else:
                self.sync_status = (
                    "stale" if self.last_sync is not None else "unavailable"
                )
                logging.warning("Discogs %s, retrying in 10 minutes", self.sync_status)
            if self.history:
                background(stats.prepare, self.history.all(), user)
            self.wait_for_change(user, seen, records is not None)

    def wait_for_change(self, user, seen, synced):
        """Return when the collection is due again. A small check notices additions
        and removals soon after they happen, and at once after a confirmed miss."""
        end = time.monotonic() + (
            services.COLLECTION_INTERVAL if synced else services.COLLECTION_RETRY
        )
        while (left := end - time.monotonic()) > 0:
            missed = self.sync_wake.wait(min(left, services.COLLECTION_CHECK))
            self.sync_wake.clear()
            found = background(services.newest, user)
            if found and found != seen:
                return
            if missed:
                time.sleep(20)  # skipping through a record asks again and again
