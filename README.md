# MOTU AVB Development Server

A tornado web server emulating a MOTU AVB interface's datastore API. Enables development of tools to read and manipulate the datastore without requiring an active interface.

For Datastore API, see [MOTU AVB Datastore API Docs](https://cdn-data.motu.com/downloads/audio/AVB/docs/MOTU%20AVB%20Web%20API.pdf)

For a websocket bridge, see [MOTU AVB Websocket Bridge](https://github.com/ChristopherJohnston/motu_websocket_bridge)

# Usage

In the command line, call:

```
./run --profile studio-1248 --port 8888
```

alternatively:

```
make run
```

For HTTP request examples, see [requests.http](./requests.http) (Requires [REST Client extension](https://marketplace.visualstudio.com/items?itemName=humao.rest-client))

## What it emulates

The datastore is a flat map of paths to values, like the device's own. It serves `GET` with ETags and the 15 second long poll (a waiting client is told everything that changed since its ETag, except its own changes), and `PATCH`, or `POST`, to write.

On top of the store sits a model of what the device does with a write (`behaviours.py`), driven by the paths, types, permissions and ranges in MOTU's API document (`api_schema.json`, built by `tools/build_schema.py`):

- numbers sent as text are read as numbers, and a value outside its range is clamped: faders 0 to 4, pan -1 to 1, trim within the channel's own `trimRange`;
- `mix/monitor/0/solocount` follows the solos, so Clear solo gives 0;
- writing a preset id to `ext/presets/load` replaces the state, as a global preset does.

With `--strict` (or `STRICT=1`) it refuses what a client should not be doing, with the reason: a read-only path (403), an unknown path or a key this channel does not have, such as `48V` on a line input (404), and the wrong type or an out of range value (400). That turns it into a check of a client against the device's rules.

Some of this was seen on a real 1248 rather than documented: the solo count, `ext/presets/*`, and how a preset replaces state. They are marked "observed" in the schema.

## Setup page and demo mode

Open the server's address in a browser (`http://localhost:8888/`). The page lets you pick the interface and reset it, switch strict mode on a running emulator, and edit what a client would: channel names, preamp gain, 48V, pad and phase, faders, pan, mute and solo. It is a client of the same `/datastore` API as any other, so what it shows is what a client sees.

**Demo mode** makes the interface play itself, like a digital console on a shop floor: faders drift, pans sweep, a few channels mute and unmute, one channel is soloed now and then (so the solo count follows), and the mic preamp gains wander by a few dB. The moves are written through the normal write path, so clients get them over the long poll, and in strict mode they are checked like any other write. Start and stop it from the page, or:

```
curl -X POST localhost:8888/admin/demo -d '{"action":"start","speed":2,"features":["faders","pans","mutes"]}'
```

Features are `faders`, `pans`, `mutes`, `solos` and `gains`. The setup page's other calls are `GET /admin/state`, `POST /admin/profile` (`{"profile": "studio-1248", "strict": false}`, which also resets) and `POST /admin/strict`.

## Meters

How the real interface's meters work (found by observation: MOTU does not document them) is written up in [docs/meters.md](docs/meters.md).

`GET /meters?meters=mix/level:mix/comp:mix/gate:mix/leveler:ext/input` is served in the format of a real 1248's, which was found by polling one with test tones (see `meters.py` for the layout): a json object with an array of integers for each key, linear amplitude (`ext/input` is x255, `mix/level` x1000, so -6 dBFS reads 128 and 501), `mix/level/0` to `14` a ring of the last second's slots, and the ETag a clock. The levels follow the mixer: a channel's fader, pan, mute, solo and sends decide what reaches the main, aux and monitor entries.

The levels flow as they do on the device, so the emulator can be used to check a client's input metering and calibration. An analog input has a level at its connector in dBu, and its trim (and a mic's pad) turn that into the dBFS the converter reads (from the specifications: a line input's 0 dBFS is 24 dBu less its trim, a mic's is 4 dBu, plus 20 with its pad in, less its gain). Each mixer channel is patched from an input (`ext/obank/<Mix In>/ch/n/src`), its Post FX level is that input's level before the fader, and mute, fader, pan and sends make the main, aux and monitor levels. So moving a trim on the setup page moves the input meter, the channel meter and the buses together. `ext/input` rounds to the nearest whole number and stops at 255; `mix/level` truncates and is not clipped (the mixer has headroom, and the real device read 1,400 on main and almost 5,000 on an aux with a +12 dB send). A request for a `meters` group the device does not have (anything but `ext/input`, `mix/level`, `mix/comp`, `mix/gate` and `mix/leveler`) is left unanswered for 20 seconds, as the device does.

What is playing is chosen on the setup page or with `POST /admin/meters`:

```
{"mode": "silent" | "tone" | "demo", "level": 0.5, "dbu": null, "inputs": ["6:0", "6:1"]}
```

`tone` plays on the listed inputs (`bank:channel`; the default is the computer's first two): `level` is the amplitude of a tone on a digital input, and `dbu`, when set, the level at the connector of a tone on an analog input, such as `{"mode": "tone", "inputs": ["2:0"], "dbu": 0}` for 0 dBu on Analog 1. `demo` gives every input music-like levels (analog inputs at mic and line levels at their connectors), and the demo starts it by itself (its `meters` feature).

## Profiles

`--profile` (or `PROFILE=`) starts from a ready-made interface. `studio-1248` is a 1248 with an 8PreES, a Stage B-16 and a 24Ai on its AVB network: about 7,000 keys with the preamp controls (trim, 48V, pad, phase), routing, the monitor section and two global presets. It was captured from a real interface, with the device ids and addresses replaced by made-up ones (`tools/sanitise_capture.py`).

`--datastore file.json` loads your own datastore instead, flat or nested.

## Tests

```
pip install -e ./src && pip install -r requirements-dev.txt
make test
```
