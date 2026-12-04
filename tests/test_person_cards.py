"""人物卡并进人格归纳的输入。"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Personality.main import HumanLikePersonality  # noqa: E402


class TestPersonCardsIntoPersona(unittest.TestCase):
    def test_format(self):
        text = HumanLikePersonality._format_person_cards(
            [
                {
                    "name": "噩壤",
                    "aliases": ["噩宝", "大鹅鹅"],
                    "relation": "主人",
                    "habits": {"作息": "七点上班", "饮食": "爱吃辣"},
                }
            ]
        )
        self.assertIn("噩壤", text)
        self.assertIn("噩宝", text)
        self.assertIn("主人", text)
        self.assertIn("七点上班", text)

    def test_empty(self):
        self.assertEqual(HumanLikePersonality._format_person_cards([]), "")
        self.assertEqual(HumanLikePersonality._format_person_cards([{}]), "")


if __name__ == "__main__":
    unittest.main()
