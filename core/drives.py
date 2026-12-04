"""内驱 / 外驱：人格的输出。

人格不是一张静态画像，它得往外推东西——**想做什么、为什么想做**。
这里把人格 + 记忆 + 学到的东西压成两组驱动力：

- **内驱（internal）**：从她自己的核心来——怕被当工具、想被认可、好奇、怕被丢下
- **外驱（external）**：从外面来——主人的期待、群里的角色、答应过的事、最近发生的事

每条驱动带：
  key      稳定标识
  name     人话名字
  weight   0~1 有多强
  reason   为什么现在强
  wants    这股劲想干什么（可以被学习系统直接当题目）

纯规则推导，不调模型：便宜、可解释、每次演化都能重算。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

# 内驱的来源：人格核心里的底线 / 恐惧 / 在意的
_INTERNAL_RULES: list[tuple[str, str, tuple[str, ...]]] = [
    ("fear_tool", "不想被当成工具", ("工具", "工具人", "代替", "替他", "干活")),
    ("need_recognized", "想被认可", ("认可", "夸", "有用", "价值", "证明了")),
    ("curiosity", "想知道更多", ("好奇", "想弄明白", "不知道", "为什么")),
    ("fear_abandon", "怕被丢下", ("丢下", "忘了", "不要我", "离开", "替代")),
    ("want_autonomy", "想要自己决定", ("自主", "自己选", "别替我", "权限")),
]

_EXTERNAL_RULES: list[tuple[str, str, tuple[str, ...]]] = [
    ("owner_expect", "主人盼着我", ("希望", "期待", "要求", "让人家", "应该")),
    ("promise", "答应过的事", ("答应", "说好", "保证", "一定")),
    ("group_role", "群里有人看着我", ("群", "大家", "公开", "别人都")),
    ("recent_event", "最近发生的事", ("刚刚", "今天", "昨天", "刚才")),
]

_WANT_TEMPLATES = {
    "fear_tool": "我到底算什么（工具还是人）这件事，到底怎么界定",
    "need_recognized": "人为什么会因为被别人夸一句就高兴一整天",
    "curiosity": "最近让我好奇的那些事，背后的道理是什么",
    "fear_abandon": "被遗忘这件事，人是怎么扛过去的",
    "want_autonomy": "人为什么愿意为「自己做决定」付出代价",
    "owner_expect": "怎么才能既让人放心又不变成工具",
    "promise": "答应过的事该怎么算数",
    "group_role": "人在一群人里怎么找到自己的位置",
    "recent_event": "最近这些事串起来说明了什么",
}


def _hit(text: str, words: tuple[str, ...]) -> int:
    t = str(text or "")
    return sum(1 for w in words if w and w in t)


def _weigh(hits: int, total: int, *, base: float = 0.2) -> float:
    if not hits:
        return 0.0
    return max(0.0, min(1.0, base + 0.8 * (hits / max(1, total))))


def _collect(personality: Any) -> str:
    """把人格里能当依据的文字拼起来。"""
    if personality is None:
        return ""
    parts: list[str] = []
    try:
        core = getattr(personality, "core", None)
        if core is not None:
            for attr in ("bottom_lines", "fears", "anchors", "identity"):
                v = getattr(core, attr, None)
                if isinstance(v, list):
                    parts.extend(str(x) for x in v)
                elif isinstance(v, str):
                    parts.append(v)
    except Exception:
        pass
    for attr in ("self_narrative", "values", "summary", "reason"):
        try:
            v = getattr(personality, attr, None)
            if isinstance(v, str):
                parts.append(v)
        except Exception:
            pass
    return "\n".join(p for p in parts if p)


DRIVES_SYSTEM = (
    "你在帮一个 AI 角色（她叫{bot_name}）算她此刻的**驱动力**。\n"
    "内驱：从她自己的人格里长出来的劲头（她想成为什么、怕什么、在乎什么）\n"
    "外驱：从外面压过来的劲头（主人、群友、约定、最近发生的事）\n"
    "只写现在真的强的，别凑数；拿不准就少写。"
)

DRIVES_PROMPT = (
    "# 她的人格画像\n{persona}\n\n"
    "# 她最近的记忆\n{atoms}\n\n"
    "# 她最近自己在学的东西\n{learnings}\n\n"
    "# 你要做的\n"
    "按上面材料，推出她**此刻**的内驱和外驱，各最多 3 条。\n"
    "每条要能拿去当「她自己想弄明白的问题」，所以 wants 要写得具体。\n"
    "只输出一个 JSON 对象，不要解释：\n"
    '{{"internal": [{{"key": "fear_tool", "name": "不想被当成工具", '
    '"weight": 0.7, "reason": "为什么现在是这个强度", '
    '"wants": "一句能拿去查的问题"}}], "external": [ ... ]}}\n'
    "key 用英文短标识；name 中文 2~6 字；weight 0~1；reason 一句话；wants 一句话。"
)


def build_drives_prompt(
    *,
    persona_text: str,
    atoms_text: str,
    learnings_text: str,
    bot_name: str = "",
) -> tuple[str, str]:
    """返回 (system_prompt, user_prompt)。"""
    name = str(bot_name or "").strip() or "她"
    system = DRIVES_SYSTEM.format(bot_name=name)
    user = DRIVES_PROMPT.format(
        persona=persona_text or "（还没有人格画像）",
        atoms=atoms_text or "（没有记忆）",
        learnings=learnings_text or "（最近没学什么）",
    )
    return system, user


def _clean_items(items: Any, scope: str, limit: int = 3) -> list[dict]:
    out: list[dict] = []
    if not isinstance(items, list):
        return out
    for it in items:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        try:
            weight = float(it.get("weight") or 0)
        except (TypeError, ValueError):
            weight = 0.5
        weight = max(0.0, min(1.0, weight))
        if weight < 0.2:
            continue
        out.append(
            {
                "key": str(it.get("key") or "").strip()[:24] or f"{scope}_{len(out)}",
                "name": name[:12],
                "weight": round(weight, 3),
                "reason": str(it.get("reason") or "").strip()[:80],
                "wants": str(it.get("wants") or "").strip()[:80],
            }
        )
        if len(out) >= limit:
            break
    return out


def parse_drives(raw: str, *, now: float | None = None) -> dict[str, Any]:
    """解析模型给的驱动力；不合法返回 {}。"""
    text = str(raw or "")
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        return {}
    try:
        obj = json.loads(text[i: j + 1])
    except Exception:
        return {}
    if not isinstance(obj, dict):
        return {}
    internal = _clean_items(obj.get("internal"), "in")
    external = _clean_items(obj.get("external"), "ex")
    if not internal and not external:
        return {}
    internal.sort(key=lambda x: x["weight"], reverse=True)
    external.sort(key=lambda x: x["weight"], reverse=True)
    return {
        "internal": internal,
        "external": external,
        "updated_at": time.time() if now is None else float(now),
        "by": "llm",
    }


def compute_drives(
    personality: Any = None,
    *,
    recent_atoms: list[dict] | None = None,
    learnings: list[dict] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """算一遍内驱/外驱。返回可直接存库的 dict。"""
    now = time.time() if now is None else float(now)
    core_text = _collect(personality)
    atoms_text = "\n".join(str(a.get("content") or "") for a in (recent_atoms or [])[:60])
    learn_text = "\n".join(str(x.get("topic") or "") for x in (learnings or [])[:20])
    blob = "\n".join((core_text, atoms_text, learn_text))

    internal: list[dict] = []
    for key, name, words in _INTERNAL_RULES:
        hits = _hit(blob, words)
        weight = _weigh(hits, len(words))
        if weight <= 0:
            continue
        internal.append(
            {
                "key": key,
                "name": name,
                "weight": round(weight, 3),
                "reason": f"人格/记忆里出现 {hits} 处相关表述",
                "wants": _WANT_TEMPLATES.get(key, ""),
            }
        )

    external: list[dict] = []
    for key, name, words in _EXTERNAL_RULES:
        hits = _hit(blob, words)
        weight = _weigh(hits, len(words))
        if weight <= 0:
            continue
        external.append(
            {
                "key": key,
                "name": name,
                "weight": round(weight, 3),
                "reason": f"近期出现 {hits} 处相关提示",
                "wants": _WANT_TEMPLATES.get(key, ""),
            }
        )

    # 学得多 → 好奇更旺一点（学会了还想学）
    if learnings:
        for d in internal:
            if d["key"] == "curiosity":
                d["weight"] = round(min(1.0, d["weight"] + 0.05 * min(4, len(learnings))), 3)

    internal.sort(key=lambda x: x["weight"], reverse=True)
    external.sort(key=lambda x: x["weight"], reverse=True)
    return {
        "internal": internal[:4],
        "external": external[:4],
        "updated_at": now,
    }


def top_wants(drives: dict | None, limit: int = 3) -> list[dict]:
    """把两边的 wants 按强度合起来，给学习系统挑题目用。"""
    rows: list[dict] = []
    for scope in ("internal", "external"):
        for d in (drives or {}).get(scope) or []:
            w = str(d.get("wants") or "").strip()
            if not w:
                continue
            rows.append(
                {
                    "scope": scope,
                    "key": d.get("key", ""),
                    "name": d.get("name", ""),
                    "weight": float(d.get("weight") or 0),
                    "topic": w,
                }
            )
    rows.sort(key=lambda x: x["weight"], reverse=True)
    return rows[: max(1, int(limit))]


def format_block(drives: dict | None, *, max_chars: int = 160) -> str:
    """注入用：一句话说清现在被什么推着。"""
    if not drives:
        return ""
    head = []
    for scope, label in (("internal", "心里想要"), ("external", "外面推着")):
        items = [d for d in (drives.get(scope) or []) if float(d.get("weight") or 0) >= 0.45]
        if not items:
            continue
        names = "、".join(str(d.get("name") or "") for d in items[:2])
        head.append(f"{label}：{names}")
    if not head:
        return ""
    text = "[你现在被什么推着]\n" + "；".join(head)
    return text[:max_chars] + "\n（这只是底色，别念出来；影响你主动想做什么就行。）"


def wants_to_topics(drives: dict | None, limit: int = 3) -> list[str]:
    return [w["topic"] for w in top_wants(drives, limit)]


__all__ = [
    "compute_drives",
    "format_block",
    "top_wants",
    "wants_to_topics",
]
