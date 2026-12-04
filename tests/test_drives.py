"""内驱 / 外驱：从人格与记忆里推出「想干什么」。"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Personality.core import drives as D  # noqa: E402


class _Core:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class _P:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class TestCompute(unittest.TestCase):
    def test_internal_from_personality(self):
        p = _P(core=_Core(bottom_lines=["不能被当成工具"], fears=["被丢下"]))
        data = D.compute_drives(p, recent_atoms=[], learnings=[])
        keys = {d["key"] for d in data["internal"]}
        self.assertIn("fear_tool", keys)
        self.assertIn("fear_abandon", keys)
        self.assertTrue(all(0 <= d["weight"] <= 1 for d in data["internal"]))

    def test_external_from_atoms(self):
        atoms = [{"content": "主人希望她多休息"}, {"content": "她答应过每天整理记忆"}]
        data = D.compute_drives(None, recent_atoms=atoms, learnings=[])
        keys = {d["key"] for d in data["external"]}
        self.assertIn("owner_expect", keys)
        self.assertIn("promise", keys)

    def test_curiosity_boosted_by_learnings(self):
        p = _P(core=_Core(bottom_lines=["好奇"]))
        a = D.compute_drives(p, recent_atoms=[], learnings=[])
        b = D.compute_drives(
            p, recent_atoms=[], learnings=[{"topic": "x"}, {"topic": "y"}]
        )
        wa = next(d for d in a["internal"] if d["key"] == "curiosity")["weight"]
        wb = next(d for d in b["internal"] if d["key"] == "curiosity")["weight"]
        self.assertGreater(wb, wa)

    def test_empty(self):
        data = D.compute_drives(None, recent_atoms=[], learnings=[])
        self.assertEqual(data["internal"], [])
        self.assertEqual(data["external"], [])
        self.assertEqual(D.format_block(data), "")

    def test_top_wants_and_topics(self):
        data = D.compute_drives(
            _P(core=_Core(bottom_lines=["不能被当成工具"])),
            recent_atoms=[{"content": "主人希望她早点睡"}],
            learnings=[],
        )
        wants = D.top_wants(data, 3)
        self.assertTrue(wants)
        self.assertTrue(all(w["topic"] for w in wants))
        self.assertEqual(len(D.wants_to_topics(data, 2)), 2)


class TestFormat(unittest.TestCase):
    def test_block_only_strong(self):
        data = {
            "internal": [{"key": "a", "name": "想被认可", "weight": 0.7}],
            "external": [{"key": "b", "name": "主人盼着", "weight": 0.2}],
        }
        block = D.format_block(data)
        self.assertIn("心里想要", block)
        self.assertNotIn("外面推着", block)

    def test_block_trim(self):
        data = {
            "internal": [
                {"key": "a", "name": "名字很长很长很长很长很长很长", "weight": 0.9}
            ],
            "external": [],
        }
        self.assertLessEqual(len(D.format_block(data, max_chars=40)), 80)


if __name__ == "__main__":
    unittest.main()
