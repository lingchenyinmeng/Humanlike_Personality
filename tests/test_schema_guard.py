"""图式守卫与冲突：同化 / 顺应。"""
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

from Humanlike_Personality.core import schema_guard as G  # noqa: E402
from Humanlike_Personality.core.store import PersonalityStore  # noqa: E402


class TestGuardParse(unittest.TestCase):
    def test_assimilate(self):
        v = G.parse_guard('{"mode":"assimilate","severity":0.1}')
        self.assertEqual(v["mode"], G.MODE_ASSIMILATE)
        self.assertFalse(G.needs_attention(v))

    def test_adjust(self):
        v = G.parse_guard(
            '{"mode":"adjust","dimension":"values","conflict":"她原来觉得被夸就有价值",'
            '"proposal":"改成靠自己做到的事","severity":0.8}'
        )
        self.assertTrue(G.needs_attention(v))
        self.assertIn("被夸", G.format_conflict(v))

    def test_low_severity_ignored(self):
        v = G.parse_guard('{"mode":"adjust","dimension":"self","severity":0.3}')
        self.assertFalse(G.needs_attention(v))

    def test_bad_input(self):
        self.assertEqual(G.parse_guard("随便说说"), {})
        self.assertEqual(G.parse_guard('{"mode":"啥"}'), {})


class TestConflictStore(unittest.TestCase):
    def test_add_list_resolve(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "guard_t.db")
            if os.path.exists(p):
                os.remove(p)
            s = PersonalityStore(p)
            await s.initialize()
            await s.add_conflict(
                mode="adjust", dimension="values", conflict="旧图式撑不住",
                proposal="改", severity=0.8,
            )
            rows = await s.unresolved_conflicts()
            self.assertEqual(len(rows), 1)
            n = await s.resolve_conflicts(12)
            self.assertEqual(n, 1)
            self.assertEqual(await s.unresolved_conflicts(), [])
            self.assertEqual(len(await s.recent_conflicts()), 1)
            os.remove(p)

        asyncio.run(run())


class TestSelfProfileStage(unittest.TestCase):
    def test_stage_continuity_roundtrip(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "guard_prof.db")
            if os.path.exists(p):
                os.remove(p)
            s = PersonalityStore(p)
            await s.initialize()
            await s.set_self_profile(
                {"version": 3, "name": "铃光", "identity": "x", "stage": "成形期",
                 "continuity": 0.9}
            )
            d = await s.get_self_profile()
            self.assertEqual(d["stage"], "成形期")
            self.assertAlmostEqual(d["continuity"], 0.9)
            os.remove(p)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
