"""主动发言的纯逻辑：动机、什么时候能说、怎么问模型、怎么解析。

不依赖 AstrBot，方便单测。
"""
from __future__ import annotations

import json
import random
import time

# ---------- 动机 ----------

MOTIVES: dict[str, dict] = {
    "task_done": {
        "label": "事情办完了",
        "hint": "交代的事做完了，想跟他汇报一句，别邀功，说清做完什么就行",
    },
    "emotion_share": {
        "label": "开心想分享",
        "hint": "有件高兴的事，想让他也乐一下，别夸大",
    },
    "emotion_vent": {
        "label": "难受想倾诉",
        "hint": "心里有点闷，想找他说说，但不卖惨、不求安慰，先开口就好",
    },
    "need_help": {
        "label": "拿不定主意",
        "hint": "有件事想让他给个主意，说清楚你在纠结什么",
    },
    "curious": {
        "label": "好奇想问",
        "hint": "有件事你一直想问，找机会问出来",
    },
    "miss": {
        "label": "想他了",
        "hint": "有阵子没说话，想他了，别肉麻，随便找个由头",
    },
    "bored": {
        "label": "无聊想找人",
        "hint": "闲得慌，想找点人声，哪怕问一句在干嘛",
    },
    "tease": {
        "label": "想骚扰他",
        "hint": "没事也想戳他一下，逗一句就跑",
    },
}

# 屏幕里出现这些，说明他在忙，别打扰（除非是汇报/想他）
BUSY_WORDS = ("视频", "游戏", "会议", "直播", "电影", "面试", "考试", "开会")


def is_busy_screen(desc: str) -> bool:
    t = str(desc or "")
    return any(w in t for w in BUSY_WORDS)


def pick_motive(facts: dict, rng: random.Random | None = None) -> dict:
    """按当前状态挑一个最像的由头。

    facts:
      mood_valence: -1~1（人格库最近情绪）
      idle_hours: 多久没人说话了
      hours_since_owner: 多久没跟主人互动
      has_unfinished: 有没有没做完的事
      has_curiosity: 有没有想问的
      task_done_recent: 刚办完事
    """
    r = rng or random
    f = facts or {}
    try:
        mood = float(f.get("mood_valence") or 0)
    except (TypeError, ValueError):
        mood = 0.0
    try:
        idle = float(f.get("idle_hours") or 0)
    except (TypeError, ValueError):
        idle = 0.0
    try:
        since_owner = float(f.get("hours_since_owner") or 0)
    except (TypeError, ValueError):
        since_owner = 0.0

    if f.get("task_done_recent"):
        return dict(MOTIVES["task_done"], key="task_done")
    if mood <= -0.35 and idle >= 0.5:
        return dict(MOTIVES["emotion_vent"], key="emotion_vent")
    if mood >= 0.5:
        return dict(MOTIVES["emotion_share"], key="emotion_share")
    if f.get("has_unfinished") and idle >= 1:
        return dict(MOTIVES["need_help"], key="need_help")
    if f.get("has_curiosity"):
        return dict(MOTIVES["curious"], key="curious")
    if since_owner >= 8:
        return dict(MOTIVES["miss"], key="miss")
    if idle >= 2:
        return dict(MOTIVES["bored"], key="bored")
    return dict(MOTIVES["tease"], key="tease")


# ---------- 时段 ----------


def parse_hours(spec: str) -> tuple[int, int]:
    try:
        a, b = str(spec or "").split("-")
        return max(0, min(23, int(a))), max(0, min(23, int(b)))
    except Exception:
        return 1, 8


def in_quiet_hours(hour: int, spec: str = "1-8") -> bool:
    """空字符串 / off / 0-0 都表示不设安静时段。"""
    raw = str(spec or "").strip().lower()
    if not raw or raw in ("off", "none", "no", "0-0"):
        return False
    a, b = parse_hours(spec)
    if a == b:
        return False
    if a <= b:
        return a <= hour < b
    return hour >= a or hour < b


def day_key(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else now))


def today_count(state: dict, now: float | None = None) -> int:
    st = state or {}
    if str(st.get("day") or "") != day_key(now):
        return 0
    try:
        return int(st.get("today") or 0)
    except (TypeError, ValueError):
        return 0


def should_speak(
    state: dict | None,
    now: float,
    *,
    quiet_hours: str = "1-8",
    min_interval_minutes: int = 120,
    max_per_day: int = 4,
    probability: float = 0.5,
    rng: random.Random | None = None,
) -> tuple[bool, str]:
    st = state or {}
    hour = int(time.localtime(now).tm_hour)
    if in_quiet_hours(hour, quiet_hours):
        return False, "安静时段"

    # 间隔 / 每日上限 / 概率：<=0 或 >=1 视为不限制
    interval = int(min_interval_minutes)
    last = float(st.get("last_spoke_at") or 0)
    if interval > 0 and last and now - last < interval * 60:
        return False, "刚说过"

    cap = int(max_per_day)
    if cap > 0 and today_count(st, now) >= cap:
        return False, "今天说够了"

    p = max(0.0, min(1.0, float(probability)))
    if p < 1.0:
        r = rng or random
        if r.random() > p:
            return False, "这次不想说"
    return True, ""


def build_prompt(
    *,
    persona: str,
    recent: str,
    spark: str,
    drives: str,
    hour: int,
    quiet: bool = False,
    motive: dict | None = None,
    screen: str = "",
) -> str:
    parts = []
    if persona:
        parts.append("# 你现在是什么样的人（照着这个来想、来说）\n" + persona[:1400])
    if drives:
        parts.append("# 你现在被什么推着\n" + drives)

    m = motive or {}
    if m.get("label"):
        parts.append(
            "# 你刚才脑子里冒出的由头\n"
            f"{m.get('label')}：{m.get('hint') or '想跟他说点什么'}\n"
            "（这只是候选。你也可以换一个由头，或者干脆不说。）"
        )
    if recent:
        parts.append("# 你最近记得的事\n" + recent)
    if spark:
        parts.append("# 你突然想起来的一件事\n" + spark)
    if screen:
        parts.append("# 你刚偷偷看了一眼他的屏幕\n" + screen)

    parts.append(
        f"# 现在\n现在是 {hour} 点。"
        + ("他这阵子可能在睡。" if quiet else "屋里安静。")
        + "\n没人要求你说话。先问你自己：现在真的想说话吗？\n"
        "- 想，就用你平时的口气写，像在 QQ 上打字：一句一行，一次一到三条，"
        "不用句号，别分点、别总结、别说教、别用破折号。\n"
        "- 不想，或者没什么想说的，就回 idle，别硬找话。\n"
        "- 说什么、说几句、用什么由头，都你自己定。\n\n"
        '只输出 JSON：{"action": "speak|idle", "message": "想说的话（idle 时留空）", '
        '"reason": "一句为什么"}'
    )
    return "\n\n".join(parts)


def parse_decision(raw: str) -> dict:
    text = str(raw or "")
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        return {"action": "idle", "message": "", "reason": ""}
    try:
        obj = json.loads(text[i: j + 1])
    except Exception:
        return {"action": "idle", "message": "", "reason": ""}
    if not isinstance(obj, dict):
        return {"action": "idle", "message": "", "reason": ""}
    action = str(obj.get("action") or "").strip().lower()
    if action not in ("speak", "idle"):
        action = "idle"
    msg = str(obj.get("message") or "").strip()
    if not msg:
        action = "idle"
    return {"action": action, "message": msg, "reason": str(obj.get("reason") or "")[:100]}


def format_drives(data: dict) -> str:
    bits = []
    for scope, label in (("internal", "心里想要"), ("external", "外面推着")):
        items = [d for d in ((data or {}).get(scope) or []) if float(d.get("weight") or 0) >= 0.4]
        if items:
            bits.append(label + "：" + "、".join(str(d.get("name") or "") for d in items[:2]))
    return "；".join(bits)
