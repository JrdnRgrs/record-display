"""Exercise a disposable server with no credentials and no external calls."""

import http.client
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path


def probe(port, token):
    with_deadline = time.monotonic() + 15
    while True:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            conn.connect()
            break
        except OSError:
            if time.monotonic() > with_deadline:
                raise
            time.sleep(0.2)

    def request(path, data=None):
        headers = {"Authorization": "Bearer " + token}
        conn.request("GET" if data is None else "POST", path, data, headers)
        res = conn.getresponse()
        body = res.read()
        if res.status != (200 if data is None else 204):
            raise RuntimeError((res.status, body))
        return body

    try:
        page = request("/")
        assert b"html" in page and page == request("/status")
        revision = json.loads(request("/api/now"))["revision"]
        assert revision.encode() in page
        assert json.loads(request("/api/now"))["state"] == "Capture offline"
        request("/api/audio", b"\x00\x04" * 96000)
        assert json.loads(request("/api/now"))["state"] == "Listening"
        for _ in range(3):
            request("/api/audio", b"")
        assert json.loads(request("/api/now"))["state"] == "Standby"
        assert json.loads(request("/api/history")) == []
        assert json.loads(request("/api/records")) == []
        assert b"html" in request("/stats")
        assert json.loads(request("/api/stats"))["plays"] == []
        print("HTTP, stereo ingest, silence and history passed")
    finally:
        conn.close()


def main():
    token = secrets.token_hex(32)
    if "--local" in sys.argv:
        env = dict(
            os.environ,
            CAPTURE_TOKEN=token,
            DISCOGS_USER="",
            LASTFM_SESSION="",
            DATABASE=":memory:",
            HOST="127.0.0.1",
        )
        with subprocess.Popen(
            [sys.executable, "app.py", "serve", "--port", "18673"], env=env
        ) as proc:
            try:
                probe(18673, token)
            finally:
                proc.terminate()
        return
    subprocess.run(["docker", "build", "-t", "record-display:smoke", "."], check=True)
    # Isolate provider access and all state. Send this same probe over stdin.
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network=none",
            "--read-only",
            "--tmpfs",
            "/data:uid=10001,gid=10001",
            "-e",
            "CAPTURE_TOKEN=" + token,
            "record-display:smoke",
            "python3",
            "-",
            "--inside",
        ],
        input=Path(__file__).read_bytes(),
        check=True,
    )


if __name__ == "__main__":
    if "--inside" in sys.argv:
        with subprocess.Popen(["python3", "app.py", "serve"]) as server:
            try:
                probe(8080, os.environ["CAPTURE_TOKEN"])
            finally:
                server.terminate()
    else:
        main()
