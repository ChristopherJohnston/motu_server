"""
Tests for the /meters endpoint, against what a real 1248 was seen to serve with test tones.
"""
import asyncio
import json
import unittest

import tornado.testing

from motu_server import server
from motu_server.datastore import Datastore
from motu_server.meters import Meters
from motu_server.profiles import load_profile


def meters(mode="silent", level=0.5, now=10.0, **state):
    flat = load_profile("studio-1248")
    flat.update(state)
    m = Meters(Datastore(flat), clock=lambda: 0.0)
    m.mode, m.tone_level = mode, level
    return m


def put(m, path, value):
    """Change a value the way a client does."""
    asyncio.run(m.store.write("", {path: value}))


ALL = ["mix/level", "mix/comp", "mix/gate", "mix/leveler", "ext/input"]


class MeterTests(unittest.TestCase):
    def test_the_arrays_are_the_sizes_the_real_device_serves(self):
        out = meters().render(ALL, now=5.0)
        self.assertEqual(len(out["ext/input"]), 176)
        self.assertEqual([len(out[f"mix/level/{n}"]) for n in range(15)], [70] * 15)
        for key in ("mix/comp/gain", "mix/comp/level", "mix/gate/level"):
            self.assertEqual(len(out[key]), 44)
        self.assertEqual(out["mix/leveler/gain"], [1000] * 5)
        self.assertEqual(out["mix/comp/gain"], [1000] * 44)

    def test_silence_is_zero(self):
        out = meters().render(["ext/input", "mix/level"], now=5.0)
        self.assertEqual(set(out["ext/input"]), {0})
        self.assertEqual(set(out["mix/level/3"]), {0})

    def test_only_the_groups_asked_for_are_returned(self):
        self.assertEqual(list(meters().render(["ext/input"], now=1.0)), ["ext/input"])

    def test_a_tone_reads_linear_amplitude_like_the_device(self):
        # the real device: 0 dBFS reads 255 and 999, -6 dBFS 128 and 501, -18 dBFS 32, -20 dBFS 25 and 99
        for level, ext, mix in ((1.0, 255, 1000), (0.50119, 128, 501), (0.12589, 32, 125), (0.1, 26, 100)):
            m = meters("tone", level)
            out = m.render(ALL, now=5.0)
            self.assertAlmostEqual(out["ext/input"][16], ext, delta=1)  # Computer 1: input 16, as seen on the 1248
            # the tone is patched to mixer channel 3 (src 6:0), whose Post FX level is the input's
            self.assertAlmostEqual(out["mix/level/0"][2], mix, delta=1)

    def test_the_tone_reaches_main_and_monitor_through_fader_pan_and_mute(self):
        m = meters("tone", 0.5)
        main = lambda: m.render(["mix/level"], now=5.0)["mix/level/0"][52:54]  # noqa: E731
        monitor = lambda: m.render(["mix/level"], now=5.0)["mix/level/0"][68:70]  # noqa: E731
        self.assertGreater(main()[0], 0)
        self.assertEqual(main(), monitor())
        before = main()
        # the tone is on channels 3 and 4 (patched from Computer 1 and 2)
        put(m, "mix/chan/2/matrix/mute", 1)
        put(m, "mix/chan/3/matrix/mute", 1)
        self.assertEqual(main(), [0, 0])
        put(m, "mix/chan/2/matrix/mute", 0)
        put(m, "mix/chan/3/matrix/mute", 0)
        put(m, "mix/chan/2/matrix/fader", 0.05)
        self.assertLess(main()[0], before[0])

    def test_aux_sends_show_on_the_aux_entries(self):
        silent_sends = {f"mix/chan/{n}/matrix/aux/{k}/send": 0.0 for n in (2, 3) for k in range(14)}
        m = meters("tone", 0.5, **{**silent_sends, "mix/chan/2/matrix/aux/3/send": 1.0})
        aux = m.render(["mix/level"], now=5.0)["mix/level/0"][54:68]
        self.assertGreater(aux[3], 0)
        self.assertEqual(sum(aux) - aux[3], 0)

    def test_one_slot_changes_between_polls(self):
        m = meters("demo")
        a = m.render(["mix/level"], now=10.00)
        b = m.render(["mix/level"], now=10.00 + 1 / 15.5)
        changed = [n for n in range(15) if a[f"mix/level/{n}"] != b[f"mix/level/{n}"]]
        self.assertEqual(len(changed), 1)

    def test_the_etag_is_a_clock(self):
        m = meters()
        self.assertGreater(m.etag(now=2.0), m.etag(now=1.0))
        self.assertAlmostEqual(m.etag(now=2.0) - m.etag(now=1.0), 85, delta=1)


class MetersHttpTests(tornado.testing.AsyncHTTPTestCase):
    def get_app(self):
        server.setupDatastore(profile="studio-1248")
        return server.make_app()

    def test_the_endpoint(self):
        r = self.fetch("/meters?meters=ext/input:mix/comp")
        self.assertEqual(r.code, 200)
        self.assertTrue(r.headers["ETag"].isdigit())
        self.assertEqual(r.headers["Content-Type"].split(";")[0], "application/json")
        self.assertEqual(sorted(json.loads(r.body)), ["ext/input", "mix/comp/gain", "mix/comp/level"])

    def test_without_a_meters_argument_the_body_is_empty(self):
        self.assertEqual(self.fetch("/meters").body, b"")

    def test_the_mode_is_set_from_the_admin_calls(self):
        body = json.dumps({"mode": "tone", "level": 1.0})
        self.assertEqual(json.loads(self.fetch("/admin/meters", method="POST", body=body).body)["mode"], "tone")
        out = json.loads(self.fetch("/meters?meters=ext/input").body)
        self.assertEqual(out["ext/input"][16], 255)
        bad = self.fetch("/admin/meters", method="POST", body=json.dumps({"mode": "loud"}), raise_error=False)
        self.assertEqual(bad.code, 400)

    def test_demo_plays_music_levels_and_stopping_it_is_silence(self):
        self.fetch("/admin/demo", method="POST", body=json.dumps({"action": "start"}))
        self.assertEqual(json.loads(self.fetch("/admin/state").body)["meters"]["mode"], "demo")
        self.fetch("/admin/demo", method="POST", body=json.dumps({"action": "stop"}))
        self.assertEqual(json.loads(self.fetch("/admin/state").body)["meters"]["mode"], "silent")


class AnalogChainTests(unittest.TestCase):
    """Levels flow as on the device: the connector, the trim, the converter, the channel, the buses."""

    ANALOG_1 = (2, 0)  # Analog 1 of the 1248

    def rig(self, trim=0, **state):
        # channel 13 patched from Analog 1, with its fader up and not muted (the profile has it down and muted)
        m = meters(
            "tone",
            0.5,
            **{
                "ext/ibank/2/ch/0/trim": trim,
                "ext/obank/24/ch/12/src": "2:0",
                "mix/chan/12/matrix/fader": 1,
                "mix/chan/12/matrix/mute": 0,
                **state,
            },
        )
        m.tone_inputs = [self.ANALOG_1]
        return m

    def test_a_line_input_reads_its_level_at_the_connector_through_the_trim(self):
        # the specification: a line input's 0 dBFS is 24 dBu less its trim. 0 dBu at 0 trim is -24 dBFS; at +6 trim it is -18.
        for trim, expected in ((0, 255 * 10 ** (-24 / 20)), (6, 255 * 10 ** (-18 / 20)), (-6, 255 * 10 ** (-30 / 20))):
            m = self.rig(trim)
            m.tone_dbu = 0.0
            self.assertAlmostEqual(m.render(["ext/input"], now=5.0)["ext/input"][6], expected, delta=0.6, msg=f"trim {trim}")

    def test_a_mic_input_follows_its_gain_and_pad(self):
        m = meters("tone", 0.5, **{"ext/ibank/0/ch/0/trim": 30, "ext/ibank/0/ch/0/pad": 0})
        m.tone_inputs, m.tone_dbu = [(0, 0)], -30.0  # 0 dBFS is 4 - 30 = -26 dBu: this is -4 dBFS
        self.assertAlmostEqual(m.render(["ext/input"], now=5.0)["ext/input"][0], 255 * 10 ** (-4 / 20), delta=0.6)
        put(m, "ext/ibank/0/ch/0/pad", 1)  # the pad takes 20 dB off what is read: 0 dBFS is now -6 dBu
        self.assertAlmostEqual(m.render(["ext/input"], now=5.0)["ext/input"][0], 255 * 10 ** (-24 / 20), delta=0.6)

    def test_the_trim_moves_the_input_the_channel_and_the_main_together(self):
        low, high = self.rig(0), self.rig(12)
        for m in (low, high):
            m.tone_dbu = -6.0
        read = lambda m: (  # noqa: E731
            m.render(["ext/input", "mix/level"], now=5.0)["ext/input"][6],
            m.render(["ext/input", "mix/level"], now=5.0)["mix/level/0"][12],  # Post FX, channel 13
            m.render(["ext/input", "mix/level"], now=5.0)["mix/level/0"][52],  # main left
        )
        a, b = read(low), read(high)
        for i in range(3):
            self.assertGreater(b[i], a[i] * 3.5)  # 12 dB is a factor of 4 in amplitude

    def test_a_level_at_the_connector_beyond_full_scale_clips_the_input_but_not_the_mixer(self):
        m = self.rig(0)
        m.tone_dbu = 27.0  # 3 dB over the +24 dBu full scale
        out = m.render(["ext/input", "mix/level"], now=5.0)
        self.assertEqual(out["ext/input"][6], 255)  # the converter clips
        self.assertGreater(out["mix/level/0"][12], 1300)  # the mixer carries it: 1414 before the fader

    def test_a_digital_tone_is_the_same_whatever_the_trim(self):
        m = meters("tone", 0.5)
        before = m.render(["ext/input"], now=5.0)["ext/input"][16]
        put(m, "ext/ibank/2/ch/0/trim", 12)
        self.assertEqual(m.render(["ext/input"], now=5.0)["ext/input"][16], before)

    def test_ext_input_rounds_and_mix_level_truncates(self):
        m = meters("tone", 0.50119)  # -6 dBFS: 127.8 on the 8-bit scale, 501.19 on the mixer's
        out = m.render(["ext/input", "mix/level"], now=5.0)
        self.assertEqual(out["ext/input"][16], 128)
        self.assertEqual(out["mix/level/0"][2], 501)
        m.tone_level = 0.99995  # full scale, just under: the mixer reads 999, as the device did
        self.assertEqual(m.render(["mix/level"], now=5.0)["mix/level/0"][2], 999)

    def test_the_demo_has_analog_inputs_that_follow_their_trim(self):
        low = meters("demo", **{"ext/ibank/0/ch/0/trim": 20})
        high = meters("demo", **{"ext/ibank/0/ch/0/trim": 40})
        a = max(low.render(["ext/input"], now=t)["ext/input"][0] for t in range(10, 40))
        b = max(high.render(["ext/input"], now=t)["ext/input"][0] for t in range(10, 40))
        self.assertGreater(b, a)  # 20 dB more gain


class UnknownGroupTests(tornado.testing.AsyncHTTPTestCase):
    def get_app(self):
        server.setupDatastore(profile="studio-1248")
        server.UNKNOWN_GROUP_HOLD = 0.3
        return server.make_app()

    def tearDown(self):
        server.UNKNOWN_GROUP_HOLD = 20.0
        super().tearDown()

    def test_a_group_the_device_has_not_got_is_left_unanswered_for_a_while(self):
        import time

        started = time.monotonic()
        self.fetch("/meters?meters=mix/aux")
        self.assertGreater(time.monotonic() - started, 0.25)
        started = time.monotonic()
        self.fetch("/meters?meters=ext/input")
        self.assertLess(time.monotonic() - started, 0.25)

    def test_tone_inputs_and_a_level_in_dbu_can_be_set(self):
        r = self.fetch("/admin/meters", method="POST", body=json.dumps({"mode": "tone", "inputs": ["2:0"], "dbu": 0}))
        status = json.loads(r.body)
        self.assertEqual((status["inputs"], status["dbu"]), (["2:0"], 0.0))
        bad = self.fetch("/admin/meters", method="POST", body=json.dumps({"inputs": ["analog 1"]}), raise_error=False)
        self.assertEqual(bad.code, 400)


class BusFaderTests(unittest.TestCase):
    def test_the_levels_on_a_bus_are_before_its_own_fader_but_through_the_channels_fader_and_send(self):
        # checked on a 1248: moving an aux's fader did not move its meter entries; a channel's fader and send are in them
        m = meters("tone", 1.0, **{"mix/chan/2/matrix/fader": 0.5, "mix/chan/2/matrix/aux/4/send": 0.5, "mix/aux/4/matrix/fader": 1.0, "mix/main/0/matrix/fader": 1.0})
        read = lambda: m.render(["mix/level"], now=5.0)["mix/level/0"]  # noqa: E731
        before = read()
        self.assertEqual(before[58], 250)  # aux 4: the channel's 1.0 x 0.5 (fader) x 0.5 (send) = 0.25
        put(m, "mix/aux/4/matrix/fader", 0.1)
        put(m, "mix/main/0/matrix/fader", 0.1)
        self.assertEqual(read(), before)  # neither bus fader moves a thing


class DeltaTests(unittest.TestCase):
    """A request that carries the last ETag in If-None-Match gets only the frames written since, oldest first."""

    def keys(self, out):
        return [int(k.rsplit("/", 1)[1]) for k in out if k.startswith("mix/level/")]

    def test_the_whole_ring_comes_in_the_order_it_was_written_ending_with_the_newest(self):
        m = meters("demo")
        out = m.render(["mix/level"], now=10.0)
        newest = int(10.0 * 15.5)
        self.assertEqual(self.keys(out), [n % 15 for n in range(newest - 14, newest + 1)])
        self.assertEqual(self.keys(out)[-1], newest % 15)

    def test_a_request_with_an_etag_gets_only_the_frames_since(self):
        m = meters("demo")
        first = m.etag(now=10.0)
        out = m.render(["mix/level"], now=10.0 + 0.3, since=first)
        keys = self.keys(out)
        self.assertTrue(3 <= len(keys) <= 6, keys)  # about 15.5 frames a second
        newest = int(10.3 * 15.5)
        self.assertEqual(keys[-1], newest % 15)
        self.assertEqual(keys, [(newest - len(keys) + 1 + i) % 15 for i in range(len(keys))])  # consecutive and in order

    def test_the_frames_are_the_levels_at_the_time_they_were_written(self):
        m = meters("demo")
        whole = m.render(["mix/level"], now=10.0)
        part = m.render(["mix/level"], now=10.0, since=m.etag(now=9.8))
        for key, levels in part.items():
            self.assertEqual(levels, whole[key])  # the same frame whichever request it comes in

    def test_nothing_newer_is_no_frames_but_the_other_arrays_still_come(self):
        m = meters("demo")
        now = 10.0
        out = m.render(["mix/level", "mix/comp"], now=now, since=m.etag(now=now))
        self.assertEqual(self.keys(out), [])
        self.assertIn("mix/comp/gain", out)

    def test_a_long_gap_gets_the_whole_ring_again(self):
        m = meters("demo")
        out = m.render(["mix/level"], now=20.0, since=m.etag(now=10.0))
        self.assertEqual(len(self.keys(out)), 15)

    def test_ext_input_is_sent_when_it_has_changed_and_not_when_it_has_not(self):
        m = meters("tone", 0.5)  # a steady tone: nothing changes
        steady = m.render(["ext/input"], now=10.0, since=m.etag(now=9.5))
        self.assertNotIn("ext/input", steady)
        self.assertIn("ext/input", m.render(["ext/input"], now=10.0))  # without an ETag it always comes
        m.mode = "demo"  # music: it moves
        moving = m.render(["ext/input"], now=10.0, since=m.etag(now=9.5))
        self.assertIn("ext/input", moving)


class DeltaHttpTests(tornado.testing.AsyncHTTPTestCase):
    def get_app(self):
        server.setupDatastore(profile="studio-1248")
        return server.make_app()

    def test_the_etag_header_selects_the_frames(self):
        self.fetch("/admin/demo", method="POST", body=json.dumps({"action": "start"}))
        self.io_loop.run_sync(lambda: asyncio.sleep(1.1))  # the ring has a second's frames in it
        first = self.fetch("/meters?meters=mix/level")
        etag = first.headers["ETag"]
        self.assertEqual(len(json.loads(first.body)), 15)
        self.io_loop.run_sync(lambda: asyncio.sleep(0.25))
        later = self.fetch("/meters?meters=mix/level", headers={"If-None-Match": etag})
        frames = json.loads(later.body)
        self.assertTrue(1 <= len(frames) <= 8, len(frames))
        self.assertGreater(int(later.headers["ETag"]), int(etag))


class SharedWorkTests(unittest.TestCase):
    """Many clients poll the meters many times a second, so a frame is worked out once and shared."""

    def counting(self, mode="demo"):
        m = meters(mode)
        calls = []
        levels = m._levels
        m._levels = lambda t: calls.append(t) or levels(t)
        return m, calls

    def test_a_second_client_costs_nothing(self):
        m, calls = self.counting()
        first = m.render(["mix/level", "ext/input"], now=10.0)
        worked = len(calls)
        self.assertEqual(m.render(["mix/level", "ext/input"], now=10.0), first)
        self.assertEqual(len(calls), worked)

    def test_the_next_poll_works_out_only_what_is_new(self):
        m, calls = self.counting()
        m.render(["mix/level", "ext/input"], now=10.0)
        calls.clear()
        out = m.render(["mix/level", "ext/input"], now=10.125, since=m.etag(now=10.0))
        frames = [k for k in out if k.startswith("mix/level")]
        self.assertEqual(len(calls), len(frames) + 1)

    def test_a_change_to_a_value_or_to_what_plays_is_seen_at_once(self):
        m, _ = self.counting("tone")
        before = m.render(["mix/level", "ext/input"], now=10.0)
        m.tone_level = 0.1
        quieter = m.render(["mix/level", "ext/input"], now=10.0)
        self.assertLess(max(quieter["ext/input"]), max(before["ext/input"]))
        put(m, "mix/chan/2/matrix/mute", 1)
        put(m, "mix/chan/3/matrix/mute", 1)
        self.assertEqual(m.render(["mix/level"], now=10.0)["mix/level/5"][52:54], [0, 0])

    def test_another_interface_has_its_own_banks(self):
        m = meters("silent")
        self.assertEqual(len(m.render(["ext/input"], now=1.0)["ext/input"]), 176)
        asyncio.run(m.store.replace({"ext/ibank/0/calcCh": 8}))
        self.assertEqual(len(m.render(["ext/input"], now=1.0)["ext/input"]), 8)

    def test_only_so_much_is_remembered(self):
        m = meters("silent")
        for i in range(3000):
            m.render(["mix/level", "ext/input"], now=10.0 + i / 20)
        self.assertLessEqual(len(m._frames), 15)
        self.assertLessEqual(len(m._sent_inputs), 1000)
