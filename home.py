"""Home Assistant link. Publishes the turntable over MQTT and offers one switch
per screen that shows the display and one per speaker that plays the record. Home
Assistant creates every entity from the discovery message below, so nothing is set
up by hand over there.
"""

import json
import logging
import os
import re
import socket
import struct
import threading
import time
from urllib.parse import urljoin

ROOT = "record-display"
DISCOVERY = "homeassistant/device/record_display/config"
RESTING = ("Standby", "Capture offline", "Starting", "Down")
DASHCAST = "84912283"
PLAYER = "CC1AD845"  # Google's default media player
NOTHING = (None, "", "E8C28D3C")  # no app, or the ambient screen
CHECK_SECONDS = 10
SILENT_SECONDS = 60  # between attempts while a device does not answer


def slug(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def screens_from(text):
    """Parse "Nest Hub=192.0.2.3,Living Room TV=192.0.2.2"."""
    pairs = (item.split("=", 1) for item in text.split(",") if "=" in item)
    return [(name.strip(), host.strip()) for name, host in pairs]


def names_from(text):
    return [item.strip() for item in text.split(",") if item.strip()]


def find(hosts, timeout=1.5):
    """Ask the devices themselves for their names and ports. A speaker group has
    no fixed address, one of its members answers for it on a changing port.
    Multicast does not reach this container, but direct questions do."""
    from zeroconf import DNSIncoming, DNSService, DNSText

    question = (
        struct.pack(">6H", 1, 0, 1, 0, 0, 0)
        + b"\x0b_googlecast\x04_tcp\x05local\x00"
        + struct.pack(">2H", 12, 1)
    )
    ports, titles, found = {}, {}, {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for host in hosts:
            sock.sendto(question, (host, 5353))
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            sock.settimeout(left)
            try:
                data, (host, _) = sock.recvfrom(9000)
            except socket.timeout:
                break
            if host not in hosts:
                continue
            answers = DNSIncoming(data).answers
            for row in answers() if callable(answers) else answers:
                if isinstance(row, DNSService):
                    ports[row.name] = (host, row.port)
                elif isinstance(row, DNSText):
                    text, at = row.text, 0
                    while at < len(text):
                        size = text[at]
                        entry = text[at + 1 : at + 1 + size]
                        at += 1 + size
                        if entry.startswith(b"fn="):
                            titles[row.name] = entry[3:].decode("utf-8", "replace")
    for service, title in titles.items():
        if service in ports:
            found[title] = ports[service]
    return found


def short(text):
    """Home Assistant shows a state of more than 255 characters as unknown."""
    return text[:254].rstrip() + "\u2026" if text and len(text) > 255 else text


def describe(now):
    """Reduce /api/now to what automations need. No values that tick each second,
    because Home Assistant records every change to its SD card."""
    song, record = now.get("song") or {}, now.get("record") or {}
    state = now.get("state")
    confirmed = bool(song) and now.get("confirmations", 0) >= 2
    if not confirmed and record and not record.get("playing"):
        song = {}  # an unlikely title that the display does not show either
    if state == "Capture offline":
        status = "Offline"
    elif confirmed:
        status = "Playing"
    elif song:
        status = "Identifying"
    elif state in RESTING:
        status = "Idle"
    else:
        status = "Between songs" if record else "Identifying"
    tracks, index = record.get("tracks") or [], record.get("index")
    following = None
    if index is not None and index + 1 < len(tracks):
        following = tracks[index + 1]["title"]
    return dict(
        status=status,
        confirmed=confirmed,
        title=short(song.get("title")),
        artist=short(song.get("artist") or record.get("artist")),
        album=short(record.get("album") or (song.get("album") or "").strip() or None),
        side=record.get("side"),
        track=index + 1 if song and index is not None else None,
        tracks=len(tracks) or None,
        next=short(following),
        in_collection=bool(record.get("release") or song.get("release")),
        last_fm=now.get("play_status") if confirmed else None,
    )


def cover(now):
    art = (now.get("record") or {}).get("art") or now.get("cover") or ""
    return art if art.startswith("https://") else ""


def discovery(screens, speakers=()):
    def item(platform, key, name, **extra):
        return dict(
            extra, platform=platform, name=name, unique_id=f"record_display_{key}"
        )

    def text(key, name, icon, field=None):
        # "None" is how an MQTT sensor is told that it has no value.
        field = field or key
        return item(
            "sensor",
            key,
            name,
            icon=icon,
            value_template="{{ value_json.%s or 'None' }}" % field,
        )

    parts = dict(
        status=item(
            "sensor",
            "status",
            "Status",
            icon="mdi:record-player",
            device_class="enum",
            options=["Playing", "Identifying", "Between songs", "Idle", "Offline"],
            value_template="{{ value_json.status }}",
            json_attributes_topic=f"{ROOT}/state",
        ),
        playing=item(
            "binary_sensor",
            "playing",
            "Playing",
            icon="mdi:music",
            value_template="{{ 'ON' if value_json.status in "
            "['Playing', 'Identifying', 'Between songs'] else 'OFF' }}",
        ),
        # Only confirmed songs, so an automation never acts on a guess.
        song=item(
            "sensor",
            "song",
            "Song",
            icon="mdi:music-note",
            value_template="{{ value_json.title if value_json.confirmed else 'None' }}",
        ),
        artist=text("artist", "Artist", "mdi:account-music"),
        album=text("album", "Album", "mdi:album"),
        next=text("next", "Next song", "mdi:skip-next"),
        last_play=item(
            "sensor",
            "last_play",
            "Last saved play",
            icon="mdi:history",
            state_topic=f"{ROOT}/last_play",
            value_template="{{ value_json.name }}",
            json_attributes_topic=f"{ROOT}/last_play",
        ),
        cover=item("image", "cover", "Cover", url_topic=f"{ROOT}/cover"),
    )
    for name in screens:
        key = slug(name)
        parts[f"screen_{key}"] = item(
            "switch",
            f"screen_{key}",
            f"Show on {name}",
            icon="mdi:cast",
            state_topic=f"{ROOT}/screen/{key}/state",
            command_topic=f"{ROOT}/screen/{key}/set",
        )
    for name in speakers:
        key = slug(name)
        parts[f"speaker_{key}"] = item(
            "switch",
            f"speaker_{key}",
            f"Play on {name}",
            icon="mdi:speaker-wireless",
            state_topic=f"{ROOT}/speaker/{key}/state",
            command_topic=f"{ROOT}/speaker/{key}/set",
        )
    return dict(
        device=dict(
            identifiers=["record_display"],
            name="Turntable",
            manufacturer="Record Display",
        ),
        origin=dict(name="record-display"),
        state_topic=f"{ROOT}/state",
        availability_topic=f"{ROOT}/availability",
        components=parts,
    )


class Device:
    """The few cast operations a screen needs. One connection is opened when it is
    first needed and kept until release(), because small devices should not have to
    accept a new one for every check."""

    cast = None

    def __init__(self, name, host):
        self.name, self.host = name, host

    def address(self):
        return self.host, 8009

    def _answers(self):
        """Ask for a new status, so that nothing is decided on an old one."""
        client, heard = self.cast.socket_client, threading.Event()
        if client.is_stopped or not client.is_connected:
            return False
        try:
            client.receiver_controller.update_status(lambda _: heard.set())
        except Exception:
            return False
        return heard.wait(5)

    def _use(self, action):
        import pychromecast

        if self.cast and not self._answers():
            self.release()
        try:
            if not self.cast:
                self.cast = pychromecast.get_chromecast_from_host(
                    (*self.address(), None, self.name, self.name), tries=1, timeout=8
                )
                self.cast.wait(timeout=10)
                if self.cast.status is None:
                    raise TimeoutError("no answer")
            return action(self.cast)
        except Exception:
            self.release()
            raise

    def release(self):
        cast, self.cast = self.cast, None
        if cast:
            cast.disconnect(timeout=3)

    def check(self):
        """What it is doing: ours, free or busy with something else."""

        def action(cast):
            if cast.app_id == DASHCAST:
                return "ours"
            return "free" if cast.app_id in NOTHING else "busy"

        return self._use(action)

    def dropped(self, state, age):
        """Google TV closes every cast page ten minutes after it opened. Any other
        time, someone closed it, so leave it closed."""
        return state == "free" and 570 <= age <= 660

    def close(self):
        """Leave the screen alone when it is showing something else."""

        def action(cast):
            if cast.app_id == DASHCAST:
                cast.quit_app()
                time.sleep(1)

        self._use(action)

    def open(self, url):
        from pychromecast.controllers.dashcast import DashCastController

        def action(cast):
            if cast.app_id == DASHCAST:
                # Once DashCast shows a page it ignores requests for another.
                cast.quit_app()
                time.sleep(3)
            dash = DashCastController()
            cast.register_handler(dash)
            dash.load_url(url, force=True)
            for _ in range(15):
                time.sleep(1)
                if cast.app_id == DASHCAST:
                    time.sleep(2)  # let the page request go out
                    return True
            return False

        return self._use(action)


class Speaker(Device):
    """A speaker or speaker group that plays the live stream."""

    def __init__(self, name, hosts):
        self.name, self.hosts = name, hosts

    def address(self):
        found = find(self.hosts)
        if self.name not in found:
            raise LookupError(self.name)
        return found[self.name]

    def _state(self, cast):
        if cast.app_id in NOTHING:
            return "free"
        if cast.app_id != PLAYER:
            return "busy"
        media, heard = cast.media_controller, threading.Event()
        media.update_status(callback_function_param=lambda _: heard.set())
        heard.wait(5)
        status = media.status
        if status.player_state == "IDLE" and status.idle_reason in ("ERROR", "FINISHED"):
            return "ended"
        if not (status.content_id or "").endswith("/listen.wav"):
            return "busy" if status.content_id else "free"
        return "free" if status.player_state == "IDLE" else "ours"

    def check(self):
        return self._use(self._state)

    def dropped(self, state, age):
        return state == "ended" and age >= 30

    def close(self):
        def action(cast):
            if self._state(cast) in ("ours", "ended"):
                cast.quit_app()
                time.sleep(1)

        self._use(action)

    def open(self, url):
        def action(cast):
            media = cast.media_controller
            for _ in range(2):
                media.play_media(
                    url, "audio/wav", title="Turntable", stream_type="LIVE"
                )
                for second in range(15):
                    time.sleep(1)
                    if media.status.player_state == "PLAYING":
                        return True
                    if second >= 4 and cast.app_id != PLAYER:
                        # A group closes at once when a member, such as the Hub,
                        # was showing something. The next attempt works.
                        break
            return False

        return self._use(action)


class Screen:
    """Keep the display or the music on one device until it is no longer wanted."""

    def __init__(self, device, url, resting_for, idle_seconds, clock=time.monotonic):
        self.device, self.url, self.clock = device, url, clock
        self.resting_for, self.idle_seconds = resting_for, idle_seconds
        self.on = False
        self.reported = False  # answers a tap at once, before the cast finishes
        self.opened = 0
        self.request = None
        self.resume = False  # it was on before a server restart
        self.silent = None  # since when the device has not answered
        self.wake = threading.Event()

    def ask(self, on):
        self.request = self.reported = on
        self.wake.set()

    def was_on(self):
        """Look at the device once. Any other device is left alone after a restart."""
        if not self.on and self.request is None:
            self.resume = self.reported = True
            self.wake.set()

    def adopt(self):
        """After a server restart, carry on with a page that is still showing."""
        if self.device.check() == "ours":
            self.on, self.opened = True, self.clock()

    def show(self):
        self.on = self.device.open(self.url)
        self.opened = self.clock()
        logging.info("Screen %r %s", self.device.name, "on" if self.on else "failed")

    def hide(self, reason):
        self.device.close()
        self.on = False
        logging.info("Screen %r off (%s)", self.device.name, reason)

    def step(self):
        request, self.request = self.request, None
        if request is not None:
            return self.show() if request else self.hide("switched off")
        if not self.on:
            return
        state, age = self.device.check(), self.clock() - self.opened
        if state == "ours":
            if min(age, self.resting_for()) >= self.idle_seconds:
                self.hide("no music")
        elif self.device.dropped(state, age) and self.resting_for() < 60:
            logging.info("Screen %r stopped during a record", self.device.name)
            self.show()
        else:
            self.on = False
            logging.info("Screen %r was closed or is in use", self.device.name)

    def attempt(self):
        """One round of work. Logs when the device goes silent and when it is back,
        to compare with other trouble on the network."""
        asked, used = self.request is not None, self.on or self.resume
        try:
            if self.resume:
                self.resume = False
                self.adopt()
            self.step()
        except Exception as exc:
            if self.silent is None or asked:
                logging.warning(
                    "Screen %r unreachable (%s)", self.device.name, type(exc).__name__
                )
            if self.silent is None:
                self.silent = self.clock()
            if self.on and self.resting_for() >= self.idle_seconds:
                self.on = False
                logging.info("Screen %r given up, no music", self.device.name)
        else:
            if self.silent is not None and (asked or used):
                logging.info(
                    "Screen %r answers again after %ds",
                    self.device.name,
                    self.clock() - self.silent,
                )
                self.silent = None

    def run(self):
        while True:
            self.attempt()
            if self.request is None and not self.resume:
                self.reported = self.on
                if not self.on:
                    self.device.release()
                pause = CHECK_SECONDS if self.silent is None else SILENT_SECONDS
                self.wake.wait(pause if self.on else None)
            self.wake.clear()


class Home:
    def __init__(
        self,
        listener,
        client,
        screens=(),
        url="",
        idle_minutes=15,
        speakers=(),
        speaker_hosts=(),
    ):
        self.listener, self.client = listener, client
        self.sent = {}
        self.subscribed = False
        self.rested = time.monotonic()
        idle = idle_minutes * 60
        self.screens = {
            f"screen/{slug(name)}": Screen(
                Device(name, host), url, self.resting_for, idle
            )
            for name, host in screens
        }
        for name in speakers:
            self.screens[f"speaker/{slug(name)}"] = Screen(
                Speaker(name, speaker_hosts),
                urljoin(url, "listen.wav"),
                self.resting_for,
                idle,
            )
        self.names = [name for name, _ in screens], list(speakers)
        client.will_set(f"{ROOT}/availability", "offline", qos=1, retain=True)
        client.on_connect = self.connected
        client.on_message = self.message

    def resting_for(self):
        return time.monotonic() - self.rested

    def connected(self, client, userdata, flags, code):
        if code:
            return logging.warning("MQTT refused the connection (code %s)", code)
        logging.info("MQTT connected")
        self.sent.clear()
        self.publish_raw(DISCOVERY, json.dumps(discovery(*self.names)))
        self.publish_raw(f"{ROOT}/availability", "online")
        # The broker still holds the switch states from before a restart. Ask for them
        # before update() publishes new ones.
        client.subscribe(
            [
                (f"{ROOT}/{kind}/+/{last}", 1)
                for kind in ("screen", "speaker")
                for last in ("set", "state")
            ]
        )
        self.subscribed = True

    def message(self, client, userdata, message):
        screen = self.screens.get("/".join(message.topic.split("/")[1:-1]))
        if message.topic.endswith("/state"):
            # Only the retained state is from before, the rest are our own messages.
            if screen and message.retain and message.payload == b"ON":
                screen.was_on()
            return
        # A retained command is old news. Never cast because of one.
        if screen and not message.retain and message.payload in (b"ON", b"OFF"):
            screen.ask(message.payload == b"ON")

    def publish_raw(self, topic, payload):
        self.client.publish(topic, payload, qos=1, retain=True)

    def publish(self, topic, payload):
        """Send changes only."""
        if self.sent.get(topic) != payload:
            self.sent[topic] = payload
            self.publish_raw(topic, payload)

    def update(self):
        now = dict(self.listener.snapshot)
        if now.get("state") not in RESTING:
            self.rested = time.monotonic()
        if not self.client.is_connected():
            return
        if now.get("play_id"):
            now["play_status"] = self.listener.history.status(now["play_id"])
        self.publish(f"{ROOT}/state", json.dumps(describe(now)))
        if cover(now):
            self.publish(f"{ROOT}/cover", cover(now))
        mark = (now.get("play_id"), now.get("play_status"))
        if self.sent.get("play") != mark:
            self.sent["play"] = mark
            for play in self.listener.history.recent()[:1]:
                saved = {k: play.get(k) for k in ("title", "artist", "album", "status")}
                saved["name"] = short(f"{play['title']} by {play['artist']}")
                self.publish(f"{ROOT}/last_play", json.dumps(saved))
                if f"{ROOT}/cover" not in self.sent and cover(dict(cover=play.get("art"))):
                    self.publish(f"{ROOT}/cover", play["art"])
        for key, screen in self.screens.items() if self.subscribed else ():
            self.publish(f"{ROOT}/{key}/state", "ON" if screen.reported else "OFF")

    def run(self):
        while True:
            try:
                self.update()
            except Exception:
                logging.exception("Home Assistant update failed")
            time.sleep(1)

    def start(self):
        self.client.loop_start()
        for screen in self.screens.values():
            threading.Thread(target=screen.run, daemon=True).start()
        threading.Thread(target=self.run, daemon=True).start()


def start(listener):
    """Do nothing unless MQTT_HOST is set."""
    host = os.getenv("MQTT_HOST")
    if not host:
        return None
    import paho.mqtt.client as mqtt

    logging.getLogger("pychromecast").setLevel(logging.WARNING)
    client = mqtt.Client(client_id="record-display")
    client.username_pw_set(os.getenv("MQTT_USER"), os.getenv("MQTT_PASSWORD"))
    client.reconnect_delay_set(1, 60)
    home = Home(
        listener,
        client,
        screens_from(os.getenv("SCREENS", "")),
        os.getenv("SCREEN_URL", ""),
        float(os.getenv("SCREEN_IDLE_MINUTES") or 15),
        names_from(os.getenv("SPEAKERS", "")),
        names_from(os.getenv("SPEAKER_HOSTS", "")),
    )
    client.connect_async(host, int(os.getenv("MQTT_PORT") or 1883))
    home.start()
    return home
