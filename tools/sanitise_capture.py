"""
Turn a capture of a real interface's datastore (a flat `GET /datastore` saved as JSON) into a profile the emulator
can load: device ids and LAN addresses are replaced with made-up ones. The profile stays flat, like the device's
own datastore, which is how the emulator stores it too.

    python tools/sanitise_capture.py capture.json src/package/motu_server/profiles/studio-1248.json

Names of channels, mixes and presets are kept, since they carry no identity. The tool refuses to write a file that
still contains anything that looks like a home address or hostname.
"""
import json
import re
import sys

# 16 hex digits: MOTU's address prefix, then the device's own part
UID = re.compile(r"\b0001f2fffe[0-9a-f]{6}\b")
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
LEFTOVERS = re.compile(r"\.local|johnno|@|\b10\.73\.|\b192\.168\.", re.IGNORECASE)


def build_maps(flat: dict) -> tuple[dict, dict]:
    uids: dict[str, str] = {}
    ips: dict[str, str] = {}
    texts = [str(k) for k in flat] + [str(v) for v in flat.values()]
    for text in texts:
        for uid in UID.findall(text):
            uids.setdefault(uid, f"0001f2fffe{len(uids) + 1:06x}")
        for ip in IPV4.findall(text):
            if all(0 <= int(part) <= 255 for part in ip.split(".")) and ip.split(".")[0] != "0":
                # documentation range, keeping the last number so devices stay distinguishable
                ips.setdefault(ip, f"192.0.2.{ip.rsplit('.', 1)[1]}")
    return uids, ips


def sanitise(flat: dict) -> dict:
    uids, ips = build_maps(flat)

    def clean(text: str) -> str:
        text = UID.sub(lambda m: uids[m.group(0)], text)
        return IPV4.sub(lambda m: ips.get(m.group(0), m.group(0)), text)

    out = {}
    for key, value in flat.items():
        out[clean(key)] = clean(value) if isinstance(value, str) else value
    return out


def main(source: str, target: str) -> None:
    with open(source) as f:
        flat = json.load(f)
    if not isinstance(flat, dict) or not all("/" in k or isinstance(v, (int, float, str)) for k, v in flat.items()):
        raise SystemExit("expected a flat datastore capture: {path: value}")
    clean = sanitise(flat)
    leftovers = [(k, v) for k, v in clean.items() if LEFTOVERS.search(k) or LEFTOVERS.search(str(v))]
    if leftovers:
        for key, value in leftovers[:20]:
            print(f"still looks personal: {key} = {value}", file=sys.stderr)
        raise SystemExit(f"{len(leftovers)} values need a look before this can be published")
    with open(target, "w") as f:
        json.dump(clean, f, indent=0, sort_keys=True)
        f.write("\n")
    print(f"{len(clean)} keys -> {target}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
