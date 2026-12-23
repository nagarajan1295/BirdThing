"""Run on Linux: audio must come through unchanged, with real-time silence in the gap."""
import os, subprocess, sys, threading, time

p = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(__file__) or ".", "fill.py")],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
got = bytearray()
t = threading.Thread(target=lambda: [got.extend(b) for b in iter(lambda: p.stdout.read1(65536), b"")])
t.start()
sound = bytes(range(1, 252)) * 40               # no zero bytes
for part in (sound[:5001], sound[5001:]):       # an odd split mid-sample
    p.stdin.write(part); p.stdin.flush(); time.sleep(0.05)
time.sleep(3.0)
p.stdin.write(sound); p.stdin.close()
t.join(10)
assert got.replace(b"\0", b"") == sound * 2, "audio changed"
gap = (len(got) - 2 * len(sound)) / 176400
assert len(got) % 4 == 0 and 2.6 < gap < 3.1, gap
print(f"OK: audio unchanged, {gap:.2f} s of silence over a 3.0 s pause")
