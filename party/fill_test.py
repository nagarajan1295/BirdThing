"""Run on Linux: audio must come through unchanged, with real-time silence in the gap."""
import os, subprocess, sys, tempfile, threading, time

fifo = os.path.join(tempfile.mkdtemp(), "calib.fifo")
os.mkfifo(fifo)
p = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(__file__) or ".", "fill.py"), fifo],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
got = bytearray()
t = threading.Thread(target=lambda: [got.extend(b) for b in iter(lambda: p.stdout.read1(65536), b"")])
t.start()
sound = bytes(range(1, 252)) * 40               # no zero bytes
for part in (sound[:5001], sound[5001:]):       # an odd split mid-sample
    p.stdin.write(part); p.stdin.flush(); time.sleep(0.05)
time.sleep(3.0)
p.stdin.write(sound); p.stdin.flush(); time.sleep(0.5)

mark = len(got)
click = b"\xfc" * 4000                          # a byte the music never uses
with open(fifo, "wb", buffering=0) as f:
    f.write(click); time.sleep(0.05)
    p.stdin.write(sound); p.stdin.flush()       # music during calibration is dropped
    time.sleep(0.05); f.write(click)
time.sleep(0.5)
assert bytes(got[mark:]).replace(b"\0", b"") == click * 2, "clicks must replace the music"
p.stdin.write(sound); p.stdin.close()
t.join(10)
assert got[:mark].replace(b"\0", b"") == sound * 2, "audio changed"
assert got[mark:].replace(b"\0", b"").endswith(sound), "music must come back"
gap = (mark - 2 * len(sound)) / 176400 - 0.5     # the 0.5 s wait before the clicks
assert len(got) % 4 == 0 and 2.6 < gap < 3.1, gap
print(f"OK: audio unchanged, {gap:.2f} s of silence over a 3.0 s pause")
