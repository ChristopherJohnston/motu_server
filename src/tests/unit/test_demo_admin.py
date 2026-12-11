"""
Tests for demo mode and the setup controls.
"""
import asyncio
import json
import unittest

import tornado.testing

from motu_server import server
from motu_server.datastore import Datastore
from motu_server.demo import FEATURES, Demo
from motu_server.profiles import load_profile


def make_demo(**kwargs) -> Demo:
    demo = Demo(Datastore(load_profile("studio-1248")), **kwargs)
    demo.plan()
    return demo


class DemoTests(unittest.TestCase):
    def test_the_moves_are_a_function_of_time(self):
        a, b = make_demo(), make_demo()
        self.assertEqual(a.step(12.5), b.step(12.5))
        self.assertNotEqual(a.step(12.5), make_demo(seed=2).step(12.5))

    def test_every_move_is_one_the_device_accepts(self):
        # a strict device refuses anything out of range
        server.setupDatastore(profile="studio-1248", strict=True)
        demo = server.ServerObjects.demo
        demo.plan()

        async def play():
            for t in range(0, 300, 3):
                changes = demo.step(float(t))
                demo._last.update(changes)
                if changes:
                    await demo.store.write("", changes)

        asyncio.run(play())
        data = demo.store.read("")
        for p in demo._faders:
            self.assertTrue(0 <= data[p.key] <= 4)

    def test_unticked_features_stay_still(self):
        demo = make_demo(features={"faders"})
        keys = demo.step(30.0)
        self.assertTrue(keys)
        self.assertTrue(all(k.endswith("/matrix/fader") for k in keys))

    def test_only_what_moved_is_sent(self):
        demo = make_demo()
        first = demo.step(5.0)
        demo._last.update(first)
        self.assertEqual(demo.step(5.0), {})

    def test_solo_count_follows_the_demo_solos(self):
        server.setupDatastore(profile="studio-1248", strict=True)
        demo = server.ServerObjects.demo
        demo.plan()

        async def play():
            changes = demo.step(35.0)  # the solo part of the first cycle
            await demo.store.write("", changes)

        asyncio.run(play())
        data = demo.store.read("")
        self.assertEqual(data["mix/monitor/0/solocount"], 1)


class AdminTests(tornado.testing.AsyncHTTPTestCase):
    def get_app(self):
        server.setupDatastore(profile="studio-1248")
        return server.make_app()

    def post(self, path, body):
        return json.loads(self.fetch(path, method="POST", body=json.dumps(body), raise_error=False).body)

    def test_the_page_is_served(self):
        r = self.fetch("/")
        self.assertEqual(r.code, 200)
        self.assertIn(b"MOTU emulator", r.body)

    def test_state(self):
        s = json.loads(self.fetch("/admin/state").body)
        self.assertEqual(s["profile"], "studio-1248")
        self.assertIn("studio-1248", s["profiles"])
        self.assertEqual(s["demo"]["running"], False)
        self.assertEqual(len(s["channels"]), 48)
        self.assertTrue(any(p["48V"] is not None for p in s["preamps"]))
        self.assertEqual(sorted(s["features"]), sorted(FEATURES))

    def test_demo_start_moves_things_and_stop_stops(self):
        before = json.loads(self.fetch("/datastore").headers["Etag"].__str__() or "0")
        started = self.post("/admin/demo", {"action": "start", "speed": 4})
        self.assertTrue(started["running"])
        self.io_loop.run_sync(lambda: asyncio.sleep(0.5))
        after = int(self.fetch("/datastore").headers["Etag"])
        self.assertGreater(after, before)
        self.assertFalse(self.post("/admin/demo", {"action": "stop"})["running"])
        settled = int(self.fetch("/datastore").headers["Etag"])
        self.io_loop.run_sync(lambda: asyncio.sleep(0.3))
        self.assertEqual(int(self.fetch("/datastore").headers["Etag"]), settled)

    def test_strict_can_be_switched_on_a_running_device(self):
        self.assertEqual(self.post("/admin/strict", {"strict": True}), {"strict": True})
        r = self.fetch("/datastore/mix/chan/0/matrix/fader", method="PATCH", body="json=" + json.dumps({"value": "x"}),
                       headers={"Content-Type": "application/x-www-form-urlencoded"}, raise_error=False)
        self.assertEqual(r.code, 400)

    def test_reset_puts_the_interface_back_and_sends_pollers_everything(self):
        self.fetch("/datastore/mix/chan/6/matrix/fader", method="PATCH", body="json=" + json.dumps({"value": 0.5}),
                   headers={"Content-Type": "application/x-www-form-urlencoded"})
        etag = self.fetch("/datastore").headers["Etag"]
        self.assertEqual(self.post("/admin/profile", {"profile": "studio-1248"}), {"profile": "studio-1248"})
        # a client holding the old eTag is given everything again, not a diff
        r = self.fetch("/datastore", headers={"If-None-Match": etag})
        self.assertEqual(r.code, 200)
        self.assertGreater(len(json.loads(r.body)), 5000)
        self.assertEqual(json.loads(self.fetch("/datastore/mix/chan/6/matrix/fader").body)["value"], load_profile("studio-1248")["mix/chan/6/matrix/fader"])

    def test_an_unknown_profile_is_refused(self):
        self.assertIn("no profile", self.post("/admin/profile", {"profile": "nope"})["error"])
