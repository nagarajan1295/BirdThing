#!/usr/bin/env python3
"""Keep the AirPlay audio continuous: pass it through, write silence when it stops.

Without this the speakers close their Bluetooth stream after 5 s of pause, and
an Echo may buffer a different amount when it reopens, undoing the calibration.

For the same reason calibration clicks arrive here (through a fifo) and replace
the music, instead of being a second stream the speakers would have to switch to.
"""
import os
import select
import sys
import time

RATE = 44100 * 4            # bytes per second: 16-bit stereo
BLOCK = RATE // 50          # 20 ms
QUIET = 0.06                # a gap this long means nothing is playing


def write(data):
    while data:
        data = data[os.write(1, data):]


def main(fifo="/var/lib/party/calib.fifo"):
    # read-write, so the fifo never reports end of file between two writers
    clicks = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    sources = {0: b"", clicks: b""}     # fd -> bytes of a sample still incomplete
    last = time.monotonic()             # when sound was last passed on
    calibrating = 0.0                   # music is discarded until this time
    due = None                          # when the next silent block is owed
    while True:
        next_at = last + QUIET if due is None else due
        ready = select.select(list(sources), [], [], max(0.0, next_at - time.monotonic()))[0]
        for fd in sorted(ready, reverse=True):          # clicks before music
            data = os.read(fd, 65536)
            if not data:
                return
            data = sources[fd] + data
            whole = len(data) // 4 * 4      # never split a stereo sample
            sources[fd] = data[whole:]
            now = time.monotonic()
            if fd == clicks:
                calibrating = now + QUIET
            elif now < calibrating:
                continue
            write(data[:whole])
            last, due = now, None
        now = time.monotonic()
        if now >= (last + QUIET if due is None else due):
            if due is None:
                due = last          # fill the gap too: a hole makes snapserver shift its clock
            elif now - due > 1:
                due = now
            write(bytes(BLOCK))
            due += BLOCK / RATE


if __name__ == "__main__":
    main(*sys.argv[1:])
