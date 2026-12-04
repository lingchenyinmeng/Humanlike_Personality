"""口头禅限额：嘿嘿 / 总结腔按天算。"""
from __future__ import annotations

import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Personality.core.tics import track  # noqa: E402


class TestHehe(unittest.TestCase):
    def test_under_limit_kept(self):
        st = {}
        out, st = track("嘿嘿，我也觉得", st, hehe_limit=2)
        self.assertIn("嘿嘿", out)
        self.assertEqual(st["hehe"], 1)

    def test_over_limit_removed(self):
        st = {"date": time.strftime("%Y-%m-%d"), "hehe": 2, "summary": 0}
        out, st2 = track("嘿嘿这我就不知道了", st, hehe_limit=2)
        self.assertNotIn("嘿", out)
        self.assertEqual(st2["hehe"], 2)

    def test_run_counts_once(self):
        st = {}
        out, st = track("嘿嘿嘿", st, hehe_limit=1)
        self.assertIn("嘿嘿嘿", out)
        self.assertEqual(st["hehe"], 1)

    def test_zero_limit_removes_all(self):
        out, st = track("嘿嘿好的", {}, hehe_limit=0)
        self.assertNotIn("嘿", out)
        self.assertEqual(st["hehe"], 0)


class TestSummary(unittest.TestCase):
    def test_under_limit(self):
        st = {}
        out, st = track("总的来说，这事不难", st, summary_limit=3)
        self.assertIn("总的来说", out)
        self.assertEqual(st["summary"], 1)

    def test_over_limit_removed(self):
        st = {"date": time.strftime("%Y-%m-%d"), "hehe": 0, "summary": 3}
        out, st2 = track("总之，先备份", st, summary_limit=3)
        self.assertNotIn("总之", out)
        self.assertIn("先备份", out)
        self.assertEqual(st2["summary"], 3)

    def test_mixed(self):
        st = {"date": time.strftime("%Y-%m-%d"), "hehe": 0, "summary": 1}
        out, st = track("简单来说，先备份，嘿嘿", st, hehe_limit=0, summary_limit=1)
        self.assertNotIn("嘿", out)
        self.assertNotIn("简单来说", out)

    def test_empty(self):
        out, st = track("", {})
        self.assertEqual(out, "")
        self.assertIn("date", st)


if __name__ == "__main__":
    unittest.main()
