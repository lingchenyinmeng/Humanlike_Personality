"""去 AI 味：确定性清洗。

模型（尤其小模型）天生爱写：
  好的，…… / 总的来说，…… / 首先……其次…… / —— / 分点 / 加粗 / 一长段

这里不调模型，纯规则把这些擦掉，改成像人随手打字的样子。
只做保守替换：不改变意思，不删内容，只去壳。
"""
from __future__ import annotations

import re

# 开头废话（只在句首删）
_LEAD_FILLERS = (
    "好的，", "好的,", "好的。",
    "当然，", "当然,", "当然！",
    "没问题，", "没问题,",
    "明白了，", "明白，",
    "收到，", "收到！",
    "嗯，", "嗯。",
    "OK，", "ok，",
)

# 结尾废话（从这句话开始，后面全砍）
_TAIL_CUTS = (
    "希望对你有帮助",
    "希望能帮到你",
    "希望这些对你有帮助",
    "如有需要",
    "如果你需要",
    "有需要的话可以",
    "还有什么需要",
    "如果需要进一步",
)

# 句首连接词
_CONNECTORS = ("总的来说，", "总之，", "总结一下，", "首先，", "其次，", "最后，", "另外，")

# 自曝 AI
_AI_CLAIMS = (
    "作为一个AI", "作为一个 AI", "作为AI", "作为 AI",
    "我是一个AI", "我是一个 AI", "我作为AI", "我作为 AI",
)

_MD_PATTERNS = (
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (re.compile(r"__(.+?)__"), r"\1"),
    (re.compile(r"`([^`]+)`"), r"\1"),
    (re.compile(r"^#{1,6}\s*", re.M), ""),
    (re.compile(r"^\s*[-*•]\s+", re.M), ""),
    (re.compile(r"^\s*\d+[.、)]\s*", re.M), ""),
    (re.compile(r"^\s*[①②③④⑤⑥⑦⑧⑨⑩]\s*", re.M), ""),
)


def has_ai_smell(text: str) -> bool:
    t = str(text or "")
    if not t:
        return False
    if "——" in t or "**" in t or "`" in t:
        return True
    if "，而是" in t or "不是" in t and "而是" in t:
        return True
    if re.search(r"^\s*[-*•]\s+", t, re.M) or re.search(r"^\s*\d+[.、)]", t, re.M):
        return True
    return any(w in t for w in _LEAD_FILLERS + _TAIL_CUTS + _CONNECTORS + _AI_CLAIMS)


def _chunk_line(line: str, limit: int) -> list[str]:
    """把一句长话按逗号/分号切短，保证每段不超过 limit。"""
    if limit <= 0 or len(line) <= limit:
        return [line]
    segs = re.split(r"(?<=[，,；;、])", line)
    out: list[str] = []
    buf = ""
    for seg in segs:
        if not seg:
            continue
        if len(buf) + len(seg) <= limit or not buf:
            buf += seg
        else:
            out.append(buf)
            buf = seg
    if buf:
        out.append(buf)
    cleaned: list[str] = []
    for x in out:
        x = x.strip().rstrip("，,；;、 ")
        if x:
            cleaned.append(x)
    # 没有逗号可切、还是很长 → 在「所以/然后/因为/但是/不过」前面断
    final: list[str] = []
    for x in cleaned or [line]:
        if len(x) <= limit:
            final.append(x)
            continue
        pieces = re.split(r"(?<=所以)|(?<=然后)|(?<=但是)|(?<=不过)|(?<=因为)", x)
        buf2 = ""
        for p in pieces:
            if not p:
                continue
            if len(buf2) + len(p) <= limit or not buf2:
                buf2 += p
            else:
                final.append(buf2.strip())
                buf2 = p
        if buf2.strip():
            final.append(buf2.strip())
    return final or [line]


def deslop(
    text: str,
    *,
    split_lines: bool = True,
    max_lines: int = 4,
    split_chars: int = 0,
) -> str:
    """把一段 AI 腔的回复洗成随手打字的样子。

    split_chars>0 时，超过这个字数的句子会再按逗号拆行（默认 0 = 不拆）。
    """
    t = str(text or "").strip()
    if not t:
        return ""

    # 整体包裹的引号/书名号
    t = t.strip("\"'""''「」『』")

    # markdown 壳
    for pat, rep in _MD_PATTERNS:
        t = pat.sub(rep, t)

    # 开头废话
    changed = True
    while changed:
        changed = False
        for w in _LEAD_FILLERS:
            if t.startswith(w):
                t = t[len(w):].lstrip()
                changed = True

    # 「总结：」前缀
    t = re.sub(r"^总结[：:]\s*", "", t)

    # 句首连接词（句首 + 分句首都清）
    for w in _CONNECTORS:
        if t.startswith(w):
            t = t[len(w):].lstrip()
    for w in ("总的来说", "总之", "总结一下", "首先", "其次", "最后", "另外"):
        t = re.sub(rf"(?<=[。；;！？!?\n])\s*{w}[，,、]\s*", "", t)
        t = re.sub(rf"^{w}[，,、]\s*", "", t)

    # 「不是……而是……」→ 口语（逗开）
    t = re.sub(r"不是(.{0,30}?)而是", r"不是\1，是", t)
    t = t.replace("，而是", "，是")

    # 自曝 AI（整句删掉含这句的那一小段）
    for w in _AI_CLAIMS:
        if w in t:
            t = re.sub(rf"[^。！？!?\n]*{re.escape(w)}[^。！？!?\n]*[。！？!?]?", "", t).strip()

    # 结尾废话：从出现处截断
    for w in _TAIL_CUTS:
        idx = t.find(w)
        if idx > 0:
            t = t[:idx].rstrip("，,。;； ")

    # 破折号 / 省略号
    t = t.replace("——", "，").replace("—", "，")
    t = t.replace("……", "…").replace("...", "…")

    # 去掉句末括号补充（注：…）（补充：…）
    t = re.sub(r"[（(]\s*(注|补充|注：|PS)[^）)]*[）)]", "", t)

    # 长段拆行：只在真的长的时候拆，避免把人话拆碎
    if split_lines and len(t) > 45:
        parts = [p.strip() for p in re.split(r"(?<=[。！？!?])", t) if p.strip()]
        if len(parts) > 1:
            parts = parts[:max_lines]
            t = "\n".join(parts)

    # 超长句再按逗号拆（激进模式）
    if split_chars and int(split_chars) > 0:
        limit = max(8, int(split_chars))
        out_lines: list[str] = []
        for line in t.split("\n"):
            out_lines.extend(_chunk_line(line, limit))
            if len(out_lines) > 8:
                break
        t = "\n".join(out_lines)

    # 行尾的句号删掉（她不用句号）
    t = re.sub(r"。$", "", t, flags=re.M)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()
