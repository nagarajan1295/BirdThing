"""
Apple Media Service (AMS) consumer - "now playing" over the same BLE link ANCS
uses. Covers whatever iOS shows as now playing (Spotify, Music, podcasts, ...).

Everything here is best-effort: a media failure must never disturb ANCS.
"""

import threading
import time

from gi.repository import GLib
import dbus

BUS_NAME = "org.bluez"
CHRC_IFACE = "org.bluez.GattCharacteristic1"
PROP_IFACE = "org.freedesktop.DBus.Properties"

ENTITY_UPDATE = "2f7cabce-808d-411f-9a0c-bb92ba96c102"

PLAYER, TRACK = 0, 2
# what to subscribe to: [entity, attribute, attribute, ...]
REGISTRATIONS = (
    [TRACK, 0, 1, 2, 3],      # artist, album, title, duration
    [PLAYER, 0, 1],           # app name, playback info
)
TRACK_KEYS = {0: "artist", 1: "album", 2: "title", 3: "duration"}

RETRY_MS = 700
MAX_TRIES = 8


class Media:
    def __init__(self, log):
        self.log = log
        self._lock = threading.Lock()
        self._gen = 0             # bumps on detach so stale retries die
        self._reset()

    def _reset(self):
        self.attached = False
        self.data = {"app": "", "artist": "", "album": "", "title": "",
                     "duration": 0.0}
        self.state = 0            # 0 paused, 1 playing, 2 rewind, 3 fast-fwd
        self.rate = 0.0
        self.elapsed = 0.0
        self.elapsed_at = 0.0

    # -- lifecycle (GLib thread) --
    def attach(self, bus, chrcs):
        path = chrcs.get(ENTITY_UPDATE)
        if path is None:
            self.log("media: phone offers no AMS")
            return
        with self._lock:
            self._reset()
        self._gen += 1
        obj = bus.get_object(BUS_NAME, path)
        chrc = dbus.Interface(obj, CHRC_IFACE)
        # BlueZ's Notifying flag can survive a reconnect while iOS has reset the
        # subscription, so clear it and subscribe for real (same as ANCS).
        try:
            if dbus.Interface(obj, PROP_IFACE).Get(CHRC_IFACE, "Notifying"):
                chrc.StopNotify()
        except Exception as exc:                            # noqa: BLE001
            self.log("media: StopNotify ignored: %s" % exc)
        steps = [lambda ok, err: chrc.StartNotify(reply_handler=ok,
                                                  error_handler=err)]
        for reg in REGISTRATIONS:
            steps.append(lambda ok, err, reg=reg: chrc.WriteValue(
                dbus.Array([dbus.Byte(b) for b in reg], signature="y"),
                {"type": dbus.String("request")},
                reply_handler=ok, error_handler=err))
        self._run(steps, 0, self._gen)

    def _run(self, steps, tries, gen):
        """One ATT operation at a time; retry InProgress."""
        if gen != self._gen:
            return False
        if not steps:
            self.attached = True
            self.log("media: subscribed to now playing")
            return False

        def ok():
            self._run(steps[1:], 0, gen)

        def err(exc):
            if "Already" in str(exc):
                ok()
            elif tries < MAX_TRIES:
                GLib.timeout_add(RETRY_MS, self._run, steps, tries + 1, gen)
            else:
                self.log("media: subscribe failed: %s" % exc)

        try:
            steps[0](ok, err)
        except Exception as exc:                            # noqa: BLE001
            err(exc)
        return False

    def detach(self):
        self._gen += 1
        with self._lock:
            self._reset()

    # -- events --
    def on_update(self, value):
        raw = bytes(value)
        if len(raw) < 3:
            return
        entity, attr = raw[0], raw[1]
        text = raw[3:].decode("utf-8", "replace").strip()
        with self._lock:
            self.attached = True
            if entity == TRACK and attr in TRACK_KEYS:
                key = TRACK_KEYS[attr]
                if key == "duration":
                    self.data[key] = _num(text)
                else:
                    self.data[key] = text
            elif entity == PLAYER and attr == 0:
                self.data["app"] = text
            elif entity == PLAYER and attr == 1:
                parts = (text.split(",") + ["", "", ""])[:3]
                self.state = int(_num(parts[0]))
                self.rate = _num(parts[1])
                self.elapsed = _num(parts[2])
                self.elapsed_at = time.time()

    def snapshot(self):
        with self._lock:
            out = dict(self.data)
            elapsed = self.elapsed
            playing = bool(self.attached and self.state != 0 and out["title"])
            if playing:
                elapsed += (time.time() - self.elapsed_at) * self.rate
            out.update(ok=True, attached=self.attached, playing=playing,
                       elapsed=round(max(0.0, elapsed), 1))
            return out


def _num(text):
    try:
        return float(text)
    except ValueError:
        return 0.0
