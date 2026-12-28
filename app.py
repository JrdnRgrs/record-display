import argparse
import hashlib
import json
import logging
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import services
import stats
from listener import History, Listener, level


def config():
    file = services.ROOT / ".env"
    if file.exists():
        for line in file.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


def server(listener, host, port, source=None, tap=None):
    html = (services.ROOT / "index.html").read_bytes()
    # Open displays compare this and reload themselves after an update.
    revision = hashlib.sha256(html).hexdigest()[:12]
    html = html.replace(b"{{revision}}", revision.encode())

    stats_html = (services.ROOT / "stats.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 6

        def do_POST(self):
            if source is None or self.path != "/api/audio":
                return self.send_error(404)
            source.receive(self)

        def finish(self):
            if source:
                with source.lock:
                    if source.owner is self:
                        source.reset()
            super().finish()

        def do_GET(self):
            if self.path in ("/", "/status"):
                data, mime = html, "text/html"
            elif self.path == "/stats":
                data, mime = stats_html, "text/html"
            elif self.path == "/api/stats":
                found = stats.summary(listener.history.all(), os.getenv("DISCOGS_USER"))
                data, mime = json.dumps(found).encode(), "application/json"
            elif self.path == "/api/now":
                snapshot = dict(
                    listener.snapshot,
                    collection_synced_at=listener.last_sync,
                    revision=revision,
                    # Cast devices may not share the server's time zone.
                    now=int(time.time()),
                    utc_offset=time.localtime().tm_gmtoff,
                )
                if snapshot.get("play_id"):
                    snapshot["play_status"] = listener.history.status(
                        snapshot["play_id"]
                    )
                if listener.sync_status != "off":
                    snapshot["collection"] = listener.sync_status
                data, mime = json.dumps(snapshot).encode(), "application/json"
            elif self.path == "/api/records":
                data, mime = (
                    json.dumps(listener.history.records()).encode(),
                    "application/json",
                )
            elif self.path == "/api/history":
                data, mime = (
                    json.dumps(listener.history.recent()).encode(),
                    "application/json",
                )
            elif self.path == "/listen.wav" and tap:
                return tap.serve(self)
            else:
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer((host, port), Handler)


def capture(device):
    return subprocess.Popen(
        [
            "arecord",
            "-q",
            "-D",
            device,
            "-t",
            "raw",
            "-f",
            "S16_LE",
            "-r",
            "16000",
            "-c",
            "1",
        ],
        stdout=subprocess.PIPE,
    )


def identify(pcm, user):
    song = services.recognize(pcm)
    if not song:
        print("No match")
        return
    if user:
        try:
            song = services.resolve(song, services.catalog(user))
        except Exception as exc:
            print(f"Discogs lookup failed ({exc}). Showing Shazam metadata.")
    else:
        print("Discogs disabled. Set DISCOGS_USER in .env to match your collection.")
    print(song)


def main():
    config()
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode",
        choices=[
            "serve",
            "run",
            "meter",
            "identify",
            "demo",
            "auth",
            "sync",
            "test-lastfm",
        ],
    )
    parser.add_argument(
        "--file", type=Path, help="local file for identify only (requires ffmpeg)"
    )
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8080")))
    args = parser.parse_args()
    device = os.getenv("DEVICE", "plughw:CARD=CODEC,DEV=0")
    user = os.getenv("DISCOGS_USER")
    if args.mode == "auth":
        return services.authorize()
    if args.mode == "test-lastfm":
        for field in ("LASTFM_KEY", "LASTFM_SECRET", "LASTFM_SESSION"):
            if not os.getenv(field):
                parser.error(f"Set {field} in .env")
        song = dict(
            artist="Marvin Gaye", title="What's Going On", album="What's Going On"
        )
        try:
            result = services.report(song)
        except (OSError, ValueError) as exc:
            parser.error(f"Last.fm request failed: {exc}")
        status = result.get("nowplaying", {}).get("ignoredMessage", {})
        if str(status.get("code")) != "0":
            parser.error(f"Last.fm did not confirm Now Playing: {status}")
        print(
            "Last.fm accepted Now Playing for Marvin Gaye - What's Going On. No scrobble sent."
        )
        return
    if args.mode == "sync":
        if not user:
            parser.error("Set DISCOGS_USER in .env")
        print(
            services.release_count(services.catalog(user, force=True)), "vinyl releases"
        )
        return
    if args.mode == "identify" and args.file:
        pcm = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(args.file),
                "-t",
                "12",
                "-ar",
                "16000",
                "-ac",
                "1",
                "-f",
                "s16le",
                "-",
            ]
        )
        identify(pcm, user)
        return
    if args.mode == "demo":
        demo = Listener(History(":memory:"))
        demo.snapshot = dict(
            state="Playing",
            db=-21,
            collection="preview",
            lastfm=False,
            confirmations=2,
            credit=100,
            threshold=161,
            song=dict(
                title="Robot Stop",
                artist="King Gizzard & the Lizard Wizard",
                album="Nonagon Infinity",
                year=2016,
                art="",
            ),
            record=dict(
                artist="King Gizzard & the Lizard Wizard",
                album="Nonagon Infinity",
                art="",
                side="A",
                index=0,
                playing=True,
                tracks=[
                    dict(title="Robot Stop", seconds=322),
                    dict(title="Big Fig Wasp", seconds=295),
                    dict(title="Gamma Knife", seconds=261),
                    dict(title="People-Vultures", seconds=285),
                ],
            ),
        )
        print(f"Demo at http://127.0.0.1:{args.port}", flush=True)
        return server(demo, "127.0.0.1", args.port).serve_forever()
    if args.mode != "meter" and not services.HELPER.is_file():
        parser.error("Build bin/fingerprint first. See README.md")
    if args.mode in ("run", "serve"):
        logging.basicConfig(
            level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
        )
        enabled = all(
            os.getenv(k) for k in ("LASTFM_KEY", "LASTFM_SECRET", "LASTFM_SESSION")
        )
        listener = Listener(
            History(os.getenv("DATABASE", "plays.sqlite")),
            float(os.getenv("GATE_DB", "-48")),
            enabled,
        )
        listener.lookup_tracks = True
        source = tap = None
        if args.mode == "serve":
            from ingest import Input
            from stream import Tap

            token = os.getenv("CAPTURE_TOKEN", "")
            if len(token) < 32 or not token.isascii() or not token.isalnum():
                parser.error(
                    "Set CAPTURE_TOKEN to at least 32 random alphanumeric characters"
                )
            tap = Tap()
            source = Input(listener, token, tap)
        http = server(listener, os.getenv("HOST", "0.0.0.0"), args.port, source, tap)
        if user:
            threading.Thread(target=listener.sync, args=(user,), daemon=True).start()
        if source:
            threading.Thread(target=source.maintain, daemon=True).start()
            import home

            home.start(listener)
            print(f"Waiting for capture on port {args.port}", flush=True)
            return http.serve_forever()
        threading.Thread(target=http.serve_forever, daemon=True).start()
    with capture(device) as proc:
        try:
            if args.mode == "identify":
                pcm = proc.stdout.read(384000)
                if len(pcm) != 384000:
                    raise RuntimeError("Short capture. Check arecord -l and DEVICE")
                identify(pcm, user)
                return
            while True:
                pcm = proc.stdout.read(32000)
                if len(pcm) != 32000:
                    raise RuntimeError("Capture stopped. Check arecord -l and DEVICE")
                if args.mode == "meter":
                    print(f"{level(pcm):5.1f} dBFS", flush=True)
                else:
                    listener.feed(pcm)
        finally:
            if proc.poll() is None:
                proc.terminate()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
