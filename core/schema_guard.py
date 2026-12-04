"""图式守卫：新经历是「同化」进旧图式，还是逼着「顺应」改图式。

皮亚杰那套：
- 同化（assimilation）：把新事解释进已有的认知模板，人格不变；
- 顺应（accommodation）：旧模板撑不住了，得改 schema / 价值观 / 对自己的看法。

这里只负责判：判完记一条 schema_conflicts，下一次演化时当重点。
"""
from __future__ import annotations

import json

MODE_ASSIMILATE = "assimilate"
MODE_ADJUST = "adjust"

_SYSTEM = (
    "你在帮一个 AI 角色做「认知自洽」检查。\n"
    "她的认知图式（schema）决定了她怎么解读新经历。\n"
    "你要判断：新经历能不能被旧图式解释掉（同化），还是必须改图式（顺应）。\n"
    "别急着让她改——能同化就同化，人格是慢变量。"
)

_PROMPT = (
    "# 她现在的图式\n"
    "自我图式：{self_schema}\n"
    "对主人：{owner_schema}\n"
    "对别人：{others_schema}\n"
    "角色定位：{role_schema}\n"
    "价值观：{values}\n"
    "自我叙事：{narrative}\n\n"
    "# 最近的新经历（上次演化之后）\n{atoms}\n\n"
    "# 判断标准\n"
    "- 新经历能被现有图式解释，或只是个别情况 → assimilate，别动人格；\n"
    "- 新经历反复出现、且和现有图式直接冲突（她原来坚信的东西被推翻）→ adjust，\n"
    "  要指出冲突在哪个维度（self/owner/others/role/values/narrative 之一）；\n"
    "- 只有一次、或用「他今天心情不好」就能解释的，一律 assimilate。\n\n"
    "# 输出（只输出 JSON）\n"
    '{{"mode": "assimilate|adjust", "dimension": "self|owner|others|role|values|narrative", '
    '"conflict": "一句话说清冲突在哪", "proposal": "如果要改，改成什么样（不改就空）", '
    '"severity": 0.0}}\n'
    "severity 0~1：这次冲突有多硬。"
)


def build_guard_prompt(
    *,
    self_schema: list[str] | None = None,
    owner_schema: str = "",
    others_schema: str = "",
    role_schema: str = "",
    values: list[str] | None = None,
    narrative: str = "",
    atoms_text: str = "",
) -> tuple[str, str]:
    return (
        _SYSTEM,
        _PROMPT.format(
            self_schema="、".join(self_schema or []) or "（还没形成）",
            owner_schema=owner_schema or "（空）",
            others_schema=others_schema or "（空）",
            role_schema=role_schema or "（空）",
            values="、".join(values or []) or "（空）",
            narrative=(narrative or "（空）")[:200],
            atoms=atoms_text or "（没有新经历）",
        ),
    )


def parse_guard(raw: str) -> dict:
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
    mode = str(obj.get("mode") or "").strip().lower()
    if mode not in (MODE_ASSIMILATE, MODE_ADJUST):
        return {}
    try:
        severity = float(obj.get("severity") or 0.0)
    except (TypeError, ValueError):
        severity = 0.0
    severity = max(0.0, min(1.0, severity))
    dimension = str(obj.get("dimension") or "").strip()[:20]
    if mode == MODE_ADJUST and dimension not in (
        "self", "owner", "others", "role", "values", "narrative"
    ):
        dimension = "self"
    return {
        "mode": mode,
        "dimension": dimension,
        "conflict": str(obj.get("conflict") or "").strip()[:200],
        "proposal": str(obj.get("proposal") or "").strip()[:200],
        "severity": round(severity, 2),
    }


def needs_attention(verdict: dict, *, min_severity: float = 0.5) -> bool:
    return (
        str(verdict.get("mode")) == MODE_ADJUST
        and float(verdict.get("severity") or 0) >= float(min_severity)
    )


def format_conflict(verdict: dict) -> str:
    """给注入用的一句话：她在纠结什么。"""
    if not verdict:
        return ""
    conflict = str(verdict.get("conflict") or "").strip()
    if not conflict:
        return ""
    return f"[我在纠结] {conflict}（还没想通，别装作没事，也别硬下结论）"


__all__ = [
    "build_guard_prompt",
    "parse_guard",
    "needs_attention",
    "format_conflict",
    "MODE_ASSIMILATE",
    "MODE_ADJUST",
]
