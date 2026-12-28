"""Listening statistics for /stats. Read-only, works from saved data alone and
never contacts Discogs. One play is one song that qualified, not a whole record."""

import json
import os
import threading
import time

import services

DORMANT_DAYS = 183

_lock = threading.Lock()
_shelf = None, None, {}, {}


def shelf(user):
    """The saved collection as {release: details}, plus the matching index.
    Parsed again only when the background sync has replaced the file."""
    global _shelf
    if not user:
        return None, {}, {}
    path = services._cache_path(services._catalog_name(user))
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return None, {}, {}
    with _lock:
        if _shelf[:2] != (path, stamp):
            items = json.loads(path.read_bytes())
            index, found = services.index_records(items), {}
            vinyl = {rid for options in index.values() for rid in options}
            for item in items:
                rid, info = int(item["id"]), item["basic_information"]
                if rid not in vinyl:
                    continue
                added = (item.get("date_added") or "")[:10]
                if rid in found:  # a second copy of the same pressing
                    found[rid]["added"] = min(found[rid]["added"], added)
                    continue
                found[rid] = dict(
                    artist=" / ".join(
                        services.re.sub(r" \(\d+\)$", "", a["name"])
                        for a in info["artists"]
                    ),
                    album=info["title"].strip(),
                    year=info.get("year") or None,
                    art=info.get("cover_image") or "",
                    thumb=info.get("thumb") or "",
                    added=added,
                )
            _shelf = path, stamp, found, index
        return int(stamp), _shelf[2], _shelf[3]


def local(stamp):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp))


def _same_artist(index, artist):
    return {rid for (name, _), rids in index.items() if name == artist for rid in rids}


def _album(song):
    return services.normalize(song["artist"]), services.album_key(
        (song.get("album") or "").strip()
    )


def prepare(plays, user):
    """Runs after a background sync. Fetch the tracklists that summary() needs to
    recognize older plays by song. Discogs is asked once per record a month."""
    _, _, index = shelf(user)
    artists = {
        _album(song)[0]
        for _, song in plays
        if not song.get("release") and not index.get(_album(song))
    }
    for artist in sorted(artists):
        for rid in sorted(_same_artist(index, artist)):
            services.tracklist(rid)


def summary(plays, user=None, now=None):
    """plays is a list of (started, song), oldest first."""
    now = time.time() if now is None else now
    synced, owned, index = shelf(user)
    records, artists, listed = {}, {}, []
    tracklists = {}  # by artist, read from the cache once per request
    unsure = set()  # editions of an album that was played, but which one is unknown
    for started, song in plays:
        album = (song.get("album") or "").strip()
        release, editions, matched = song.get("release"), 0, False
        key = _album(song)
        if not release:
            # Saved before the record was catalogued, or several editions fit.
            options = index.get(key, {}) if album else {}
            if not options:
                # The service may name another album that has the same song.
                if key[0] not in tracklists:
                    tracklists[key[0]] = {
                        rid: services.saved_tracklist(rid)
                        for rid in _same_artist(index, key[0])
                    }
                options = services.containing(tracklists[key[0]], song["title"])
                options = options if len(options) == 1 else []
            if len(options) == 1:
                release, matched = next(iter(options)), True
            elif options:
                editions = len(options)
                unsure.update(options)
        ident = release or key
        if ident not in records:
            details = owned.get(release) or dict(
                artist=song["artist"],
                album=album,
                year=song.get("year") or None,
                art=song.get("art") or "",
                thumb="",
                added="",
            )
            records[ident] = dict(
                details,
                release=release,
                owned=release in owned,
                editions=editions,
                matched=0,
                songs=0,
                days=set(),
                at=len(records),
            )
        record, when = records[ident], local(started)
        record["art"] = record["art"] or song.get("art") or ""
        name = services.normalize(song["artist"])
        artist = artists.setdefault(
            name, dict(name=song["artist"], songs=0, days=set(), records=set())
        )
        for row in (record, artist):
            row["songs"] += 1
            row["days"].add(when[:10])
        record["matched"] += matched
        record["last"] = when
        artist["records"].add(record["at"])
        listed.append([when, record["at"], song["title"]])
    cutoff = local(now - DORMANT_DAYS * 86400)
    for record in records.values():
        record["days"] = len(record["days"])
        record["dormant"] = record["owned"] and record["last"] < cutoff
        del record["at"]
    for artist in artists.values():
        artist["days"], artist["records"] = len(artist["days"]), len(artist["records"])
    played = {r["release"] for r in records.values() if r["owned"]}
    unplayed = [
        dict(release=rid, **{k: v for k, v in row.items() if k != "thumb"})
        for rid, row in owned.items()
        if rid not in played and rid not in unsure
    ]
    return dict(
        since=listed[0][0][:10] if listed else None,
        today=local(now)[:10],
        collection=dict(
            total=len(owned),
            played=len(played),
            unsure=len(unsure - played),
            synced_at=synced,
        )
        if owned
        else None,
        records=list(records.values()),
        artists=sorted(artists.values(), key=lambda a: (-a["songs"], a["name"])),
        plays=listed,
        unplayed=sorted(unplayed, key=lambda r: (r["added"], r["artist"])),
    )
