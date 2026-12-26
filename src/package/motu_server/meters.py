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

What is on the meters comes from signals on the interface's inputs: silence, a tone (to calibrate against) or the demo's
music-like levels. The levels then flow the way they do on the device: an analog input has a level at its connector in dBu
and the trim (and a mic's pad) turn that into the dBFS the converter reads, which is what ext/input shows; each mixer
channel is patched from an input (ext/obank/<Mix In>/ch/n/src) and its Post FX level is that input's level, before the fader;
mute, fader, pan and sends then make the main, aux and monitor levels. So a trim moved in the setup page moves the input
meter, the channel meter and the buses together. The numbers are whole numbers: ext/input stops
at 255 (and rounds to the nearest), and mix/level, which truncates and is not clipped (the mixer has headroom), can go well above 1000.
"""
import math
import random
import re
import time
from functools import lru_cache
from typing import Any, Callable, Optional

from motu_server.datastore import Datastore

BANK_KEY = re.compile(r"^ext/(ibank|obank)/(\d+)/(?:calcCh|name)$")
SLOTS = 15
SLOT_RATE = 15.5  # new slots a second
ETAG_RATE = 85.3  # the meter clock's ticks a second
INPUT_SCALE = 255
LEVEL_SCALE = 1000
LEVEL_MAX = 32767  # an arbitrary ceiling: the real device was seen at about 5000
LEVELER_COUNT = 5
SILENT, TONE, DEMO = "silent", "tone", "demo"
MODES = (SILENT, TONE, DEMO)
COMPUTER = 6
POST_FX, REVERB, GROUP, MAIN, AUX, MONITOR = 23, 24, 25, 26, 27, 28  # the mixer's own input banks
MIX_ORDER = (POST_FX, REVERB, GROUP, MAIN, AUX, MONITOR)
INPUTS_KEPT = 1000  # how many past ext/input arrays are remembered, by meter clock (about 12 seconds of them)
KNOWN_GROUPS = frozenset({"ext/input", "mix/level", "mix/comp", "mix/gate", "mix/leveler"})


@lru_cache(maxsize=1024)
def _character(seed: int) -> tuple[float, float, float, float]:
    """The rates and phases of the made-up music on one input."""
    rng = random.Random(seed)
    return rng.uniform(0.15, 0.6), rng.uniform(1.5, 4.0), rng.uniform(0, 6.3), rng.uniform(0, 6.3)


class Meters:
    def __init__(self, store: Datastore, clock: Callable[[], float] = time.monotonic, seed: int = 1) -> None:
        self.store = store
        self.clock = clock
        self.mode = SILENT
        self.tone_level = 0.5  # the amplitude of a tone on a digital input (0 to 1)
        self.tone_dbu: Optional[float] = None  # the level of a tone on an analog input, at its connector
        self.tone_inputs: list[tuple[int, int]] = [(COMPUTER, 0), (COMPUTER, 1)]  # (bank, channel), as played by the computer
        self.seed = seed
        self._start = clock()
        # Several clients poll these many times a second, so each thing is worked out once: which banks there are until the
        # set of paths changes, and a frame until a value or what is playing changes.
        self._layout: tuple[int, list[int], list[int]] = (-1, [], [])
        self._frames_for: Any = None
        self._frames: dict[int, list[int]] = {}
        self._now_input: Optional[tuple[int, list[int]]] = None
        self._sent_inputs: dict[int, list[int]] = {}  # ext/input as it was at a tick of the meter clock

    def _bank_numbers(self) -> tuple[list[int], list[int]]:
        """The (input banks, output banks) there are. This looks at every path, of which there are thousands."""
        if self._layout[0] != self.store.layout_revision:
            found: tuple[set[int], set[int]] = (set(), set())
            for key in self.store.keys():
                if m := BANK_KEY.match(key):
                    found[0 if m.group(1) == "ibank" else 1].add(int(m.group(2)))
            self._layout = (self.store.layout_revision, sorted(found[0]), sorted(found[1]))
        return self._layout[1], self._layout[2]

    def _forget_if_changed(self) -> None:
        """Drop what was worked out if a value in the datastore, or what is playing, is no longer what it was worked out from."""
        current = (self.store.revision, self.mode, self.tone_level, self.tone_dbu, tuple(self.tone_inputs), self.seed)
        if current != self._frames_for:
            self._frames_for = current
            self._frames.clear()
            self._now_input = None

    # ---------------------------------------------------------------- layout
    def banks(self) -> list[tuple[int, int]]:
        """(bank, channels in use) for every input bank, in order."""
        counts = ((b, self.store.value(f"ext/ibank/{b}/calcCh")) for b in self._bank_numbers()[0])
        return [(b, int(count)) for b, count in counts if count is not None]

    def status(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "level": self.tone_level,
            "dbu": self.tone_dbu,
            "inputs": [f"{bank}:{channel}" for bank, channel in self.tone_inputs],
        }

    # ---------------------------------------------------------------- the analog chain
    def full_scale_dbu(self, bank: int, channel: int) -> Optional[float]:
        """
        The level at the connector, in dBu, that reads 0 dBFS on an analog input, as the interfaces' specifications give it
        (Appendix B of the guides): a line input is 24 less its trim; a mic input is 4 plus 20 with its pad in, less its gain. None
        for an input with no figure (digital, or the guitar input).
        """
        v = self.store.value
        base = f"ext/ibank/{bank}/ch/{channel}"
        trim = float(v(f"{base}/trim", 0))
        if v(f"{base}/48V") is not None:
            return 4 + (20 if v(f"{base}/pad", 0) else 0) - trim
        if v(f"{base}/trim") is not None and v(f"ext/ibank/{bank}/name") != "Guitar":
            return 24 - trim
        return None

    # ---------------------------------------------------------------- what is playing
    @staticmethod
    def _envelope(seed: int, t: float) -> float:
        """A music-like swell with faster hits on it, 0 to 1."""
        f1, f2, p1, p2 = _character(seed)
        return (0.3 + 0.7 * abs(math.sin(math.tau * f1 * t + p1))) * (0.55 + 0.45 * abs(math.sin(math.tau * f2 * t + p2)))

    def _input_level(self, bank: int, channel: int, t: float) -> float:
        """The amplitude the converter reads on an input at time t (1.0 is 0 dBFS; above it clips)."""
        full_scale = self.full_scale_dbu(bank, channel)
        if self.mode == TONE:
            if (bank, channel) not in self.tone_inputs:
                return 0.0
            if full_scale is not None and self.tone_dbu is not None:
                return 10 ** ((self.tone_dbu - full_scale) / 20)  # a level at the connector, through the trim
            return self.tone_level
        if self.mode != DEMO:
            return 0.0
        seed = self.seed * 100_003 + bank * 257 + channel
        envelope = self._envelope(seed, t)
        if full_scale is None:  # digital: a level in dBFS
            return 0.3 * envelope
        # an analog signal has a level at the connector: a mic is quiet, a line is at line level
        peak_dbu = -32.0 if self.store.value(f"ext/ibank/{bank}/ch/{channel}/48V") is not None else 6.0
        return 10 ** ((peak_dbu + 20 * math.log10(max(envelope, 1e-6)) - full_scale) / 20)

    def _mix_in(self) -> Optional[int]:
        """The output bank the mixer's channels take their inputs from (named Mix In)."""
        return next((b for b in self._bank_numbers()[1] if self.store.value(f"ext/obank/{b}/name") == "Mix In"), None)

    def _channel_input(self, mix_in: Optional[int], n: int) -> Optional[tuple[int, int]]:
        """The (bank, channel) mixer channel n is patched from."""
        src = self.store.value(f"ext/obank/{mix_in}/ch/{n}/src") if mix_in is not None else None
        m = re.match(r"^(\d+):(\d+)$", str(src or ""))
        return (int(m.group(1)), int(m.group(2))) if m else None

    def _mix(self, t: float, count: int) -> dict[int, list[float]]:
        """What the mixer's own banks carry at time t, from the inputs the channels are patched from and the datastore's
        channel faders, mutes, sends and solos, before the buses' own faders. The levels are not clipped: the mixer has headroom."""
        v = self.store.value
        mix_in = self._mix_in()
        patched = [self._channel_input(mix_in, n) for n in range(count)]
        post = [self._input_level(*src, t) if src else 0.0 for src in patched]  # before the fader, as the device's Post FX levels are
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
        # the buses' own faders are not in these levels (a client multiplies by them, as the Touch Console does): moving an aux's
        # fader on a 1248 did not move its meter entries, and the main is the same
        if solos:  # the monitor hears the soloed channels instead of the main mix
            hear = sum(post[n] * float(v(f"mix/chan/{n}/matrix/fader", 0)) for n in solos) * math.cos(math.pi / 4)
            monitor = [hear, hear]
        else:
            monitor = list(main)
        return {POST_FX: post, REVERB: [0.0] * 2, GROUP: [0.0] * 6, MAIN: main, AUX: aux, MONITOR: monitor}

    def _levels(self, t: float) -> tuple[list[float], list[float]]:
        """(ext/input, mix/level) as amplitudes at time t."""
        banks = self.banks()
        counts = dict(banks)
        mix = self._mix(t, counts.get(POST_FX, 0))
        mix_levels: list[float] = []
        for bank in MIX_ORDER:
            mix_levels += (mix[bank] + [0.0] * counts.get(bank, 0))[: counts.get(bank, 0)]
        inputs: list[float] = []
        for bank, n in banks:
            if bank in mix:
                inputs += (mix[bank] + [0.0] * n)[:n]
            else:  # the physical inputs and Computer: what the converter reads, trim included
                inputs += [self._input_level(bank, i, t) for i in range(n)]
        return inputs, mix_levels

    # ---------------------------------------------------------------- the endpoint
    def etag(self, now: Optional[float] = None) -> int:
        now = self.clock() if now is None else now
        return int((now - self._start) * ETAG_RATE) + 1000

    def frame_etag(self, frame: int) -> int:
        """The meter clock when frame number `frame` was written."""
        return int(frame / SLOT_RATE * ETAG_RATE) + 1000

    def render(
        self, groups: list[str], now: Optional[float] = None, since: Optional[int] = None
    ) -> dict[str, list[int]]:
        """
        The json for a request: only the groups asked for, each key an array of integers. With `since` (the ETag the client
        last had, from If-None-Match) mix/level has only the frames written after it, and ext/input only if it has changed;
        without it the whole ring (the last 15 frames) and ext/input. Frames are in the order they were written, oldest
        first, so the last key is the newest. A frame is a mix/level/<n> key, n being its place in the ring of 15.
        """
        now = self.clock() if now is None else now
        t = now - self._start
        tick = self.etag(now)
        self._forget_if_changed()
        out: dict[str, list[int]] = {}
        wanted = set(groups)
        banks = dict(self.banks())
        # from the tones played into a 1248: ext/input rounds to the nearest (-6 dBFS, 127.8, read 128) and clips at full scale;
        # mix/level truncates (0 dBFS read 999, -20 dBFS read 99) and is not clipped, the mixer having headroom
        round_input = lambda values: [max(0, min(INPUT_SCALE, int(a * INPUT_SCALE + 0.5))) for a in values]  # noqa: E731
        truncate_level = lambda values: [max(0, min(LEVEL_MAX, int(a * LEVEL_SCALE + 1e-9))) for a in values]  # noqa: E731
        if "mix/level" in wanted:
            newest = int(t * SLOT_RATE)
            frames = [n for n in range(max(0, newest - SLOTS + 1), newest + 1) if since is None or self.frame_etag(n) > since]
            for n in frames:
                if n not in self._frames:
                    self._frames[n] = truncate_level(self._levels(n / SLOT_RATE)[1])
                out[f"mix/level/{n % SLOTS}"] = self._frames[n]
            for n in [n for n in self._frames if n <= newest - SLOTS]:  # overwritten in the ring
                del self._frames[n]
        count = banks.get(POST_FX, 0)
        if "ext/input" in wanted:
            if self._now_input is None or self._now_input[0] != tick:
                self._now_input = (tick, round_input(self._levels(t)[0]))
            current = self._now_input[1]
            before = self._sent_inputs.get(since) if since is not None else None
            if before is None and since is not None:  # from longer ago than is remembered
                before = round_input(self._levels(max(0.0, (since - 1000) / ETAG_RATE))[0])
            self._sent_inputs[tick] = current
            while len(self._sent_inputs) > INPUTS_KEPT:
                del self._sent_inputs[next(iter(self._sent_inputs))]
            if before is None or before != current:  # the device sends it when it has changed
                out["ext/input"] = current
        if "mix/comp" in wanted:
            out["mix/comp/gain"] = [LEVEL_SCALE] * count
            out["mix/comp/level"] = [0] * count
        if "mix/gate" in wanted:
            out["mix/gate/level"] = [0] * count
        if "mix/leveler" in wanted:
            out["mix/leveler/gain"] = [LEVEL_SCALE] * LEVELER_COUNT
        return out
