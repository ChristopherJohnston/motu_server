"""
Tests for the HTTP side of the emulator, with the captured 1248 behind it.
"""
import asyncio
import json
import urllib.parse

import tornado.testing

from motu_server import server


FORM = {"Content-Type": "application/x-www-form-urlencoded"}  # what curl and aiohttp send with form data


def form(**values):
    return urllib.parse.urlencode({"json": json.dumps(values)})


class ServerTests(tornado.testing.AsyncHTTPTestCase):
    strict = True

    def get_app(self):
        server.setupDatastore(profile="studio-1248", strict=self.strict)
        return server.make_app()

    def patch(self, path, body, method="PATCH", client=None):
        suffix = f"?client={client}" if client is not None else ""
        return self.fetch(f"/datastore/{path}{suffix}", method=method, body=body, headers=FORM, raise_error=False)

    def test_get_a_value_a_subtree_and_the_etag(self):
        value = self.fetch("/datastore/ext/ibank/0/ch/0/trim")
        self.assertEqual(json.loads(value.body), {"value": 34})
        self.assertEqual(value.headers["Etag"], "0")
        subtree = json.loads(self.fetch("/datastore/ext/ibank/0/ch/0").body)
        self.assertEqual(subtree["trim"], 34)  # keys are relative to the path
        self.assertGreater(len(json.loads(self.fetch("/datastore").body)), 5000)

    def test_patch_and_post_behave_the_same_and_move_the_etag(self):
        r = self.patch("mix/chan/6/matrix/fader", form(value=0.5))
        self.assertEqual((r.code, r.headers["Etag"]), (200, "1"))
        r = self.patch("mix/chan/6/matrix/pan", form(value=-0.5), method="POST")
        self.assertEqual((r.code, r.headers["Etag"]), (200, "2"))
        self.assertEqual(json.loads(self.fetch("/datastore/mix/chan/6/matrix/fader").body), {"value": 0.5})
        self.assertEqual(json.loads(self.fetch("/datastore/mix/chan/6/matrix/pan").body), {"value": -0.5})

    def test_a_write_the_device_would_refuse_is_refused_with_the_reason(self):
        r = self.patch("ext/caps/mixer", form(value="2.0.0"))
        self.assertEqual(r.code, 403)
        self.assertIn("read-only", json.loads(r.body)["error"])
        r = self.patch("ext/ibank/2/ch/0/48V", form(value=1))
        self.assertEqual(r.code, 404)
        r = self.patch("mix/chan/6/matrix/fader", form(value=40))
        self.assertEqual(r.code, 400)
        self.assertEqual(json.loads(self.fetch("/datastore/mix/chan/6/matrix/fader").body)["value"], 1)
        self.assertEqual(self.fetch("/datastore/mix/chan/6/matrix/fader").headers["Etag"], "0")

    @tornado.testing.gen_test
    async def test_a_long_poll_wakes_with_the_change_and_the_solo_count(self):
        client = self.http_client
        first = await client.fetch(self.get_url("/datastore?client=7"))
        etag = first.headers["Etag"]
        poll = asyncio.ensure_future(
            client.fetch(self.get_url("/datastore?client=7"), headers={"If-None-Match": etag}, raise_error=False)
        )
        await asyncio.sleep(0.2)
        self.assertFalse(poll.done())  # nothing has changed, so it waits
        await client.fetch(
            self.get_url("/datastore/mix/chan/6/matrix/solo?client=8"), method="PATCH", body=form(value=1), headers=FORM
        )
        response = await asyncio.wait_for(poll, 5)
        self.assertEqual(response.code, 200)
        self.assertEqual(
            json.loads(response.body),
            {"mix/chan/6/matrix/solo": 1, "mix/monitor/0/solocount": 1},
        )
        self.assertEqual(response.headers["Etag"], "1")

    @tornado.testing.gen_test
    async def test_a_long_poll_for_a_subtree_only_wakes_for_changes_under_it(self):
        client = self.http_client
        etag = (await client.fetch(self.get_url("/datastore/ext/ibank/0?client=7"))).headers["Etag"]
        poll = asyncio.ensure_future(
            client.fetch(
                self.get_url("/datastore/ext/ibank/0?client=7"), headers={"If-None-Match": etag}, raise_error=False
            )
        )
        await asyncio.sleep(0.1)  # let the poll reach the server and wait, or it would simply be answered with the change
        await client.fetch(
            self.get_url("/datastore/mix/chan/6/matrix/fader?client=8"), method="PATCH", body=form(value=0.2), headers=FORM
        )
        await asyncio.sleep(0.2)
        self.assertFalse(poll.done(), poll.result().body[:200] if poll.done() else "")  # that was not under ext/ibank/0
        await client.fetch(
            self.get_url("/datastore/ext/ibank/0/ch/0/trim?client=8"), method="PATCH", body=form(value=40), headers=FORM
        )
        response = await asyncio.wait_for(poll, 5)
        self.assertEqual(json.loads(response.body), {"ch/0/trim": 40})


class LenientServerTests(ServerTests):
    """The default: the same device, but forgiving."""

    strict = False

    def test_a_write_the_device_would_refuse_is_refused_with_the_reason(self):
        # lenient clamps instead of refusing
        r = self.patch("mix/chan/6/matrix/fader", form(value=40))
        self.assertEqual(r.code, 200)
        self.assertEqual(json.loads(self.fetch("/datastore/mix/chan/6/matrix/fader").body), {"value": 4})
