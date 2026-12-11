"""
The /meters endpoint, in the format the real interface serves it (found by polling a 1248 with a test tone).

    GET /meters?meters=mix/level:mix/comp:mix/gate:mix/leveler:ext/input

gives a json object with one array of integers per key. The ETag is a clock that runs at about 85 a second.
The levels are linear amplitude: ext/input is amplitude x 255 and mix/level amplitude x 1000, so a -6 dBFS tone
reads 128 and 501. What is in each array:

- ext/input: one entry per channel of every input bank, in bank order, as many as each bank is using (calcCh):
  the physical inputs and Computer, then the mixer's own banks (Post FX channels, reverbs, groups, main, auxes,
  monitor), which is why a signal on the main output shows at the main entries here and in mix/level.
- mix/level/0 to 14: a ring of 15 slots (about the last second), each holding the mixer's levels in the order
  Post FX, reverb, group, main, aux, monitor. Each new slot overwrites the oldest, so between two polls
  only one slot changes. Which one is newest is not said: the client sees which changed.
- mix/comp/gain and mix/leveler/gain: gain reduction, 1000 at rest. mix/comp/level and mix/gate/level: 0 at rest.

What is on the meters comes from a source: silence, a tone on the first channels (to calibrate against), or the
demo's music-like levels. The mixer's levels follow the datastore, so muting a channel or pulling its fader down
shows on the main meters as it does on the real thing.
"""
import math
import random
import re
import time
from typing import Any, Callable, Optional

from motu_server.datastore import Datastore

SLOTS = 15
SLOT_RATE = 15.5  # new slots a second
ETAG_RATE = 85.3  # the meter clock's ticks a second
INPUT_SCALE = 255
LEVEL_SCALE = 1000
LEVELER_COUNT = 5
SILENT, TONE, DEMO = "silent", "tone", "demo"
MODES = (SILENT, TONE, DEMO)
COMPUTER = 6
POST_FX, REVERB, GROUP, MAIN, AUX, MONITOR = 23, 24, 25, 26, 27, 28  # the mixer's own input banks
MIX_ORDER = (POST_FX, REVERB, GROUP, MAIN, AUX, MONITOR)


class Meters:
    def __init__(self, store: Datastore, clock: Callable[[], float] = time.monotonic, seed: int = 1) -> None:
        self.store = store
        self.clock = clock
        self.mode = SILENT
        self.tone_level = 0.5
        self.tone_channels = 2
        self.seed = seed
        self._start = clock()

    # ---------------------------------------------------------------- layout
    def banks(self) -> list[tuple[int, int]]:
        """(bank, channels in use) for every input bank, in order."""
        banks = sorted({int(m.group(1)) for k in self.store.keys() if (m := re.match(r"^ext/ibank/(\d+)/calcCh$", k))})
        return [(b, int(self.store.value(f"ext/ibank/{b}/calcCh", 0))) for b in banks]

    def status(self) -> dict[str, Any]:
        return {"mode": self.mode, "level": self.tone_level}

    # ---------------------------------------------------------------- what is playing
    def _source(self, n: int, t: float) -> float:
        """The amplitude on mixer channel n at time t, before its fader."""
        if self.mode == TONE:
            return self.tone_level if n < self.tone_channels else 0.0
        if self.mode != DEMO:
            return 0.0
        rng = random.Random(self.seed * 1000 + n)
        base, f1, f2, p1, p2 = rng.uniform(0.08, 0.3), rng.uniform(0.15, 0.6), rng.uniform(1.5, 4.0), rng.uniform(0, 6.3), rng.uniform(0, 6.3)
        # a slow swell with faster hits on it, like a played instrument
        return min(1.0, base * (0.3 + 0.7 * abs(math.sin(math.tau * f1 * t + p1))) * (0.55 + 0.45 * abs(math.sin(math.tau * f2 * t + p2))))

    def _mix(self, t: float, count: int) -> dict[str, list[float]]:
        """What the mixer's own banks carry at time t, from the datastore's faders, mutes, sends and solos."""
        v = self.store.value
        post = [self._source(n, t) for n in range(count)]
        solos = [n for n in range(count) if v(f"mix/chan/{n}/matrix/solo", 0)]
        main = [0.0, 0.0]
        aux = [0.0] * 14
        heard = [(n, a) for n, a in enumerate(post) if not v(f"mix/chan/{n}/matrix/mute", 0)]
        for n, a in heard:
            out = a * float(v(f"mix/chan/{n}/matrix/fader", 0))
            pan = float(v(f"mix/chan/{n}/matrix/pan", 0))
            send = float(v(f"mix/chan/{n}/matrix/main/0/send", 1))
            main[0] += out * send * math.cos((pan + 1) * math.pi / 4)
            main[1] += out * send * math.sin((pan + 1) * math.pi / 4)
            for k in range(14):
                aux[k] += out * float(v(f"mix/chan/{n}/matrix/aux/{k}/send", 0))
        gain = float(v("mix/main/0/matrix/fader", 1))
        main = [min(1.0, m * gain) for m in main]
        if solos:  # the monitor hears the soloed channels instead of the main mix
            hear = sum(post[n] * float(v(f"mix/chan/{n}/matrix/fader", 0)) for n in solos) * math.cos(math.pi / 4)
            monitor = [min(1.0, hear)] * 2
        else:
            monitor = list(main)
        return {POST_FX: post, REVERB: [0.0] * 2, GROUP: [0.0] * 6, MAIN: main, AUX: [min(1.0, a) for a in aux], MONITOR: monitor}

    def _levels(self, t: float) -> tuple[list[float], list[float]]:
        """(ext/input, mix/level) as amplitudes at time t."""
        banks = self.banks()
        counts = dict(banks)
        mix = self._mix(t, counts.get(POST_FX, 0))
        mix_levels: list[float] = []
        for bank in MIX_ORDER:
            mix_levels += (mix[bank] + [0.0] * counts.get(bank, 0))[: counts.get(bank, 0)]
        inputs: list[float] = []
        physical = 0
        for bank, n in banks:
            if bank in mix:
                inputs += (mix[bank] + [0.0] * n)[:n]
            elif self.mode == TONE:  # the tone is played from the computer, its first channels
                inputs += [self.tone_level if bank == COMPUTER and i < self.tone_channels else 0.0 for i in range(n)]
            else:  # the physical inputs and Computer: channel after channel takes the first sources
                inputs += [self._source(physical + i, t) for i in range(n)]
                physical += n
        return inputs, mix_levels

    # ---------------------------------------------------------------- the endpoint
    def etag(self, now: Optional[float] = None) -> int:
        now = self.clock() if now is None else now
        return int((now - self._start) * ETAG_RATE) + 1000

    def render(self, groups: list[str], now: Optional[float] = None) -> dict[str, list[int]]:
        """The json for a request: only the groups asked for, each key an array of integers."""
        now = self.clock() if now is None else now
        t = now - self._start
        out: dict[str, list[int]] = {}
        wanted = set(groups)
        banks = dict(self.banks())
        quantise = lambda values, scale: [max(0, min(scale, round(a * scale))) for a in values]  # noqa: E731
        if "ext/input" in wanted:
            out["ext/input"] = quantise(self._levels(t)[0], INPUT_SCALE)
        if "mix/level" in wanted:
            newest = int(t * SLOT_RATE)
            for slot in range(SLOTS):
                age = (newest - slot) % SLOTS  # slots behind the newest
                at = max(0.0, (newest - age) / SLOT_RATE)
                out[f"mix/level/{slot}"] = quantise(self._levels(at)[1], LEVEL_SCALE)
        count = banks.get(POST_FX, 0)
        if "mix/comp" in wanted:
            out["mix/comp/gain"] = [LEVEL_SCALE] * count
            out["mix/comp/level"] = [0] * count
        if "mix/gate" in wanted:
            out["mix/gate/level"] = [0] * count
        if "mix/leveler" in wanted:
            out["mix/leveler/gain"] = [LEVEL_SCALE] * LEVELER_COUNT
        return out
