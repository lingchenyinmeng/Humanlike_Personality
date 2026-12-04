"""自我模型：三个插件共用一份「我」。"""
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
from Humanlike_Personality.main import HumanLikePersonality  # noqa: E402


class TestSelfProfile(unittest.TestCase):
    def test_set_get(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "hlp_self.db")
            if os.path.exists(p):
                os.remove(p)
            s = PersonalityStore(p)
            await s.initialize()
            await s.set_self_profile(
                {
                    "version": 12,
                    "name": "铃光",
                    "aliases": ["小光"],
                    "identity": "我是被叫名字叫出来的人",
                    "style": "语气：轻松",
                    "boundaries": ["不记隐私"],
                }
            )
            d = await s.get_self_profile()
            self.assertEqual(d["version"], 12)
            self.assertEqual(d["name"], "铃光")
            self.assertEqual(d["aliases"], ["小光"])
            self.assertEqual(d["boundaries"], ["不记隐私"])
            os.remove(p)

        asyncio.run(run())

    def test_pick_identity_prefers_narrative(self):
        class N:
            narrative = "我是铃光，是被他喊出来的。后面还有一句。"

        self.assertEqual(
            HumanLikePersonality._pick_identity(N()), "我是铃光，是被他喊出来的"
        )

    def test_pick_identity_empty(self):
        class N:
            narrative = ""

        self.assertEqual(HumanLikePersonality._pick_identity(N()), "")


if __name__ == "__main__":
    unittest.main()
