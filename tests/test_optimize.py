"""优化项测试：快照保留、驱动力按需刷新。"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Personality.core.store import PersonalityStore  # noqa: E402
from Humanlike_Personality.core.model import Personality  # noqa: E402
from Humanlike_Personality.main import HumanLikePersonality  # noqa: E402


class TestSnapshotPrune(unittest.TestCase):
    def test_keep_v1_and_recent(self):
        async def run():
            path = os.path.join(tempfile.gettempdir(), "prune_t.db")
            if os.path.exists(path):
                os.remove(path)
            s = PersonalityStore(path)
            await s.initialize()
            for i in range(1, 6):
                p = Personality()
                p.narrative = f"v{i} 叙事" + ("改" * i)
                await s.save(p, reason=f"第{i}次")
            removed = await s.prune_snapshots(2)
            self.assertEqual(removed, 2)  # 删掉 v2 v3，留 v1 v4 v5
            hist = await s.history(limit=50)
            vers = sorted(int(r["version"]) for r in hist)
            self.assertEqual(vers, [1, 4, 5])
            # 旧事件一起清掉
            evs = await s.events(limit=100)
            self.assertTrue(all(int(e["version"]) in (1, 4, 5) for e in evs), evs)
            await s.prune_snapshots(0)  # 0 = 不清理
            os.remove(path)

        asyncio.run(run())


class FakeStore:
    def __init__(self):
        self.state = {}

    async def get_state(self, key, default=""):
        return self.state.get(key, default)

    async def set_state(self, key, value):
        self.state[key] = value


class TestDrivesGating(unittest.TestCase):
    def test_only_when_new_atoms_and_interval(self):
        async def run():
            p = HumanLikePersonality.__new__(HumanLikePersonality)
            p.conf = {"drives_enabled": True, "drives_refresh_minutes": 120}
            p.store = FakeStore()
            calls = []
            now = time.time()

            async def count():
                return 100

            async def update():
                calls.append(1)
                return {"by": "test"}

            p._count_atoms = count
            p._update_drives = update

            # 没有状态 → 先算一次
            await p._maybe_update_drives()
            self.assertEqual(len(calls), 1)
            p.store.state["drives_updated_at"] = str(now)
            p.store.state["drives_total_atoms"] = "100"

            # 没新记忆 → 不重算
            await p._maybe_update_drives()
            self.assertEqual(len(calls), 1)

            # 有新记忆但没到间隔 → 不重算
            async def count2():
                return 110

            p._count_atoms = count2
            await p._maybe_update_drives()
            self.assertEqual(len(calls), 1)

            # 有新记忆且过了间隔 → 重算
            p.store.state["drives_updated_at"] = str(now - 121 * 60)
            await p._maybe_update_drives()
            self.assertEqual(len(calls), 2)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
