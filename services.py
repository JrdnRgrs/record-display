"""Network integrations. Capture never waits for these calls."""

import logging
import tempfile
import threading
import hashlib
import json
import os
import re
import subprocess
import time
import unicodedata
import uuid
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
HELPER = ROOT / "bin" / ("fingerprint.exe" if os.name == "nt" else "fingerprint")
UA = "RecordDisplay/1.0 (personal turntable)"


def request(url, data=None, **headers):
    req = Request(url, data, {"User-Agent": UA, **headers})
    with urlopen(req, timeout=10) as response:
        return {} if response.status == 204 else json.load(response)


def fingerprint(pcm):
    return json.loads(
        subprocess.run(
            [str(HELPER)], input=pcm, stdout=subprocess.PIPE, check=True, timeout=20
        ).stdout
    )


def parse_song(result):
    t = result.get("track") or {}
    if not result.get("matches") or not t.get("title") or not t.get("subtitle"):
        return None
    meta = {
        item["title"]: item.get("text", "")
        for section in t.get("sections", [])
        for item in section.get("metadata", [])
        if "title" in item
    }
    art = t.get("images") or {}
    return dict(
        artist=t["subtitle"],
        title=t["title"],
        album=meta.get("Album", ""),
        art=art.get("coverarthq") or art.get("coverart", ""),
        key=t.get("key"),
    )


def recognize(pcm):
    sig = fingerprint(pcm)
    if not sig.pop("peaks"):
        return None
    url = (
        f"https://amp.shazam.com/discovery/v5/en-US/US/iphone/-/tag/{uuid.uuid4()}/{uuid.uuid4()}"
        "?sync=true&webv3=true&sampling=true&connected=&shazamapiversion=v3"
        "&sharehub=true&hubv5minorversion=v5.1&hidelb=true&video=v3"
    )
    payload = dict(
        signature=sig,
        timestamp=int(time.time() * 1000),
        context={},
        geolocation={},
        timezone=os.getenv("TZ") or "UTC",
    )
    return parse_song(
        request(
            url, json.dumps(payload).encode(), **{"Content-Type": "application/json"}
        )
    )


def normalize(s):
    s = unicodedata.normalize("NFKD", s.casefold()).replace("&", "and")
    return "".join(c for c in s if c.isalnum())


def clean_title(title):
    """Remove only trailing mastering credits, keeping performance distinctions."""
    cleaned = re.sub(
        r"\s*(?:[\[(]|\s+[-\u2013\u2014]\s+)\s*(?:(?:19|20)\d\d\s+)?"
        r"remaster(?:ed)?(?:\s+(?:19|20)\d\d)?\s*[\])]?$",
        "",
        title.strip(),
        flags=re.I,
    )
    return cleaned.strip() or title


def track_key(title):
    return normalize(
        re.sub(
            r"\b(vocal|instrumental) version\b", r"\1", clean_title(title), flags=re.I
        )
    )


_VERSION = re.compile(r"\s*[\[(](?P<name>[^()\[\]]*) version[\])]\s*$", re.I)
_SUITE = re.compile(
    r"\W+part (?:i|1|one)\b.*\bpart (?:ii|2|two)\b.*$", re.I
)
_PERFORMANCE = re.compile(
    r"\b(vocal|instrumental|live|demo|acoustic|alternate|karaoke)\b", re.I
)


def short_title(title):
    """A printed title without the subtitle that recognition often leaves out:
    a named version, or the parts of a suite. None when there is no such subtitle.
    A different kind of performance is never treated as the same title."""
    title = title.strip()
    named = _VERSION.search(title)
    if named and not _PERFORMANCE.search(named["name"]):
        return title[: named.start()]
    suite = _SUITE.search(title)
    return title[: suite.start()] if suite else None


def listed(tracks, title):
    """Where a recognized title stands in a tracklist. An exact title wins."""
    key = track_key(title)
    if not key:
        return []
    rows = [
        (i, t["title"])
        for i, t in enumerate(tracks)
        if t.get("title") and t.get("type_", "track") == "track"
    ]
    return [i for i, name in rows if track_key(name) == key] or [
        i for i, name in rows if (short := short_title(name)) and track_key(short) == key
    ]


def containing(tracklists, title):
    """Releases with this song. Exact titles on one rule out shortened ones on others."""
    exact, close = [], []
    for rid, tracks in tracklists.items():
        if found := listed(tracks, title):
            same = track_key(tracks[found[0]]["title"]) == track_key(title)
            (exact if same else close).append(rid)
    return exact or close


def album_key(s):
    from album import base_title

    return normalize(base_title(s))


_discogs_lock = threading.Lock()
_next_request = 0.0


def discogs(path):
    global _next_request
    headers = {}
    if token := os.getenv("DISCOGS_TOKEN"):
        headers["Authorization"] = "Discogs token=" + token
    with _discogs_lock:
        time.sleep(max(0, _next_request - time.monotonic()))
        _next_request = time.monotonic() + (1.1 if token else 3.2)
        return request("https://api.discogs.com/" + path, **headers)


def newest(user):
    """The size of the collection and its latest addition, in one small request."""
    data = discogs(
        f"users/{quote(user, safe='')}/collection/folders/0/releases"
        "?per_page=1&page=1&sort=added&sort_order=desc"
    )
    return data["pagination"]["items"], [r["instance_id"] for r in data["releases"]]


def inventory(user):
    path = f"users/{quote(user, safe='')}/collection/folders/0/releases"
    items = []
    page = 1
    while True:
        data = discogs(f"{path}?per_page=100&page={page}")
        items.extend(data["releases"])
        if page >= data["pagination"]["pages"]:
            return items
        page += 1


def index_records(items):
    records = {}
    for item in items:
        info = item["basic_information"]
        if not any(f["name"] == "Vinyl" for f in info.get("formats", [])):
            continue
        for a in info["artists"]:
            artist = normalize(re.sub(r" \(\d+\)$", "", a["name"]))
            key = artist, album_key(info["title"])
            records.setdefault(key, {})[int(item["id"])] = dict(
                album=info["title"].strip(), year=info.get("year"), art=info.get("cover_image")
            )
    return records


def release_count(records):
    """Count each pressing once, even when several artists index it."""
    return len({rid for options in records.values() for rid in options})


def collection(user):
    return index_records(inventory(user))


def _cache_path(name):
    default = "/var/lib/record-display" if str(ROOT) == "/opt/record-display" else ROOT
    return Path(os.getenv("STATE_DIRECTORY") or default) / ".discogs-cache" / name


def cached(name, ttl, fetch, force=False):
    path = _cache_path(name)
    root = path.parent
    old = None
    if not force:
        try:
            old = json.loads(path.read_bytes())
            if time.time() - path.stat().st_mtime < ttl:
                return old
        except (OSError, ValueError):
            pass
    try:
        value = fetch()
    except Exception:
        if old is None or force:
            raise
        logging.warning("Provider unavailable, using cached %s", name)
        return old
    try:
        root.mkdir(exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(dir=root, delete=False, mode="w") as f:
            json.dump(value, f)
        Path(f.name).replace(path)
    except OSError:
        logging.warning("Cannot write Discogs cache in %s", root)
    return value


COLLECTION_INTERVAL = 30 * 60
COLLECTION_RETRY = 10 * 60
COLLECTION_CHECK = 2 * 60


def _catalog_name(user):
    return "user-" + quote(user, safe="") + ".json"


def saved_catalog(user):
    """Load even an expired snapshot before attempting network access."""
    try:
        with _cache_path(_catalog_name(user)).open("rb") as stream:
            return index_records(json.load(stream)), int(
                os.fstat(stream.fileno()).st_mtime
            )
    except FileNotFoundError:
        return None


def catalog(user, force=False):
    def fetch():
        items = inventory(user)
        index_records(items)  # Validate before replacing the last usable snapshot.
        return items

    return index_records(cached(_catalog_name(user), COLLECTION_INTERVAL, fetch, force))


def tracklist(rid):
    return cached(
        f"tracks-{rid}.json",
        30 * 86400,
        lambda: discogs(f"releases/{rid}")["tracklist"],
    )


def saved_tracklist(rid):
    """What tracklist() stored earlier, however old, without network access."""
    try:
        return json.loads(_cache_path(f"tracks-{rid}.json").read_bytes())
    except (OSError, ValueError):
        return []


def with_release(song, options, source):
    if len(options) != 1:
        return dict(song, copies=len(options), match="ambiguous" if options else "none")
    rid, record = next(iter(options.items()))
    return dict(
        song,
        shazam_album=song["album"],
        album=record["album"],
        art=record["art"] or (song["art"] if source == "album" else ""),
        year=record["year"],
        release=rid,
        copies=1,
        match=source,
    )


def enrich(song, records):
    options = records.get((normalize(song["artist"]), album_key(song["album"])), {})
    return with_release(song, options, "album")


def resolve(song, records):
    """Blocking Discogs lookup. Never run on the audio capture thread."""
    direct = enrich(song, records)
    if direct["copies"]:
        return direct
    artist = normalize(song["artist"])
    owned = {
        rid: record
        for (name, _), releases in records.items()
        if name == artist
        for rid, record in releases.items()
    }
    found = containing({rid: tracklist(rid) for rid in owned}, song["title"])
    return with_release(song, {rid: owned[rid] for rid in found}, "track")


def lastfm(method, **params):
    fields = dict(method=method, api_key=os.environ["LASTFM_KEY"], **params)
    signed = (
        "".join(k + str(fields[k]) for k in sorted(fields))
        + os.environ["LASTFM_SECRET"]
    )
    fields["api_sig"] = hashlib.md5(signed.encode()).hexdigest()
    fields["format"] = "json"
    result = request("https://ws.audioscrobbler.com/2.0/", urlencode(fields).encode())
    if "error" in result:
        raise ValueError(f"Last.fm error {result['error']}")
    return result


def authorize():
    token = lastfm("auth.getToken")["token"]
    print(
        "https://www.last.fm/api/auth/?"
        + urlencode(dict(api_key=os.environ["LASTFM_KEY"], token=token))
    )
    input("Approve access in the browser, then hit Enter here. ")
    key = lastfm("auth.getSession", token=token)["session"]["key"]
    print("Save this privately in .env\nLASTFM_SESSION=" + key)


def report(song, start=None):
    params = dict(
        sk=os.environ["LASTFM_SESSION"], artist=song["artist"], track=song["title"]
    )
    if song.get("album"):
        params["album"] = song["album"]
    if start is None:
        response = lastfm("track.updateNowPlaying", **params)
        code = response.get("nowplaying", {}).get("ignoredMessage", {}).get("code")
        logging.info(
            "Last.fm now playing title=%r ignored_code=%r", song["title"], code
        )
        return response
    response = lastfm("track.scrobble", timestamp=start, **params)
    result = response["scrobbles"]
    if int(result["@attr"]["accepted"]):
        return "sent"
    row = result.get("scrobble") or {}
    if isinstance(row, list):
        row = row[0]
    code = row.get("ignoredMessage", {}).get("code")
    logging.warning("Last.fm ignored title=%r code=%r", song["title"], code)
    return "ignored"


def duration(song):
    data = request(
        "https://ws.audioscrobbler.com/2.0/?"
        + urlencode(
            dict(
                method="track.getInfo",
                artist=song["artist"],
                track=song["title"],
                api_key=os.environ["LASTFM_KEY"],
                format="json",
            )
        )
    )
    track = data.get("track") or {}
    artist = track.get("artist") or {}
    if isinstance(artist, dict):
        artist = artist.get("name")
    title = track.get("name")
    # A canonicalized title can collapse vocal and instrumental recordings.
    if (artist and normalize(artist) != normalize(song["artist"])) or (
        title and track_key(title) != track_key(song["title"])
    ):
        logging.info("Ignoring mismatched Last.fm duration for %r by %r", title, artist)
        return 0
    return max(0, int(track.get("duration") or 0)) / 1000
