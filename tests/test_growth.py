"""成长事件：顺应之后留下「我改过什么」，并回灌下一次演化。"""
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
from Humanlike_Personality.core.synthesizer import build_prompt  # noqa: E402


class TestGrowthEvents(unittest.TestCase):
    def test_resolve_writes_reflection(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "growth_t.db")
            if os.path.exists(p):
                os.remove(p)
            s = PersonalityStore(p)
            await s.initialize()
            await s.add_conflict(
                mode="adjust", dimension="values",
                conflict="她原来觉得被夸就有价值",
                proposal="改成靠自己做成的事", severity=0.8,
            )
            n = await s.resolve_conflicts(12)
            self.assertEqual(n, 1)
            ev = await s.growth_events(days=30)
            self.assertEqual(len(ev), 1)
            self.assertIn("被夸", ev[0]["reflection"])
            self.assertIn("靠自己", ev[0]["reflection"])
            self.assertEqual(int(ev[0]["resolved_version"]), 12)
            await s.touch_growth([int(ev[0]["id"])])
            os.remove(p)

        asyncio.run(run())

    def test_no_proposal_still_reflects(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "growth_t2.db")
            if os.path.exists(p):
                os.remove(p)
            s = PersonalityStore(p)
            await s.initialize()
            await s.add_conflict(mode="adjust", dimension="owner", conflict="他说话其实很软", severity=0.7)
            await s.resolve_conflicts(3)
            ev = await s.growth_events(days=30)
            self.assertIn("调整", ev[0]["reflection"])
            os.remove(p)

        asyncio.run(run())

    def test_growth_into_prompt(self):
        text = build_prompt(
            atoms_text="- x", signals={}, current=None, total_atoms=1, new_atoms=1,
            people_text="", bot_name="铃光",
            growth_text="- 第 12 版：因为「被夸就有价值」？我把「values」改成了：靠自己做成的事",
        )
        self.assertIn("她最近改过的地方", text)
        self.assertIn("第 12 版", text)


if __name__ == "__main__":
    unittest.main()
