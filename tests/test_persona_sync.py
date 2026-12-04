"""人设自更新：学来的说法。"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Personality.core import persona_sync as S  # noqa: E402


class TestBlock(unittest.TestCase):
    def test_render(self):
        block = S.render_block(["句子压到十个字", "句尾爱带个哦"], max_rules=6)
        self.assertTrue(block.startswith(S.MARK_START))
        self.assertTrue(block.endswith(S.MARK_END))
        self.assertIn("句子压到十个字", block)

    def test_render_empty(self):
        self.assertEqual(S.render_block([]), "")

    def test_splice_append(self):
        text = "你是铃光。\n\n【底线】\n不替主人乱花钱。"
        block = S.render_block(["句子短一点"])
        out = S.splice_persona(text, block)
        self.assertIn("【学来的说法】", out)
        self.assertIn("句子短一点", out)

    def test_splice_replace(self):
        text = "你是铃光。\n\n【学来的说法】\n- 旧规则\n【/学来的说法】\n\n【底线】\n不乱花钱。"
        block = S.render_block(["新规则"])
        out = S.splice_persona(text, block)
        self.assertNotIn("旧规则", out)
        self.assertIn("新规则", out)
        self.assertEqual(out.count("【学来的说法】"), 1)
        self.assertIn("【底线】", out)

    def test_splice_empty_block(self):
        text = "你是铃光。"
        self.assertEqual(S.splice_persona(text, ""), "你是铃光。")


class TestParse(unittest.TestCase):
    def test_parse(self):
        import json

        raw = json.dumps(
            {"rules": ["句子短", "- 句尾带哦", "句子短", "这" * 50]},
            ensure_ascii=False,
        )
        got = S.parse_rules(raw, max_rules=5)
        self.assertEqual(got[0], "句子短")
        self.assertIn("句尾带哦", got)
        self.assertEqual(got.count("句子短"), 1)
        self.assertEqual(len(got), 2)

    def test_bad_json(self):
        self.assertEqual(S.parse_rules("没有 json"), [])
        self.assertEqual(S.parse_rules('{"rules": 1}'), [])


class TestPrompt(unittest.TestCase):
    def test_build(self):
        sys_p, user_p = S.build_prompt(
            bot_name="铃光",
            voice={"avg_len": 11.8, "catchphrases": ["倒是你", "行吧"]},
            people=[{"name": "噩壤", "intimacy": 0.89, "vector": {"avg_len": 20.8}}],
            slang=["沃鲸鲸", "看番"],
            hers=["行吧", "你别自己瞎改"],
        )
        self.assertIn("铃光", sys_p)
        self.assertIn("噩壤", user_p)
        self.assertIn("沃鲸鲸", user_p)
        self.assertIn("你别自己瞎改", user_p)
        self.assertIn("JSON", user_p)


if __name__ == "__main__":
    unittest.main()
