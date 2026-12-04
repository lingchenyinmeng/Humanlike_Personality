"""口头禅限额：嘿嘿 / 总结腔一天最多几次，超了就删。

她自己也觉得「嘿嘿」太多、爱总结。光在提示词里说没用，这里按天计数，
超过额度就把那几个词直接拿掉（不改变意思，只把壳子摘掉）。
"""
from __future__ import annotations

import time

# 总结腔：出现即计数，超额度就摘掉这个词和紧跟的逗号
SUMMARY_WORDS = (
    "总的来说",
    "总而言之",
    "总之",
    "简单来说",
    "简单说",
    "说白了",
    "换句话说",
    "其实说白了",
    "总的来说吧",
)

HEHE = "嘿嘿"


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _reset_if_new_day(stats: dict) -> dict:
    stats = dict(stats or {})
    if str(stats.get("date") or "") != _today():
        return {"date": _today(), "hehe": 0, "summary": 0}
    stats.setdefault("hehe", 0)
    stats.setdefault("summary", 0)
    return stats


def track(
    text: str,
    stats: dict | None = None,
    *,
    hehe_limit: int = 2,
    summary_limit: int = 3,
) -> tuple[str, dict]:
    """返回 (清洗后的文本, 新的计数状态)。"""
    t = str(text or "")
    st = _reset_if_new_day(stats or {})
    if not t.strip():
        return t, st

    # ---- 嘿嘿：超过额度的都删（整串「嘿嘿嘿」算一次）----
    hehe_limit = max(0, int(hehe_limit))
    kept = 0
    out: list[str] = []
    i = 0
    while i < len(t):
        if t[i] == "嘿":
            j = i
            while j < len(t) and t[j] == "嘿":
                j += 1
            run = t[i:j]
            if st["hehe"] + kept < hehe_limit:
                kept += 1
                out.append(run)
            i = j
            continue
        out.append(t[i])
        i += 1
    t = "".join(out)
    st["hehe"] += kept

    # ---- 总结腔：超额度就摘掉 ----
    summary_limit = max(0, int(summary_limit))
    for word in SUMMARY_WORDS:
        while word in t:
            if st["summary"] < summary_limit:
                st["summary"] += 1
                break
            # 超了：删掉这个词和紧跟的逗号/冒号
            t = t.replace(word + "，", "", 1)
            t = t.replace(word + ",", "", 1)
            t = t.replace(word, "", 1)

    # 清理删词留下的空行/双逗号
    t = t.replace("，，", "，").replace("。。", "。").strip("，, ")
    lines = [ln.strip() for ln in t.split("\n") if ln.strip()]
    t = "\n".join(lines)
    return t, st
