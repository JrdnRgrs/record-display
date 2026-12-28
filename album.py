"""Advisory record context. Never synthesizes an identified play."""

import hashlib
import logging
import os
import re
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode

import services


# Only remove suffixes. A title like "The Remix" is significant.
_EDITION = re.compile(
    r"(?:\s*[\[(]\s*|\s+(?:-{1,2}|[\u2013\u2014:])\s*|\s+(?!remix$))"
    r"(?:(?:19|20)\d{2} |(?:\d+(?:st|nd|rd|th) )?anniversary )?"
    r"(?:deluxe|expanded|remaster(?:ed)?|anniversary|remix(?:ed)?|"
    r"(?<=[0-9] )mix|single|ep|edition)"
    r"(?: (?:edition|version|release|mix|remaster(?:ed)?|(?:19|20)\d{2}))*[\])]?$",
    re.I,
)
_SOUNDTRACK = re.compile(
    r"\s*[\[(](?:original )?(?:\d{4} )?(?:tv |motion picture |film )?soundtrack[\])]$",
    re.I,
)


def base_title(title):
    """Group equivalent releases without rewriting the provider's album title."""
    original = title.strip()
    title = original
    while title:
        shorter = _SOUNDTRACK.sub("", _EDITION.sub("", title)).strip()
        if shorter == title:
            break
        title = shorter
    return title or original


def seconds(clock):
    """Printed length such as 4:05 or 1:02:03, or 0 when absent or unclear."""
    match = re.fullmatch(r"(?:(\d+):)?(\d{1,3}):([0-5]\d)", (clock or "").strip())
    if not match:
        return 0
    hours, minutes, rest = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + rest


def side_of(row):
    match = re.fullmatch(r"([A-Z])\d*[a-z]?", row.get("position") or "")
    return match[1] if match else None


_mb_lock = threading.Lock()
_next_request = 0.0


def _mb(path, contact, **params):
    global _next_request
    with _mb_lock:
        time.sleep(max(0, _next_request - time.monotonic()))
        _next_request = time.monotonic() + 1.1
        try:
            return services.request(
                "https://musicbrainz.org/ws/2/release/"
                + path
                + "?"
                + urlencode(dict(params, fmt="json")),
                **{"User-Agent": f"RecordDisplay/1.0 ({contact})"},
            )
        except HTTPError as exc:
            stage = "release" if path else "search"
            raise RuntimeError(f"MusicBrainz {stage} HTTP {exc.code}") from exc


def _public_tracks(artist, title, contact):
    """Choose a reference tracklist only. This cannot identify a pressing."""

    def quote(value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    query = f"artist:{quote(artist)} AND release:{quote(title)} AND status:official"
    releases = _mb("", contact, query=query, limit=25)["releases"]
    matches = []
    for release in releases:
        credits = release.get("artist-credit", [])
        if len(credits) != 1 or services.normalize(
            credits[0]["name"]
        ) != services.normalize(artist):
            continue
        if services.normalize(base_title(release["title"])) != services.normalize(
            title
        ):
            continue
        matches.append(release)
    if not matches:
        return []

    def rank(release):
        vinyl = any(
            "vinyl" in (m.get("format") or "").lower() for m in release.get("media", [])
        )
        return (not vinyl, release.get("date") or "9999", release["id"])

    reference = min(matches, key=rank)
    release = _mb(reference["id"], contact, inc="recordings")
    return [
        {"position": t.get("number", ""), "title": t["title"]}
        for medium in release["media"]
        for t in medium.get("tracks", [])
    ]


def _tracks(release, artist, title, contact):
    if release:
        rows = services.tracklist(release)
    else:
        key = hashlib.sha256(f"{artist}\n{title}".encode()).hexdigest()
        rows = services.cached(
            f"mb-{key}.json", 7 * 86400, lambda: _public_tracks(artist, title, contact)
        )
    return [t for t in rows if t.get("type_", "track") == "track" and t.get("title")]


class Context:
    def __init__(self):
        self.job = None
        self.clear()

    def clear(self):
        if self.job:
            self.job.cancel()
        self.job = self.release = self.expected = None
        self.artist = self.credit = self.album = self.art = ""
        self.at = None  # last confirmed place in the tracklist
        self.tracks = []
        self.last = 0
        self.retry = 0
        self.retried_overload = False

    def supports(self, song, tick):
        """Only fill missing metadata for a uniquely listed, recognized recording."""
        if (
            not self.album
            or tick - self.last > 60
            or services.normalize(song["artist"]) != self.artist
        ):
            return False
        title = services.track_key(song["title"])
        return (
            bool(title)
            and sum(services.track_key(row["title"]) == title for row in self.tracks)
            == 1
        )

    def length(self, song):
        """Seconds printed for this track on the matched pressing, or 0."""
        if not self.release or song.get("release") != self.release:
            return 0
        title = services.track_key(song["title"])
        rows = [t for t in self.tracks if services.track_key(t["title"]) == title]
        if not title or len(rows) != 1:
            return 0
        return seconds(rows[0].get("duration"))

    def record(self, song, hits):
        """The LP on the platter, for display only. Survives gaps between songs."""
        if not self.album:
            return None
        at, playing = self.at, bool(song) and hits >= 2
        if song and not playing and services.normalize(song["artist"]) == self.artist:
            # A provisional title is believable when this record lists it.
            title = services.track_key(song["title"])
            found = [
                i
                for i, row in enumerate(self.tracks)
                if title and services.track_key(row["title"]) == title
            ]
            if len(found) == 1:
                at, playing = found[0], True
        side = side_of(self.tracks[at]) if at is not None else None
        rows = [i for i, row in enumerate(self.tracks) if side and side_of(row) == side]
        return dict(
            artist=self.credit,
            album=self.album,
            art=self.art,
            release=self.release,
            side=side,
            tracks=[
                dict(
                    title=self.tracks[i]["title"],
                    seconds=seconds(self.tracks[i].get("duration")),
                )
                for i in rows
            ],
            index=rows.index(at) if side else None,
            playing=playing,
        )

    def unlikely_change(self, song, tick):
        """Require extra evidence while an owned LP is recent, even after a flip."""
        if (
            not self.release
            or not self.expected
            or tick - self.last > 180
            or self.artist == "variousartists"
            or services.normalize(song["artist"]) == self.artist
        ):
            return False
        title = services.track_key(song["title"])
        return all(services.track_key(row["title"]) != title for row in self.tracks)

    def conflict(self, song, tick):
        """Flag a contrary credit for the expected composition for review only."""
        if not song or not self.expected or tick - self.last > 60:
            return None
        if services.normalize(song["artist"]) == self.artist:
            return None
        expected = services.track_key(self.expected)
        recognized = services.track_key(song["title"])
        if expected == recognized or (len(expected) >= 7 and expected in recognized):
            return self.expected
        if expected in ("furelise", "forelise") and (
            "furelise" in recognized or "forelise" in recognized
        ):
            return self.expected
        return None

    def update(self, song, hits, tick, executor=None):
        """Advance only on confirmed observations. All network I/O runs off-thread."""
        if self.artist and tick - self.last > 180:
            self.clear()
        if not song:
            return None
        artist = services.normalize(song["artist"])
        title = base_title(song.get("album") or "")
        release = song.get("release")
        same = (
            self.artist == artist
            and (
                not title or services.normalize(title) == services.normalize(self.album)
            )
            and (not release or release == self.release)
        )
        if hits < 2:
            if not same:
                return None
        else:
            if not same:
                self.clear()
                self.artist, self.album, self.release = artist, title, release
                self.credit = song["artist"]
            self.last = tick
            self.art = self.art or song.get("art") or ""
            contact = os.getenv("MUSICBRAINZ_CONTACT", "").strip()
            public = self.album and contact and artist not in ("", "variousartists")
            if (
                executor
                and not self.job
                and not self.tracks
                and tick >= self.retry
                and (self.release or public)
            ):
                self.job = executor.submit(
                    _tracks, self.release, song["artist"], self.album, contact
                )
            if self.job and self.job.done():
                delay = 300
                try:
                    self.tracks = self.job.result()
                except Exception as exc:
                    provider = "Discogs" if self.release else "MusicBrainz"
                    cause = exc.__cause__ or exc
                    detail = type(exc).__name__
                    if isinstance(cause, HTTPError):
                        if (
                            not self.release
                            and cause.code == 503
                            and not self.retried_overload
                        ):
                            self.retried_overload = True
                            retry_after = (
                                cause.headers.get("Retry-After")
                                if cause.headers
                                else None
                            )
                            if not retry_after:
                                delay = 30
                            elif retry_after.isdigit():
                                delay = max(30, int(retry_after))
                        detail = (
                            str(exc)
                            if exc.__cause__ is cause and not self.release
                            else f"HTTP {cause.code}"
                        )
                    logging.warning(
                        "Tracklist unavailable provider=%s album=%r error=%s",
                        provider,
                        self.album,
                        detail,
                    )
                else:
                    logging.info(
                        "Tracklist provider=%s album=%r tracks=%d",
                        "Discogs" if self.release else "MusicBrainz",
                        self.album,
                        len(self.tracks),
                    )
                self.job = None
                self.retry = tick + delay

        position = side = expected = None
        indices = [
            i
            for i, t in enumerate(self.tracks)
            if services.track_key(t["title"]) == services.track_key(song["title"])
        ]
        if len(indices) == 1:
            index = indices[0]
            position = self.tracks[index].get("position") or None
            match = re.fullmatch(r"([A-Z])\d+[a-z]?", position or "")
            side = match[1] if match else None
            if index + 1 < len(self.tracks):
                expected = self.tracks[index + 1]["title"]
        if hits >= 2:
            if self.expected != expected:
                logging.info(
                    "Album=%r release=%s position=%s expected=%r",
                    self.album,
                    self.release,
                    position,
                    expected,
                )
            self.expected = expected
            self.at = indices[0] if len(indices) == 1 else None
        source = (
            "discogs" if self.release else "musicbrainz" if self.tracks else "shazam"
        )
        return dict(
            album=self.album,
            art=self.art,
            position=position,
            side=side,
            expected=expected,
            source=source,
        )
