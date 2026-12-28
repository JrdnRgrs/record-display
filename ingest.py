"""One active keep-alive upload connection. No audio on disk."""

import hmac
import threading
import time

import numpy as np

FRAME = 48000 * 2 * 2
# Low pass before decimating by three. Carry filter history across frames.
n = np.arange(-48, 49)
taps = np.sinc(n * 0.30) * np.hamming(len(n))
taps /= taps.sum()


class Input:
    def __init__(self, listener, token, tap=None):
        self.listener = listener
        self.tap = tap
        self.token = "Bearer " + token
        self.lock = threading.Lock()
        self.owner = None
        self.reset()

    def reset(self):
        self.owner = None
        self.tail = np.zeros(len(taps) - 1)
        self.listener.disconnect()

    def receive(self, request):
        if not hmac.compare_digest(
            request.headers.get("Authorization", "").encode(), self.token.encode()
        ):
            return request.send_error(401)
        if request.headers.get("Transfer-Encoding") or request.headers.get_all(
            "Content-Length"
        ) not in (["0"], [str(FRAME)]):
            return request.send_error(400)
        size = int(request.headers["Content-Length"])
        data = request.rfile.read(size)
        if len(data) != size:
            return request.send_error(400)
        with self.lock:
            self.expire()
            if self.owner is not None and self.owner is not request:
                return request.send_error(409)
            self.owner = request
            self.last = time.monotonic()
            data = data or bytes(FRAME)
            if self.tap:
                self.tap.feed(data)
            stereo = np.frombuffer(data, dtype="<i2").reshape(-1, 2)
            mono = np.concatenate((self.tail, stereo.mean(axis=1)))
            self.tail = mono[1 - len(taps) :].copy()
            pcm = np.convolve(mono, taps, "valid")[::3].round().clip(-32768, 32767)
            self.listener.feed(pcm.astype("<i2").tobytes())
        request.send_response(204)
        request.end_headers()

    def expire(self):
        if self.owner is not None and time.monotonic() - self.last > 5:
            self.reset()

    def maintain(self):
        while True:
            with self.lock:
                self.expire()
                self.listener.flush_pending()
            time.sleep(1)
