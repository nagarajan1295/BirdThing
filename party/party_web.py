#!/usr/bin/env python3
"""House Party control page (Mac mini, :1790): see every speaker, pair new ones,
trim volume and delay, and calibrate sync from a phone recording."""
import json, os, subprocess, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import numpy as np

import calib

PORT = 1790
RPC = "http://127.0.0.1:1780/jsonrpc"
FIFO = "/var/lib/party/calib.fifo"
HERE = os.path.dirname(os.path.abspath(__file__))
# "Room label=host" pairs; each runs party_agent.py on :1791
HOSTS = dict(h.split("=", 1) for h in os.environ.get("PARTY_HOSTS", "Mac mini=127.0.0.1").split(","))
MAIN_STREAM = "party"     # the clicks go into this stream too (fill.py), so nothing reconnects

JOB = {"busy": False, "message": "", "order": [], "latency": {}}


def rpc(method, params=None):
    body = json.dumps({"id": 1, "jsonrpc": "2.0", "method": method, "params": params or {}}).encode()
    req = urllib.request.Request(RPC, body, {"Content-Type": "application/json"})
    reply = json.load(urllib.request.urlopen(req, timeout=8))
    if "error" in reply:
        raise RuntimeError(reply["error"].get("data") or reply["error"].get("message"))
    return reply["result"]


def agent(host, path, post=False, timeout=8):
    req = urllib.request.Request(f"http://{HOSTS[host]}:1791{path}", method="POST" if post else "GET",
                                 headers={"X-Party": "1"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))


def snap():
    server = rpc("Server.GetStatus")["server"]
    clients = {c["id"]: dict(c, group=g["id"]) for g in server["groups"] for c in g["clients"]}
    return server, clients


def client_id(mac):
    return "party-" + mac.replace(":", "")


def state():
    def one(name):
        try:
            return name, agent(name, "/state")
        except Exception as e:
            return name, {"error": str(e)}

    with ThreadPoolExecutor(len(HOSTS)) as pool:
        hosts = dict(pool.map(one, HOSTS))
    server, clients = snap()
    speakers = []
    for host, st in hosts.items():
        for mac, s in st.get("speakers", {}).items():
            c = clients.get(client_id(mac))
            speakers.append(dict(s, mac=mac, host=host, id=client_id(mac),
                                 live=bool(c and c["connected"]),
                                 latency=c["config"]["latency"] if c else 0,
                                 volume=c["config"]["volume"]["percent"] if c else 100))
    return {"speakers": speakers,
            "hosts": {h: {"error": st.get("error"), "scan": st.get("scan", {})} for h, st in hosts.items()},
            "playing": any(s["status"] == "playing" for s in server["streams"]),
            "job": {"busy": JOB["busy"], "message": JOB["message"]}}


# ------------------------------------------------------------ test signals
def to_pcm(mono, rng):
    """16 bit stereo. A whisper of noise keeps snapserver from calling it idle."""
    x = mono * 0.7 + rng.uniform(-3, 3, len(mono)) / 32768
    return np.repeat((np.clip(x, -1, 1) * 32767).astype("<i2"), 2).tobytes()


def feed(out, pcm, t0, sent):
    """Write pcm to the fifo at real-time pace (100 ms ahead)."""
    step = calib.RATE // 50 * 4
    for i in range(0, len(pcm), step):
        out.write(pcm[i:i + step])
        sent += len(pcm[i:i + step])
        ahead = sent / (calib.RATE * 4) - (time.time() - t0)
        if ahead > 0.1:
            time.sleep(ahead - 0.1)
    return sent


def expected_clients():
    return sorted(client_id(s["mac"]) for s in state()["speakers"] if s["enabled"] and s["paired"])


SAVED = "/var/lib/party/volumes.json"     # survives a restart in the middle of a test


def restore_volumes():
    """Put back the volumes a test turned down, even if it never finished."""
    try:
        with open(SAVED) as f:
            for c, vol in json.load(f).items():
                rpc("Client.SetVolume", {"id": c, "volume": vol})
        os.remove(SAVED)
    except FileNotFoundError:
        pass
    except Exception as e:
        print("volume restore failed:", e, flush=True)


def run_test(mode):
    rng = np.random.default_rng()
    saved = {}
    restore_volumes()
    try:
        want = expected_clients()
        if not want:
            JOB["message"] = "No paired speakers yet."
            return
        if len(want) > len(calib.BANDS):
            raise RuntimeError("too many speakers for one calibration run")
        server, _ = snap()
        streams = {g["id"]: g["stream_id"] for g in server["groups"]}
        t0, sent = time.time(), 0
        with open(FIFO, "wb", buffering=0) as out:
            JOB["message"] = "Connecting speakers…"
            while time.time() - t0 < 60:
                sent = feed(out, to_pcm(np.zeros(calib.RATE), rng), t0, sent)
                _, clients = snap()
                ready = [c for c in want if c in clients and clients[c]["connected"]]
                if len(ready) == len(want) and time.time() - t0 > 6:
                    break
            _, clients = snap()
            ready = [c for c in want if c in clients and clients[c]["connected"]]
            if not ready:
                raise RuntimeError("no speaker connected")
            saved = {c: clients[c]["config"]["volume"] for c in ready}
            JOB["latency"] = {c: clients[c]["config"]["latency"] for c in ready}
            with open(SAVED, "w") as f:
                json.dump(saved, f)

            def mute(only):
                # silence the others by volume, not mute: a muted client stops streaming, and a
                # radio that carries two speakers then measures faster than it plays music
                for c in ready:
                    rpc("Client.SetVolume", {"id": c, "volume": {
                        "percent": saved[c]["percent"] if only in (None, c) else 0, "muted": False}})

            if mode == "clicks":     # all together, for judging by ear
                mute(None)
                JOB["message"] = "Playing clicks on all speakers for 30 s."
                sig = np.zeros(30 * calib.RATE)
                tick = 0.8 * calib.chirp(1)
                for s in range(30):
                    sig[s * calib.RATE:s * calib.RATE + len(tick)] = tick
                sent = feed(out, to_pcm(sig, rng), t0, sent)
            else:
                JOB["order"] = ready
                sig = calib.test_signal(len(ready))
                begin = 0
                names = {s["id"]: s["name"] for s in state()["speakers"]}
                for turn, (k, a, _b) in enumerate(calib.slots(len(ready))):
                    cut = int((a - 1) * calib.RATE)
                    sent = feed(out, to_pcm(sig[begin:cut], rng), t0, sent)
                    begin = cut
                    mute(ready[k])
                    order = [names[ready[x]] for x, _a, _b in calib.slots(len(ready))]
                    then = f" Next: {order[turn + 1]}." if turn + 1 < len(order) else " Last one."
                    JOB["message"] = f"Turn {turn + 1} of {len(order)}: now playing {order[turn]}.{then}"
                sent = feed(out, to_pcm(sig[begin:], rng), t0, sent)
            sent = feed(out, to_pcm(np.zeros(3 * calib.RATE), rng), t0, sent)
        JOB["message"] = ("Done. Stop the recording and upload it below." if mode == "calibrate"
                          else "Test finished.")
        missing = len(want) - len(ready)
        if missing:
            JOB["message"] += f" ({missing} speaker(s) did not connect.)"
    except Exception as e:
        JOB["message"] = f"Test failed: {e}"
    finally:
        try:
            _, clients = snap()
            restore_volumes()
            for c in clients.values():
                rpc("Group.SetStream", {"id": c["group"], "stream_id": MAIN_STREAM})
        except Exception as e:
            print("restore failed:", e, flush=True)
        JOB["busy"] = False


def analyse_upload(data):
    order, before = JOB["order"], JOB["latency"]
    if not order:           # restarted since the run: same speakers, delays as they stand
        _, clients = snap()
        order = [c for c in expected_clients() if c in clients]
        before = {c: clients[c]["config"]["latency"] for c in order}
    if not order:
        raise RuntimeError("No speakers to calibrate.")
    # a seekable file: m4a from Voice Memos keeps its index at the end
    path = "/var/lib/party/recording.bin"
    with open(path, "wb") as f:
        f.write(data)
    try:
        dec = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(calib.RATE),
                              "-t", "400", "-f", "f32le", "-"], capture_output=True, timeout=120)
    finally:
        os.remove(path)          # a recording of the house is not kept
    if dec.returncode:
        raise RuntimeError("Could not read that file as audio.")
    results = calib.analyse(np.frombuffer(dec.stdout, "<f4").astype(float), len(order))
    heard = [r for r in results if r]
    if not heard:
        raise RuntimeError("Could not pick out the clicks. Turn the speakers up or move closer, and try again.")
    off = calib.offsets(results)
    new = {c: before[c] + o for c, o in zip(order, off) if o is not None}
    if len(heard) < 2:      # nothing to compare with: every setting stays as it is
        missed = ", ".join(s["name"] for s in state()["speakers"]
                           if any(c == s["id"] and r is None for c, r in zip(order, results)))
        return f"Could not hear {missed}, so nothing was changed. Turn it up or move closer to it."
    low = min(new.values())
    lines = []
    for c, r, o in zip(order, results, off):
        name = next((s["name"] for s in state()["speakers"] if s["id"] == c), c)
        if r is None:
            lines.append(f"{name}: not heard, left unchanged")
            continue
        ms = int(round(new[c] - low))
        rpc("Client.SetLatency", {"id": c, "latency": ms})
        lines.append(f"{name}: was {o:.0f} ms behind the earliest, delay setting now {ms} ms")
        heard_as = "strong" if r["strength"] > 20 else "fair" if r["strength"] > 9 else "faint"
        if r["repeat_ms"] is None:
            lines.append(f"   heard in one round only ({heard_as} signal): less certain")
        else:
            lines.append(f"   two rounds agree within {r['repeat_ms']:.0f} ms ({heard_as} signal)"
                         + (": unsteady, run it once more" if r["repeat_ms"] > 15 else ""))
    return "\n".join(lines)


# ------------------------------------------------------------ http
class Web(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, kind="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            if self.path == "/":
                with open(os.path.join(HERE, "page.html"), "rb") as f:
                    return self.send(200, f.read(), "text/html; charset=utf-8")
            if self.path == "/api/state":
                return self.send(200, state())
            self.send(404, {})
        except Exception as e:
            self.send(500, {"error": str(e)})

    def do_POST(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if self.headers.get("X-Party") != "1":      # blocks cross-site form posts
            return self.send(403, {"error": "forbidden"})
        try:
            size = int(self.headers.get("Content-Length") or 0)
            if size > 40_000_000:
                return self.send(413, {"error": "file too big"})
            data = self.rfile.read(size)
            p = url.path
            if p == "/api/scan":
                for host in HOSTS:
                    try:
                        agent(host, "/scan?seconds=45", post=True)
                    except Exception:
                        pass
            elif p in ("/api/pair", "/api/forget", "/api/enable"):
                agent(q["host"], f"/{p[5:]}?mac={q['mac']}&on={q.get('on', '')}", post=True, timeout=120)
            elif p == "/api/latency":
                rpc("Client.SetLatency", {"id": q["id"], "latency": max(0, min(1500, int(q["ms"])))})
            elif p == "/api/volume":
                rpc("Client.SetVolume", {"id": q["id"], "volume": {"muted": False, "percent": int(q["pct"])}})
            elif p in ("/api/clicks", "/api/calibrate"):
                if JOB["busy"]:
                    return self.send(409, {"error": "a test is already running"})
                JOB.update(busy=True, message="Starting…")
                threading.Thread(target=run_test, args=(p[5:],), daemon=True).start()
            elif p == "/api/upload":
                return self.send(200, {"result": analyse_upload(data)})
            else:
                return self.send(404, {})
            self.send(200, {"ok": True})
        except urllib.error.HTTPError as e:
            self.send(500, {"error": json.load(e).get("error", str(e))})
        except Exception as e:
            self.send(500, {"error": str(e)})


if __name__ == "__main__":
    threading.Timer(5, restore_volumes).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Web).serve_forever()
