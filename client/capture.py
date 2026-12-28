"""Capture Pi. Only Python's standard library and arecord are required."""

import http.client
import os
import queue
import subprocess
import threading
import time
from urllib.parse import urlsplit

FRAME = 48000 * 2 * 2
WAITING = 12  # seconds of audio kept in memory while uploads are slow


def payload(frame):
    # Never suppress a frame with a peak above -60 dBFS on either channel.
    if os.getenv("CONTINUOUS") == "1":
        return frame
    samples = memoryview(frame).cast("h")
    return frame if max(samples) > 32 or min(samples) < -32 else b""


def record(pipe, frames):
    """Keep reading while an upload waits. An unread recording loses audio."""
    while True:
        try:
            frame = pipe.read(FRAME)
        except (OSError, ValueError):  # closed after a failed upload
            frame = b""
        if len(frame) != FRAME:
            return frames.put(frame)
        if frames.qsize() < WAITING:
            frames.put(frame)
        else:
            print("Uploads too slow, lost one second")


def stream(pipe, conn, token):
    # A new queue per connection, so old audio is never sent after a reconnect.
    frames = queue.SimpleQueue()
    threading.Thread(target=record, args=(pipe, frames), daemon=True).start()
    count = 0
    while True:
        frame = frames.get()
        if len(frame) != FRAME:
            raise OSError("short ALSA read")
        body = payload(frame)
        conn.request(
            "POST",
            "/api/audio",
            body,
            {
                "Authorization": "Bearer " + token,
                "Content-Type": "application/octet-stream",
            },
        )
        response = conn.getresponse()
        if response.status != 204:
            raise OSError(f"server returned HTTP {response.status}")
        response.read()
        if not count:
            print("Capture connected")
        count += 1


def main():
    url = urlsplit(os.environ["SERVER_URL"])
    token = os.environ["CAPTURE_TOKEN"]
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.path.strip("/")
        or not token
    ):
        raise SystemExit("Configure SERVER_URL and CAPTURE_TOKEN")
    transport = (
        http.client.HTTPSConnection
        if url.scheme == "https"
        else http.client.HTTPConnection
    )
    device = os.getenv("DEVICE", "plughw:CARD=CODEC,DEV=0")
    while True:
        conn = transport(url.hostname, url.port, timeout=4)
        try:
            with subprocess.Popen(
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
                    "48000",
                    "-c",
                    "2",
                    # The default is half a second. The UCA202 grants two of
                    # these four.
                    "--buffer-time=4000000",
                    "--period-time=125000",
                ],
                stdout=subprocess.PIPE,
            ) as proc:
                try:
                    stream(proc.stdout, conn, token)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
        except (OSError, http.client.HTTPException) as exc:
            print(f"Capture interrupted ({exc}), retrying in 5s")
        finally:
            conn.close()
        time.sleep(5)


if __name__ == "__main__":
    main()
