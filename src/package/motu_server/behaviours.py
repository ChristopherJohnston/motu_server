"""
What the device does with a write, beyond storing it.

The datastore itself is a plain key-value store. A real interface also checks what it is given, keeps values
in range, and updates values of its own when something changes (the solo count, the state a preset loads).
This model does the same, from the documented schema (see schema.py) plus a few behaviours seen on a real 1248.

Two modes. Lenient (the default) behaves like a forgiving device: numbers as text are read as numbers, values
outside a range are clamped, and anything else is stored. Strict rejects what a client should not be doing:
writing a read-only or unknown path, a key that this channel does not have (48V on a line input), the wrong
type, or a value out of range. Strict is for checking a client against the device's rules.

What is documented is marked below; the rest was seen on a 1248 or is a choice made here.
"""
import re
from typing import Any, Mapping, Optional

from motu_server.datastore import WriteRejected
from motu_server.schema import Entry, Schema, load_schema

SOLO = re.compile(r"^mix/(?:chan|group|reverb)/\d+/matrix/solo$")
SOLO_COUNT = "mix/monitor/0/solocount"
TRIM = re.compile(r"^(ext/(?:ibank|obank)/\d+/ch/\d+)/trim$")
PRESET_LOAD = "ext/presets/load"

_DROP = object()


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class DeviceModel:
    def __init__(
        self,
        schema: Optional[Schema] = None,
        strict: bool = False,
        presets: Optional[Mapping[str, Mapping[str, Any]]] = None,
    ) -> None:
        self.schema = schema or load_schema()
        self.strict = strict
        # global presets by id: the paths and values loading one sets
        self.presets = dict(presets or {})

    # ----- checks

    def _reject(self, status: int, message: str) -> None:
        if self.strict:
            raise WriteRejected(status, message)

    def _range(self, path: str, entry: Entry, data: Mapping[str, Any], updates: Mapping[str, Any]):
        """The allowed (minimum, maximum) for a path, if it has one: its documented range, or the channel's trimRange."""
        trim = TRIM.match(path)
        if trim:
            text = updates.get(f"{trim.group(1)}/trimRange", data.get(f"{trim.group(1)}/trimRange"))
            low, _, high = str(text).partition(":")
            if _number(low) is not None and _number(high) is not None:
                return float(low), float(high)
        if entry.minimum is not None and entry.maximum is not None:
            return entry.minimum, entry.maximum
        return None

    def _check(self, path: str, raw: Any, data: Mapping[str, Any], updates: Mapping[str, Any]) -> Any:
        entry = self.schema.lookup(path)
        exists = path in data

        if entry is None:
            if not exists:
                self._reject(404, f"{path} is not a datastore path")
            return raw
        if not entry.writable:
            self._reject(403, f"{path} is read-only")
            return _DROP if self.strict else raw
        if "opt" in entry.modifiers and not exists:
            self._reject(404, f"{path} is not available on this channel")
            return raw

        if entry.base in ("int", "real"):
            number = _number(raw)
            if number is None:
                self._reject(400, f"{path} needs a number, got {raw!r}")
                return raw
            if entry.base == "int" and number != int(number):
                self._reject(400, f"{path} needs a whole number, got {raw!r}")
                number = round(number)
            value: Any = int(number) if entry.base == "int" else number
            if "bool" not in entry.modifiers:
                limits = self._range(path, entry, data, updates)
                if limits and not limits[0] <= value <= limits[1]:
                    self._reject(400, f"{path} must be {limits[0]:g} to {limits[1]:g}, got {raw!r}")
                    value = min(max(value, limits[0]), limits[1])
                    value = int(value) if entry.base == "int" else value
            return value

        if not isinstance(raw, str):
            self._reject(400, f"{path} needs text, got {raw!r}")
            return str(raw)
        return raw

    # ----- effects

    def _derived(self, data: Mapping[str, Any], out: dict[str, Any]) -> None:
        """Values the device updates itself after a write."""
        if PRESET_LOAD in out:
            preset = self.presets.get(str(out[PRESET_LOAD]))
            if preset is None:
                self._reject(404, f"there is no preset {out[PRESET_LOAD]}")
            else:
                # loading a preset sets the state it holds; the load key keeps what was written
                out.update({k: v for k, v in preset.items() if k != PRESET_LOAD})

        if (SOLO_COUNT in data or SOLO_COUNT in out) and any(SOLO.match(k) for k in out):
            soloed = {k: v for k, v in data.items() if SOLO.match(k)}
            soloed.update({k: v for k, v in out.items() if SOLO.match(k)})
            out[SOLO_COUNT] = sum(1 for v in soloed.values() if (_number(v) or 0) > 0)

    def process(self, data: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for path, raw in updates.items():
            value = self._check(path, raw, data, updates)
            if value is not _DROP:
                out[path] = value
        self._derived(data, out)
        return out
