# How the meters work on a MOTU AVB interface

MOTU's [Web API document](https://cdn-data.motu.com/downloads/audio/AVB/docs/MOTU%20AVB%20Web%20API.pdf) covers the datastore but
says nothing about meters, although the interface advertises them (`ext/caps/meters` is `0.0.0`) and its own web page and the
MOTU Touch Console both draw them. Everything here was found by polling a **1248** (with the Stage-B16, 8preES and 24Ai on its AVB
network) while playing test tones into it and changing its settings, on 11 December 2026. It is observation, not documentation: the
firmware may differ, and what is marked *inferred* is a conclusion from the data, not something seen directly. The emulator's
`/meters` (`src/package/motu_server/meters.py`) implements what is written here, and `tools/capture_meters.py` records the
traffic if you want to check it against your own interface.

## The request

```
GET http://<interface>/meters?meters=mix/gate:mix/comp:mix/level:mix/leveler:ext/input
```

- `meters` is a colon-separated list of **groups**. The device page asks for `ext/input` alone; the Touch Console asks for all
  five, whatever it is showing (the same request for Input, Main or a headphone aux on its faders).
- Only these groups answer: `ext/input`, `mix/level`, `mix/comp`, `mix/gate`, `mix/leveler`. Every other name tried (`mix`,
  `mix/aux`, `mix/send`, `ext/output`, `mix/chan/level`, and about forty more) was left **unanswered** until the client's timeout. A
  request with no `meters` argument returns an empty body.
- The reply is JSON: one array of integers for each key the groups expand to (see below). The response has the headers
  `Content-Type: application/json`, `Cache-Control: no-cache`, and `Date` as 1 January 1970 (the interface has no clock).
- It is **polled**, not long-polled, and it is a **delta feed**: the `ETag` is a clock, about 85 ticks a second, and rises on every
  request. A request that carries the last `ETag` in `If-None-Match` is answered at once with only what has come since: the
  `mix/level` frames written after that ETag (about one per 5.5 ticks), and `ext/input` only if it has changed. A plain request
  (or one more than about a second behind) gets all 15 frames. The Touch Console polls this way, again as soon as an answer
  arrives, and takes a step for each frame; a poll of 8 to 10 Hz is plenty for a meter. The
  [websocket bridge](https://github.com/ChristopherJohnston/motu_websocket_bridge)'s `/meters` does it and passes each frame on in order.

## The groups

| Key | Entries | Scale | What it is |
| --- | --- | --- | --- |
| `mix/level/0` to `mix/level/14` | 70 each | linear amplitude x 1000 | the mixer's levels: a **ring** of 15 slots (below) |
| `ext/input` | 176 on a 1248 | linear amplitude x 255 | the level on every input channel, and on the mixer's own buses |
| `mix/comp/gain`, `mix/comp/level` | 44 | 1000 = no reduction; 0 | per channel (44, the Post FX channels). Only the idle values have been seen |
| `mix/gate/level` | 44 | 0 | per channel. Only the idle value has been seen |
| `mix/leveler/gain` | 5 | 1000 | the main, group and reverb levelers. Only the idle value has been seen |

### `mix/level`: frames, 15 to a ring

The 15 keys are **not** 15 different meters. Each is a **frame**: a reading of the mixer's levels, written about every 64 ms
(15.6 a second) into a ring of 15, so `mix/level/<n>` holds the frame written when the counter was *n* modulo 15. A response
lists the frames it has **in the order they were written, oldest first: the last key is the newest** (for example `11, 12, 13,
14, 0, 1 ... 10`). With `If-None-Match` it has only the frames since the ETag you quote (usually one or two at 8 Hz); a client
steps its meters once for each frame, so that it moves the same at any poll rate. Muting a channel makes its entries clear one
frame at a time over about a second.

The Touch Console takes the loudest value of an entry over the frames in an update, lifts its meter to it at once, and lets the
meter fall by a fixed part (x0.6) for each frame; its peak is held for 45 frames (about 2.9 s) before it falls the same way.

Each slot has 70 entries, in the order of the mixer's own input banks (their `calcCh`, the number of channels in use, from
`ext/ibank/<n>/calcCh`):

| Entries on a 1248 | What |
| --- | --- |
| 0 to 43 | **Post FX** channels (bank "Mix Post FX"), one per mixer channel: the channel after its input processing, **before its fader, its sends and its mute** |
| 44, 45 | reverb (one stereo return) |
| 46 to 51 | groups, two each (left, right): group *g* is 46 + 2*g* and 47 + 2*g* (*inferred* from the bank size; not seen with signal) |
| 52, 53 | **main** left and right |
| 54 to 67 | **aux**, one entry per channel: aux *k* is 54 + *k*, and a stereo pair (`mix/aux/k/config/format` `2:0` and `2:1`) is two entries |
| 68, 69 | **monitor** left and right |

A bus entry is the sum of what feeds it, with each channel's **fader and send** (and pan on the main) already applied, but **not the bus's own fader**: with a tone running through channel 3 into aux 4, the aux 4 entry read Post FX (125) x the channel's fader (0.480) x its send (0.446) = 27, and moving aux 4's own fader from 1.0 to 0.5 did not move it (nor main or monitor). A client that shows a bus meter after the bus's fader multiplies by it itself, as it does for a channel through its own fader. An aux send of +12 dB through a
full-scale tone read about 4,900 (the entries are not clipped: the mixer has headroom). Mute makes the main and aux entries
zero, and leaves the channel's Post FX entry alone.

Values are `floor(amplitude x 1000)` (**truncated**: a 0 dBFS tone reads 999, and a -20 dBFS tone 99). They can be well above 1000.

### `ext/input`: what the converters and the mixer's buses read

The entries are every input bank in bank-number order, each with as many entries as its `calcCh` (so a bank with no channels in
use has none). On the 1248 that is Mic (4), Guitar (2), Analog (8), S/PDIF (2), ADAT A and B (0 each), Computer (34), AVB streams
1 to 7 (8 each), and then the mixer's banks again: Post FX (44), reverb (2), group (6), main (2), aux (14), monitor (2): 176.
The Computer bank therefore starts at entry 16, Analog 1 is entry 6, and main left is entry 158. The mixer banks here are the
same levels as in `mix/level`. Only the physical and AVB inputs are the converters' own readings.

Values are `round(amplitude x 255)` (**rounded to the nearest**: a -6 dBFS tone, 127.8, read 128; -18 dBFS read 32) and stop at
255: they cannot show a level over full scale, which clips. At -18 dBFS one step is about 0.17 dB, and near -50 dBFS it is several dB.

The level is the one at the converter, so it includes the **trim** (analog gain before the ADC): turning the trim up 6 dB doubles
every reading, and `ext/input` for a channel is the same as that channel's Post FX level when no EQ, gate or compressor is in use.

## What is not in the meters, and not shared between clients

- **There is no meter per send.** The meters are before the fader and the sends. A client that shows a level "through a send"
  (the Touch Console with an aux on its faders) multiplies the level by the send's gain itself. Changing what is on the faders
  changes neither the request nor the values (four views, four identical requests; the same entries active).
- **What is on the faders is local to each client.** It was not in the datastore: switching the Touch Console between Input, Main
  and aux views, and recording every datastore change meanwhile, wrote nothing. Changing it on a Stream Deck (through a
  Companion module that keeps its own selection) does not change the Touch Console, and the other way round. The
  `mix/ctrls/*` keys are descriptions of the controls (`mix/ctrls/assignids` is `solo:-2:main:0:aux:1024:group:2048:reverb:3072`,
  `mix/ctrls/assign` is `int:-2:-2:4096`), not state. `mix/monitor/0/assign` is a real key (the monitor section's assigned mix: 0
  is main), and it did not change either.

## Levels in dB

The values are linear. The usual conversions: `dBFS = 20 log10(value / 255)` for `ext/input`, and `20 log10(value / 1000)` for
`mix/level`. To turn dBFS into dBu at an analog input, the specifications (Appendix B of the 1248, 24Ai/24Ao and Stage-B16 guides)
give the level that reads 0 dBFS at 0 dB trim:

| Input | 0 dBFS is | Trim |
| --- | --- | --- |
| Line (1248, 16A, 24Ai) | +24 dBu, less the trim | -96 to +22 dB |
| Mic (1248, Stage-B16) | +24 dBu with the pad in, so +4 dBu without it, less the gain | 0 to +63 dB |
| Guitar (1248) | the manual's range (-2 to +10 dBu over 12 dB) does not match the datastore's `trimRange` of -12:12 | |
| Line out (1248, 24Ao, 16A) | +20 dBu at trim 0 by the specification; **+22.5 dBu measured on a 1248** (multimeter, below) | -24 to 0 dB |

So 0 dBu is -24 dBFS at 0 trim on a line input, and the EBU R68 alignment (0 dBu = -18 dBFS) is +6 dB of trim.

**A measurement against the specifications.** Analog out 1 and 2 patched to analog in 1 and 2 (trims 0, 1 kHz tone from the
computer): a 0 dBFS tone read **-1.5 dBFS** on both inputs (Logic's input meter agreed: -19.5 for a -18 dBFS tone), where +20 dBu
out and +24 dBu in predict -4 dB. The chain is linear (the same at both levels) and not a limiter or soft clip, which the manual
describes only for the 8M's mic and guitar inputs. So either the output is up to 2.5 dB hotter than +20 dBu or the input up to 2.5 dB
less sensitive than +24 dBu. **A multimeter on the output settled it** (a 400 Hz tone at -18 dBFS from the computer, Analog
Out 1 at trim 0): **1.301 Vrms tip to ring** (0.646 V tip to sleeve and 0.653 V ring to sleeve, so both legs are driven evenly), which
is +4.50 dBu, so **0 dBFS is +22.5 dBu on this output at trim 0, not the +20 dBu of the specification**. With the loop at -1.6 dB the
line input's 0 dBFS is +24.1 dBu, which is the specified +24. So: the output is about 2.5 dB hotter than specified, and the input is as
specified (measured on one 1248; the mic input and other units are untested).

The input trim was checked on the same loop with a -18 dBFS tone (Logic's input meter read the same as the interface's):

| Input trim | Reading | Loop gain |
| --- | --- | --- |
| 0 | -19.8 dBFS (26) | -1.8 dB |
| +4 | -15.7 dBFS (42; Logic -15.6) | +2.4 dB |

The trim is therefore a plain 1 dB a step (+4 gave +4.2 dB, within the 8-bit step), the loop gain at trim 0 is about -1.6 dB
whichever tone is used, and unity needs about +1.6 dB of input trim. A 0 dBFS tone at +4 trim reads 255 and a clipped 0 dBFS in
Logic, which is **not** evidence of unity: `ext/input` cannot show a level above full scale, so use a lower tone to check
calibration.

## Quantisation, from known tones

| Tone | `ext/input` | `mix/level` |
| --- | --- | --- |
| 0 dBFS | 255 | 999 |
| -6 dBFS (127.8, 501.2) | 128 | 501 |
| -18 dBFS (32.1) | 32 | |
| -20 dBFS (25.5, 100) | 25 | 99 |

## Checking it yourself

`tools/capture_meters.py <interface> <seconds>` records the meter frames and every datastore change, with timestamps, to a JSON
file. Play something, change a setting, and compare which entries move.
