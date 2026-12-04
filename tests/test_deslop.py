"""去 AI 味：确定性清洗。"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Personality.core.deslop import (  # noqa: E402
    deslop,
    has_ai_smell,
)


class TestDeslop(unittest.TestCase):
    def test_remove_filler_prefix(self):
        self.assertEqual(deslop("好的，我这就去看。"), "我这就去看")
        self.assertEqual(deslop("当然！没问题，我来处理。"), "我来处理")

    def test_markdown_and_bullets(self):
        out = deslop("- 检查日志\n- 重启服务\n- 再试一次")
        self.assertEqual(out, "检查日志\n重启服务\n再试一次")
        self.assertEqual(deslop("**总结**：变量没定义"), "变量没定义")

    def test_ai_claim_removed(self):
        out = deslop("作为一个AI，我无法直接访问你的文件。建议你手动检查一下。")
        self.assertNotIn("AI", out)
        self.assertIn("手动检查", out)

    def test_dash_and_paren(self):
        out = deslop("这件事我来处理——你先等着。")
        self.assertNotIn("——", out)

    def test_bu_shi_er_shi(self):
        out = deslop("这不是配置的问题而是权限的问题。")
        self.assertEqual(out, "这不是配置的问题，是权限的问题")

    def test_connectors(self):
        out = deslop("首先，你得先备份。其次，改完再重启。最后，别忘了。")
        self.assertNotIn("首先", out)
        self.assertNotIn("其次", out)

    def test_keep_human_text(self):
        human = "让我看看\n你那个变量是不是没定义\n卡这儿多久了"
        self.assertEqual(deslop(human), human)
        self.assertFalse(has_ai_smell(human))

    def test_tail_cut(self):
        out = deslop("大概是配置没改。希望对你有帮助！")
        self.assertEqual(out, "大概是配置没改")

    def test_has_smell(self):
        self.assertTrue(has_ai_smell("总的来说，这事不难"))
        self.assertTrue(has_ai_smell("**重点**在这里"))
        self.assertTrue(has_ai_smell("1. 先这样\n2. 再那样"))
        self.assertFalse(has_ai_smell("行吧\n那你先放着"))

    def test_empty(self):
        self.assertEqual(deslop(""), "")
        self.assertEqual(deslop("   "), "")


if __name__ == "__main__":
    unittest.main()
