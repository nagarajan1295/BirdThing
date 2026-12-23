#!/usr/bin/env python3
"""Keep the AirPlay audio continuous: pass it through, write silence when it stops.

Without this the speakers close their Bluetooth stream after 5 s of pause, and
an Echo may buffer a different amount when it reopens, undoing the calibration.
"""
import os
import select
import time

RATE = 44100 * 4            # bytes per second: 16-bit stereo
BLOCK = RATE // 50          # 20 ms
QUIET = 0.2                 # a gap this long means nothing is playing


def write(data):
    while data:
        data = data[os.write(1, data):]


def main():
    rest, due = b"", None   # due: when the next silent block is owed
    while True:
        wait = QUIET if due is None else max(0.0, due - time.monotonic())
        if select.select([0], [], [], wait)[0]:
            data = os.read(0, 65536)
            if not data:
                return
            data = rest + data
            whole = len(data) // 4 * 4      # never split a stereo sample
            write(data[:whole])
            rest, due = data[whole:], None
        else:
            now = time.monotonic()
            if due is None or now - due > 1:
                due = now
            write(bytes(BLOCK))
            due += BLOCK / RATE


if __name__ == "__main__":
    main()
