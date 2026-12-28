"""Live stereo from the turntable for speakers. Memory only, never on disk."""

from collections import deque
import logging
import queue
import struct
import threading
import time

RATE, BYTES = 48000, 192000  # one second of 16-bit stereo
SILENCE = bytes(BYTES)
CUSHION = 4  # seconds sent ahead, so short Wi-Fi gaps are not heard
LIMIT = 6
# An endless WAV. Its largest possible size is about six hours.
HEADER = struct.pack(
    "<4sI4s4sIHHIIHH4sI",
    b"RIFF", 0xFFFFFFFF, b"WAVE", b"fmt ", 16,
    1, 2, RATE, BYTES, 4, 16, b"data", 0xFFFFFFFF,
)  # fmt: skip


class Tap:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.recent = deque(maxlen=CUSHION)
        self.listeners = set()

    def feed(self, chunk):
        """Called from the capture handler, so it must never wait."""
        with self.lock:
            self.recent.append(chunk)
            for waiting in self.listeners:
                try:
                    waiting.put_nowait(chunk)
                except queue.Full:
                    pass  # a slow speaker only hurts itself

    def join(self):
        with self.lock:
            if len(self.listeners) >= LIMIT:
                return None, []
            waiting = queue.Queue(maxsize=8)
            self.listeners.add(waiting)
            recent = list(self.recent)
        return waiting, [SILENCE] * (CUSHION - len(recent)) + recent

    def leave(self, waiting):
        with self.lock:
            self.listeners.discard(waiting)

    def chunks(self, waiting, start):
        """Follow the clock. Fill lost audio with silence so a speaker does not
        run dry, and skip audio that would push it further behind the record."""
        began, sent = self.clock(), 0
        for chunk in start:
            yield chunk
            sent += 1
        while True:
            try:
                chunk = waiting.get(timeout=0.25)
            except queue.Empty:
                chunk = None
            ahead = sent - (self.clock() - began)
            if chunk is None:
                if ahead >= 1:  # a three second Wi-Fi stall was measured
                    continue
                chunk = SILENCE
            elif ahead > CUSHION + 2:
                continue
            yield chunk
            sent += 1

    def serve(self, request):
        waiting, start = self.join()
        if waiting is None:
            return request.send_error(503)
        who = request.client_address[0]
        logging.info("Listener %s connected", who)
        request.close_connection = True
        try:
            request.send_response(200)
            request.send_header("Content-Type", "audio/wav")
            request.send_header("Cache-Control", "no-store")
            request.send_header("Accept-Ranges", "none")
            request.send_header("Connection", "close")
            request.end_headers()
            request.wfile.write(HEADER)
            for chunk in self.chunks(waiting, start):
                request.wfile.write(chunk)
        except OSError as exc:
            logging.info("Listener %s left (%s)", who, type(exc).__name__)
        finally:
            self.leave(waiting)
