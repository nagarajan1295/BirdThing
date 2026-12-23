#!/usr/bin/env python3
"""House Party agent. Runs (as root) on every machine that owns a Bluetooth
speaker: one radio per speaker is what keeps the audio clean.

While snapserver (on the Mac mini) is playing, connect this machine's speakers
(/opt/party/speakers.json) and run one snapclient for each. After IDLE_S of
silence, stop them and drop the links so the speakers are free again.

A small LAN-only HTTP API (:1791) lets the control page scan, pair and forget.

Env: PARTY_SERVER  snapserver host (default 127.0.0.1)
     PARTY_PAUSE   units to stop while a party plays
"""
import json, os, re, socket, subprocess, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import dbus

CONF = "/opt/party/speakers.json"
SERVER = os.environ.get("PARTY_SERVER", "127.0.0.1")
RPC = f"http://{SERVER}:1780/jsonrpc"
IDLE_S = 600      # reconnecting can shift a speaker's own delay, so hold links between songs
RETRY_S = 20
PAUSE_UNITS = os.environ.get("PARTY_PAUSE", "").split()
API_PORT = 1791
ADAPTER = "/org/bluez/hci0"
NAME_OK = re.compile(r"echo|alexa|google|nest|home|speaker", re.I)
MAC_OK = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")

LOCK = threading.Lock()      # guards speakers.json
SCAN = {"running": False, "found": {}, "message": ""}
STATE = {"playing": False}


def log(msg):
    print(msg, flush=True)


def bus():
    # one private connection per call site: dbus-python is not thread safe
    return dbus.SystemBus(private=True)


def objects(b):
    om = dbus.Interface(b.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
    return om.GetManagedObjects()


def dev_path(mac):
    return ADAPTER + "/dev_" + mac.replace(":", "_")


def device(b, mac, iface="org.bluez.Device1"):
    return dbus.Interface(b.get_object("org.bluez", dev_path(mac)), iface)


def speakers():
    try:
        return json.load(open(CONF))
    except Exception:
        return {}


def save(data):
    with open(CONF + ".tmp", "w") as f:
        json.dump(data, f, indent=1)
    os.replace(CONF + ".tmp", CONF)


def playing():
    body = json.dumps({"id": 1, "jsonrpc": "2.0", "method": "Server.GetStatus"}).encode()
    req = urllib.request.Request(RPC, body, {"Content-Type": "application/json"})
    try:
        r = json.load(urllib.request.urlopen(req, timeout=8))
        return any(s["status"] == "playing" for s in r["result"]["server"]["streams"])
    except Exception:
        return False


def pcm_ready(b, mac):
    tag = "dev_" + mac.replace(":", "_") + "/a2dpsrc"
    try:
        obj = b.get_object("org.bluealsa", "/org/bluealsa")
        try:    # BlueALSA >= 4.1
            paths = dbus.Interface(obj, "org.freedesktop.DBus.ObjectManager").GetManagedObjects()
        except dbus.DBusException:   # 4.0 (bookworm)
            paths = dbus.Interface(obj, "org.bluealsa.Manager1").GetPCMs()
    except dbus.DBusException:
        return False
    return any(tag in str(p) for p in paths)


def unit(mac):
    return "party-client@" + mac.replace(":", "") + ".service"


def systemctl(*args):
    return subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=20).stdout.strip()


# ---------------------------------------------------------------- play loop
def play_loop():
    b = bus()
    last_play, ours, next_try, paused = 0.0, set(), {}, False
    for u in PAUSE_UNITS:          # never leave them stopped across a restart
        systemctl("start", u)
    while True:
        try:
            spk = {m: s for m, s in speakers().items() if s.get("enabled", True)}
            STATE["playing"] = playing()
            if STATE["playing"] and spk:
                last_play = time.time()
                if PAUSE_UNITS and not paused:
                    for u in PAUSE_UNITS:
                        systemctl("stop", u)
                    paused = True
                objs = objects(b)
                for mac, s in spk.items():
                    info = objs.get(dev_path(mac), {}).get("org.bluez.Device1")
                    if not info or not info.get("Paired"):
                        continue          # forgotten by BlueZ: needs pairing again
                    if not info.get("Connected"):
                        if time.time() >= next_try.get(mac, 0):
                            next_try[mac] = time.time() + RETRY_S
                            try:
                                device(b, mac).Connect(timeout=25)
                                ours.add(mac)
                                log(f"connected {s['name']}")
                            except dbus.DBusException as e:
                                log(f"connect {s['name']} failed: {e.get_dbus_message()}")
                        continue
                    ours.add(mac)
                    if systemctl("is-active", unit(mac)) != "active" and pcm_ready(b, mac):
                        systemctl("reset-failed", unit(mac))
                        systemctl("start", unit(mac))
                        log(f"client up {s['name']}")
            elif last_play and time.time() - last_play > IDLE_S:
                for mac in set(spk) | ours:
                    systemctl("stop", unit(mac))
                for mac in ours:
                    try:
                        device(b, mac).Disconnect()
                    except dbus.DBusException:
                        pass
                for u in PAUSE_UNITS:
                    systemctl("start", u)
                log(f"idle: released {len(ours)} speaker(s)")
                last_play, paused = 0.0, False
                ours.clear()
        except Exception as e:      # keep the loop alive through bluetoothd restarts
            log(f"loop error: {e}")
            time.sleep(5)
            b = bus()
        time.sleep(2)


# ---------------------------------------------------------------- pairing
def scan(seconds):
    b = bus()
    adapter = dbus.Interface(b.get_object("org.bluez", ADAPTER), "org.bluez.Adapter1")
    try:
        adapter.SetDiscoveryFilter({"Transport": dbus.String("bredr")})
        adapter.StartDiscovery()
        end = time.time() + seconds
        while time.time() < end:
            for path, ifs in objects(b).items():
                p = ifs.get("org.bluez.Device1")
                if not p or "RSSI" not in p or p.get("Paired"):
                    continue
                name = str(p.get("Name", ""))
                # Audio/Video class only: speakers also advertise a same-named LE beacon
                audio = (int(p.get("Class", 0)) >> 8) & 0x1F == 0x04
                if audio and NAME_OK.search(name):     # never list a neighbour's random device
                    SCAN["found"][str(p["Address"])] = {"name": name, "rssi": int(p["RSSI"])}
            time.sleep(1)
        adapter.StopDiscovery()
    except dbus.DBusException as e:
        SCAN["message"] = f"scan failed: {e.get_dbus_message()}"
    finally:
        SCAN["running"] = False
        b.close()


def pair(mac):
    b = bus()
    props = dbus.Interface(b.get_object("org.bluez", ADAPTER), "org.freedesktop.DBus.Properties")
    # a non-bondable adapter "pairs" without storing a key and is refused later
    props.Set("org.bluez.Adapter1", "PairableTimeout", dbus.UInt32(0))
    props.Set("org.bluez.Adapter1", "Pairable", dbus.Boolean(True))
    name = SCAN["found"].get(mac, {}).get("name", mac)
    d = device(b, mac)
    d.Pair(timeout=60)
    device(b, mac, "org.freedesktop.DBus.Properties").Set("org.bluez.Device1", "Trusted", dbus.Boolean(True))
    try:
        d.Connect(timeout=30)
        time.sleep(3)
        d.Disconnect()
    except dbus.DBusException as e:
        log(f"paired {name}, test connect failed: {e.get_dbus_message()}")
    with LOCK:
        data = speakers()
        data[mac] = {"name": name, "paired_at": time.strftime("%Y-%m-%d %H:%M"), "enabled": True}
        save(data)
    SCAN["found"].pop(mac, None)
    log(f"paired {name} {mac}")


def forget(mac):
    b = bus()
    systemctl("stop", unit(mac))
    try:
        dbus.Interface(b.get_object("org.bluez", ADAPTER), "org.bluez.Adapter1").RemoveDevice(
            dbus.ObjectPath(dev_path(mac)))
    except dbus.DBusException:
        pass
    with LOCK:
        data = speakers()
        data.pop(mac, None)
        save(data)


def enable(mac, on):
    with LOCK:
        data = speakers()
        if mac not in data:
            return
        data[mac]["enabled"] = on
        save(data)
    if not on:
        systemctl("stop", unit(mac))
        b = bus()
        try:
            device(b, mac).Disconnect()
        except dbus.DBusException:
            pass
        b.close()


def status():
    b = bus()
    objs = objects(b)
    out = {}
    for mac, s in speakers().items():
        info = objs.get(dev_path(mac), {}).get("org.bluez.Device1", {})
        out[mac] = {"name": s.get("name", mac), "enabled": s.get("enabled", True),
                    "paired": bool(info.get("Paired")), "connected": bool(info.get("Connected")),
                    "playing": systemctl("is-active", unit(mac)) == "active"}
    b.close()
    return {"host": socket.gethostname(), "speakers": out, "scan": SCAN}


class Api(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(200, status()) if self.path == "/state" else self.reply(404, {})

    def do_POST(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        # a browser page from another site cannot set this header without CORS approval
        if self.headers.get("X-Party") != "1":
            return self.reply(403, {"error": "forbidden"})
        try:
            if url.path == "/scan":
                if not SCAN["running"]:
                    SCAN.update(running=True, found={}, message="")
                    threading.Thread(target=scan, args=(min(int(q.get("seconds", 45)), 120),),
                                     daemon=True).start()
                return self.reply(200, {"ok": True})
            mac = q.get("mac", "").upper()
            if not MAC_OK.match(mac):
                return self.reply(400, {"error": "bad mac"})
            if url.path == "/pair":
                if mac not in SCAN["found"]:
                    return self.reply(400, {"error": "scan first"})
                pair(mac)
            elif url.path == "/enable":
                enable(mac, q.get("on") == "1")
            elif url.path == "/forget":
                forget(mac)
            else:
                return self.reply(404, {})
            self.reply(200, {"ok": True})
        except dbus.DBusException as e:
            self.reply(500, {"error": e.get_dbus_message()})


if __name__ == "__main__":
    try:        # libdbus needs this before connections are used from several threads
        from dbus.mainloop.glib import threads_init
        threads_init()
    except ImportError:
        pass
    log(f"agent start, snapserver {SERVER}")
    threading.Thread(target=play_loop, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", API_PORT), Api).serve_forever()
