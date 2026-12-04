"""人设自更新：把「学来的说法」写回人设。

记忆插件提供素材（群里怎么说话、谁说话什么样），人格插件决定哪些该学，
再让模型把它压成几条「说法」规则，替换人设里带标记的那一段。

写好的人设由 AstrBot 的 persona_manager 更新，会顺带刷新内存缓存。
"""
from __future__ import annotations

import json

MARK_START = "【学来的说法】"
MARK_END = "【/学来的说法】"

STYLE_SYSTEM = (
    "你要帮一个角色（她叫{bot_name}）把「学来的说法」压成几条能直接用的话。\n"
    "不要写道理，写她下次开口时会怎么做。\n"
    "只输出 JSON，不要解释。"
)

STYLE_PROMPT = (
    "# 她自己说话的样子\n{voice}\n\n"
    "# 她身边这些人怎么说话（按亲近程度排）\n{people}\n\n"
    "# 群里最近常出现的词\n{slang}\n\n"
    "# 她最近说过的原始句子（自己说的）\n{hers}\n\n"
    "# 你要做的\n"
    "从上面前三条里，挑出值得她学的说法，写成 4~6 条短规则，每条一句话，不超过 20 字。\n"
    "规则要能直接照着说话，比如「句子压到十个字以内」「学亲近的人，句尾爱带个哦」这种。\n"
    "不要写「要自然」「要像人」这种空话。\n"
    '只输出 JSON：{{"rules": ["…", "…"]}}'
)


def find_block(text: str) -> tuple[int, int] | None:
    """找到人设里已存在的「学来的说法」段（含标记）。"""
    t = str(text or "")
    i = t.find(MARK_START)
    if i < 0:
        return None
    j = t.find(MARK_END, i)
    if j < 0:
        return None
    return i, j + len(MARK_END)


def render_block(rules: list[str], *, max_rules: int = 6) -> str:
    items = [str(r).strip() for r in (rules or []) if str(r).strip()]
    items = items[: max(1, int(max_rules))]
    if not items:
        return ""
    return MARK_START + "\n" + "\n".join(f"- {r}" for r in items) + "\n" + MARK_END


def splice_persona(text: str, block: str) -> str:
    """把新块塞进人设：有旧块就替换，没有就接在结尾。"""
    t = str(text or "").strip()
    if not block:
        return t
    span = find_block(t)
    if span:
        i, j = span
        return (t[:i] + block + t[j:]).strip()
    return (t + "\n\n" + block).strip()


def parse_rules(raw: str, *, max_rules: int = 6) -> list[str]:
    text = str(raw or "")
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        return []
    try:
        obj = json.loads(text[i: j + 1])
    except Exception:
        return []
    if not isinstance(obj, dict):
        return []
    raw_rules = obj.get("rules")
    if isinstance(raw_rules, str):
        raw_rules = [raw_rules]
    if not isinstance(raw_rules, list):
        return []
    out: list[str] = []
    for r in raw_rules:
        s = str(r).strip().strip("-•").strip()
        if not s or len(s) > 40:
            continue
        if s not in out:
            out.append(s)
        if len(out) >= max(1, int(max_rules)):
            break
    return out


def build_prompt(
    *,
    bot_name: str,
    voice: dict,
    people: list[dict],
    slang: list[str],
    hers: list[str],
) -> tuple[str, str]:
    """返回 (system_prompt, user_prompt)。"""
    name = str(bot_name or "").strip() or "她"
    voice_lines = []
    for k, label in (
        ("avg_len", "平均句长"),
        ("short_rate", "短句比例"),
        ("question_rate", "问句比例"),
        ("exclaim_rate", "感叹号比例"),
        ("particle_rate", "语气词比例"),
        ("emoji_rate", "表情比例"),
    ):
        if k in (voice or {}):
            voice_lines.append(f"- {label}：{voice[k]}")
    if (voice or {}).get("catchphrases"):
        voice_lines.append("- 口头禅：" + "、".join(map(str, voice["catchphrases"][:4])))
    if (voice or {}).get("sentence_style"):
        voice_lines.append("- 句子风格：" + str(voice["sentence_style"]))

    people_lines = []
    for p in (people or [])[:4]:
        v = p.get("vector") or {}
        bits = []
        if v.get("avg_len") is not None:
            bits.append(f"句长{v['avg_len']}")
        if v.get("particle_rate") is not None:
            bits.append(f"语气词{v['particle_rate']}")
        if v.get("question_rate") is not None:
            bits.append(f"问句{v['question_rate']}")
        people_lines.append(
            f"- {p.get('name') or p.get('person_key')}（亲近 {float(p.get('intimacy') or 0):.2f}）："
            + "、".join(bits)
        )

    return (
        STYLE_SYSTEM.format(bot_name=name),
        STYLE_PROMPT.format(
            voice="\n".join(voice_lines) or "（没统计到）",
            people="\n".join(people_lines) or "（没人）",
            slang="、".join(str(s) for s in (slang or [])[:15]) or "（没统计到）",
            hers="\n".join(f"- {h}" for h in (hers or [])[:8]) or "（没样本）",
        ),
    )
