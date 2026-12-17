"""演化明细修复：personality_events 写得进去，且明细失败不拖垮整次演化。"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Personality.core.store import PersonalityStore  # noqa: E402
from Humanlike_Personality.core.model import Personality  # noqa: E402


class TestEventsFix(unittest.TestCase):
    def test_save_records_events_with_trigger_ids(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "events_t.db")
            if os.path.exists(p):
                os.remove(p)
            store = PersonalityStore(p)
            await store.initialize()
            p1 = Personality()
            p1.total_atoms = 10
            await store.save(p1, reason="v1")
            p2 = Personality()
            p2.total_atoms = 20
            p2.traits.extraversion = 61
            p2.narrative = "我变了一点"
            version = await store.save(p2, reason="v2", trigger_atom_ids=[123, 456])
            self.assertEqual(version, 2)
            evs = await store.events(limit=20)
            self.assertTrue(evs, "should have recorded events")
            dims = {e["dimension"] for e in evs}
            self.assertIn("traits.extraversion", dims)
            self.assertIn("narrative", dims)
            for e in evs:
                self.assertEqual(int(e["version"]), 2)
                self.assertIn(e["trigger_atom_ids"], ("[123, 456]", ""))
            self.assertEqual(evs[0]["trigger_atom_ids"], "[123, 456]")
            self.assertTrue(all(str(e.get("reason") or "") for e in evs), evs)
            self.assertEqual(evs[0]["reason"], "v2")
            os.remove(p)

        asyncio.run(run())

    def test_diff_failure_does_not_break_save(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "events_t2.db")
            if os.path.exists(p):
                os.remove(p)
            store = PersonalityStore(p)
            await store.initialize()
            await store.save(Personality(), reason="v1")

            async def boom(*a, **k):
                raise RuntimeError("diff boom")

            store._record_diff = boom  # type: ignore[assignment]
            p2 = Personality()
            p2.narrative = "v2"
            version = await store.save(p2, reason="v2")
            self.assertEqual(version, 2)
            hist = await store.history(limit=5)
            self.assertEqual(hist[0]["version"], 2)
            os.remove(p)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
