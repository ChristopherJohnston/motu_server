"""
Tests for what the emulated device does with a write: validation, ranges, derived values and presets.
"""
import json
import unittest

from motu_server.behaviours import DeviceModel
from motu_server.datastore import Datastore, WriteRejected
from motu_server.profiles import default_presets, load_profile, profile_names
from motu_server.schema import load_schema


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.schema = load_schema()

    def test_paths_with_placeholders_are_matched(self):
        fader = self.schema.lookup("mix/chan/17/matrix/fader")
        self.assertEqual((fader.base, fader.writable, fader.minimum, fader.maximum), ("real", True, 0, 4))
        trim = self.schema.lookup("ext/ibank/3/ch/2/trim")
        self.assertEqual((trim.base, "opt" in trim.modifiers), ("int", True))
        self.assertIs(self.schema.lookup("ext/obank/3/ch/2/trim"), trim)  # the same entry for either bank type
        self.assertTrue(self.schema.lookup("ext/ibank/0/ch/1/48V").writable)
        self.assertIn("bool", self.schema.lookup("mix/monitor/0/auto").modifiers)

    def test_read_only_and_unknown_paths(self):
        self.assertFalse(self.schema.lookup("ext/caps/mixer").writable)
        self.assertFalse(self.schema.lookup("mix/monitor/0/solocount").writable)  # seen on the device
        self.assertIsNone(self.schema.lookup("mix/chan/0/not/a/thing"))


def store(strict=False, **extra):
    """A small interface: a mic input on bank 0, a line input on bank 2, two channels and a monitor section."""
    state = {
        "ext/ibank/0/ch/0/trim": 20, "ext/ibank/0/ch/0/trimRange": "0:63",
        "ext/ibank/0/ch/0/48V": 0, "ext/ibank/0/ch/0/pad": 0, "ext/ibank/0/ch/0/phase": 0,
        "ext/ibank/2/ch/0/trim": 0, "ext/ibank/2/ch/0/trimRange": "-96:22",
        "mix/chan/0/matrix/fader": 1.0, "mix/chan/0/matrix/pan": 0.0, "mix/chan/0/matrix/solo": 0,
        "mix/chan/1/matrix/solo": 0, "mix/group/0/matrix/solo": 0,
        "mix/monitor/0/auto": 1, "mix/monitor/0/solocount": 0,
        "ext/presets/load": 0, "ext/presets/device": "1000:Studio:1001:Quiet",
    }
    state.update(extra)
    presets = {"1001": {"mix/chan/0/matrix/fader": 0.0, "mix/chan/1/matrix/solo": 1}}
    return Datastore(state, DeviceModel(strict=strict, presets=presets))


class LenientTests(unittest.IsolatedAsyncioTestCase):
    async def test_numbers_as_text_are_read_as_numbers_and_ranges_are_clamped(self):
        ds = store()
        await ds.write("mix/chan/0/matrix", {"fader": "0.5", "pan": 3})
        self.assertEqual(ds.read("mix/chan/0/matrix/fader"), {"value": 0.5})
        self.assertEqual(ds.read("mix/chan/0/matrix/pan"), {"value": 1})  # pan is -1 to 1
        await ds.write("mix/chan/0/matrix/fader", {"value": 9})
        self.assertEqual(ds.read("mix/chan/0/matrix/fader"), {"value": 4})  # the fader tops out at 4 (+12 dB)

    async def test_trim_is_kept_within_the_channels_own_range(self):
        ds = store()
        await ds.write("ext/ibank/0/ch/0", {"trim": 200})
        await ds.write("ext/ibank/2/ch/0", {"trim": -200})
        self.assertEqual(ds.read("ext/ibank/0/ch/0/trim"), {"value": 63})
        self.assertEqual(ds.read("ext/ibank/2/ch/0/trim"), {"value": -96})

    async def test_anything_else_is_stored_as_it_always_was(self):
        ds = store()
        await ds.write("made/up/path", {"value": 3})
        await ds.write("ext/caps/mixer", {"value": "9.9.9"})
        self.assertEqual(ds.read("made/up/path"), {"value": 3})


class StrictTests(unittest.IsolatedAsyncioTestCase):
    async def refused(self, ds, path, values, status):
        with self.assertRaises(WriteRejected) as caught:
            await ds.write(path, values)
        self.assertEqual(caught.exception.status, status, caught.exception.message)
        return caught.exception.message

    async def test_valid_writes_are_accepted(self):
        ds = store(strict=True)
        await ds.write("ext/ibank/0/ch/0", {"trim": 35, "48V": 1, "pad": 1, "phase": 0})
        await ds.write("mix/chan/0/matrix/fader", {"value": 0.5})
        await ds.write("mix/monitor/0/auto", {"value": 0})
        self.assertEqual(ds.read("ext/ibank/0/ch/0")["trim"], 35)
        self.assertEqual(ds.read("ext/ibank/0/ch/0")["48V"], 1)
        self.assertEqual(ds.read("mix/monitor/0/auto"), {"value": 0})

    async def test_read_only_unknown_and_missing_keys_are_refused(self):
        ds = store(strict=True)
        await self.refused(ds, "ext/caps/mixer", {"value": "2.0.0"}, 403)
        await self.refused(ds, "mix/monitor/0/solocount", {"value": 5}, 403)  # the device sets that itself
        await self.refused(ds, "mix/chan/0/not/a/thing", {"value": 1}, 404)
        # a line input has no 48V or pad: the key is optional and this channel does not have it
        message = await self.refused(ds, "ext/ibank/2/ch/0/48V", {"value": 1}, 404)
        self.assertIn("not available", message)

    async def test_wrong_types_and_out_of_range_values_are_refused(self):
        ds = store(strict=True)
        await self.refused(ds, "mix/chan/0/matrix/fader", {"value": "loud"}, 400)
        await self.refused(ds, "mix/chan/0/matrix/fader", {"value": 5}, 400)
        await self.refused(ds, "ext/ibank/0/ch/0/trim", {"value": 64}, 400)
        await self.refused(ds, "ext/ibank/0/ch/0/trim", {"value": 20.5}, 400)
        await self.refused(ds, "ext/ibank/0/ch/0/name", {"value": 7}, 400)
        # nothing was written by any of them
        self.assertEqual(ds.read("ext/ibank/0/ch/0/trim"), {"value": 20})
        self.assertEqual(await ds.etag.value, 0)

    async def test_one_bad_value_refuses_the_whole_write(self):
        ds = store(strict=True)
        await self.refused(ds, "", {"mix/chan/0/matrix/fader": 0.5, "ext/caps/mixer": "x"}, 403)
        self.assertEqual(ds.read("mix/chan/0/matrix/fader"), {"value": 1.0})


class DerivedValueTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_solo_count_follows_the_solos(self):
        ds = store()
        await ds.write("mix/chan/0/matrix/solo", {"value": 1})
        self.assertEqual(ds.read("mix/monitor/0/solocount"), {"value": 1})
        await ds.write("", {"mix/chan/1/matrix/solo": 1, "mix/group/0/matrix/solo": 1})
        self.assertEqual(ds.read("mix/monitor/0/solocount"), {"value": 3})
        # Clear solo on the module sets every soloed strip to 0 in one write
        await ds.write("", {"mix/chan/0/matrix/solo": 0, "mix/chan/1/matrix/solo": 0, "mix/group/0/matrix/solo": 0})
        self.assertEqual(ds.read("mix/monitor/0/solocount"), {"value": 0})

    async def test_the_solo_count_reaches_other_clients_in_the_same_change(self):
        ds = store()
        await ds.write("mix/chan/0/matrix/solo", {"value": 1}, client_id=1)
        self.assertEqual(ds.read_since(0, client_id=2), {
            "mix/chan/0/matrix/solo": 1, "mix/monitor/0/solocount": 1,
        })

    async def test_an_interface_without_a_monitor_section_gets_no_solo_count(self):
        ds = Datastore({"mix/chan/0/matrix/solo": 0}, DeviceModel())
        await ds.write("mix/chan/0/matrix/solo", {"value": 1})
        self.assertEqual(ds.read("mix/monitor"), {})

    async def test_loading_a_preset_sets_its_state_and_updates_the_solo_count(self):
        ds = store()
        await ds.write("ext/presets/load", {"value": 1001})
        self.assertEqual(ds.read("mix/chan/0/matrix/fader"), {"value": 0.0})
        self.assertEqual(ds.read("mix/chan/1/matrix/solo"), {"value": 1})
        self.assertEqual(ds.read("mix/monitor/0/solocount"), {"value": 1})
        self.assertEqual(ds.read("ext/presets/load"), {"value": 1001})

    async def test_an_unknown_preset_is_ignored_leniently_and_refused_strictly(self):
        await store().write("ext/presets/load", {"value": 7})
        with self.assertRaises(WriteRejected) as caught:
            await store(strict=True).write("ext/presets/load", {"value": 7})
        self.assertEqual(caught.exception.status, 404)


class ProfileTests(unittest.IsolatedAsyncioTestCase):
    """The module's own writes, against the captured 1248."""

    def setUp(self):
        self.flat = load_profile("studio-1248")
        self.ds = Datastore(self.flat, DeviceModel(strict=True, presets=default_presets(self.flat)))

    def test_there_is_a_profile_and_it_is_made_anonymous(self):
        self.assertIn("studio-1248", profile_names())
        text = json.dumps(self.flat)
        for private in ("10.73.", "johnno", "0001f2fffe001"):
            self.assertNotIn(private, text)
        self.assertGreater(len(self.flat), 5000)

    def test_it_has_what_the_module_needs(self):
        for key in (
            "mix/monitor/0/auto", "mix/monitor/0/solocount", "ext/presets/load", "ext/presets/device",
            "ext/ibank/0/ch/0/trim", "ext/ibank/0/ch/0/trimRange", "ext/ibank/0/ch/0/48V",
            "ext/ibank/0/ch/0/pad", "ext/ibank/0/ch/0/phase", "avb/devs",
        ):
            self.assertIn(key, self.flat, key)

    async def test_gain_phantom_pad_and_phase_on_a_mic_input(self):
        trim = self.flat["ext/ibank/0/ch/0/trim"]
        await self.ds.write("ext/ibank/0/ch/0/trim", {"value": trim + 1})
        await self.ds.write("ext/ibank/0/ch/0", {"48V": 1, "pad": 1, "phase": 1})
        self.assertEqual(self.ds.read("ext/ibank/0/ch/0/trim"), {"value": trim + 1})
        self.assertEqual([self.ds.read(f"ext/ibank/0/ch/0/{k}")["value"] for k in ("48V", "pad", "phase")], [1, 1, 1])

    async def test_a_line_input_has_gain_but_no_phantom(self):
        await self.ds.write("ext/ibank/2/ch/0/trim", {"value": 5})
        with self.assertRaises(WriteRejected):
            await self.ds.write("ext/ibank/2/ch/0/48V", {"value": 1})

    async def test_follow_solo_clear_solo_and_the_solo_count(self):
        await self.ds.write("mix/monitor/0/auto", {"value": 0})
        self.assertEqual(self.ds.read("mix/monitor/0/auto"), {"value": 0})
        solos = [k for k in self.flat if k.startswith("mix/chan/") and k.endswith("/matrix/solo")][:3]
        await self.ds.write("", {k: 1 for k in solos})
        self.assertEqual(self.ds.read("mix/monitor/0/solocount"), {"value": 3})
        await self.ds.write("", {k: 0 for k in solos})
        self.assertEqual(self.ds.read("mix/monitor/0/solocount"), {"value": 0})

    async def test_fader_and_pan_keep_their_fractions(self):
        await self.ds.write("mix/chan/6/matrix", {"fader": 0.7, "pan": -0.35})
        self.assertEqual(self.ds.read("mix/chan/6/matrix/fader"), {"value": 0.7})
        self.assertEqual(self.ds.read("mix/chan/6/matrix/pan"), {"value": -0.35})

    async def test_global_presets(self):
        ids = default_presets(self.flat)
        self.assertEqual(sorted(ids), ["1000", "1001"])
        await self.ds.write("mix/chan/6/matrix/mute", {"value": 0})
        await self.ds.write("ext/presets/load", {"value": 1001})
        mutes = [v for k, v in self.ds.read("mix/chan").items() if k.endswith("/matrix/mute")]
        self.assertTrue(mutes and all(v == 1 for v in mutes))
        await self.ds.write("ext/presets/load", {"value": 1000})
        self.assertEqual(self.ds.read("mix/chan/6/matrix/mute"), {"value": self.flat["mix/chan/6/matrix/mute"]})
