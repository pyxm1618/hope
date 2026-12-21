"""Render HOPE's original miniature score and Foley into one indexed audio file.

Offline authoring only. Requires NumPy, SciPy and ffmpeg with libmp3lame.
Run from anywhere. The shipped app needs none of these dependencies or a mic.
"""

from pathlib import Path
import subprocess

import numpy as np
from scipy import signal


ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "backend/app/hope/static/j/assets"
RATE = 44100
RNG = np.random.default_rng(122431)
PI = np.pi


def frames(sec):
    return round(sec * RATE)


def clock(sec):
    return np.arange(frames(sec)) / RATE


def band(x, lo, hi):
    sos = signal.butter(2, [lo, hi], fs=RATE, output="sos", btype="bandpass")
    return signal.sosfilt(sos, x)


def noise(length, lo, hi):
    y = band(RNG.standard_normal(length), lo, hi)
    return y / np.std(y)


def soften(y, duration):
    n = min(len(y), frames(duration))
    y[-n:] *= np.cos(np.linspace(0, PI / 2, n)) ** 2
    return y


def room():
    # A few real-sized early reflections followed by a darker, diffuse tail.
    # Melodic attacks stay centred so one phone speaker carries the whole tune.
    t = clock(1.12)
    ir = []
    for ch in range(2):
        x = noise(len(t), 320, 5200) * np.exp(-10 * t)
        x += noise(len(t), 240, 1800) * np.exp(-6.8 * t) * .75
        x *= np.minimum(1, np.maximum(0, t - .016) * 45)
        x *= .27 / np.linalg.norm(x)
        for delay, amp in [(.011, .090), (.017, -.060), (.024, .080), (.043, .044), (.066, -.032)]:
            x[frames(delay * (1 + ch * .083))] += amp
        ir.append(x)
    return ir


ROOM = room()


class Cue:
    def __init__(self, duration):
        self.dry = np.zeros((frames(duration), 2))
        self.wet = np.zeros(len(self.dry))

    def mix(self, sec, y, gain, pan=0, send=.55):
        start = frames(sec)
        sl = slice(start, start + len(y))
        mono = gain * y[:len(self.wet[sl])]
        self.dry[sl] += mono[:, None] * np.sqrt([1 - pan, 1 + pan])
        self.wet[sl] += mono * send

    def tine(self, sec, midi, gain, pan=0, decay=.42, felt=False):
        # A felt mallet on a slightly inharmonic bar with a quiet coupled string.
        t = clock(2.6)
        f = 440 * 2 ** ((midi - 69) / 12)
        attack = .006 if felt else .0023
        modes = [(1, 1, 1), (2.002, .32, .58), (3.004, .12, .48),
                 (4.016, .056, .23), (5.031, .028, .14)] if felt else [
                     (1, 1, 1), (2.005, .17, .55), (3.012, .091, .42),
                     (4.102, .09, .19), (5.409, .063, .16), (6.82, .018, .14)]
        y = np.zeros(len(t))
        for ratio, level, tail in modes:
            phase = 2 * PI * f * ratio * (t + .000029 * (1 - np.exp(-t * 98)))
            y += level * np.sin(phase) * np.exp(-t / (decay * tail))
        y += .15 * np.sin(2 * PI * f * 1.0024 * t) * np.exp(-t / (decay * 1.13))
        y *= 1 - np.exp(-t / attack)
        breath = noise(len(t), 450, 2700) * np.exp(-90 * t) * (1 - np.exp(-1000 * t))
        self.mix(sec, y + breath * .046, gain, pan, .98)

    def cushion(self, sec, notes, gain, duration):
        # A very quiet undulating chord underneath the final resolution.
        t = clock(duration)
        envelope = (1 - np.exp(-t * 8)) ** 2 * np.exp(-t * 1.72)
        for i, note in enumerate(notes):
            f = 440 * 2 ** ((note - 69) / 12)
            phase = 2 * PI * f * (t + .00016 * np.sin(2 * PI * (2 + i * .11) * t))
            y = np.sin(phase) + .22 * np.sin(phase * 2.001) + .07 * np.sin(phase * 3)
            self.mix(sec + i * .018, y * envelope, gain, (-1) ** i * .36, 1.16)

    def knock(self, sec, gain, pitch=216, pan=0):
        # Short, damped modes of a small hollow wooden box, no sub-bass hit.
        t = clock(.19)
        y = np.zeros(len(t))
        for ratio, amp, loss in [(1, 1, 30), (1.67, .45, 53), (2.61, .31, 80), (4.17, .12, 118)]:
            phase = pitch * ratio * (t + .00066 * (1 - np.exp(-115 * t)))
            y += np.sin(2 * PI * phase) * np.exp(-loss * t) * amp
        y += noise(len(t), 520, 3600) * np.exp(-157 * t) * .17
        self.mix(sec, y * (1 - np.exp(-1250 * t)), gain, pan, .43)

    def rub(self, sec, duration, gain, pan=0, paper=False):
        # Fibre noise in two bands with uneven, windowed contacts.
        t = clock(duration)
        u = t / duration
        body = noise(len(t), 420 if paper else 260, 2100 if paper else 1400)
        edge = noise(len(t), 2600, 7400 if paper else 5500)
        ridges = .75 + .14 * np.sin(2 * PI * (55 * t + 43 * t**2))
        ridges += .12 * noise(len(t), 22, 105)
        texture = (body * (.84 - .35 * u) + edge * (.17 + .24 * u)) * ridges
        for _ in range(round(98 * duration)):
            start = RNG.uniform(.02, .94)
            width = RNG.uniform(.001, .004)
            texture += edge * RNG.uniform(.12, .54) * np.exp(-((t - duration * start) / width) ** 2)
        self.mix(sec, texture * np.sin(PI * u) ** 1.6, gain, pan, .32)

    def finish(self, peak_db):
        y = self.dry.copy()
        for i, ir in enumerate(ROOM):
            y[:, i] += signal.fftconvolve(self.wet, ir)[:len(y)]
            y[:, i] = band(y[:, i], 83, 12600)
            soften(y[:, i], min(.19, len(y) / RATE * .28))
        return y * 10 ** (peak_db / 20) / np.max(np.abs(y))


def score():
    # D add9. A–E–F# is deliberately left hanging until the first reading.
    c = Cue(1.23)
    c.tine(.012, 69, .73, -.14, .26)
    c.tine(.165, 76, .43, .16, .21)
    c.tine(.311, 78, .46, .10, .29)
    c.tine(.312, 62, .28, -.08, .30, True)
    yield "listen", c.finish(-12)

    c = Cue(.165)
    c.knock(.004, .88, 467)
    c.tine(.012, 81, .21, .04, .036, True)
    yield "pick", c.finish(-17)

    c = Cue(.26)
    c.rub(.001, .205, .56, -.10, True)
    c.knock(.167, .53, 344)
    yield "sheet", c.finish(-21)

    c = Cue(.33)
    c.rub(.003, .25, .51, -.16)
    c.rub(.079, .23, .29, .23, True)
    yield "ribbon", c.finish(-18)

    c = Cue(.38)
    c.rub(.004, .149, .16, .08, True)
    c.knock(.177, .74, 241)
    c.knock(.209, .16, 500)
    c.tine(.182, 74, .32, .06, .064, True)
    yield "stamp", c.finish(-12)

    # Closing is the retrograde of the opening motif. Lid contacts at 0.75 s.
    c = Cue(1.65)
    c.tine(.016, 78, .45, .16, .29)
    c.rub(.068, .38, .082, .18, True)
    c.tine(.239, 76, .47, -.18, .31)
    c.rub(.445, .31, .074, -.16)
    c.tine(.518, 69, .60, -.10, .44, True)
    c.knock(.751, .57, 211)
    c.knock(.788, .11, 362)
    c.tine(.753, 62, .49, .07, .39, True)
    c.tine(.767, 66, .24, -.09, .34, True)
    yield "seal", c.finish(-8)

    # Lift, paper sliding out, a glint, then the return of the lid.
    for name, speed in [("invite", 1.22), ("arrival", 1.7)]:
        end = 1 / speed
        c = Cue(1.80 if name == "invite" else 1.58)
        c.knock(.10 * end, .39, 278)
        c.rub(.06 * end, .42 * end, .11, -.18)
        c.tine(.18 * end, 69, .75, -.16, .39, True)
        c.rub(.30 * end, .42 * end, .069, .16, True)
        c.tine(.50 * end, 76, .56, .17, .35)
        if name == "invite":
            c.tine(.81 * end, 78, .51, .08, .38)
        else:
            c.tine(.81 * end, 81, .23, .07, .36)
        c.rub(end + .23, .28, .048, -.18)
        c.knock(end + .564, .25, 228)
        yield name, c.finish(-10)

    c = Cue(2.73)
    c.rub(.006, .33, .074, .07, True)
    c.tine(.025, 69, .66, -.13, .51, True)
    c.tine(.039, 57, .42, -.18, .41, True)
    c.tine(.193, 76, .41, .17, .42)
    c.tine(.426, 78, .45, .06, .49)
    c.cushion(.36, [50, 57, 64, 66], .16, 2.24)
    c.tine(.816, 50, .32, -.08, .62, True)
    c.tine(.835, 74, .62, -.09, .64, True)
    c.tine(.852, 81, .15, .22, .46)
    yield "read", c.finish(-8)


def render():
    clips, index = [], []
    for name, stereo in score():
        start = sum(map(len, clips))
        index.append((name, start, len(stereo)))
        clips.extend((stereo, np.zeros((frames(.075), 2))))
    pcm = np.round(np.concatenate(clips) * 32767).astype("<i2")
    # Indexed offsets in samples are independent of the audio output rate.
    # The JS table and sprite must ship together. No user-created data is used.
    for name, start, length in index:
        print(f"    {name}:[{start},{length}],")
    target = OUT / "hope.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "s16le", "-ar", str(RATE),
                    "-ac", "2", "-i", "-", "-c:a", "libmp3lame", "-b:a", "128k",
                    "-map_metadata", "-1", str(target)], input=pcm.tobytes(), check=True)


if __name__ == "__main__":
    render()
