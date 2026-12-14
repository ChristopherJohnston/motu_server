#!/usr/bin/env python3
"""
Record a MOTU AVB interface's meters and every datastore change for a while, to see which meter entries move when you change
something (see docs/meters.md). It only reads: it makes GET requests to /meters and a long poll of /datastore.

    tools/capture_meters.py 1248.local 60 capture.json

Play a signal and change settings (faders, mutes, sends, trims, what is on the faders in a client) while it runs. The JSON has
the meter frames [(seconds, etag, frame)] and the datastore changes [(seconds, changed keys)]. Then, for example, list the
entries of mix/level that are above zero in each few seconds, or the datastore keys that changed.
"""
import json
import sys
import threading
import time
import urllib.error
import urllib.request

GROUPS = "mix/gate:mix/comp:mix/level:mix/leveler:ext/input"


def main() -> None:
    host = sys.argv[1] if len(sys.argv) > 1 else "localhost:8888"
    seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 30
    path = sys.argv[3] if len(sys.argv) > 3 else "capture.json"
    base = host if host.startswith("http") else f"http://{host}"
    started = time.time()
    meters: list = []
    changes: list = []

    def poll_meters() -> None:
        while time.time() - started < seconds:
            try:
                with urllib.request.urlopen(f"{base}/meters?meters={GROUPS}", timeout=5) as response:
                    meters.append((round(time.time() - started, 3), response.headers.get("ETag"), json.load(response)))
            except OSError:
                pass
            time.sleep(0.1)

    def watch_datastore() -> None:
        etag = None
        while time.time() - started < seconds:
            request = urllib.request.Request(f"{base}/datastore?client=4243")
            if etag:
                request.add_header("If-None-Match", etag)
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    etag = response.headers.get("ETag")
                    data = json.load(response)
                    if len(data) < 2000:  # the first read is the whole datastore
                        changes.append((round(time.time() - started, 3), data))
            except urllib.error.HTTPError as err:
                if err.code != 304:
                    time.sleep(1)
            except OSError:
                time.sleep(1)

    poller = threading.Thread(target=poll_meters)
    poller.start()
    threading.Thread(target=watch_datastore, daemon=True).start()
    poller.join()
    with open(path, "w") as f:
        json.dump({"meters": meters, "changes": changes}, f)
    print(f"{len(meters)} meter frames and {len(changes)} datastore changes written to {path}")


if __name__ == "__main__":
    main()
