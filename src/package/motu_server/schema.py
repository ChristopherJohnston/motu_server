"""
What the datastore API says about each path: its type, whether a client may write it, and its range.

The list in api_schema.json comes from MOTU's "AVB Web API" document (see tools/build_schema.py). Paths have
placeholders in angle brackets (<index>, <uid>, <ibank_or_obank>) that stand for one path component.
"""
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Optional


@dataclass(frozen=True)
class Entry:
    path: str
    type: str
    perm: str
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    observed: bool = False

    @property
    def base(self) -> str:
        """string, int, real or semver."""
        return self.type.split("_")[0]

    @property
    def modifiers(self) -> set[str]:
        return set(self.type.split("_")[1:])

    @property
    def writable(self) -> bool:
        return self.perm == "rw"


def _pattern(path: str) -> re.Pattern:
    parts = []
    for part in path.split("/"):
        if part == "<ibank_or_obank>":
            parts.append("(?:ibank|obank)")
        elif part.startswith("<") and part.endswith(">"):
            parts.append("[^/]+")
        else:
            parts.append(re.escape(part))
    return re.compile("^" + "/".join(parts) + "$")


class Schema:
    def __init__(self, entries: list[Entry]) -> None:
        # a path with fewer placeholders is more specific, so is tried first
        ordered = sorted(entries, key=lambda e: e.path.count("<"))
        self._entries = [(_pattern(e.path), e) for e in ordered]
        self.lookup = lru_cache(maxsize=20000)(self._lookup)

    def _lookup(self, path: str) -> Optional[Entry]:
        for pattern, entry in self._entries:
            if pattern.match(path):
                return entry
        return None

    def __len__(self) -> int:
        return len(self._entries)


def load_schema() -> Schema:
    with resources.files("motu_server").joinpath("api_schema.json").open() as f:
        raw = json.load(f)
    return Schema(
        [
            Entry(
                path=e["path"],
                type=e["type"],
                perm=e["perm"],
                minimum=e.get("min"),
                maximum=e.get("max"),
                observed=bool(e.get("observed")),
            )
            for e in raw
        ]
    )
