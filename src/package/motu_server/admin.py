"""
The emulator's own controls, which a real interface does not have: set it up (pick an interface, strictness),
run the demo, and a page at / to do it from a browser. Everything about the device itself still goes through
/datastore, which the page uses too, so what it shows is what a client sees.
"""
import json
import re
from importlib import resources
from typing import Any

import tornado.web

from motu_server.demo import FEATURES, Demo
from motu_server.meters import MODES
from motu_server.profiles import profile_names


def _channels(data: dict[str, Any]) -> list[dict[str, Any]]:
    numbers = sorted({int(m.group(1)) for k in data if (m := re.match(r"^mix/chan/(\d+)/matrix/fader$", k))})
    return [
        {
            "n": n,
            "fader": data[f"mix/chan/{n}/matrix/fader"],
            "pan": data.get(f"mix/chan/{n}/matrix/pan", 0),
            "mute": data.get(f"mix/chan/{n}/matrix/mute", 0),
            "solo": data.get(f"mix/chan/{n}/matrix/solo", 0),
        }
        for n in numbers
    ]


def _preamps(data: dict[str, Any]) -> list[dict[str, Any]]:
    found = []
    for key in sorted(data, key=lambda k: [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in k.split("/")]):
        m = re.match(r"^ext/(ibank/\d+/ch/\d+)/trim$", key)
        if m:
            base = "ext/" + m.group(1)
            found.append({
                "base": base,
                "bank": data.get(base.rsplit("/ch/", 1)[0] + "/name", ""),
                "name": data.get(f"{base}/name") or data.get(f"{base}/defaultName", ""),
                "trim": data[key],
                "range": [int(n) for n in str(data[f"{base}/trimRange"]).split(":")] if f"{base}/trimRange" in data else None,
                "48V": data.get(f"{base}/48V"),
                "pad": data.get(f"{base}/pad"),
                "phase": data.get(f"{base}/phase"),
            })
    return found


class AdminHandler(tornado.web.RequestHandler):
    def initialize(self, objects) -> None:
        self.objects = objects

    def json_body(self) -> dict[str, Any]:
        try:
            body = json.loads(self.request.body or b"{}")
        except ValueError:
            raise tornado.web.HTTPError(400, "the body must be json")
        if not isinstance(body, dict):
            raise tornado.web.HTTPError(400, "the body must be a json object")
        return body

    def reply(self, data: Any, status: int = 200) -> None:
        self.set_status(status)
        self.set_header("Content-Type", "application/json")
        self.write(json.dumps(data))


class StateHandler(AdminHandler):
    async def get(self) -> None:
        store = self.objects.datastore
        data = store.read("")
        self.reply({
            "profile": self.objects.profile,
            "profiles": profile_names(),
            "strict": self.objects.strict,
            "keys": len(data),
            "etag": await store.etag.value,
            "demo": self.objects.demo.status() if self.objects.demo else {"running": False},
            "channels": _channels(data),
            "preamps": _preamps(data),
            "features": list(FEATURES),
            "meters": self.objects.meters.status(),
        })


class ProfileHandler(AdminHandler):
    async def post(self) -> None:
        body = self.json_body()
        name = body.get("profile") or self.objects.profile
        try:
            await self.objects.load(name, bool(body.get("strict", self.objects.strict)))
        except ValueError as e:
            return self.reply({"error": str(e)}, 400)
        self.reply({"profile": name})


class StrictHandler(AdminHandler):
    async def post(self) -> None:
        strict = bool(self.json_body().get("strict"))
        self.objects.strict = strict
        if self.objects.datastore.model is not None:
            self.objects.datastore.model.strict = strict
        self.reply({"strict": strict})


class MetersAdminHandler(AdminHandler):
    async def post(self) -> None:
        body = self.json_body()
        meters = self.objects.meters
        if "mode" in body:
            if body["mode"] not in MODES:
                return self.reply({"error": f"mode is one of {', '.join(MODES)}"}, 400)
            meters.mode = body["mode"]
        if "level" in body:
            meters.tone_level = max(0.0, min(1.0, float(body["level"])))
        if "dbu" in body:
            meters.tone_dbu = None if body["dbu"] is None else float(body["dbu"])
        if "inputs" in body:
            parsed = [re.fullmatch(r"(\d+):(\d+)", str(item)) for item in body["inputs"]]
            if not all(parsed):
                return self.reply({"error": 'inputs are "bank:channel" strings, e.g. ["2:0", "2:1"]'}, 400)
            meters.tone_inputs = [(int(m.group(1)), int(m.group(2))) for m in parsed if m]
        self.reply(meters.status())


class DemoHandler(AdminHandler):
    async def post(self) -> None:
        body = self.json_body()
        demo: Demo = self.objects.demo
        if "speed" in body:
            demo.speed = max(0.1, min(10.0, float(body["speed"])))
        if "features" in body:
            demo.features = {f for f in body["features"] if f in FEATURES}
        action = body.get("action")
        if action == "start":
            demo.start()
        elif action == "stop":
            demo.stop()
        elif action is not None:
            return self.reply({"error": "action is start or stop"}, 400)
        self.reply(demo.status())


class PageHandler(tornado.web.RequestHandler):
    def get(self) -> None:
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.write(resources.files("motu_server").joinpath("ui.html").read_text())


def handlers(objects) -> list:
    args = {"objects": objects}
    return [
        (r"/", PageHandler),
        (r"/admin/state", StateHandler, args),
        (r"/admin/profile", ProfileHandler, args),
        (r"/admin/strict", StrictHandler, args),
        (r"/admin/demo", DemoHandler, args),
        (r"/admin/meters", MetersAdminHandler, args),
    ]
