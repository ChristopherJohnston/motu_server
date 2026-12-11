"""
Demo mode: the interface plays itself, the way a digital console on a shop floor does, so that a client can be
shown (or tested) against moving faders, pans, mutes, solos and preamp gains with nobody at the desk.

The moves are a pure function of time (see Demo.step), so a demo is repeatable and testable; the runner writes
them through the datastore's normal write path, so clients see exactly what they would see from a real device.
"""
import asyncio
import logging
import math
import random
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from motu_server.datastore import Datastore

logger = logging.getLogger(__name__)

FEATURES = ("faders", "pans", "mutes", "solos", "gains", "meters")
FADER_MAX = 4.0
# A write is only made when a value moved by at least this much: a quiet channel is not rewritten ten times a second.
MIN_MOVE = {"fader": 0.004, "pan": 0.01, "trim": 1}


@dataclass
class Performer:
    """One strip's moves: where it rests, and how far and how fast it wanders from there."""
    key: str
    rest: float
    depth: float
    period: float
    phase: float


@dataclass
class Demo:
    store: Datastore
    rate: float = 10.0  # steps per second
    speed: float = 1.0  # how fast the moves go
    features: set[str] = field(default_factory=lambda: set(FEATURES))
    seed: int = 1
    meters: Optional[Any] = None  # motu_server.meters.Meters: music-like levels while the demo plays
    running: bool = False
    clock: float = 0.0
    _task: Optional[asyncio.Task] = None
    _last: dict[str, Any] = field(default_factory=dict)
    _faders: list[Performer] = field(default_factory=list)
    _pans: list[Performer] = field(default_factory=list)
    _gains: list[Performer] = field(default_factory=list)
    _mutes: list[tuple[str, float, float]] = field(default_factory=list)
    _solos: list[str] = field(default_factory=list)

    # ------------------------------------------------------------------ planning
    def plan(self) -> None:
        """Choose who plays what, from the state the interface is in now. Called when the demo starts."""
        data = self.store.read("")
        rng = random.Random(self.seed)
        self._last = {}
        chans = sorted({int(m.group(1)) for k in data if (m := re.match(r"^mix/chan/(\d+)/matrix/fader$", k))})
        live = [c for c in chans if float(data[f"mix/chan/{c}/matrix/fader"]) > 0.01][:16]

        self._faders = [
            Performer(f"mix/chan/{c}/matrix/fader", float(data[f"mix/chan/{c}/matrix/fader"]),
                      rng.uniform(0.12, 0.35), rng.uniform(14, 40), rng.uniform(0, math.tau))
            for c in live
        ]
        self._pans = [
            Performer(f"mix/chan/{c}/matrix/pan", 0.0, rng.uniform(0.3, 0.9), rng.uniform(20, 60), rng.uniform(0, math.tau))
            for c in live if f"mix/chan/{c}/matrix/pan" in data
        ][:8]
        self._mutes = [(f"mix/chan/{c}/matrix/mute", rng.uniform(25, 70), rng.uniform(0, 70)) for c in live[:6]]
        self._solos = [f"mix/chan/{c}/matrix/solo" for c in live if f"mix/chan/{c}/matrix/solo" in data]
        self._gains = [
            Performer(trim, float(data[trim]), 3.0, rng.uniform(25, 60), rng.uniform(0, math.tau))
            for trim in sorted(data)
            if re.match(r"^ext/ibank/\d+/ch/\d+/trim$", trim) and trim.rsplit("/", 1)[0] + "/48V" in data
        ][:8]

    # ------------------------------------------------------------------ moves
    @staticmethod
    def _swing(p: Performer, t: float) -> float:
        """How far from rest the strip is at time t."""
        return p.depth * math.sin(math.tau * t / p.period + p.phase)

    def step(self, t: float) -> dict[str, Any]:
        """What the demo sets at time t (seconds of demo time): only values that moved enough to be worth sending."""
        want: dict[str, Any] = {}
        if "faders" in self.features:
            for p in self._faders:
                want[p.key] = round(min(FADER_MAX, max(0.0, p.rest * (1 + self._swing(p, t)))), 4)
        if "pans" in self.features:
            for p in self._pans:
                want[p.key] = round(max(-1.0, min(1.0, p.rest + self._swing(p, t))), 3)
        if "gains" in self.features:
            for p in self._gains:
                want[p.key] = round(p.rest + self._swing(p, t))  # the preamp moves in whole dB
        if "mutes" in self.features:
            for key, period, offset in self._mutes:
                want[key] = 1 if ((t + offset) % period) > period * 0.8 else 0
        if "solos" in self.features and self._solos:
            cycle = 40.0
            n = int(t // cycle)
            soloing = (t % cycle) > cycle * 0.7  # solo one strip for the last part of each cycle
            for i, key in enumerate(self._solos):
                want[key] = 1 if soloing and i == n % len(self._solos) else 0

        changes = {}
        for key, value in want.items():
            old = self._last.get(key)
            kind = "fader" if key.endswith("/fader") else "pan" if key.endswith("/pan") else "trim" if key.endswith("/trim") else None
            if old is None or (kind is None and old != value) or (kind and abs(value - old) >= MIN_MOVE[kind]):
                changes[key] = value
        return changes

    # ------------------------------------------------------------------ running
    async def _run(self) -> None:
        interval = 1.0 / self.rate
        while True:
            self.clock += interval * self.speed
            changes = self.step(self.clock)
            if changes:
                self._last.update(changes)
                try:
                    await self.store.write("", changes)
                except Exception:  # a strict model may refuse a value: the show goes on
                    logger.exception("Demo write refused")
            await asyncio.sleep(interval)

    def start(self) -> None:
        if self.running:
            return
        self.plan()
        if self.meters is not None and "meters" in self.features:
            self.meters.mode = "demo"
        self.running = True
        self._task = asyncio.ensure_future(self._run())
        logger.info(f"Demo started: {len(self._faders)} faders, {len(self._pans)} pans, {len(self._gains)} gains")

    def stop(self) -> None:
        if self.meters is not None and self.meters.mode == "demo":
            self.meters.mode = "silent"
        if self._task:
            self._task.cancel()
            self._task = None
        self.running = False

    def status(self) -> dict[str, Any]:
        return {"running": self.running, "speed": self.speed, "rate": self.rate, "features": sorted(self.features),
                "clock": round(self.clock, 1)}
