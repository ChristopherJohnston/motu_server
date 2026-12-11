"""
Tests for the datastore module
"""
import unittest
import datetime
import pytest
from motu_server.datastore import ETag, Datastore

class ETagTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.etag = ETag()

    @pytest.mark.asyncio
    async def test_increment(self):
        self.assertEqual(await self.etag.value, 0)
        await self.etag.increment(client_id=1001)
        self.assertEqual(await self.etag.value, 1)
        self.assertEqual(await self.etag.updated_by, 1001)
    

class DatastoreTests(unittest.IsolatedAsyncioTestCase):
    """
    Tests the datastore class
    """
    def setUp(self):
        super().setUp()
        initState = {
            "mix": {
                "aux": {
                    "0": {
                        "matrix": {
                            "mute": 0.0,
                            "fader": 1.0,
                            "pan": 0.0
                        }
                    }            
                },
                "chan": {
                    "0": {
                        "matrix": {
                            "aux": {
                                "0": {
                                    "send": 1.0,
                                    "pan": 0.0
                                }
                            }
                        }
                    },
                    "1": {
                        "matrix": {
                            "aux": {
                                "0": {
                                    "send": 1.0,
                                    "pan": 0.0
                                }
                            }
                        }
                    },
                },
                "group": {
                    "0": {
                        "matrix": {
                            "aux": {
                                "0": {
                                    "send": 1.0,
                                    "pan": 0.0
                                }
                            }
                        }            
                    }
                },
                "reverb": {
                    "0": {
                        "matrix": {
                            "aux": {
                                "0": {
                                    "send": 1.0,
                                    "pan": 0.0
                                }
                            }                    
                        }
                    }
                }
            },             
        }
        self.ds = Datastore(initState)

    def test__flatten_tree(self):
        res = self.ds._flatten_tree({
            "mix": {
                "chan": {
                    "0": {
                        "name": "Channel 0"
                    }
                },
                "group": {
                    "0": {
                        "matrix": {
                            "aux": {
                                "0": {
                                    "send": 1.0
                                }
                            }
                        }
                    }
                }
            }
        })
        self.assertEqual(res, {
            "mix/chan/0/name": "Channel 0",
            "mix/group/0/matrix/aux/0/send": 1.0
        })

    def test_parse_value(self):
        self.assertEqual(self.ds.parse_value("1"), 1)
        self.assertEqual(self.ds.parse_value("1.0"), 1.0)
        self.assertEqual(self.ds.parse_value("Channel1"), "Channel1")
        # numbers that are already numbers are kept as they are (a JSON 0.5 must not become 0)
        self.assertEqual(self.ds.parse_value(0.5), 0.5)
        self.assertEqual(self.ds.parse_value(-1), -1)

    def test_read(self):
        # single value
        self.assertEqual(self.ds.read("mix/aux/0/matrix/fader"), { "value": 1.0 })

        # multi-values
        self.assertEqual(self.ds.read("mix/aux/0/matrix"), {
            "fader": 1.0,
            "pan": 0.0,
            "mute": 0.0
        })

    async def test_wait_for_updates(self):
        res = await self.ds.wait_for_updates(datetime.timedelta(milliseconds=1))
        self.assertFalse(res)

    async def test_write(self):
        self.assertEqual(await self.ds.etag.value, 0)

        await self.ds.write("mix/aux/0/matrix", {
            "fader": 0.0,
            "pan": -1.0,
            "mute": 1
        })
        self.assertEqual(await self.ds.etag.value, 1)

        self.assertEqual(self.ds.read("mix/aux/0/matrix"), {
            "fader": 0.0,
            "pan": -1.0,
            "mute": 1
        })

    async def test_json_numbers_keep_their_value(self):
        await self.ds.write("mix/aux/0/matrix/fader", {"value": 0.5})
        self.assertEqual(self.ds.read("mix/aux/0/matrix/fader"), {"value": 0.5})
        await self.ds.write("mix/aux/0/matrix", {"pan": -0.25, "fader": 2})
        self.assertEqual(self.ds.read("mix/aux/0/matrix/pan"), {"value": -0.25})
        self.assertEqual(self.ds.read("mix/aux/0/matrix/fader"), {"value": 2})

    async def test_full_paths_and_nested_values_can_be_written_at_the_root(self):
        await self.ds.write("", {"mix/aux/0/matrix/mute": 1, "mix/chan": {"0": {"name": "Kick"}}})
        self.assertEqual(self.ds.read("mix/aux/0/matrix/mute"), {"value": 1})
        self.assertEqual(self.ds.read("mix/chan/0/name"), {"value": "Kick"})

    async def test_a_path_can_be_a_value_and_have_others_under_it(self):
        # the device has some, e.g. mix/ctrls/reverb
        ds = Datastore({"mix/ctrls/reverb": "eq:leveler", "mix/ctrls/reverb/enable": 0})
        self.assertEqual(ds.read("mix/ctrls/reverb"), {"value": "eq:leveler", "enable": 0})
        self.assertEqual(ds.read("mix/ctrls/reverb/enable"), {"value": 0})
        self.assertEqual(ds.read("mix/ctrls"), {"reverb": "eq:leveler", "reverb/enable": 0})

    def test_state_can_be_loaded_flat_or_nested(self):
        flat = Datastore({"a/b": 1, "a/c": 2})
        nested = Datastore({"a": {"b": 1, "c": 2}})
        self.assertEqual(flat.read(), nested.read())

    async def test_read_since_gives_every_change_after_an_etag_except_the_clients_own(self):
        await self.ds.write("mix/aux/0/matrix/fader", {"value": 0.1}, client_id=1)
        await self.ds.write("mix/aux/0/matrix/pan", {"value": 0.2}, client_id=2)
        await self.ds.write("mix/aux/0/matrix/fader", {"value": 0.3}, client_id=2)
        await self.ds.write("mix/chan/0/matrix/aux/0/send", {"value": 0.9}, client_id=3)
        # a client at etag 0 that wrote nothing hears about all of it, the latest value of each
        self.assertEqual(self.ds.read_since(0), {
            "mix/aux/0/matrix/fader": 0.3,
            "mix/aux/0/matrix/pan": 0.2,
            "mix/chan/0/matrix/aux/0/send": 0.9,
        })
        # client 2's own writes are left out
        self.assertEqual(self.ds.read_since(0, client_id=2), {
            "mix/aux/0/matrix/fader": 0.1,
            "mix/chan/0/matrix/aux/0/send": 0.9,
        })
        # only what is under the path, with keys relative to it
        self.assertEqual(self.ds.read_since(0, path="mix/aux/0"), {
            "matrix/fader": 0.3,
            "matrix/pan": 0.2,
        })
        # and only what came after the client's etag
        self.assertEqual(self.ds.read_since(3), {"mix/chan/0/matrix/aux/0/send": 0.9})
        self.assertEqual(self.ds.read_since(4), {})

    async def test_read_since_says_when_the_history_has_run_out(self):
        from motu_server import datastore as module
        ds = Datastore({"a": 0})
        for n in range(module.HISTORY_LIMIT + 5):
            await ds.write("a", {"value": n})
        self.assertIsNone(ds.read_since(0))
        self.assertEqual(ds.read_since(module.HISTORY_LIMIT + 4), {"a": module.HISTORY_LIMIT + 4})
