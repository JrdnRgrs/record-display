# Record Display

A small capture Pi (an original Zero W is enough) records USB line-in. A server Pi runs recognition, Discogs, Last.fm, history and the display in one Docker container. Any LAN browser can open the display. Run `python app.py demo` for a local sample screen. The same page fits phones, the Nest Hub and a TV. `/status` shows recent plays, signal level and sync state.

Addresses such as 192.0.2.10 in this file are placeholders. Replace them with your server's LAN address. Everything specific to one home belongs in `.env`, `client.env` or the Portainer stack variables, none of which are committed.

## Status and releases

v1.0 is in daily use: recognition, Last.fm, Discogs, the display, Home Assistant controls and Google Cast audio. [AGENTS.md](AGENTS.md) holds the design decisions, constraints and [proposed roadmap](AGENTS.md#roadmap) for anyone, human or agent, working on the code.

GitHub Actions tests every push. It publishes `ghcr.io/<owner>/record-display` for amd64 and arm64: `edge` from `main`, and the version plus `latest` from a tag. The workflow needs no added secrets. compose.yaml still uses the image that `deploy.ps1` builds on the server, so publishing does not change a running installation.

`main` is the released line. Releases are annotated tags such as `v1.0`. `deploy.ps1` stamps the image with `git describe`, so a server deployed from a tag reports that tag in the label org.opencontainers.image.revision.

## Updating the server from Windows

For an existing Portainer stack, run this in PowerShell 7 from the project root. Requires key-based SSH to the server, Docker access there and the development tools below. Set DEPLOY_HOST (SSH alias or user@host), DEPLOY_URL and PORTAINER_URL in the desktop .env first.

```powershell
./deploy.ps1
```

The script builds the local helper, runs offline tests and a local API probe, then streams only the server build files over SSH. The server builds a candidate and runs an isolated smoke test without external networking or real data. Only after success does it tag the running image as record-display:previous and the candidate as record-display:local. No registry or manual archive copy is needed. Use `./deploy.ps1 -CheckOnly` to stop before SSH. With PORTAINER_API_KEY in the desktop .env, it then updates the Portainer stack over the LAN without pulling images or changing its settings and waits until the new image is running and healthy. It also restarts while a record is playing. The current song then starts over. The script leaves the old ~/record-display source tree untouched. Building manually there later could roll back changes.

Without the key, update the stack in the Portainer editor with re-pull unchecked. Create the key in Portainer under My account, Access tokens. It has all of that account's permissions, so keep it private and only on the desktop. If stack settings changed, update the stack using compose.yaml and your existing settings, then verify it uses the new image. Check logs and /api/now before playing a record. The capture Pi requires no update for server changes. To roll back after a successful promotion, run `ssh your-server 'docker image tag record-display:previous record-display:local'` and recreate again.

### Test an uncatalogued record

1. For optional tracklist lookup add MUSICBRAINZ_CONTACT (your contact email or project URL) to Portainer and include it in the stack environment list. This value goes to MusicBrainz in the User-Agent along with requests for artist and album metadata. Leaving it blank disables public tracklists. Shazam, Discogs and local cover continuity still work.
2. If testing a new purchase, leave it uncatalogued initially. Follow `ssh your-server 'docker logs --since 5m -f record-display'` and check the provisional title, confirmation, duration, threshold, submission and transition to the next track.
3. Read /api/now for confirmations, heard seconds, threshold, album_context and collection_synced_at (Unix time). Compare /api/history against Last.fm. Only submitted or queued qualifying listens appear in history when Last.fm is enabled. A missed historical listen is never automatically backfilled.
4. Add the correct pressing through Discogs and verify the next refresh. The page has no collection write or refresh controls. A unique collection match takes priority over public metadata.

## First deployment

From the project folder on Windows, use PowerShell 7. Archives are built by `./package.ps1` and exclude local settings and recordings. Replace logins and addresses as needed.

```powershell
$server = 'pi@192.0.2.10'
$client = 'pi@capture-pi.local'
scp ./bin/record-display-server.tar.gz "${server}:"
scp ./bin/record-display-client.tar.gz "${client}:"
python -c "import secrets; print(secrets.token_hex(32))"
```

Keep the generated CAPTURE_TOKEN private. Use that same value on both hosts. Only the server gets Discogs and Last.fm credentials. Use a trusted LAN. Default HTTP carries the bearer token and audio in cleartext. Keep port 8080 off the public internet. Read-only page and history are unauthenticated.

### Server via Portainer

Use Portainer for deployment and updates. The Web editor uses a local image built on the server. No project .env file is needed on the server. SSH to the Pi after copying the archive above.

```sh
mkdir -p ~/record-display
cd ~/record-display
tar xzf ~/record-display-server.tar.gz
sudo install -d -m 0750 -o 10001 -g 10001 /docker/data/record-display
docker build -t record-display:local .
ss -ltn 'sport = :8080'
```

The image runs as UID/GID 10001. Create the writable state directory before deploying so SQLite can open /data/plays.sqlite. If you already deployed the earlier named volume, stop that stack and copy the contents of record-display-state (including .discogs-cache) into the new directory with ownership 10001:10001 before switching. Keep the old volume until you verify history.

1. Select the server in Portainer. Open **Stacks → Add stack → Web editor**, name it **record-display**, and paste `compose.yaml` unchanged. For an existing stack use its Editor tab.
2. Under **Environment variables**, set DATA_BASE_PATH=/docker/data, TZ to your time zone and GATE_DB for your turntable (see [First record](#first-record)). Fill in the remaining names from compose.yaml, or load a local .env. Verify **CAPTURE_TOKEN** is present. Older files may lack it. Use the same random 64-character hex value on the capture Pi. Reuse an existing token if configured.
3. Confirm DISCOGS_USER and optional DISCOGS_TOKEN. Leave LASTFM_SESSION blank for a local-only test or set all three Last.fm values for real plays. GATE_DB defaults to -48. DEVICE belongs on the capture Pi. HOST and PORT from a desktop .env are ignored.
4. If the port check above shows an existing listener, change the host side of 8080:8080 in the stack to a free port and update the capture Pi and browser URLs. The container listens internally on 8080.
5. Deploy with image pulling disabled. Check **Containers → record-display → Logs** and open http://192.0.2.10:8080/. Expect **Capture offline** until the capture Pi connects. The health check measures HTTP availability independently of capture.

## Home Assistant

home.py publishes the turntable to the MQTT broker. Home Assistant finds it by itself and creates one device named Turntable. Nothing is configured in Home Assistant, so this repository is the only place the entities are defined. Set MQTT_USER and MQTT_PASSWORD in the Portainer stack. Set MQTT_HOST, SCREENS, SCREEN_URL, SPEAKERS and SPEAKER_HOSTS there too, in the format shown in .env.example. Without MQTT_HOST all of this is off.

The screen and speaker switches are named after your own devices. These are examples.

| Entity | Meaning |
| --- | --- |
| sensor.turntable_status | Playing, Identifying, Between songs, Idle or Offline. Attributes hold title, artist, album, side, track, next and confirmed |
| binary_sensor.turntable_playing | On while a record is playing, also between songs |
| sensor.turntable_song | The song, only once confirmed |
| sensor.turntable_artist, _album, _next_song | The current record |
| sensor.turntable_last_saved_play | Last play that qualified, with its Last.fm result |
| image.turntable_cover | Jacket |
| switch.turntable_show_on_nest_hub, _show_on_living_room_tv | On casts the display to that screen, off closes it |
| switch.turntable_play_on_kitchen_speaker, _all_speakers | On plays the record on that speaker or group, off stops it |

The switches close the page or stop the speaker after SCREEN_IDLE_MINUTES (15) without music, and turn themselves off when someone opens another app. Google TV closes every cast page after ten minutes, so the server opens it again while a record is playing. SCREENS lists the devices by name and address, so give them fixed addresses in the router. Anyone who can use the MQTT broker can use the switches. The web page itself stays read-only.

### Playing on speakers

stream.py serves the turntable as uncompressed 48 kHz stereo at http://192.0.2.10:8080/listen.wav, straight from the capture and never stored. Anyone on the LAN can open it, for example in VLC. The speaker runs at least four seconds behind the record, so use it in other rooms. Upload stalls of up to about three seconds are bridged, longer ones are filled with silence to keep the speaker connected. If you hear skips, look for `overrun` or `Uploads too slow` in `journalctl -u record-display-client` on the capture Pi. Set the volume on the speaker's own Home Assistant entity.

SPEAKERS lists speakers and groups by their exact Google Home names. SPEAKER_HOSTS lists the addresses of the single speakers. The server asks those addresses for the groups, whose ports change. A device can only do one thing at a time, so playing on a group that contains the Nest Hub closes the display there. After a server update, switch the speaker on again. Any other cast speaker can play the same address with the Home Assistant action media_player.play_media and content type audio/wav.

To open the display when a record starts, add this automation in Home Assistant:

```yaml
alias: Show the record on the Nest Hub
triggers:
  - trigger: state
    entity_id: binary_sensor.turntable_playing
    from: "off"
    to: "on"
actions:
  - action: switch.turn_on
    target:
      entity_id: switch.turntable_show_on_nest_hub
```

The current 8080:8080 mapping publishes on all host interfaces. Use 192.0.2.10:8080:8080 to bind only to that LAN address. Leave it on its own default bridge, off any network shared with a tunnel or reverse proxy. No tunnel hostname, router port forward or host networking is needed. Other LAN services can read `/api/now`, `/api/history` and `/api/records` at that same address. History returns the last eight qualifying plays and records the last eight different albums.

For code updates, transfer and extract the new archive, repeat the Docker build and recreate the container in Portainer with pulling disabled. For Compose or variable changes, edit the stack and update it. Reuse the same data directory.

If Python reports `Permission denied` opening `/app/app.py`, check the image independently of the stack with `docker run --rm --network none --read-only record-display:local python3 app.py --help`. The Dockerfile sets file modes explicitly and checks startup as UID 10001 during the build. Rebuild from the updated archive and recreate the container with pulling disabled. If the image passes but the container still fails, compare their image IDs and check for unexpected mounts over /app. Changing /data permissions cannot fix access to /app.

**CLI alternative** — After building the image, configure .env beside compose.yaml with permissions 0600, then run `docker compose config --quiet` and `docker compose up -d --pull never`. Use only one deployment method per installation.

### Capture Pi

Use Raspberry Pi OS Lite 32-bit. The original Zero W is ARMv6, outside [official Docker Engine support](https://docs.docker.com/engine/install/raspberry-pi-os/). Use one systemd service with a dynamic user. Attach the UCA202 via USB OTG to the data port and feed its RCA inputs from the phono preamp's line output. Leave the normal speaker path connected. Stop any previous record-display or DarkIce capture service first.

```sh
sudo apt update
sudo apt install -y python3 alsa-utils
arecord -l
mkdir -p ~/record-display-client
cd ~/record-display-client
tar xzf ~/record-display-client.tar.gz
sudo sh install.sh
sudoedit /opt/record-display-client/client.env
sudo systemctl enable record-display-client
sudo systemctl restart record-display-client
systemctl status record-display-client
journalctl -u record-display-client -f
```

Set SERVER_URL to the server origin, e.g. http://192.0.2.10:8080 using a reserved LAN address. Set CAPTURE_TOKEN and the ALSA DEVICE from arecord -l. Card CODEC device 0 maps to plughw:CARD=CODEC,DEV=0. A 401 means mismatched tokens, 409 means another sender holds the input. Check the journal if the unit is active but the page says offline.

### First record

1. Expect Standby with the needle up. Set CONTINUOUS=1 temporarily and restart the sender for an accurate noise floor reading. Compare dB on the page with needle up, quiet grooves and music. Adjust server GATE_DB above noise and below quiet music (try -48 dBFS). Recreate the container after edits.
2. Play a familiar side. Allow 12 active seconds plus lookup time for a first match. Verify album art, another track, a gapless transition and return to standby. Stop the client to check Capture offline, then start it again.
3. Enable Last.fm on the server when ready and listen through a complete track. Check Now Playing, one accepted scrobble and the album on Last.fm. Local-only plays stay local.

### Operations and removal

- Inventory the Zero with `systemctl cat record-display-client` and `systemctl is-enabled record-display-client`. The unit lives in /etc/systemd/system/record-display-client.service. Everything else installed by the script is under /opt/record-display-client/. No Python packages, cron entries, permanent user or client database.
- For updates, transfer and extract the new archive again, repeat install.sh and restart the unit. The installer preserves client.env. To remove, run `sudo sh /opt/record-display-client/uninstall.sh`. The only installed file retained is client.env. Remove it separately if retiring the device.
- On the server use Portainer or `docker compose down` to stop and remove the stack. Keep /docker/data/record-display. Back up this directory with the container stopped to preserve SQLite and the Discogs cache.

### Audio contract and casting

One persistent HTTP/1.1 connection sends POST /api/audio with Authorization Bearer CAPTURE_TOKEN. Each second is 192,000 bytes of interleaved 48 kHz stereo signed 16-bit little-endian PCM (1.536 Mbps). A zero-length body means a quiet second when both channels peak at or below 32 counts. CONTINUOUS=1 preserves even those frames. The client retries after five seconds and discards interrupted audio. The server resets the listen on disconnect or five seconds without a frame. A brief outage can split a play.

The server filters and downsamples to 16 kHz mono in memory. Only the fingerprint goes to Shazam. No raw audio is saved. For casting, ingest.py passes the original stereo samples to stream.Tap before downmixing. Each listener has a bounded queue. Use CONTINUOUS=1 for uninterrupted capture. See [Playing on speakers](#playing-on-speakers) for controls and latency.

## Accounts

* **Discogs** uses the live API. Set DISCOGS_USER in .env. For private collections set DISCOGS_TOKEN from https://www.discogs.com/settings/developers. Run `python app.py sync` on Windows or `docker exec record-display python3 app.py sync` on the server to force a fresh collection download. The API calls page through folder 0. A first sync can take tens of seconds. API results are cached in .discogs-cache under the project directory or /data in Docker. The server loads the last usable cache immediately and refreshes in the background at startup and every 30 minutes. A confirmed collection miss can request an earlier refresh, with a ten-minute cooldown. Failed loads retain the last usable collection and retry after ten minutes. The last successful sync time is on /status.
* Both identify and live mode try artist + album, then check tracklists from /releases/{id} for vinyl releases by the recognized artist. Tracklists are fetched on demand and cached for 30 days. A unique match supplies album, cover, year and release ID. The CLI shows match=album or track and preserves shazam_album. Ambiguous or absent matches keep the original result. Different artist credits, compilations and alternate titles can miss. A unique collection match is a best guess about the physical record.
* **Last.fm** is off until all three fields are present. Get a desktop API account at https://www.last.fm/api/account/create. Put LASTFM_KEY and LASTFM_SECRET in your local .env. Run `python app.py auth` on Windows, open the printed URL, approve it and press Enter. Put the resulting LASTFM_SESSION line in server settings and recreate the container. Keep this output private. Verify the Pi clock with `timedatectl` before scrobbling. Use one account per database.

## What counts as a listen

* One second of signed 16-bit mono PCM per tick. A rolling 12-second window stays in memory. The local helper creates a fingerprint. Only the signature and request metadata go to Shazam. This is an **unofficial**, online endpoint. There is no API key, availability guarantee or paid failover.
* A second matching artist/title triggers Now Playing. The normal 18-second check interval shortens near the listen threshold. One contradictory result cannot replace a confirmed track. Only another matching window adds credit after a miss. Three consecutive quiet seconds clear recognition and ten clear the displayed jacket. Between songs the display keeps the jacket and shows the album and the expected next song. A title with one match is shown as Checking match only when it is on the current record or no record is known. The ring fills toward the scrobble threshold and becomes a check only after Last.fm accepts the play. Three minutes after the last song the display changes to a clock and recent jackets. Open displays reload themselves after an update. The API still exposes the actual state. Recognition expires after 65 seconds without reconfirmation.
* Matching groups common remaster, mix and expanded edition suffixes. A confirmed album context can survive up to three minutes between tracks. The display preloads replacement covers. Discogs tracklists take priority. Optional MusicBrainz reference tracklists are cached for seven days. Only a unique title on the tracklist supports a position or an expected next track. A recent expected composition with a different performer is withheld and checked again. No prediction creates a listen. For three minutes after a confirmed performer, albumless Various Artists results are withheld even if the tracklist service fails. The listener retries recognition and can skip a real compilation track in this case. Check provider, stage and HTTP status in the logs for failed public lookups. A confirmed recording with missing album metadata can inherit an album only when the same artist and a unique tracklist entry corroborate it.
* During continuous audio, a bare albumless title can support the same artist and title with an explicit vocal or instrumental suffix and album. Keep the richer identification. Explicit vocal and instrumental versions remain distinct. Trailing remaster credits are removed from track names. A silent gap still resets recognition.
* For three minutes after a confirmed Discogs track, an albumless result by another artist with a title absent from that record needs three consistent matches if the record has an expected successor. This applies to gapless transitions, short and long gaps, and side flips. The display and Last.fm receive no title from this hold. During a gapless change the previous track stays on screen until the new one is confirmed. Check pending_change_hits in /api/now and the position and expected title in logs. This can delay a genuine switch. A listed track can trigger a confirmation check after 12 seconds. A MusicBrainz HTTP 503 gets one early retry after 30 seconds unless the server provides a longer numeric Retry-After.
* The log includes recognition results, conflicts, credited seconds, duration decisions, play IDs and submission outcomes. Last.fm durations with a conflicting artist or version title are discarded. Audio and credentials stay out of logs.
* A play is saved once per continuous match after half the track duration or 240 seconds, whichever is sooner. The length printed for a uniquely matched track on the Discogs pressing comes first. Last.fm is the fallback because its lengths can belong to live or extended versions. Known tracks of 30 seconds or less are excluded. Unknown durations use a **90-second heuristic**. Time is estimated from active seconds between matching windows. The start is the first matching window's start, not an exact needle drop. Skips and bad matches can distort it.
* /data/plays.sqlite stores qualifying plays. Local-only listens stay local. Enabled scrobbles are queued before transmission and retried once per minute on failures, including after restart. An explicit Last.fm rejection is marked ignored. A lost acknowledgement can result in a retry with the same timestamp. The Recent plays button shows the latest eight and their status. If recognition itself is offline there is no recording to backfill.

## Development

Generated helpers and archives live in bin/. The standalone fallback uses the ARMv6 archive, root install.sh and `app.py run` on a single device. Never run it alongside the sender on the same sound card. From source run `./package.ps1` in PowerShell 7 on Windows with Go 1.22+, Python 3.11+, NumPy (`python -m pip install numpy`) and tar. Run `python -m unittest -v` or `python app.py demo` for a local-only preview at http://127.0.0.1:8080. To check an authorized local recording with FFmpeg installed, `python app.py identify --file recording.mp3` submits a fingerprint, checks Discogs if configured and never scrobbles. For a fresh checkout copy .env.example to .env first.

The four Go files and MIT license in thirdparty/signature are from [goshazam v0.8.1](https://github.com/alexgorbatchev/goshazam/tree/v0.8.1/pkg/signature). The helper reads stdin and uses the full available window. The endpoint format follows [ShazamIO](https://github.com/shazamio/ShazamIO). No old API keys are bundled.

## Design notes

* Earlier prototypes used a capture, stream and clip path with separate recognition providers. The old silence check was worth keeping. Direct ALSA removes disk clips and Icecast from the critical path.
* The recognition loop can run while the paginated catalog loads.
* [now-playing](https://github.com/schuettc/now-playing) uses Sonos source detection, a richer catalog, track predictions and learned matches. This first version avoids auto-scrobbling a predicted track. [Now Spinning](https://concerts.morperhaus.org/how-it-works/now-spinning) inspired direct wired capture, local fingerprints and gap detection. [VinylPi64](https://github.com/simontrost/VinylPi64) and [record-pi](https://github.com/allaboutduncan/record-pi) illustrate separate displays. A browser or a future small screen can consume the same JSON here.
