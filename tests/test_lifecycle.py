"""后台任务生命周期：reload 不再留下孤儿循环。"""
from __future__ import annotations

import asyncio
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Personality.main import HumanLikePersonality  # noqa: E402


class TestLifecycle(unittest.TestCase):
    def test_spawn_and_terminate(self):
        async def run():
            p = HumanLikePersonality.__new__(HumanLikePersonality)
            p._bg_tasks = []

            async def sleeper():
                await asyncio.sleep(60)

            task = p._spawn(sleeper())
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            await p.terminate()
            self.assertTrue(task.cancelled() or task.done())
            self.assertEqual(p._bg_tasks, [])

        asyncio.run(run())

    def test_reap_old_tasks(self):
        async def run():
            async def sleeper():
                await asyncio.sleep(60)

            old = asyncio.create_task(sleeper())
            await asyncio.sleep(0.05)
            p = HumanLikePersonality.__new__(HumanLikePersonality)
            await p._reap_old_tasks()
            await asyncio.sleep(0)
            self.assertTrue(old.cancelled() or old.done())

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
