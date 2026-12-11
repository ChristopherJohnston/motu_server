"""
Build api_schema.json, the list of datastore paths with their type, permission and range, from the text of
MOTU's "AVB Web API" document (`pdftotext -layout "MOTU AVB Web API.pdf" api.txt`).

    python tools/build_schema.py api.txt src/package/motu_server/api_schema.json

Only facts are kept (path patterns, types, permissions, ranges), not the document's text. A few keys that real
interfaces have but the document does not describe are added at the end, marked "observed".
"""
import json
import re
import sys

PATH = re.compile(
    r"^(?:(?:ext|mix|avb|host)(?:/[A-Za-z0-9_<>.\-]+)+|uid|locked|firmware_version|update_channel|dac_mode(?:_valid)?)\s*$"
)

# Seen on a real interface (a 1248 on firmware with mixer 1.1.0) but not in the document. Types are inferred.
OBSERVED = [
    {"path": "mix/monitor/<index>/solocount", "type": "int", "perm": "r",
     "note": "the number of soloed strips; the device updates it when a solo changes"},
    {"path": "ext/presets/load", "type": "int", "perm": "rw", "note": "write a preset id to load it"},
    {"path": "ext/presets/device", "type": "string_list", "perm": "r", "note": "id:name pairs of global presets"},
    {"path": "ext/presets/user", "type": "string_list", "perm": "r", "note": "id:name:kind triples"},
]


def parse(text: str) -> list[dict]:
    entries: list[dict] = []
    current = None
    for line in text.split("\n"):
        stripped = line.strip()
        # a path starts a line at the left margin; the same text indented is part of a description
        if PATH.match(stripped) and (len(line) - len(line.lstrip())) < 6:
            current = {"path": stripped, "type": None, "perm": None, "min": None, "max": None, "unit": None}
            entries.append(current)
            continue
        if current is None:
            continue
        for key, label in (("type", "Type"), ("perm", "Permission"), ("unit", "Unit")):
            match = re.match(rf"{label}:\s*(.+)", stripped)
            if match and current[key] is None:
                current[key] = match.group(1).strip()
        for key, label in (("min", "Minimum Value"), ("max", "Maximum Value")):
            match = re.match(rf"{label}:\s*(-?[\d.]+)", stripped)
            if match and current[key] is None:
                current[key] = float(match.group(1))
    return [e for e in entries if e["type"] and e["perm"]]


def main(source: str, target: str) -> None:
    with open(source) as f:
        entries = parse(f.read())
    known = {e["path"] for e in entries}
    entries += [dict(e, observed=True) for e in OBSERVED if e["path"] not in known]
    with open(target, "w") as f:
        json.dump(entries, f, indent=1)
        f.write("\n")
    print(f"{len(entries)} paths -> {target}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
