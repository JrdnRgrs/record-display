# Record Display: guide for contributors and agents

This repository is public. README.md is the operating runbook. This file holds the design decisions, constraints and roadmap. If AGENTS.local.md exists, read it too: it is ignored by Git and holds the notes for one specific installation (hosts, devices, preferences, test evidence).

**Keep private details out of tracked files and commit messages.** That means real addresses, hostnames, logins, room and device names, account names, listening history and logs. Use placeholders such as 192.0.2.10, and put the real values in .env, client.env, the Portainer stack variables or AGENTS.local.md.

## Goals

Dependable vinyl identification, consistent album art and accurate Last.fm history come before new features. The record player should feel like an integrated music player, with a live LAN display, the correct jacket, listening history and scrobbling. It must also work for purchases that are not in Discogs yet. The display is read-only, even for guests: no add-to-collection and no privileged refresh button. Credentials stay on the server.

## Architecture and contracts

- Two hosts. The capture Pi can be an ARMv6 Zero W, which official Docker packages no longer support, so it runs one systemd unit with only the Python standard library and alsa-utils. The server runs one container.
- client/capture.py posts one second per persistent HTTP/1.1 request to /api/audio: 48 kHz stereo signed little-endian 16-bit PCM, 192000 bytes/s. Empty bodies advance silence. One active sender, token required. Connection loss clears stale recognition, filter and album state. Never replay old audio on reconnect. Recording runs in its own thread with up to 12 seconds in memory, because the largest ALSA buffer of a cheap USB interface (about 2 seconds) is shorter than some Wi-Fi stalls.
- The container runs as UID/GID 10001 with a read-only root and /data for SQLite and caches. Preserve /data through updates. HTTP is unencrypted and the read side is unauthenticated, so it belongs on a trusted LAN only. Do not publish it through a tunnel, including /listen.wav.
- app.py serve starts HTTP, sync and maintenance. ingest.py low-pass filters stereo and converts to 16 kHz mono for listener.py. Each tick is one second. Keep network work off the capture handler. services.py handles providers, catalog and cache, fingerprint.go processes a rolling 12-second window, album.py tracks record context, home.py talks to Home Assistant, stream.py serves the live audio, stats.py summarizes the history, index.html polls every two seconds. Keep identify --file, sync, auth, demo, meter and the standalone run command working. test-lastfm really sends Now Playing. It is not an offline check.
- Shazam is an unofficial online dependency. Only a fingerprint is sent. No raw audio is uploaded to recognition providers or archived. Preserve thirdparty/signature/LICENSE.

## Recognition and data decisions

- The first hit is provisional. Normally two matching artist/title observations confirm Now Playing. A single conflicting result cannot replace a confirmed track. Three quiet seconds reset a listen independently of display holds. Normal checks every 18 seconds, extra checks at qualification and on conflicts. No recognition for 65 seconds expires a track. Do not assign missed time to a prediction.
- SQLite stores qualifying plays. Eligibility starts at half the duration or 240 seconds, whichever comes first. Prefer the uniquely matched Discogs track length over Last.fm, whose lengths were too long for every track of one tested album. Exclude known tracks of 30 seconds or less. Unknown duration uses 90 active seconds. Plays queue before transmission and retry on failure. No backfill for unrecognized music.
- Match owned vinyl by artist and normalized album first, then by unique track under the same artist. services.listed compares titles: exact first, then without a closing (… Version) or the parts of a suite. Performance versions such as vocal and instrumental are never shortened. album.py keeps exact comparison for conflicts. Ambiguous or absent matches fall back. The collection count is unique releases, not one per credited artist. Year 0 is unknown.
- Collection refresh is automatic, which is why the display needs no refresh button. A full download runs every 30 minutes. A one-item request every two minutes, and right after a confirmed miss, triggers it early when the size or the newest entry changed.
- Album context lives in memory for up to 180 ticks. A unique tracklist position can supply side and next track. Predictions never create plays. MusicBrainz lookup needs MUSICBRAINZ_CONTACT, is advisory and does not prove ownership. Distinct vocal and instrumental versions stay distinct.
- Off-album hold: false matches in intros can repeat reliably on a given pressing. An albumless mismatch after an owned track with an expected successor therefore needs three consistent results, for 180 seconds, including across gapless changes and side flips. A named album still needs only two. This trades some switch latency for fewer false reports. A wrong named album or three consistent errors can still slip through. See test_side.py and test_album.py.
- Weak generic credits (for example Various Artists for a classical piece) are withheld after a confirmed artist. A missed scrobble is preferable to counting the wrong performance. Never force an expected title into Last.fm.
- One stable jacket is better than a more accurate image that switches every track. Between songs the page keeps the jacket and shows the album and the expected next title. A provisional state is not a scrobble, and the display makes saved plays obvious.

## Display, Home Assistant and casting

- One index.html serves phones, a 7 inch Nest Hub, a TV and /status. The Hub is slow. Keep the page light: one jacket, a background blurred once on a small canvas, short fades, no constant animation, no frameworks. Put heavier features on separate pages. Open pages reload themselves when revision changes. design/mockup.html is the approved design.
- home.py publishes one retained MQTT discovery message, so entities are defined only here. Coordinate changes to entity names with existing dashboards. Published values must not tick every second, because Home Assistant stores every change.
- When DashCast already shows a page, load_url does nothing and reports no error, so quit the app, wait and load again. Google TV closes any cast page ten minutes after launch. The server reopens it only while music plays.
- Contact a screen or speaker only when its switch is used or was on. After a restart home.py reads the retained switch states from the broker, before publishing new ones, and leaves the other devices alone.
- home.Device keeps one cast connection while its switch is on and asks for a fresh status before each decision. A new connection every ten seconds was needless load on a small screen. A screen can stop taking cast connections while the rest of it works, and only a power cycle helped.
- examples/home-assistant holds a generic package. It is documentation, not part of the image. Keep real names and addresses out of it.
- stream.Tap gives each listener its own bounded queue, so a stuck speaker cannot block capture. Speakers and groups are found by asking SPEAKER_HOSTS directly over mDNS, because multicast does not reach a bridged container and group ports change. Casting to a group that contains a screen closes the display there, and the first attempt can fail, so the server tries twice.
- Skips on a speaker: compare the time with overrun and Uploads too slow in the client journal before tuning buffers.

## Listening history

- stats.py builds /api/stats from listener.History.all and the saved collection file, never from the network. The parsed collection is kept until the background sync replaces the file. stats.html fetches it once and does not poll. Keep this work off index.html and Cast devices.
- Count each qualifying play once regardless of Last.fm status. Rank records by days played, then songs. Use the release ID for pressing-level counts. Never imply "never played", only "not played since logging began". Do not derive minutes from start times or printed lengths.
- A play without a release joins a record only when exactly one release has the same artist and album or, if no album fits, the same artist and song, and the page says so. stats.prepare fetches the tracklists for this after a sync. The page reads only saved ones. Matching happens on reading, so saved plays are never rewritten. Several possible editions stay unattributed and are left out of the suggestions. Everything else is listed as not matched to the collection.
- Day and time are formatted on the server in its TZ, so daylight saving and the viewer's time zone do not matter.

## Roadmap

Reliability comes first. Nothing below is started.

### Listening statistics, next steps

The first version is /stats, see below. Ideas: filter the suggestion by genre or decade, a yearly summary, measured listening time with a backwards-compatible migration, grouping of songs into album sessions. Decide how to treat side flips, pauses and replays before claiming album sessions.

### Learned local fingerprints

Worth it only for faster identification, fewer Shazam requests or offline resilience. The Go helper creates a query signature, not a searchable library. Train only on repeated, independently confirmed recordings, never on predictions or unresolved false matches. Store no raw audio. Measure accuracy and false positives before using local results for scrobbles.

### Smaller ideas

Recover speaker playback after a server restart, measure Cast delay, show track titles on speaker entities, original album years through Discogs masters, better handling of ambiguous pressings and short classical pieces, measured runout detection.

## Development and releases

- PowerShell 7, Go 1.22+, Python 3.11+, NumPy, tar. ./check.ps1 runs the offline tests and the local probe. Use synthetic PCM and mock providers in tests. Never simulate a listen against real accounts. Keep Linux files LF.
- If adding a runtime file, update package.ps1, Dockerfile, .dockerignore and the standalone install.sh. The Dockerfile fixes file permissions explicitly because a tar deployment once left app.py unreadable. Do not solve that by running as root.
- .github/workflows/image.yml tests every push and pull request. main publishes ghcr.io :edge, a v* tag publishes that tag and :latest, for amd64 and arm64.
- Release: tests pass, main is clean, create an annotated tag (git tag -a v1.1 -m "...") and push main and the tag. Do not move a published tag.
- deploy.ps1 moves the Portainer stack to a published version. It pulls and probes the image on the server, changes only the image line through Portainer's API and waits for a healthy container. Nothing is built on the server. Roll back by deploying the older version. Never print the key or stack variables. Portainer's stack webhook was dropped because it returned HTTP 204 without redeploying (Portainer issue 11048).
