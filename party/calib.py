#!/usr/bin/env python3
"""Measure how late each speaker really plays, from one phone recording.

The test signal is a click pattern that repeats every PERIOD_S of the snapcast
stream. Its gaps are all different, so a delay of up to +-3.5 s reads one way
only (an even 1 s tick cannot tell 427 ms late from 573 ms early). Speakers take turns (the others are muted), each with its own pitch, so
one continuous recording tells them apart even if it was started late. Where a
speaker's pattern falls inside the recording's period is its delay; the
differences between speakers are what snapcast has to compensate.
"""
import numpy as np

RATE = 44100
BANDS = [(1200, 2000), (2400, 3400), (3900, 5400), (6000, 7800)]   # one per speaker
LEAD_S, SLOT_S, GAP_S, CLICK_S = 10, 14, 6, 0.04
PERIOD_S, PATTERN = 7.0, (0.0, 0.9, 2.1, 3.6, 5.2)


def chirp(k, rate=RATE):
    f0, f1 = BANDS[k]
    t = np.arange(int(CLICK_S * rate)) / rate
    return np.sin(2 * np.pi * (f0 * t + (f1 - f0) * t * t / (2 * CLICK_S))) * np.hanning(len(t))


def slots(n):
    """[(start_s, end_s)] of each speaker's turn."""
    return [(LEAD_S + k * (SLOT_S + GAP_S), LEAD_S + k * (SLOT_S + GAP_S) + SLOT_S) for k in range(n)]


def test_signal(n):
    """Mono float array for n speakers."""
    out = np.zeros(int((slots(n)[-1][1] + 3) * RATE))
    for k, (a, b) in enumerate(slots(n)):
        c = 0.8 * chirp(k)
        for rep in range(int(b / PERIOD_S) + 1):
            for p in PATTERN:
                t = rep * PERIOD_S + p
                if a <= t < b:
                    i = int(round(t * RATE))
                    out[i:i + len(c)] = c
    return out


def analyse(rec, n, rate=RATE):
    """[{phase_ms, clicks, spread_ms} or None] per speaker."""
    size = 1 << int(np.ceil(np.log2(len(rec) + rate)))
    spec = np.fft.rfft(rec, size)
    results = []
    for k in range(n):
        tpl = chirp(k, rate)
        corr = np.fft.irfft(spec * np.conj(np.fft.rfft(tpl, size)), size)[:len(rec)]
        energy = np.convolve(rec * rec, np.ones(len(tpl)), mode="full")[len(tpl) - 1:][:len(rec)]
        score = np.abs(corr) / np.sqrt(np.maximum(energy, 1e-12) * np.sum(tpl * tpl))
        # weight by loudness so quiet noise that merely correlates does not count
        strength = np.abs(corr) * score
        win = rate // 2
        peaks = []      # (strength, time) - best hit per half second
        for i in range(0, len(rec) - win, win):
            j = i + int(np.argmax(strength[i:i + win]))
            peaks.append((strength[j], score[j], j / rate))
        top = np.percentile([p[0] for p in peaks], 98)
        good = [(t, s) for s, sc, t in peaks if s > 0.2 * top and sc > 0.2]
        if len(good) < 6:
            results.append(None)
            continue
        # every hit could be any click of the pattern: the right phase is the one most agree on
        times = np.array([t for t, _ in good])
        cand = ((times[:, None] - np.array(PATTERN)[None, :]) % PERIOD_S).ravel()
        half = PERIOD_S / 2
        dist = np.abs((cand[:, None] - cand[None, :] + half) % PERIOD_S - half)
        centre = cand[int(np.argmax((dist < 0.012).sum(axis=1)))]
        near = cand[np.abs((cand - centre + half) % PERIOD_S - half) < 0.012]
        if len(near) < 6:
            results.append(None)
            continue
        off = (near - centre + half) % PERIOD_S - half
        med = (centre + np.median(off)) % PERIOD_S
        results.append({"phase_ms": float(med * 1000), "clicks": int(len(near)),
                        "spread_ms": float(np.std(off) * 1000)})
    return results


def offsets(results):
    """Delay of each measured speaker relative to the fastest one, in ms."""
    ref = next(r for r in results if r)["phase_ms"]
    period = PERIOD_S * 1000
    rel = [None if r is None else (r["phase_ms"] - ref + period / 2) % period - period / 2 for r in results]
    low = min(x for x in rel if x is not None)
    return [None if x is None else x - low for x in rel]


if __name__ == "__main__":
    # self test: simulate 3 speakers with known delays, noise, an echo, a late start
    rng = np.random.default_rng(1)
    n, delays, start = 3, [0.212, 0.947, 0.168], 3.7317   # one is far over 500 ms late
    sig = test_signal(n)
    rec = np.zeros(len(sig) + RATE)
    for k, (a, b) in enumerate(slots(n)):
        part = sig[a * RATE:b * RATE]
        i = int((a + delays[k]) * RATE)
        rec[i:i + len(part)] += part * [0.5, 0.1, 0.25][k]
        e = i + int(0.023 * RATE)
        rec[e:e + len(part)] += part * [0.5, 0.1, 0.25][k] * 0.4
    rec += rng.normal(0, 0.02, len(rec))
    rec = rec[int(start * RATE):]
    res = analyse(rec, n)
    got = offsets(res)
    want = [d - min(delays) for d in delays]
    for g, w, r in zip(got, want, res):
        print(f"measured {g:7.2f} ms  expected {w * 1000:7.2f} ms  {r}")
    assert all(abs(g - w * 1000) < 1.0 for g, w in zip(got, want)), "calibration self test failed"
    assert analyse(rng.normal(0, 0.05, 40 * RATE), 3) == [None] * 3, "noise must not measure"
    print("OK")
