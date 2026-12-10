"""
Ready-made interfaces to emulate: a captured datastore with the identifying parts made up (see
tools/sanitise_capture.py), and the global presets it offers.
"""
import json
import re
from importlib import resources
from typing import Any

# What loading a global preset sets: the mixer, and each input and output channel's name, routing and preamp.
PRESET_STATE = re.compile(r"^(?:mix/.*|ext/(?:ibank|obank)/\d+/ch/\d+/(?:name|src|trim|48V|pad|phase))$")
PRESET_LOAD = "ext/presets/load"


def profile_names() -> list[str]:
    return sorted(
        p.name[: -len(".json")]
        for p in resources.files("motu_server").joinpath("profiles").iterdir()
        if p.name.endswith(".json")
    )


def load_profile(name: str) -> dict[str, Any]:
    path = resources.files("motu_server").joinpath("profiles", f"{name}.json")
    if not path.is_file():
        raise ValueError(f"no profile called {name!r}; there are {', '.join(profile_names())}")
    with path.open() as f:
        return json.load(f)


def default_presets(flat: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """
    The interface's global presets (ext/presets/device is "id:name:id:name") as the state loading each one sets.
    The first is the state the profile starts in, so loading it puts everything back; each later one is that
    state with every channel muted and unsoloed, which is enough to see a preset replace the state.
    """
    parts = str(flat.get("ext/presets/device", "")).split(":")
    ids = parts[0::2]
    baseline = {k: v for k, v in flat.items() if PRESET_STATE.match(k)}
    presets: dict[str, dict[str, Any]] = {}
    for n, preset_id in enumerate(ids):
        state = dict(baseline)
        if n > 0:
            for key in state:
                if re.match(r"^mix/chan/\d+/matrix/mute$", key):
                    state[key] = 1
                elif re.match(r"^mix/(?:chan|group|reverb)/\d+/matrix/solo$", key):
                    state[key] = 0
        presets[preset_id] = state
    return presets
