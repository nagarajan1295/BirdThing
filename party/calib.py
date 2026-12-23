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


def one_turn(times):
    """(phase_s, mean_time_s, clicks, spread_s) of one turn's hits, or None."""
    if len(times) < 6:
        return None
    # every hit could be any click of the pattern: the right phase is the one most agree on
    cand = ((times[:, None] - np.array(PATTERN)[None, :]) % PERIOD_S).ravel()
    centre = cand[int(np.argmax((np.abs(wrap(cand[:, None] - cand[None, :])) < 0.012).sum(axis=1)))]
    best = wrap(times[:, None] - np.array(PATTERN)[None, :] - centre)
    best = best[np.arange(len(times)), np.argmin(np.abs(best), axis=1)]
    keep = np.abs(best) < 0.012
    if keep.sum() < 6:
        return None
    off = best[keep]
    return (centre + np.median(off), float(times[keep].mean()), int(keep.sum()), float(np.std(off)))


def analyse(rec, n, rate=RATE):
    """[{phase_ms, clicks, spread_ms, repeat_ms, drift_ppm} or None] per speaker."""
    size = 1 << int(np.ceil(np.log2(len(rec) + rate)))
    spec = np.fft.rfft(rec, size)
    turns = []
    for k in range(n):
        tpl = chirp(k, rate)
        corr = np.fft.irfft(spec * np.conj(np.fft.rfft(tpl, size)), size)[:len(rec)]
        energy = np.convolve(rec * rec, np.ones(len(tpl)), mode="full")[len(tpl) - 1:][:len(rec)]
        score = np.abs(corr) / np.sqrt(np.maximum(energy, 1e-12) * np.sum(tpl * tpl))
        # weight by loudness so quiet noise that merely correlates does not count
        strength = np.abs(corr) * score
        win = rate // 2
        peaks = []      # (strength, score, time) - best hit per half second
        for i in range(0, len(rec) - win, win):
            j = i + int(np.argmax(strength[i:i + win]))
            peaks.append((strength[j], score[j], j / rate))
        top = np.percentile([p[0] for p in peaks], 98)
        times = np.array([t for s, sc, t in peaks if s > 0.15 * top and sc > 0.2])
        # turns of one speaker are far apart
        groups = np.split(times, np.where(np.diff(times) > 12)[0] + 1) if len(times) else []
        groups = sorted(sorted(groups, key=len)[-ROUNDS:], key=lambda g: g[0] if len(g) else 0)
        turns.append([t for t in map(one_turn, groups) if t])
    # the phone's clock runs slightly off the server's: same rate for every speaker
    rates = [wrap(t[-1][0] - t[0][0]) / (t[-1][1] - t[0][1]) for t in turns if len(t) > 1]
    drift = float(np.median(rates)) if rates else 0.0
    if abs(drift) > 300e-6:     # no real clock is that wrong: something else moved
        drift = 0.0
    results = []
    for t in turns:
        if not t:
            results.append(None)
            continue
        flat = [t[0][0] + wrap(x[0] - t[0][0]) - drift * x[1] for x in t]
        results.append({"phase_ms": float(np.mean(flat) % PERIOD_S * 1000),
                        "clicks": sum(x[2] for x in t),
                        "spread_ms": float(np.mean([x[3] for x in t]) * 1000),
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
    assert analyse(rng.normal(0, 0.05, 90 * RATE), 3) == [None] * 3, "noise must not measure"
    print("OK")
