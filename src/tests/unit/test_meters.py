"""
Tests for the /meters endpoint, against what a real 1248 was seen to serve with test tones.
"""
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
        # the real device: 0 dBFS reads 255 and 1000, -6 dBFS 128 and 501, -20 dBFS 25 and 99/100
        for level, ext, mix in ((1.0, 255, 1000), (0.5012, 128, 501), (0.1, 26, 100)):
            m = meters("tone", level)
            out = m.render(ALL, now=5.0)
            self.assertAlmostEqual(out["ext/input"][16], ext, delta=1)  # Computer 1: input 16, as seen on the 1248
            self.assertAlmostEqual(out["mix/level/0"][0], mix, delta=1)  # Post FX 1

    def test_the_tone_reaches_main_and_monitor_through_fader_pan_and_mute(self):
        m = meters("tone", 0.5)
        main = lambda: m.render(["mix/level"], now=5.0)["mix/level/0"][52:54]  # noqa: E731
        monitor = lambda: m.render(["mix/level"], now=5.0)["mix/level/0"][68:70]  # noqa: E731
        self.assertGreater(main()[0], 0)
        self.assertEqual(main(), monitor())
        before = main()
        m.store._data["mix/chan/0/matrix/mute"] = 1
        m.store._data["mix/chan/1/matrix/mute"] = 1
        self.assertEqual(main(), [0, 0])
        m.store._data["mix/chan/0/matrix/mute"] = 0
        m.store._data["mix/chan/1/matrix/mute"] = 0
        m.store._data["mix/chan/0/matrix/fader"] = 0.5
        self.assertLess(main()[0], before[0])

    def test_aux_sends_show_on_the_aux_entries(self):
        m = meters("tone", 0.5, **{"mix/chan/0/matrix/aux/3/send": 1.0})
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
