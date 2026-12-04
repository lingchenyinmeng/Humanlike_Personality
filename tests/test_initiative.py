"""主动发言的纯逻辑测试。"""
from __future__ import annotations

import os
import random
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Personality.core import initiative as C  # noqa: E402


class TestQuiet(unittest.TestCase):
    def test_range(self):
        self.assertTrue(C.in_quiet_hours(3, "1-8"))
        self.assertFalse(C.in_quiet_hours(9, "1-8"))
        self.assertFalse(C.in_quiet_hours(0, "1-8"))

    def test_wrap(self):
        self.assertTrue(C.in_quiet_hours(23, "22-6"))
        self.assertTrue(C.in_quiet_hours(3, "22-6"))
        self.assertFalse(C.in_quiet_hours(12, "22-6"))

    def test_bad(self):
        self.assertEqual(C.parse_hours("xx"), (1, 8))


class TestShouldSpeak(unittest.TestCase):
    def _rng(self, val):
        class R(random.Random):
            def random(self_inner):
                return val

        return R(1)

    def test_ok(self):
        now = time.time()
        ok, why = C.should_speak(
            {}, now, quiet_hours="1-8", min_interval_minutes=0,
            max_per_day=4, probability=1.0, rng=self._rng(0.0),
        )
        # 凌晨可能是安静时段，换个不静的小时
        hour = int(time.localtime(now).tm_hour)
        if 1 <= hour < 8:
            ok2, why2 = C.should_speak(
                {}, now, quiet_hours="0-0", min_interval_minutes=0,
                max_per_day=4, probability=1.0, rng=self._rng(0.0),
            )
            self.assertTrue(ok2)
        else:
            self.assertTrue(ok, why)

    def test_cooldown(self):
        now = time.time()
        st = {"last_spoke_at": now - 60}
        ok, why = C.should_speak(
            st, now, quiet_hours="0-0", min_interval_minutes=120,
            max_per_day=4, probability=1.0, rng=self._rng(0.0),
        )
        self.assertFalse(ok)
        self.assertIn("刚说过", why)

    def test_daily_cap(self):
        now = time.time()
        st = {"day": C.day_key(now), "today": 4}
        ok, why = C.should_speak(
            st, now, quiet_hours="0-0", min_interval_minutes=0,
            max_per_day=4, probability=1.0, rng=self._rng(0.0),
        )
        self.assertFalse(ok)
        self.assertIn("够了", why)

    def test_probability(self):
        now = time.time()
        ok, why = C.should_speak(
            {}, now, quiet_hours="0-0", min_interval_minutes=0,
            max_per_day=4, probability=0.0, rng=self._rng(0.9),
        )
        self.assertFalse(ok)


class TestPrompt(unittest.TestCase):
    def test_contains_parts(self):
        p = C.build_prompt(
            persona="你是铃光。",
            recent="- [12-01] 他说要早点睡",
            spark="他说过想听歌",
            drives="心里想要：补歌还债",
            hour=21,
        )
        self.assertIn("你是铃光", p)
        self.assertIn("他说要早点睡", p)
        self.assertIn("他说过想听歌", p)
        self.assertIn("补歌还债", p)
        self.assertIn("\"action\"", p)
        self.assertIn("21 点", p)


class TestParse(unittest.TestCase):
    def test_speak(self):
        raw = '{"action":"speak","message":"在吗\\n想问问你睡了没","reason":"想他"}'
        d = C.parse_decision(raw)
        self.assertEqual(d["action"], "speak")
        self.assertIn("睡了没", d["message"])

    def test_idle(self):
        d = C.parse_decision('{"action":"idle","reason":"没什么想说的"}')
        self.assertEqual(d["action"], "idle")

    def test_bad(self):
        self.assertEqual(C.parse_decision("没有 json")["action"], "idle")
        self.assertEqual(C.parse_decision('{"action":"speak"}')["action"], "idle")

    def test_code_block(self):
        raw = '```json\n{"action":"speak","message":"嗯"}\n```'
        self.assertEqual(C.parse_decision(raw)["action"], "speak")


class TestDrives(unittest.TestCase):
    def test_format(self):
        d = {
            "internal": [{"name": "补歌还债", "weight": 0.8}, {"name": "低", "weight": 0.1}],
            "external": [{"name": "交文档", "weight": 0.6}],
        }
        out = C.format_drives(d)
        self.assertIn("补歌还债", out)
        self.assertIn("交文档", out)
        self.assertNotIn("低", out)


class TestMotive(unittest.TestCase):
    def test_task_done_first(self):
        m = C.pick_motive({"task_done_recent": True, "mood_valence": -0.8})
        self.assertEqual(m["key"], "task_done")

    def test_vent(self):
        m = C.pick_motive({"mood_valence": -0.6, "idle_hours": 2})
        self.assertEqual(m["key"], "emotion_vent")

    def test_share(self):
        m = C.pick_motive({"mood_valence": 0.7})
        self.assertEqual(m["key"], "emotion_share")

    def test_help(self):
        m = C.pick_motive({"has_unfinished": True, "idle_hours": 2, "mood_valence": 0})
        self.assertEqual(m["key"], "need_help")

    def test_curious(self):
        m = C.pick_motive({"has_curiosity": True, "mood_valence": 0, "idle_hours": 0.2})
        self.assertEqual(m["key"], "curious")

    def test_miss(self):
        m = C.pick_motive({"hours_since_owner": 10, "idle_hours": 0.2})
        self.assertEqual(m["key"], "miss")

    def test_bored(self):
        m = C.pick_motive({"idle_hours": 3})
        self.assertEqual(m["key"], "bored")

    def test_tease_fallback(self):
        m = C.pick_motive({"idle_hours": 0.1})
        self.assertEqual(m["key"], "tease")

    def test_busy_screen(self):
        self.assertTrue(C.is_busy_screen("在看视频"))
        self.assertTrue(C.is_busy_screen("在打游戏"))
        self.assertFalse(C.is_busy_screen("在写代码"))


class TestPromptExtra(unittest.TestCase):
    def test_motive_and_screen(self):
        p = C.build_prompt(
            persona="你是铃光。",
            recent="",
            spark="",
            drives="",
            hour=21,
            motive={"key": "tease", "label": "想骚扰他", "hint": "逗一句"},
            screen="在写代码",
        )
        self.assertIn("想骚扰他", p)
        self.assertIn("在写代码", p)
        self.assertIn("偷偷看了一眼", p)


class TestUnlimited(unittest.TestCase):
    def test_no_quiet(self):
        now = time.time()
        ok, why = C.should_speak(
            {}, now, quiet_hours="", min_interval_minutes=0,
            max_per_day=0, probability=1.0,
        )
        self.assertTrue(ok, why)

    def test_off_quiet(self):
        self.assertFalse(C.in_quiet_hours(3, "off"))
        self.assertFalse(C.in_quiet_hours(3, ""))

    def test_zero_cap(self):
        now = time.time()
        st = {"day": C.day_key(now), "today": 99}
        ok, _ = C.should_speak(
            st, now, quiet_hours="", min_interval_minutes=0,
            max_per_day=0, probability=1.0,
        )
        self.assertTrue(ok)

    def test_zero_interval(self):
        now = time.time()
        st = {"last_spoke_at": now - 5}
        ok, _ = C.should_speak(
            st, now, quiet_hours="", min_interval_minutes=0,
            max_per_day=0, probability=1.0,
        )
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()

