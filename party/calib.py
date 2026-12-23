#!/usr/bin/env python3
"""Measure how late each speaker really plays, from one phone recording.

The test signal is a click pattern that repeats every PERIOD_S of the snapcast
stream. Its gaps are all different, so a delay of up to +-3.5 s reads one way
only (an even 1 s tick cannot tell 427 ms late from 573 ms early). Speakers take turns (the others are muted), each with its own pitch, so
one continuous recording tells them apart even if it was started late. Where a
speaker's pattern falls inside the recording's period is its delay; the
differences between speakers are what snapcast has to compensate.

A click recorded from across the house can be weaker than the room noise, so no
click is detected on its own. The times of all ~20 clicks in a turn are known,
so the recording is added up at those spacings and the one alignment where they
all land together is taken.
"""
import sys

import numpy as np

RATE = 44100
BANDS = [(1200, 2000), (2400, 3400), (3900, 5400), (6000, 7800)]   # one per speaker
LEAD_S, SLOT_S, GAP_S, CLICK_S, ROUNDS = 10, 28, 8, 0.04, 2
PERIOD_S, PATTERN = 7.0, (0.0, 0.9, 2.1, 3.6, 5.2)


def chirp(k, rate=RATE):
    f0, f1 = BANDS[k]
    t = np.arange(int(CLICK_S * rate)) / rate
    return np.sin(2 * np.pi * (f0 * t + (f1 - f0) * t * t / (2 * CLICK_S))) * np.hanning(len(t))


def slots(n):
    """[(speaker, start_s, end_s)] in playing order: everyone once, then again."""
    return [(i % n, LEAD_S + i * (SLOT_S + GAP_S), LEAD_S + i * (SLOT_S + GAP_S) + SLOT_S)
            for i in range(n * ROUNDS)]


def test_signal(n):
    """Mono float array for n speakers."""
    out = np.zeros(int((slots(n)[-1][2] + 3) * RATE))
    for k, a, b in slots(n):
        c = 0.8 * chirp(k)
        for rep in range(int(b / PERIOD_S) + 1):
            for p in PATTERN:
                t = rep * PERIOD_S + p
                if a <= t < b:
                    i = int(round(t * RATE))
                    out[i:i + len(c)] = c
    return out


def wrap(x):
    return (x + PERIOD_S / 2) % PERIOD_S - PERIOD_S / 2


BLOCK = 0.004           # coarse search step
FAR = 3.5               # speakers cannot be further apart than this
NEED = 3.5              # how far the right alignment must stand out (noise alone stays under 2)


def envelope(rec, tpl, rate):
    """How much each instant sounds like this chirp, relative to its surroundings."""
    size = 1 << int(np.ceil(np.log2(len(rec) + rate)))
    spec = np.fft.fft(rec, size) * np.conj(np.fft.fft(tpl, size))
    spec[size // 2 + 1:] = 0                # analytic signal: |.| is the envelope
    spec[1:size // 2] *= 2
    a = np.abs(np.fft.ifft(spec)[:len(rec)])
    w = rate                                # local noise level, over 1 s
    total = np.concatenate(([0.0], np.cumsum(a)))
    lo = np.clip(np.arange(len(a)) - w // 2, 0, len(a))
    hi = np.clip(lo + w, 0, len(a))
    floor = (total[hi] - total[lo]) / np.maximum(hi - lo, 1)
    # capped, so one door bang cannot outvote twenty quiet clicks
    return np.minimum(a / np.maximum(floor, 1e-12), 12.0)


def click_times(k, a, b):
    """Clicks of one turn, in seconds after the turn's start."""
    return np.array([rep * PERIOD_S + p - a for rep in range(int(b / PERIOD_S) + 1)
                     for p in PATTERN if a <= rep * PERIOD_S + p < b])


def coarse(env, turns, rate):
    """(score, s_grid): how well each recording-offset s explains both turns."""
    d = int(BLOCK * rate)
    blocks = env[:len(env) // d * d].reshape(-1, d).max(axis=1)
    blocks = np.maximum(np.maximum(blocks, np.roll(blocks, 1)), np.roll(blocks, -1))
    step = d / rate
    s = np.arange(-int(40 / step), len(blocks)) * step      # recording may start late
    score = np.zeros(len(s))
    for a, c in turns:
        for t in c:
            i = np.round((s + a + t) / step).astype(int)
            score += np.where((i >= 0) & (i < len(blocks)), blocks[np.clip(i, 0, len(blocks) - 1)], 1.0)
    return score, s


def fine(env, a, c, s0, rate):
    """(offset_s, time_in_recording_s, clicks that stand out) for one turn."""
    u = int(round((s0 + a) * rate)) + np.arange(-int(0.04 * rate), int(0.04 * rate))
    i = u[:, None] + np.round(c * rate).astype(int)[None, :]
    inside = (i >= 0) & (i < len(env))
    if inside[len(u) // 2].mean() < 0.6:        # turn mostly outside the recording
        return None
    v = np.where(inside, env[np.clip(i, 0, len(env) - 1)], 1.0)
    score = v.sum(axis=1)
    best = int(np.argmax(score))
    # an echo can be louder than the direct sound: take the first strong arrival
    early = max(0, best - int(0.03 * rate))
    level = np.median(score) + 0.6 * (score[best] - np.median(score))
    first = early + int(np.argmax(score[early:best + 1] >= level))
    while first < best and score[first + 1] >= score[first]:
        first += 1
    at = u[first] / rate
    return at - a, at, int((v[first] > 4).sum())


def analyse(rec, n, rate=RATE):
    """[{phase_ms, clicks, strength, repeat_ms, drift_ppm} or None] per speaker."""
    plan = slots(n)
    envs, turns, found = [], [], []
    for k in range(n):
        envs.append(envelope(rec, chirp(k, rate), rate))
        turns.append([(a, click_times(k, a, b)) for j, a, b in plan if j == k])
        score, s = coarse(envs[k], turns[k], rate)
        mid = np.median(score)
        spread = 1.4826 * np.median(np.abs(score - mid)) + 1e-9
        found.append(((score - mid) / spread, s))
    # the clearest speaker fixes when the recording started; the rest must be near it
    ref = max(range(n), key=lambda k: found[k][0].max())
    s_ref = found[ref][1][int(np.argmax(found[ref][0]))]
    hits = []
    for k in range(n):
        z, s = found[k]
        z = np.where(np.abs(s - s_ref) < FAR, z, -np.inf)
        j = int(np.argmax(z))
        got = [fine(envs[k], a, c, s[j], rate) for a, c in turns[k]] if z[j] > NEED else []
        hits.append((float(z[j]), [g for g in got if g]))
    # the phone's clock runs slightly off the server's: same rate for every speaker
    rates = [(t[-1][0] - t[0][0]) / (t[-1][1] - t[0][1]) for _z, t in hits if len(t) > 1]
    drift = float(np.median(rates)) if rates else 0.0
    if abs(drift) > 300e-6:     # no real clock is that wrong: something else moved
        drift = 0.0
    results = []
    for z, t in hits:
        flat = [off - drift * at for off, at, _c in t]
        if not flat or max(flat) - min(flat) > 0.04:
            print(f"speaker {len(results) + 1} rejected: strength {z:.1f}, rounds "
                  f"{[round(float(x), 3) for x in flat]}", file=sys.stderr, flush=True)
            results.append(None)
            continue
        results.append({"phase_ms": float(np.mean(flat) % PERIOD_S * 1000),
                        "clicks": sum(c for _o, _a, c in t),
                        "strength": z,
                        "repeat_ms": float((max(flat) - min(flat)) * 1000) if len(t) > 1 else None,
                        "drift_ppm": drift * 1e6})
    return results


def offsets(results):
    """Delay of each measured speaker relative to the fastest one, in ms."""
    ref = next(r for r in results if r)["phase_ms"]
    period = PERIOD_S * 1000
    rel = [None if r is None else (r["phase_ms"] - ref + period / 2) % period - period / 2 for r in results]
    low = min(x for x in rel if x is not None)
    return [None if x is None else x - low for x in rel]


if __name__ == "__main__":
    # self test: known delays, a phone clock 80 ppm fast, noise, an echo, a late start
    rng = np.random.default_rng(1)
    for n, delays in ((2, [0.212, 0.314]), (3, [0.212, 0.947, 0.168])):
        start, skew = 3.7317, 80e-6
        sig = test_signal(n)
        rec = np.zeros(len(sig) + 2 * RATE)
        for k, a, b in slots(n):
            part = sig[a * RATE:b * RATE]
            i = int((a + delays[k]) * (1 + skew) * RATE)
            vol = [0.5, 0.1, 0.25][k]
            rec[i:i + len(part)] += part * vol
            e = i + int(0.023 * RATE)
            rec[e:e + len(part)] += part * vol * 0.4
        rec += rng.normal(0, 0.02, len(rec))
        res = analyse(rec[int(start * RATE):], n)
        got = offsets(res)
        for g, d, r in zip(got, delays, res):
            print(f"measured {g:7.2f} ms  expected {(d - min(delays)) * 1000:7.2f} ms  "
                  f"clicks {r['clicks']} repeat {r['repeat_ms']:.2f} ms drift {r['drift_ppm']:.0f} ppm")
        assert all(abs(g - (d - min(delays)) * 1000) < 2.0 for g, d in zip(got, delays)), "self test failed"
    # from across the house: each click far below the noise, echoes, bangs
    sig = test_signal(2)
    for seed, level in ((2, 0.012), (3, 0.008)):
        rng = np.random.default_rng(seed)
        rec = rng.normal(0, 0.02, len(sig) + 3 * RATE)
        for k, a, b in slots(2):
            part = sig[a * RATE:b * RATE] * level * [1.0, 0.8][k]
            for extra, vol in ((0.0, 1.0), (0.011, 1.3), (0.047, 0.7)):     # echoes, one louder
                i = int((a + [0.150, 0.380][k] + extra) * (1 + 60e-6) * RATE)
                rec[i:i + len(part)] += part * vol
        for i in rng.integers(0, len(rec) - RATE, 40):
            rec[i:i + 2000] += rng.normal(0, 0.4, 2000)
        res = analyse(rec[2 * RATE:], 2)
        assert all(res), ("far speakers not found", level, res)
        got = offsets(res)
        print(f"far, level {level}: measured {got[1] - got[0]:.1f} ms (expected 230), "
              f"strength {res[0]['strength']:.0f}/{res[1]['strength']:.0f}, clicks alone {res[0]['clicks']}/{res[1]['clicks']}")
        assert abs(got[1] - got[0] - 230) < 4, ("far measurement wrong", res)
    # a speaker that is not there must not be invented, and noise must not measure
    rec = rng.normal(0, 0.02, len(sig) + RATE)
    for k, a, b in slots(2):
        if k == 0:
            rec[a * RATE:b * RATE] += sig[a * RATE:b * RATE] * 0.5
    res = analyse(rec, 2)
    assert res[0] and res[1] is None, ("silent speaker measured", res)
    for seed in (4, 5, 6):
        noise = np.random.default_rng(seed).normal(0, 0.05, 150 * RATE)
        assert analyse(noise, 2) == [None] * 2, "noise must not measure"
    print("OK")
