"""Human-like Personality —— 人格生成和管理。

和 human_like_memory 的分工：
  记忆插件管「发生过什么」，这个插件管「因此我是谁」。
和 fish_heart 的分工：
  鱼的心管「此刻什么心情」（天气），这个管「长期是什么样的人」（气候）。

理论：McAdams 三层人格模型
  特质层（大五 + 依恋）→ 特征适应层（价值观/目标/应对）→ 生命叙事层（自我故事）
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
from typing import Any

import aiosqlite

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from .core.analyzer import analyze_voice, behavior_signals
from .core.coherence import apply_fixes, build_review_prompt, check_coherence, parse_review
from .core.injector import build_block, build_self_report
from .core.model import Personality, Voice
from .core.store import PersonalityStore
from .core.synthesizer import build_prompt, apply_response, synthesize
from .core import adapt as adapt_mod
from .core import decision as decision_mod
from .core import drives as drives_mod
from .core import schema_guard as guard_mod
from .core.params import SCOPE_PERSONALITY, ParamStore
from .core import events as events_mod
from .core import mood as mood_mod
from .core import scripts as scripts_mod
from .core import deslop as deslop_mod
from .core import persona_sync as sync_mod
from .core import tics as tics_mod
from .core import style as style_mod

PLUGIN_NAME = "Humanlike_Personality"
MEMORY_PLUGIN = "Humanlike_Memory"


@register(PLUGIN_NAME, "噩壤", "人格不是写死的提示词，是从记忆里长出来的", "3.17.5")
class HumanLikePersonality(Star):
    def __init__(self, context: Context, config: dict | None = None) -> None:
        super().__init__(context)
        self.conf = config or {}
        self.context = context
        self.store: PersonalityStore | None = None
        self.current: Personality | None = None
        self.memory_db: str | None = None
        self.params = ParamStore(self._plugin_data_dir(), SCOPE_PERSONALITY)
        self._eff_params: dict = {}
        self._params_ts = 0.0
        self._evolve_lock = asyncio.Lock()
        # 本实例起的后台任务（演化循环 / 主动发言循环 / 首次演化）
        self._bg_tasks: list = []
        self._last_check = 0.0
        # 昵称 → QQ，评价统一键到 QQ，避免同一个人两套评价
        self._name_qq_map: dict[str, str] = {}
        # 发言主动权：每个会话的连发计数与上次她回话的时间
        self._streak: dict[str, dict] = {}
        # 当前情绪缓存（2 分钟内复用，避免每条消息都查库）
        self._mood_cache: dict | None = None
        self._mood_cache_ts = 0.0
        # 群聊主动开口的冷却（每个群上次她插话的时间）
        self._group_last_speak: dict[str, float] = {}

    # ---------- 初始化 ----------

    async def initialize(self) -> None:
        await self._reap_old_tasks()
        data_dir = self._plugin_data_dir()
        os.makedirs(data_dir, exist_ok=True)
        self.store = PersonalityStore(os.path.join(data_dir, "personality.db"))
        await self.store.initialize()
        await self._prune_snapshots()
        # 面板 API（页面在 views/dashboard/）
        try:
            from .core.page_api import PageApi

            self.page_api = PageApi(self)
            self.page_api.register_routes()
            logger.info("[hlp] 面板 API 已注册")
        except Exception as e:
            logger.warning(f"[hlp] 面板 API 注册失败（不影响人格功能）: {e!r}")
        self.memory_db = self._find_memory_db()
        self.current = await self.store.latest()
        # 自我模型：启动时同步一次（表空/名字改了都能补上）
        try:
            await self._update_self_profile(
                int(getattr(self.current, "version", 0) or 0)
            )
        except Exception as e:
            logger.debug(f"[hlp] 初始化自我模型失败: {e!r}")
        logger.info(
            f"[hlp] 人格插件就绪 | 当前版本 "
            f"{self.current.version if self.current else '无'} | 记忆库 {self.memory_db or '未找到'}"
        )
        # 首次启动如果没人格，后台先归纳一版
        if self.current is None and self.memory_db:
            self._spawn(self._safe_evolve("首次生成"))
        # 后台循环（演化 + 评价更新 + 漂移）放 initialize 里起：
        # on_astrbot_loaded 只在整机启动时触发，插件 reload 不会重发，
        # 放这里保证 reload 后循环照样跑。
        self._loop_started = True
        self._spawn(self._evolve_loop())
        logger.info("[hlp] 后台循环已启动（演化 + 评价 + 漂移）")

        # 主动发言（原 Humanlike_Initiative，并进来了）
        try:
            from .core.initiative_runtime import InitiativeRunner

            self.initiative = InitiativeRunner(self)
            if self.initiative.enabled:
                self._spawn(self.initiative.loop())
                logger.info(
                    f"[hlp] 主动发言已启动：每 "
                    f"{self.initiative._int('initiative_check_minutes', 10)} 分钟看一次"
                )
            else:
                logger.info("[hlp] 主动发言关闭（initiative_enabled=false）")
        except Exception as e:
            logger.warning(f"[hlp] 主动发言启动失败: {e!r}")

    def _spawn(self, coro):
        """起后台任务并记下来，reload/卸载时能一起取消。"""
        task = asyncio.create_task(coro)
        if not hasattr(self, "_bg_tasks"):
            self._bg_tasks = []
        self._bg_tasks.append(task)
        return task

    async def _reap_old_tasks(self) -> None:
        """清掉上一次 reload 遗留的本插件后台任务。

        AstrBot 的 reload 只有在插件实现了 terminate() 时才能清掉旧任务。
        历史版本没有 terminate，旧循环会一直活着（重复调模型、重复演化）。
        这里按协程源文件路径识别并取消它们。
        """
        here = os.path.dirname(os.path.abspath(__file__))
        me = asyncio.current_task()
        killed = 0
        for task in asyncio.all_tasks():
            if task is me or task.done():
                continue
            coro = task.get_coro()
            code = getattr(coro, "cr_code", None)
            filename = str(getattr(code, "co_filename", "") or "")
            if not filename:
                continue
            try:
                if os.path.commonpath([os.path.abspath(filename), here]) != here:
                    continue
            except ValueError:
                continue
            task.cancel()
            killed += 1
        if killed:
            logger.info(f"[hlp] 清理了 {killed} 个上次重载遗留的后台任务")
            await asyncio.sleep(0)

    async def terminate(self) -> None:
        """插件被卸载/重载时停掉自己的后台循环与主动发言循环。"""
        tasks = [t for t in (getattr(self, "_bg_tasks", []) or []) if t and not t.done()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            except Exception:
                pass
        self._bg_tasks = []
        if tasks:
            logger.info("[hlp] 后台任务已停")

    def _plugin_data_dir(self) -> str:
        """自己的插件数据目录。

        **优先从插件代码位置推**，不用 cwd——插件在 `data/plugins/<name>/main.py`，
        往上 4 层就是 AstrBot 根，再拼 `data/plugin_data/<name>`。
        cwd 会变（测试、别的进程调起来都不一样），代码位置不会。
        """
        try:
            here = os.path.dirname(os.path.abspath(__file__))   # data/plugins/<name>
            root = os.path.dirname(os.path.dirname(here))       # data
            root = os.path.dirname(root)                        # AstrBot 根
            candidate = os.path.join(root, "data", "plugin_data", PLUGIN_NAME)
            if os.path.isdir(os.path.join(root, "data", "plugin_data")):
                return candidate
        except Exception:
            pass
        # 其次问 AstrBot
        try:
            from astrbot.core.utils.astrbot_path import get_astrbot_data_path

            base = get_astrbot_data_path()
            if base:
                return os.path.join(base, "plugin_data", PLUGIN_NAME)
        except Exception:
            pass
        try:
            from astrbot.core.star.star_tools import StarTools

            return str(StarTools.get_data_dir(PLUGIN_NAME))
        except Exception:
            return os.path.join(os.getcwd(), "data", "plugin_data", PLUGIN_NAME)

    def _find_memory_db(self) -> str | None:
        explicit = str(self.conf.get("memory_db_path") or "").strip()
        if explicit and os.path.isfile(explicit):
            return explicit
        # 1. 和我自己的 data 目录同级
        try:
            base = os.path.dirname(self._plugin_data_dir())
            p = os.path.join(base, MEMORY_PLUGIN, "memory.db")
            if os.path.isfile(p):
                return p
        except Exception:
            pass

        # 2. 从插件代码目录往上推（某些部署 data 不在插件同级）
        try:
            here = os.path.abspath(__file__)
            for _ in range(6):
                here = os.path.dirname(here)
                p = os.path.join(
                    here, "data", "plugin_data", MEMORY_PLUGIN, "memory.db"
                )
                if os.path.isfile(p):
                    return p
        except Exception:
            pass

        return None

    # ---------- 注入 ----------

    @filter.event_message_type(filter.EventMessageType.ALL, priority=10)
    async def _track_message(self, event: AstrMessageEvent) -> None:
        """数「对方连着发了几条」——主动权要用。"""
        try:
            if not self.conf.get("enabled", True):
                return
            if not bool(self.conf.get("initiative_enabled", True)):
                return
            sid = event.unified_msg_origin or event.session_id or ""
            if not sid:
                return
            now = time.time()
            st = self._streak.setdefault(sid, {"count": 0, "last_ts": 0.0, "replied_at": 0.0})
            # 超过 3 分钟没动静，重新计数
            if now - float(st.get("last_ts") or 0) > 180:
                st["count"] = 0
            st["count"] = int(st.get("count") or 0) + 1
            st["last_ts"] = now
            event.set_extra("hlp_streak", st["count"])
        except Exception as e:
            logger.debug(f"[hlp] 连发计数失败: {e!r}")

    def _addressed_to_other(self, event: AstrMessageEvent) -> bool:
        """这句话是不是冲着群里别人说的：@了别人 / 引用回复 / 点名别人。"""
        try:
            bot_qq = str(self.conf.get("bot_qq") or "").strip()
            for comp in event.get_messages() or []:
                t = str(getattr(comp, "type", "") or "")
                data = getattr(comp, "data", {}) or {}
                if t == "at":
                    qq = str(data.get("qq") or "").strip()
                    if qq and bot_qq and qq != bot_qq:
                        return True
                if t == "reply":
                    return True
        except Exception:
            pass
        return False

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=9)
    async def _group_initiative(self, event: AstrMessageEvent):
        """群里没点她，也可能自己接一句——但先分清「是不是对她说的」。"""
        try:
            if not self.conf.get("enabled", True):
                return
            if not bool(self.conf.get("group_initiative_enabled", False)):
                return
            if event.is_at_or_wake_command:
                return
            gid = event.get_group_id() or event.session_id or ""
            now = time.time()
            cd = float(self.conf.get("group_initiative_cooldown", 600) or 600)
            if now - float(self._group_last_speak.get(gid, 0.0)) < cd:
                return
            text = event.get_message_str() or ""
            if len(text) < 6:
                return

            bot_name = str(self.conf.get("bot_name") or "").strip()
            aliases = [x.strip() for x in str(self.conf.get("bot_aliases") or "").split(",") if x.strip()]
            names = [bot_name] + aliases if bot_name else aliases
            called_me = any(n and n in text for n in names)

            # 冲别人说的：@别人 / 引用回复 / 点名别人 —— 除非叫了她名字，否则不插嘴
            if not called_me and self._addressed_to_other(event):
                return

            mood = await self._current_mood()
            v = float((mood or {}).get("valence") or 0)
            if v < -0.2:
                return
            chance = float(self.conf.get("group_initiative_chance", 0.15) or 0.15)
            score = chance + 0.10 * v
            if random.random() > max(0.02, score):
                return

            provider = self._provider()
            if provider is None:
                return
            speaker = str(event.get_sender_name() or "").strip() or "群友"

            # 先让模型判断「该不该接」——它知道这句不是对她说的
            decide_prompt = (
                "你在一个群聊里，是群成员之一，不是客服。\n"
                f"群友「{speaker}」刚说：「{text}」\n"
                "这句话不是对你说的，你只是在旁边看着。你要不要自然接一句？\n"
                "只有你确实有话想说、或这句其实跟你有关、或你能帮上忙时才接；"
                "没话说就别硬接。\n"
                "只回答两个字：接 或 不接。"
            )
            resp = await provider.text_chat(prompt=decide_prompt, contexts=[])
            ans = str(getattr(resp, "completion_text", "") or "").strip()
            if not ans or ans.startswith("不") or "不接" in ans:
                return

            self._group_last_speak[gid] = now
            event.set_extra("hlp_group_initiative", True)
            logger.info(f"[hlp] 群里主动接一句（{gid}，{speaker}）")
            yield event.request_llm(
                prompt=(
                    f"（群聊里，「{speaker}」刚说：「{text}」。"
                    "这句本来不是对你说的，你在群里可以自然接一句，也可以只回一个表情；"
                    "就当平常聊天，别自我介绍、别总结、别说教。）"
                ),
                session_id=event.session_id or gid,
            )
        except Exception as e:
            logger.debug(f"[hlp] 群主动开口失败: {e!r}")

    @filter.on_llm_request(priority=40)
    async def _decide_reply(self, event: AstrMessageEvent, request) -> None:
        """主动权：她可以选择不回。主人、被点名、被提问、连发过多 → 必须回。"""
        try:
            if not self.conf.get("enabled", True):
                return
            if not bool(self.conf.get("initiative_enabled", True)):
                return
            # 群里：没被叫到就不回（除非是她自己判断该接的那条）
            if not event.is_private_chat():
                _txt = event.get_message_str() or ""
                _bot = str(self.conf.get("bot_name") or "").strip()
                _alias = [
                    x.strip()
                    for x in str(self.conf.get("bot_aliases") or "").split(",")
                    if x.strip()
                ]
                _names = ([_bot] if _bot else []) + _alias
                _called = bool(event.is_at_or_wake_command) or any(
                    n and n in _txt for n in _names
                )
                if (
                    not _called
                    and not event.get_extra("hlp_group_initiative")
                    and bool(self.conf.get("group_reply_requires_mention", True))
                ):
                    logger.info("[hlp] 群消息没点她，不回")
                    event.stop_event()
                    return
            sid = event.unified_msg_origin or event.session_id or ""
            st = self._streak.get(sid, {})
            text = event.get_message_str() or ""
            mood = await self._current_mood()
            owner_qq = str(self.conf.get("owner_qq") or "").strip()
            bot_name = str(self.conf.get("bot_name") or "").strip()
            sender_id = str(event.get_sender_id() or "")
            is_owner = bool(owner_qq) and sender_id == owner_qq
            is_question = ("?" in text or "？" in text or text.rstrip().endswith(("吗", "呢", "么", "嘛")))
            recently = (time.time() - float(st.get("replied_at") or 0)) < 60
            d = decision_mod.decide(
                is_private=event.is_private_chat(),
                is_owner=is_owner,
                is_mention=bool(event.is_wake_up()),
                is_question=is_question,
                has_name=bool(bot_name) and bot_name in text,
                text=text,
                mood=mood,
                streak=int(st.get("count") or 0),
                recently_replied=recently,
                threshold=float(self.conf.get("initiative_threshold", 0.45) or 0.45),
                force_streak=int(self.conf.get("streak_force_reply", 3) or 3),
            )
            event.set_extra("hlp_decision", d)
            if d.get("action") == "skip":
                logger.info(f"[hlp] 这次不回（{d.get('why')}，score={d.get('score')}）")
                event.stop_event()
                return
            event.set_extra("hlp_self_express", bool(d.get("self_express")))
            if sid:
                st = self._streak.setdefault(sid, {"count": 0, "last_ts": 0.0, "replied_at": 0.0})
                st["count"] = 0
                st["replied_at"] = time.time()
        except Exception as e:
            logger.debug(f"[hlp] 发言决策失败: {e!r}")

    @filter.on_llm_request(priority=60)
    async def _inject_personality(self, event: AstrMessageEvent, request) -> None:
        if not self.conf.get("enabled", True):
            return
        # 记住最近一次会话，主动发言靠它推平台和会话（不用写死）
        self._last_event = event
        await self._refresh_params()
        try:
            p = self.current
            if p is None and self.store is not None:
                p = await self.store.latest()
                self.current = p
            block = build_block(
                p,
                max_chars=int(self._eff("inject_max_chars", 1450) or 1450),
                extra_hints=str(self.conf.get("extra_hints") or ""),
            )
            if not block:
                return
            # 统一的「我」：三插件用同一份自我模型说话
            if bool(self.conf.get("self_inject_enabled", True)):
                try:
                    me = await self._self_profile()
                    me_name = str(me.get("name") or self.conf.get("bot_name") or "").strip()
                    identity = str(me.get("identity") or "").strip()
                    if me_name:
                        head = f"【我】我是{me_name}"
                        if identity:
                            head += f"：{identity}"
                        block = head + "\n" + block
                except Exception:
                    pass
            extra = await self._dynamic_hints(event, p)
            if extra:
                block = block + "\n\n" + extra
            if bool(self.conf.get("drives_inject", True)):
                try:
                    drive_block = drives_mod.format_block(
                        await self._drives(),
                        max_chars=int(self._eff("drives_inject_chars", 160) or 160),
                    )
                except Exception:
                    drive_block = ""
                if drive_block:
                    block = block + "\n\n" + drive_block
            sp = getattr(request, "system_prompt", "") or ""
            if block in sp:
                return
            setattr(request, "system_prompt", (sp.rstrip() + "\n\n" + block).strip())
        except Exception as e:
            logger.debug(f"[hlp] 注入失败: {e!r}")

    def _eff(self, key: str, default):
        """实际生效值：共享参数 > 配置 > 默认。"""
        try:
            if key in self._eff_params:
                return self._eff_params[key]
        except Exception:
            pass
        return self.conf.get(key, default)

    async def _refresh_params(self) -> None:
        if time.time() - self._params_ts < 60:
            return
        try:
            self._eff_params = await self.params.all_effective(
                {
                    "inject_max_chars": self.conf.get("inject_max_chars", 1450),
                    "drives_inject_chars": self.conf.get("drives_inject_chars", 160),
                }
            )
            self._params_ts = time.time()
        except Exception as e:
            logger.debug(f"[hlp] 读共享参数失败: {e!r}")

    async def _auto_tune_params(self, drives: dict) -> None:
        """按驱动力调别的插件的参数：怕被忘 → 记忆忘慢点；好奇重 → 学快点。"""
        if not bool(self.conf.get("auto_tune_enabled", True)):
            return
        try:
            def _pick(words: tuple[str, ...]) -> float:
                best = 0.0
                for d in drives.get("internal") or []:
                    text = f"{d.get('key') or ''} {d.get('name') or ''}"
                    if any(w in text for w in words):
                        best = max(best, float(d.get("weight") or 0))
                return best

            # 模型给的 key 是自由的（fear_forgotten / human_talk…），按名字认
            fear = _pick(("忘", "丢", "被换", "fear", "forgot", "abandon", "tool"))
            curiosity = _pick(("好奇", "想学", "想知道", "弄明白", "curiosity", "learn"))
            mem = ParamStore(self._plugin_data_dir(), "memory")
            learn = ParamStore(self._plugin_data_dir(), "learning")
            if fear >= 0.6:
                scale = round(min(2.5, 1.0 + fear), 2)
                ok, _, actual = await mem.set(
                    "ttl_scale", scale, by="personality",
                    reason=f"怕被忘（{fear:.2f}）→ 记忆留久一点",
                )
                if ok:
                    logger.info(f"[hlp] 自动调记忆寿命倍率 → {actual}")
            if curiosity >= 0.7:
                ok, _, actual = await learn.set(
                    "growth_per_hour", 0.07, by="personality",
                    reason=f"好奇重（{curiosity:.2f}）→ 想学得勤一点",
                )
                if ok:
                    logger.info(f"[hlp] 自动调求知欲增长速度 → {actual}")
        except Exception as e:
            logger.debug(f"[hlp] 自动调参失败: {e!r}")

    # ---------- 自我模型（三个插件共用的「我」） ----------

    @staticmethod
    def _pick_identity(p) -> str:
        """从人格里压出一句「我是谁」。"""
        if p is None:
            return ""
        narrative = str(getattr(p, "narrative", "") or "").strip()
        if narrative:
            first = re.split(r"[。！？\n]", narrative)[0].strip()
            if first:
                return first[:120]
        gestalt = getattr(p, "gestalt", None)
        whole = str(getattr(gestalt, "emergent_whole", "") or "").strip()
        if whole:
            return re.split(r"[。！？\n]", whole)[0].strip()[:120]
        return ""

    @staticmethod
    def _pick_style(p) -> str:
        """说话风格压成一行。"""
        if p is None:
            return ""
        voice = getattr(p, "voice", None)
        if voice is None:
            return ""
        bits: list[str] = []
        for attr, label in (
            ("tone", "语气"), ("catchphrases", "口头禅"), ("sentence_len", "句子长度"),
            ("emoji_habit", "表情习惯"), ("summary", "风格"),
        ):
            v = getattr(voice, attr, None)
            if isinstance(v, list) and v:
                bits.append(f"{label}：" + "、".join(str(x) for x in v[:3]))
            elif isinstance(v, (int, float)) and v:
                bits.append(f"{label}：{v}")
            elif isinstance(v, str) and v.strip():
                bits.append(f"{label}：{v.strip()[:30]}")
        return "；".join(bits)[:160]

    async def _update_self_profile(self, version: int = 0) -> dict:
        """写一次自我模型（hlp 是唯一的写方）。"""
        p = self.current
        if p is None and self.store is not None:
            p = await self.store.latest()
            self.current = p
        boundaries = []
        core = getattr(p, "core", None) if p is not None else None
        if core is not None:
            for attr in ("boundaries", "bottom_lines"):
                v = getattr(core, attr, None)
                if isinstance(v, list):
                    boundaries = [str(x) for x in v if str(x).strip()][:8]
                if boundaries:
                    break
        aliases: list[str] = []
        raw = str(self.conf.get("self_aliases") or "").strip()
        if raw:
            aliases = [x.strip() for x in re.split(r"[,，、\s]+", raw) if x.strip()]
        ver = int(version or getattr(p, "version", 0) or 0)
        # 发展阶段：碎片期 → 成形期 → 稳定期
        atoms_n = await self._memory_atom_count()
        stage = "碎片期" if (atoms_n < 500 or ver < 10) else (
            "成形期" if (atoms_n < 2000 or ver < 50) else "稳定期"
        )
        # 连续性：这一版叙事和上一版像不像
        continuity = 0.0
        try:
            if p is not None and ver > 1:
                prev_p = await self.store.get_version(ver - 1)
                if prev_p is not None:
                    continuity = round(
                        self._text_similarity(
                            str(getattr(p, "narrative", "") or ""),
                            str(getattr(prev_p, "narrative", "") or ""),
                        ),
                        2,
                    )
        except Exception:
            continuity = 0.0
        data = {
            "version": ver,
            "name": str(self.conf.get("bot_name") or "").strip(),
            "aliases": aliases,
            "identity": self._pick_identity(p),
            "style": self._pick_style(p),
            "boundaries": boundaries,
            "stage": stage,
            "continuity": continuity,
        }
        if self.store is not None:
            await self.store.set_self_profile(data)
        self._self_cache = data
        return data

    async def _memory_atom_count(self) -> int:
        path = str(self.memory_db or "").strip()
        if not path:
            return 0
        try:
            uri = f"file:{path.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                cur = await db.execute(
                    "SELECT COUNT(*) FROM atoms WHERE status IN ('active','candidate')"
                )
                row = await cur.fetchone()
            return int((row or [0])[0] or 0)
        except Exception:
            return 0

    async def _check_schema(self, atoms: list[dict], prev) -> str:
        """新经历是同化还是顺应？顺应就记一条冲突，并给演化一句提示。"""
        if not atoms:
            return ""
        provider = self._provider()
        if provider is None:
            return ""
        sch = getattr(prev, "schema", None) if prev is not None else None
        adapt = getattr(prev, "adaptations", None) if prev is not None else None
        sys_p, user_p = guard_mod.build_guard_prompt(
            self_schema=list(getattr(sch, "self_schema", []) or []) if sch else [],
            owner_schema=str(getattr(sch, "owner_schema", "") or "") if sch else "",
            others_schema=str(getattr(sch, "others_schema", "") or "") if sch else "",
            role_schema=str(getattr(sch, "role_schema", "") or "") if sch else "",
            values=list(getattr(adapt, "values", []) or []) if adapt else [],
            narrative=str(getattr(prev, "narrative", "") or "") if prev else "",
            atoms_text="\n".join(
                f"- {str(a.get('content') or a.get('summary') or '')[:90]}"
                for a in atoms[:20]
            ),
        )
        try:
            resp = await asyncio.wait_for(
                provider.text_chat(prompt=user_p, system_prompt=sys_p, contexts=[]),
                timeout=float(self.conf.get("guard_timeout", 45) or 45),
            )
            raw = str(getattr(resp, "completion_text", "") or "")
        except Exception as e:
            logger.debug(f"[hlp] 图式判定调用失败: {e!r}")
            return ""
        verdict = guard_mod.parse_guard(raw)
        if not verdict:
            return ""
        if not guard_mod.needs_attention(
            verdict, min_severity=float(self.conf.get("guard_min_severity", 0.5) or 0.5)
        ):
            return ""
        try:
            await self.store.add_conflict(
                mode=verdict["mode"],
                dimension=verdict.get("dimension", ""),
                conflict=verdict.get("conflict", ""),
                proposal=verdict.get("proposal", ""),
                severity=float(verdict.get("severity") or 0),
                trigger_atoms=[int(a.get("id") or 0) for a in atoms if a.get("id")],
            )
            logger.info(
                f"[hlp] 图式冲突（{verdict.get('dimension')}）："
                f"{str(verdict.get('conflict'))[:40]}"
            )
        except Exception as e:
            logger.debug(f"[hlp] 记录图式冲突失败: {e!r}")
        hint = f"这次你确实需要调整对「{verdict.get('dimension')}」的看法：{verdict.get('conflict')}"
        if verdict.get("proposal"):
            hint += f"；可能的方向：{verdict['proposal']}"
        return hint

    async def _self_profile(self) -> dict:
        """读自我模型（带缓存）。"""
        now = time.time()
        cache = getattr(self, "_self_cache", None)
        if cache and now - float(getattr(self, "_self_cache_ts", 0)) < 300:
            return cache
        data: dict = {}
        if self.store is not None:
            try:
                data = await self.store.get_self_profile()
            except Exception:
                data = {}
        if data:
            self._self_cache = data
            self._self_cache_ts = now
        return data or (cache or {})

    # ---------- 人物卡（称呼 / 身份 / 习惯） ----------

    async def _load_person_cards(self, limit: int = 12) -> list[dict]:
        """从记忆库读人物卡（只读）。没装记忆插件就是空。"""
        path = str(self.memory_db or "").strip()
        if not path:
            return []
        try:
            uri = f"file:{path.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute(
                    "SELECT * FROM person_cards ORDER BY updated_at DESC LIMIT ?",
                    (max(1, int(limit)),),
                )
                rows = await cur.fetchall()
        except Exception as e:
            logger.debug(f"[hlp] 读人物卡失败: {e!r}")
            return []
        out: list[dict] = []
        for r in rows:
            try:
                aliases = json.loads(r["aliases"] or "[]")
            except Exception:
                aliases = []
            try:
                habits = json.loads(r["habits"] or "{}")
            except Exception:
                habits = {}
            out.append(
                {
                    "name": str(r["name"] or r["person_key"] or ""),
                    "aliases": [
                        str(a.get("text") or "")
                        for a in aliases
                        if isinstance(a, dict) and a.get("text")
                    ],
                    "relation": str(r["relation"] or ""),
                    "habits": habits if isinstance(habits, dict) else {},
                    "notes": str(r["notes"] or ""),
                }
            )
        return out

    @staticmethod
    def _format_person_cards(cards: list[dict]) -> str:
        """人物卡压成几行，给归纳人格时看。"""
        if not cards:
            return ""
        lines: list[str] = []
        for c in cards:
            name = str(c.get("name") or "").strip()
            if not name:
                continue
            bits = [name]
            aliases = c.get("aliases") or []
            if aliases:
                bits.append("叫法：" + "、".join(aliases[:6]))
            if c.get("relation"):
                bits.append(f"身份：{c['relation']}")
            habits = c.get("habits") or {}
            if isinstance(habits, dict) and habits:
                bits.append(
                    "习惯：" + "；".join(f"{k}：{v}" for k, v in list(habits.items())[:4])
                )
            lines.append("- " + "｜".join(bits))
        return "\n".join(lines)

    # ---------- 人设自更新：学来的说法 ----------

    def _bot_name(self) -> str:
        return str(self.conf.get("bot_name") or "").strip()

    def _memory_data_dir(self) -> str:
        path = str(self.memory_db or "").strip()
        return os.path.dirname(path) if path else ""

    async def _style_material(self) -> dict:
        """收集：她自己的说法、身边人的说法、群里常出现的词、她最近的句子。"""
        voice: dict = {}
        try:
            v = getattr(self.current, "voice", None)
            voice = v.to_dict() if hasattr(v, "to_dict") else {}
        except Exception:
            voice = {}

        people: list[dict] = []
        try:
            async with aiosqlite.connect(self.store.db_path) as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute(
                    "SELECT * FROM speech_adapt ORDER BY intimacy DESC LIMIT 6"
                )
                people = [dict(r) for r in await cur.fetchall()]
        except Exception as e:
            logger.debug(f"[hlp] 读 speech_adapt 失败: {e!r}")
        for p in people:
            try:
                p["vector"] = json.loads(p.get("vector") or "{}")
            except Exception:
                p["vector"] = {}

        slang: list[str] = []
        try:
            sp = os.path.join(self._memory_data_dir(), "slang.json")
            if sp and os.path.exists(sp):
                data = json.load(open(sp, encoding="utf-8"))
                counts: dict[str, int] = {}
                for words in (data.get("groups") or {}).values():
                    for w in words or []:
                        t = str((w or {}).get("word") or "").strip()
                        if t:
                            counts[t] = counts.get(t, 0) + int((w or {}).get("n") or 1)
                slang = [w for w, _ in sorted(counts.items(), key=lambda x: -x[1])[:30]]
        except Exception as e:
            logger.debug(f"[hlp] 读 slang 失败: {e!r}")

        hers: list[str] = []
        name = self._bot_name()
        try:
            async with aiosqlite.connect(str(self.memory_db)) as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute(
                    "SELECT content FROM atoms WHERE status='active' "
                    "ORDER BY id DESC LIMIT 120"
                )
                for r in await cur.fetchall():
                    content = str(r["content"] or "")
                    if name and name not in content and "说「" not in content:
                        continue
                    for seg in re.findall(r"「([^」]{4,40})」", content):
                        seg = seg.strip()
                        if seg and seg not in hers:
                            hers.append(seg)
                    if len(hers) >= 8:
                        break
        except Exception as e:
            logger.debug(f"[hlp] 取说话样本失败: {e!r}")

        return {"voice": voice, "people": people, "slang": slang, "hers": hers[:8]}

    async def _resolve_persona(self) -> tuple[str, str]:
        """返回 (persona_id, 当前人设文本)。找不到就空。"""
        pid = str(self.conf.get("persona_id") or "").strip()
        mgr = getattr(self.context, "persona_manager", None)
        if mgr is None:
            return "", ""
        if not pid:
            try:
                p = await mgr.get_default_persona_v3()
                pid = str(p.get("name") or "") if isinstance(p, dict) else ""
            except Exception as e:
                logger.debug(f"[hlp] 取默认人设失败: {e!r}")
        if not pid or pid == "default":
            try:
                allp = await mgr.get_all_personas()
                best = None
                for x in allp:
                    if x.persona_id == "default":
                        continue
                    n = len(str(getattr(x, "system_prompt", "") or ""))
                    if n > 200 and (best is None or n > best[0]):
                        best = (n, x.persona_id)
                if best:
                    pid = best[1]
            except Exception:
                pass
        if not pid:
            return "", ""
        try:
            persona = await mgr.get_persona(pid)
            return pid, str(persona.system_prompt or "")
        except Exception as e:
            logger.debug(f"[hlp] 读人设失败: {e!r}")
            return "", ""

    async def _sync_persona(self) -> list[str]:
        """学说法 → 写回人设。成功返回学到的规则列表，失败返回空。"""
        if not bool(self.conf.get("persona_sync_enabled", True)):
            return []
        provider = self._provider()
        if provider is None:
            return []
        pid, current_text = await self._resolve_persona()
        if not pid or not current_text:
            logger.debug("[hlp] 没找到人设，跳过学说法")
            return []
        material = await self._style_material()
        sys_p, user_p = sync_mod.build_prompt(
            bot_name=self._bot_name() or "她",
            voice=material.get("voice") or {},
            people=material.get("people") or [],
            slang=material.get("slang") or [],
            hers=material.get("hers") or [],
        )
        try:
            resp = await asyncio.wait_for(
                provider.text_chat(prompt=user_p, system_prompt=sys_p, contexts=[]),
                timeout=float(self.conf.get("persona_sync_timeout", 60) or 60),
            )
            raw = str(getattr(resp, "completion_text", "") or "")
        except Exception as e:
            logger.debug(f"[hlp] 学说法调用失败: {e!r}")
            return []
        rules = sync_mod.parse_rules(
            raw, max_rules=int(self.conf.get("persona_sync_rules", 6) or 6)
        )
        if not rules:
            logger.debug(f"[hlp] 学说法没解析出规则: {raw[:80]}")
            return []
        block = sync_mod.render_block(rules, max_rules=int(self.conf.get("persona_sync_rules", 6) or 6))
        new_text = sync_mod.splice_persona(current_text, block)
        if not new_text or new_text == current_text:
            return []
        mgr = getattr(self.context, "persona_manager", None)
        try:
            await mgr.update_persona(pid, system_prompt=new_text)
        except Exception as e:
            logger.warning(f"[hlp] 写回人设失败: {e!r}")
            return []
        try:
            await self.store.set_state("persona_sync_at", str(time.time()))
        except Exception:
            pass
        logger.info(
            f"[hlp] 人设已更新（{pid}），学来的说法 {len(rules)} 条："
            + "；".join(rules[:3])
        )
        return rules

    @filter.llm_tool(name="learn_style")
    async def learn_style(self, event: AstrMessageEvent):
        '''学学身边的人怎么说话，把人设里的「学来的说法」更新一遍。

        她说想学谁说话、想换个说法、或者问「我能不能学你们怎么说话」时用。
        '''
        rules = await self._sync_persona()
        if not rules:
            return "这次没学成，样本不够或者模型没给规则。"
        return "学会了：" + "；".join(rules[:6])

    async def _maybe_sync_persona(self) -> None:
        if not bool(self.conf.get("persona_sync_enabled", True)):
            return
        hours = float(self.conf.get("persona_sync_hours", 24) or 24)
        last = 0.0
        try:
            raw = await self.store.get_state("persona_sync_at", "0")
            last = float(raw or 0)
        except Exception:
            last = 0.0
        if time.time() - last < hours * 3600:
            return
        await self._sync_persona()

    # ---------- 内驱 / 外驱（人格的输出） ----------

    def _learning_db(self) -> str:
        """学习插件的库（只读）。没装就是空。"""
        try:
            root = os.path.dirname(os.path.dirname(self.db_path))
            cand = os.path.join(
                root, "Humanlike_Learning", "learning.db"
            )
            if os.path.exists(cand):
                return cand
        except Exception:
            pass
        return ""

    async def _load_learnings(self, limit: int = 6) -> list[dict]:
        path = self._learning_db()
        if not path:
            return []
        try:
            uri = f"file:{path.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute(
                    "SELECT topic, content, opinion, created_at FROM learnings "
                    "ORDER BY id DESC LIMIT ?",
                    (max(1, int(limit)),),
                )
                return [dict(r) for r in await cur.fetchall()]
        except Exception as e:
            logger.debug(f"[hlp] 读学习库失败: {e!r}")
            return []

    @staticmethod
    def _format_learnings(rows: list[dict]) -> str:
        if not rows:
            return ""
        lines = []
        for r in rows:
            t = str(r.get("topic") or "").strip()
            o = str(r.get("opinion") or "").strip()
            if not t:
                continue
            lines.append(f"- {t}" + (f"（她的看法：{o[:40]}）" if o else ""))
        return "\n".join(lines[:6])

    def _persona_text(self, p) -> str:
        """给模型看的人格摘要（别太长）。"""
        if p is None:
            return ""
        parts: list[str] = []
        for label, val in (
            ("自我叙事", getattr(p, "narrative", "")),
            ("价值观", "、".join(getattr(getattr(p, "adaptations", None), "values", []) or [])),
            ("目标", "、".join(getattr(getattr(p, "adaptations", None), "goals", []) or [])),
            ("应对方式", getattr(getattr(p, "adaptations", None), "coping", "")),
        ):
            if val:
                parts.append(f"- {label}：{val}")
        core = getattr(p, "core", None)
        if core is not None:
            for label, attr in (
                ("底线", "bottom_lines"),
                ("怕的东西", "fears"),
                ("存在锚点", "anchors"),
            ):
                v = getattr(core, attr, None)
                if isinstance(v, list) and v:
                    parts.append(f"- {label}：{'、'.join(str(x) for x in v[:5])}")
                elif isinstance(v, str) and v:
                    parts.append(f"- {label}：{v}")
        t = getattr(p, "traits", None)
        if t is not None:
            parts.append(
                f"- 大五：开放 {t.openness} / 尽责 {t.conscientiousness} / "
                f"外向 {t.extraversion} / 宜人 {t.agreeableness} / 神经质 {t.neuroticism}"
            )
        return "\n".join(parts)

    async def _drives_by_llm(self, p, atoms: list[dict], learnings: list[dict]) -> dict:
        """让模型推一次驱动力。失败返回 {}（调用方退回规则）。"""
        provider = self._provider()
        if provider is None:
            return {}
        persona_text = self._persona_text(p)
        atoms_text = "\n".join(
            f"- {str(a.get('content') or '')[:80]}" for a in (atoms or [])[:30]
        )
        learn_text = "\n".join(
            f"- {str(x.get('topic') or '')[:60]}" for x in (learnings or [])[:6]
        )
        sys_p, user_p = drives_mod.build_drives_prompt(
            persona_text=persona_text,
            atoms_text=atoms_text,
            learnings_text=learn_text,
            bot_name=str(self.conf.get("bot_name") or ""),
        )
        try:
            resp = await asyncio.wait_for(
                provider.text_chat(prompt=user_p, system_prompt=sys_p, contexts=[]),
                timeout=float(self.conf.get("drives_timeout", 40) or 40),
            )
            raw = str(getattr(resp, "completion_text", "") or "")
        except Exception as e:
            logger.debug(f"[hlp] 模型推驱动力失败: {e!r}")
            return {}
        data = drives_mod.parse_drives(raw)
        if not data:
            logger.debug(f"[hlp] 驱动力解析失败: {raw[:100]}")
        return data

    async def _update_drives(self) -> dict:
        """重算内驱/外驱：先用模型推，推不出来退回规则。"""
        if self.store is None:
            return {}
        if not bool(self.conf.get("drives_enabled", True)):
            return {}
        try:
            atoms = await self._load_atoms(int(self.conf.get("drive_source_atoms", 60) or 60))
        except Exception:
            atoms = []
        try:
            learnings = await self._load_learnings(8)
        except Exception:
            learnings = []
        p = self.current
        if p is None and self.store is not None:
            p = await self.store.latest()
            self.current = p
        data: dict = {}
        if bool(self.conf.get("drives_use_llm", True)):
            data = await self._drives_by_llm(p, atoms, learnings)
        if not data:
            try:
                data = drives_mod.compute_drives(
                    p, recent_atoms=atoms, learnings=learnings
                )
                data["by"] = "rule"
            except Exception as e:
                logger.debug(f"[hlp] 规则推驱动力失败: {e!r}")
                return {}
        try:
            await self.store.set_drives(data)
            self._drives_cache = data
            try:
                await self.store.set_state("drives_updated_at", str(time.time()))
                await self.store.set_state(
                    "drives_total_atoms", str(await self._count_atoms())
                )
            except Exception:
                pass
            try:
                await self._auto_tune_params(data)
            except Exception:
                pass
            tops = drives_mod.top_wants(data, 3)
            if tops:
                logger.info(
                    f"[hlp] 驱动力更新（{data.get('by', '?')}）: "
                    + "；".join(f"{t['name']}({t['weight']:.2f})" for t in tops)
                )
            return data
        except Exception as e:
            logger.debug(f"[hlp] 存驱动力失败: {e!r}")
            return {}

    async def _maybe_update_drives(self) -> dict:
        """定时循环用：没有新记忆就不重算；有新记忆也至少隔 N 分钟。"""
        if self.store is None or not bool(self.conf.get("drives_enabled", True)):
            return {}
        try:
            total = await self._count_atoms()
            last_total = int(await self.store.get_state("drives_total_atoms", "0") or 0)
            last_at = float(await self.store.get_state("drives_updated_at", "0") or 0)
            wait = max(1, int(self.conf.get("drives_refresh_minutes", 120) or 120)) * 60
            if last_at:
                if total <= last_total:
                    return {}
                if (time.time() - last_at) < wait:
                    return {}
        except Exception as e:
            logger.debug(f"[hlp] 判断驱动力刷新失败: {e!r}")
        return await self._update_drives()

    async def _drives(self) -> dict:
        """读缓存；没有就现算一次（10 分钟缓存）。"""
        now = time.time()
        cache = getattr(self, "_drives_cache", None)
        if cache and now - float(cache.get("updated_at") or 0) < 600:
            return cache
        if self.store is not None:
            try:
                data = await self.store.get_drives()
                if data:
                    self._drives_cache = data
                    return data
            except Exception:
                pass
        return await self._update_drives()

    # ---------- 动态层：心情 / 表达风格 / 情境 / 主动权 ----------

    async def _current_mood(self) -> dict | None:
        """最近 72 小时的热记忆 → 此刻心情。缓存 2 分钟。"""
        if not bool(self.conf.get("mood_enabled", True)):
            return None
        now = time.time()
        if self._mood_cache is not None and (now - self._mood_cache_ts) < 120:
            return self._mood_cache
        try:
            atoms = await self._recent_emotional_atoms()
            m = mood_mod.compute_mood(atoms, now=now)
            self._mood_cache = m
            self._mood_cache_ts = now
            return m
        except Exception as e:
            logger.debug(f"[hlp] 算心情失败: {e!r}")
            return None

    async def _recent_emotional_atoms(self, limit: int = 60) -> list[dict]:
        if not self.memory_db:
            return []
        try:
            uri = f"file:{self.memory_db.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute(
                    "SELECT id, valence, arousal, importance, said_at, create_time FROM atoms "
                    "WHERE valence IS NOT NULL AND status IN ('active','candidate') "
                    "AND COALESCE(said_at, create_time) >= ? "
                    "ORDER BY COALESCE(said_at, create_time) DESC LIMIT ?",
                    (time.time() - 72 * 3600, max(10, limit)),
                )
                return [dict(r) for r in await cur.fetchall()]
        except Exception:
            return []

    async def _style_for(self, event: AstrMessageEvent, p) -> dict | None:
        """当前对话对象的表达风格。"""
        try:
            sender = str(event.get_sender_id() or "")
            sender_name = str(event.get_sender_name() or "")
            aff = 50.0
            att = 50.0
            if sender and self.store is not None:
                r = await self.store.find_rating(sender) or await self.store.find_rating(sender_name)
                if r:
                    aff = float(r.get("affection") or 50)
                    att = float(r.get("attitude") or 50)
            t = p.traits if p else None
            attachment = ""
            if p is not None:
                attachment = str(p.adaptations.attachment_default or "")
                try:
                    levels = p.adaptations.attachment_levels or {}
                    for k in (sender, sender_name):
                        if k in levels:
                            attachment = str(levels[k])
                            break
                except Exception:
                    pass
            mood = await self._current_mood()
            return style_mod.compute_style(
                extraversion=t.extraversion if t else 50,
                neuroticism=t.neuroticism if t else 50,
                agreeableness=t.agreeableness if t else 50,
                conscientiousness=t.conscientiousness if t else 50,
                attachment=attachment,
                affection=aff,
                attitude=att,
                mood=mood,
            )
        except Exception as e:
            logger.debug(f"[hlp] 算表达风格失败: {e!r}")
            return None

    async def _dynamic_hints(self, event: AstrMessageEvent, p) -> str:
        """把「此刻心情 / 表达倾向 / 情境反应 / 自我表达 / 学到的说话方式」拼成一段。"""
        out: list[str] = []
        try:
            mood = await self._current_mood()
            mh = mood_mod.mood_hint(mood)
            if mh:
                out.append(mh)

            style = await self._style_for(event, p)
            if style:
                sh = style_mod.style_hint(style, to_owner=False)
                if sh:
                    out.append(sh)

            # 情境反应
            if bool(self.conf.get("script_hint_enabled", True)) and p is not None:
                text = event.get_message_str() or ""
                situation = scripts_mod.detect_situation(text)
                if situation:
                    picked = scripts_mod.pick_scripts(
                        extraversion=p.traits.extraversion,
                        neuroticism=p.traits.neuroticism,
                        agreeableness=p.traits.agreeableness,
                        conscientiousness=p.traits.conscientiousness,
                        attachment=str(p.adaptations.attachment_default or ""),
                        situation=situation,
                    )
                    if picked:
                        out.append("遇到这类事你大概是：" + "".join(picked))

            # 被连发逼到要回一句：说明自己的情绪和需求
            if event.get_extra("hlp_self_express"):
                out.append(decision_mod.self_express_hint(mood, bot_name=str(self.conf.get("bot_name") or "")))

            # 言语趋同：跟这个人说话时，稍微像一点
            if bool(self.conf.get("adapt_enabled", True)) and self.store is not None:
                sender = str(event.get_sender_id() or "")
                if sender:
                    ad = await self.store.get_adapt(sender)
                    if ad:
                        try:
                            vec = json.loads(ad.get("vector") or "{}")
                        except Exception:
                            vec = {}
                        if vec and float(ad.get("intimacy") or 0) >= 0.6:
                            out.append(
                                "跟这个人说话，你会不自觉带一点他的习惯："
                                f"句子大概 {vec.get('avg_len', 0)} 字，"
                                f"短句占 {int(float(vec.get('short_rate') or 0) * 100)}%，"
                                f"问句占 {int(float(vec.get('question_rate') or 0) * 100)}%，"
                                f"爱用语气词 {'是' if float(vec.get('particle_rate') or 0) >= 0.3 else '不多'}。"
                                "别刻意模仿到丢了自己的口头禅。"
                            )
        except Exception as e:
            logger.debug(f"[hlp] 拼动态提示失败: {e!r}")
        return "\n".join(x for x in out if x)

    @filter.on_llm_response()
    async def _rewrite_response(self, event: AstrMessageEvent, response) -> None:
        """去 AI 味 + 口头禅限额 +（可选）表达风格二次改写。"""
        if not self.conf.get("enabled", True):
            return
        try:
            text = str(getattr(response, "completion_text", "") or "").strip()
            if not text or len(text) > 300:
                return
            final = text

            # 1) 确定性去味：不花钱，把「好的，」「总的来说，」「——」「分点」这些擦掉
            if bool(self.conf.get("deslop_enabled", True)):
                try:
                    cleaned = deslop_mod.deslop(
                        final,
                        split_chars=int(self.conf.get("deslop_split_chars", 0) or 0),
                    )
                    if cleaned:
                        final = cleaned
                except Exception as e:
                    logger.debug(f"[hlp] 去 AI 味失败: {e!r}")

            # 2) 表达风格二次改写（只在风格明显时）
            if bool(self.conf.get("style_rewrite_enabled", True)):
                p = self.current
                style = await self._style_for(event, p)
                mood = await self._current_mood()
                if style_mod.needs_rewrite(style, mood):
                    provider = self._provider()
                    if provider is not None:
                        prompt = style_mod.build_rewrite_prompt(
                            final,
                            style=style or {},
                            mood=mood,
                            bot_name=str(self.conf.get("bot_name") or ""),
                            context=event.get_message_str() or "",
                        )
                        resp = await provider.text_chat(prompt=prompt, contexts=[])
                        new = str(getattr(resp, "completion_text", "") or "").strip()
                        new = new.strip("\"'“”「」").strip()
                        if len(new) >= 2:
                            # 改写也可能带回 AI 腔，再过一遍去味
                            if bool(self.conf.get("deslop_enabled", True)):
                                try:
                                    new = deslop_mod.deslop(
                                        new,
                                        split_chars=int(
                                            self.conf.get("deslop_split_chars", 0) or 0
                                        ),
                                    ) or new
                                except Exception:
                                    pass
                            final = new
                            logger.debug(
                                f"[hlp] 风格改写（{style.get('label')}）：{text[:30]} → {new[:30]}"
                            )

            # 3) 口头禅限额：嘿嘿 / 总结腔一天最多几次
            final = await self._limit_tics(final)

            if final and final != text:
                response.completion_text = final
        except Exception as e:
            logger.debug(f"[hlp] 风格改写失败: {e!r}")

    async def _limit_tics(self, text: str) -> str:
        """「嘿嘿」「总的来说」这类口头禅按天限额，超了就摘掉。"""
        if not bool(self.conf.get("tic_limit_enabled", True)):
            return text
        if self.store is None:
            logger.debug("[hlp] 无 store，跳过口头禅限额")
            return text
        try:
            raw = await self.store.get_state("tic_stats", "")
            stats = json.loads(raw) if raw else {}
            if not isinstance(stats, dict):
                stats = {}
        except Exception:
            stats = {}
        try:
            cleaned, stats = tics_mod.track(
                text,
                stats,
                hehe_limit=int(self.conf.get("hehe_daily_limit", 2) or 0),
                summary_limit=int(self.conf.get("summary_daily_limit", 3) or 0),
            )
            await self.store.set_state(
                "tic_stats", json.dumps(stats, ensure_ascii=False)
            )
            return cleaned or text
        except Exception as e:
            logger.debug(f"[hlp] 口头禅限额失败: {e!r}")
            return text

    # ---------- 自动演化 ----------

    @filter.on_astrbot_loaded()
    async def _start_loop(self) -> None:
        """起一个后台循环，每 30 分钟检查要不要演化一次。"""
        if getattr(self, "_loop_started", False):
            return
        self._loop_started = True
        self._spawn(self._evolve_loop())

    async def _evolve_loop(self) -> None:
        await asyncio.sleep(60)  # 启动后等一分钟，别和别的插件抢
        while True:
            try:
                if self.memory_db is None:
                    self.memory_db = self._find_memory_db()
                await self._maybe_auto_evolve()
                await self._update_ratings()
                await self._drift_ratings()
                await self._update_adapt()
                await self._scan_events()
                await self._maybe_promote_shadow()
                await self._maybe_update_drives()
                await self._maybe_sync_persona()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"[hlp] 自动演化循环出错: {e!r}")
            await asyncio.sleep(1800)

    # ---------- 演化 ----------

    async def _prune_snapshots(self) -> None:
        """按 snapshot_keep 保留 v1 + 最近 N 版。"""
        try:
            keep = int(self.conf.get("snapshot_keep", 30) or 0)
            if keep > 0 and self.store is not None:
                await self.store.prune_snapshots(keep)
        except Exception as e:
            logger.debug(f"[hlp] 清理旧快照失败: {e!r}")

    async def _safe_evolve(self, reason: str = "自动演化") -> int | None:
        try:
            async with self._evolve_lock:
                version = await self._evolve(reason=reason)
            if version:
                try:
                    if self.store is not None:
                        await self.store.set_state("last_evolve_fail_at", "0")
                except Exception:
                    pass
            return version
        except Exception as e:
            # 失败退避：别让自动循环每轮都重调模型、再写一份半成品快照
            try:
                if self.store is not None:
                    await self.store.set_state("last_evolve_fail_at", str(time.time()))
            except Exception:
                pass
            logger.warning(f"[hlp] 演化失败: {e!r}")
            return None

    async def _evolve(self, *, reason: str = "") -> int | None:
        if self.store is None:
            return None
        if not self.memory_db:
            logger.warning("[hlp] 没有记忆库，无法归纳人格")
            return None

        atoms = await self._load_atoms(int(self.conf.get("source_atoms", 120) or 120))
        if not atoms:
            logger.info("[hlp] 记忆为空，跳过演化")
            return None
        total = await self._count_atoms()
        prev = self.current or await self.store.latest()
        new_atoms = max(0, total - (prev.total_atoms if prev else 0))
        # 增量太少就别重算——每次重算模型可能给出不同结果，人格会飘
        floor = int(self.conf.get("evolve_min_new_atoms", 10) or 10)
        if prev is not None and prev.version > 0 and new_atoms < floor:
            logger.debug(
                f"[hlp] 只新增 {new_atoms} 条（<{floor}），跳过演化，保持第 {prev.version} 版"
            )
            return None

        voice = analyze_voice(await self._load_utterances())
        signals = behavior_signals(atoms)
        atoms_text = self._format_atoms(atoms)
        people = await self._load_people()
        # 补同框频次：依恋层级光看底色不够，还得看互动次数
        try:
            co = await self._count_cooccur()
            for item in people:
                pid = str(item.get("person_id") or "")
                if pid:
                    item["cooccur"] = sum(
                        v for (a, b), v in co.items() if pid in (a, b)
                    )
        except Exception as e:
            logger.debug(f"[hlp] 同框接线失败: {e!r}")
        people_text = self._format_people(people)
        # 人物卡：她自己记下的称呼（外号/爱称）、身份、习惯
        try:
            cards_text = self._format_person_cards(await self._load_person_cards())
            if cards_text:
                people_text = (
                    (people_text + "\n\n她记下的称呼与习惯：\n" + cards_text)
                    if people_text
                    else "她记下的称呼与习惯：\n" + cards_text
                )
        except Exception as e:
            logger.debug(f"[hlp] 人物卡并入失败: {e!r}")

        # 她最近自己学的（来自学习插件；没装就是空）
        learnings_text = self._format_learnings(await self._load_learnings())

        # 上一次改过的地方：这次要检查站不站得住
        growth_text = ""
        try:
            events = await self.store.growth_events(days=30, limit=5)
            if events:
                lines = []
                for e in events:
                    refl = str(e.get("reflection") or "").strip()
                    if refl:
                        lines.append(f"- 第 {e.get('resolved_version')} 版：{refl}")
                growth_text = "\n".join(lines)
                await self.store.touch_growth([int(e.get("id") or 0) for e in events])
        except Exception as e:
            logger.debug(f"[hlp] 读成长事件失败: {e!r}")

        # 认知自洽：先判这批新经历是同化还是顺应
        guard_hint = ""
        try:
            guard_hint = await self._check_schema(atoms, prev)
        except Exception as e:
            logger.debug(f"[hlp] 图式守卫失败: {e!r}")

        provider = self._provider()
        p = await synthesize(
            provider,
            atoms_text=atoms_text,
            signals=signals,
            current=prev,
            voice=voice,
            total_atoms=total,
            new_atoms=new_atoms,
            people_text=people_text,
            bot_name=str(self.conf.get("bot_name") or "").strip(),
            learnings_text=learnings_text,
            guard_hint=guard_hint,
            growth_text=growth_text,
        )
        if p is None:
            logger.warning("[hlp] 模型没给出有效人格，保留旧版")
            return None

        # ---------- 事件驱动：把最近发生的事并进性格（小步、有上限） ----------
        try:
            raw_n = json.loads(await self.store.get_state("pending_nudges", "{}") or "{}")
            if raw_n:
                from .core.model import BigFive

                p.traits = BigFive(
                    **events_mod.apply_nudges(p.traits.to_dict(), raw_n)
                )
                await self.store.set_state("pending_nudges", "{}")
                logger.info(f"[hlp] 事件偏移并入：{raw_n}")
        except Exception as e:
            logger.debug(f"[hlp] 并入事件偏移失败: {e!r}")

        # ---------- 统一：跨层一致性校验 ----------
        # 叙事是主锚，其余层不能打架。先做零成本的规则校验，再（可选）让模型自查一遍。
        coherence_issues: list[dict] = []
        try:
            coherence_issues += check_coherence(p)
        except Exception as e:
            logger.debug(f"[hlp] 规则一致性校验失败: {e!r}")
        if bool(self.conf.get("coherence_llm_check", True)):
            try:
                review = await provider.text_chat(
                    prompt=build_review_prompt(p), contexts=[]
                )
                raw = str(getattr(review, "completion_text", "") or "")
                fixes = parse_review(raw)
                coherence_issues += apply_fixes(p, fixes)
            except Exception as e:
                logger.debug(f"[hlp] LLM 一致性自查失败: {e!r}")

        # ---------- 演化前自检：叙事剧变要拦下来 ----------
        # 她自己：「人格这东西，权重一变、逻辑一改，我就成了另一个人」。
        # 自动演化出错（模型把叙事写成完全另一个人）时，没有人工审批，
        # 所以至少要在落盘前发现它。
        drift = 1.0
        if prev is not None and prev.narrative and p.narrative:
            drift = self._text_similarity(prev.narrative, p.narrative)
            floor = float(self.conf.get("drift_guard_ratio", 0.35) or 0.35)
            if drift < floor:
                logger.warning(
                    f"[hlp] 叙事剧变（相似度 {drift:.2f} < {floor}），拒绝落盘，保持第 {prev.version} 版。"
                    f" 新叙事：{p.narrative[:80]}"
                )
                return None

        # 把这次用的记忆 id 一起存进去——她要能查「是哪条记忆把我改成了这样」
        trigger_ids = [int(a.get("id") or 0) for a in atoms if a.get("id")]
        version = await self.store.save(
            p,
            reason=reason or p.reason,
            changed_by="llm",
            trigger_atom_ids=trigger_ids,
        )
        await self._prune_snapshots()
        # 把「统一」校验的修正记进 events，/人格 why 能查到
        if coherence_issues:
            try:
                n = await self.store.record_coherence(version, coherence_issues)
                if n:
                    logger.info(f"[hlp] 统一校验修正 {n} 处（第 {version} 版）")
            except Exception as e:
                logger.debug(f"[hlp] 记录一致性修正失败: {e!r}")
        # 影子模式：新版本先不生效，注入继续用旧版，等时间到或手动转正
        if bool(self.conf.get("shadow_mode", False)):
            prev_v = prev.version if prev else 0
            await self.store.set_state("shadow_version", str(version))
            await self.store.set_state("shadow_since", str(time.time()))
            self.current = prev if prev is not None else await self.store.latest()
            logger.info(
                f"[hlp] 影子版 v{version} 已生成，暂不生效（仍用 v{prev_v}）"
            )
        else:
            self.current = await self.store.latest()
        await self.store.set_state("last_total_atoms", str(total))
        await self.store.set_state("last_evolve_at", str(time.time()))
        # 这一次演化把这批冲突消化掉了
        try:
            n = await self.store.resolve_conflicts(version)
            if n:
                logger.info(f"[hlp] 消化了 {n} 条图式冲突（第 {version} 版）")
        except Exception as e:
            logger.debug(f"[hlp] 解决图式冲突失败: {e!r}")
        # 自我模型：把「我是谁」同步成三插件共用的那份
        try:
            await self._update_self_profile(version)
        except Exception as e:
            logger.debug(f"[hlp] 写自我模型失败: {e!r}")
        logger.info(
            f"[hlp] 人格更新到第 {version} 版（叙事相似度 {drift:.2f}）"
        )
        # 人格外显：把「现在的她是谁」同步到 QQ 签名（默认关，见 sync_signature_on_evolve）
        try:
            await self._apply_outer_sync(self.current)
        except Exception as e:
            logger.debug(f"[hlp] 人格外显同步失败: {e!r}")
        return version

    @staticmethod
    def _text_similarity(a: str, b: str) -> float:
        """字符 2-gram Jaccard。不依赖 embedding，够判「是不是同一个故事」。"""

        def grams(s: str) -> set[str]:
            s = "".join(str(s or "").split())
            return {s[i : i + 2] for i in range(len(s) - 1)}

        ga, gb = grams(a), grams(b)
        if not ga or not gb:
            return 1.0
        inter = len(ga & gb)
        union = len(ga | gb)
        return inter / union if union else 1.0

    async def _maybe_auto_evolve(self) -> None:
        """检查是否够条件自动演化。由定时任务调用。"""
        if not self.conf.get("auto_evolve", True):
            return
        if self.store is None or not self.memory_db:
            return
        every = max(10, int(self.conf.get("evolve_every_atoms", 60) or 60))
        min_hours = max(1, int(self.conf.get("evolve_min_hours", 24) or 24))

        # 失败退避：上一次演化抛异常后，先隔一会儿再试，别每轮都烧一次模型
        fail_at = float(await self.store.get_state("last_evolve_fail_at", "0") or 0)
        fail_wait = max(1.0, float(self.conf.get("evolve_fail_cooldown_minutes", 60) or 60)) * 60
        if fail_at and (time.time() - fail_at) < fail_wait:
            logger.debug("[hlp] 上次演化失败，退避中")
            return

        last_at = float(await self.store.get_state("last_evolve_at", "0") or 0)
        if last_at and (time.time() - last_at) < min_hours * 3600:
            return
        total = await self._count_atoms()
        prev_total = int(await self.store.get_state("last_total_atoms", "0") or 0)
        if total - prev_total < every:
            return
        await self._safe_evolve(f"新增 {total - prev_total} 条记忆")

    # ---------- 人格外显（QQ 签名同步） ----------

    def _qq_bot(self):
        """找 OneBot（aiocqhttp/napcat）适配器的 bot，拿到 call_action。找不到返回 None。"""
        try:
            insts = getattr(self.context.platform_manager, "platform_insts", []) or []
            for inst in insts:
                bot = getattr(inst, "bot", None)
                if bot is not None and hasattr(bot, "call_action"):
                    return bot
        except Exception:
            pass
        return None

    def _signature_for(self, p) -> str:
        """把人格压成一句能放 QQ 签名的话。"""
        if p is None:
            return ""
        head = str(p.narrative or "").strip().splitlines()
        line = " ".join((head[0] if head else "").split())
        if line:
            return line[:60]
        style = str(getattr(getattr(p, "voice", None), "sentence_style", "") or "")
        return " ".join(style.split())[:60]

    async def _apply_outer_sync(self, p) -> None:
        """人格演化后，把「现在的她是谁」同步到 QQ 个性签名。

        默认关：这层和 persona_plus（改昵称/头像）不是一个东西，别默认抢签名。
        """
        if not bool(self.conf.get("sync_signature_on_evolve", False)):
            return
        bot = self._qq_bot()
        if bot is None:
            return
        sig = self._signature_for(p)
        if not sig:
            return
        try:
            await bot.call_action("set_qq_profile", {"personal_note": sig})
            logger.info(f"[hlp] 已按第 {getattr(p, 'version', '?')} 版人格同步 QQ 签名：{sig[:40]}")
        except Exception as e:
            logger.debug(f"[hlp] 同步 QQ 签名失败: {e!r}")

    # ---------- 评价体系（好感 + 态度） ----------

    async def _name_to_qq(self) -> dict[str, str]:
        """people.db 的「昵称 → QQ」表。评价统一按 QQ 键，避免同名两套。"""
        pdb = self._find_people_db()
        if not pdb:
            return {}
        out: dict[str, str] = {}
        try:
            uri = f"file:{pdb.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                qq_by_pid: dict[str, str] = {}
                names: dict[str, list[str]] = {}
                cur = await db.execute("SELECT person_id, kind, value FROM person_tags")
                for r in await cur.fetchall():
                    pid, kind, val = str(r[0] or ""), str(r[1] or ""), str(r[2] or "").strip()
                    if not pid or not val:
                        continue
                    if kind == "qq":
                        qq_by_pid[pid] = val
                    elif kind == "nickname":
                        names.setdefault(pid, []).append(val)
                for pid, nm_list in names.items():
                    qq = qq_by_pid.get(pid, "")
                    if not qq:
                        continue
                    for nm in nm_list:
                        out.setdefault(nm, qq)
        except Exception as e:
            logger.debug(f"[hlp] 读名字→QQ 映射失败: {e!r}")
        return out

    async def _person_profile_text(self, qq: str, name: str, limit: int = 20) -> str:
        """从记忆里翻这个人说过/做过的事，当「价值观样本」。"""
        if not self.memory_db:
            return ""
        try:
            uri = f"file:{self.memory_db.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute(
                    "SELECT content FROM atoms WHERE (who_id = ? OR who_name = ?) "
                    "AND status IN ('active','candidate') "
                    "ORDER BY importance DESC, create_time DESC LIMIT ?",
                    (str(qq or ""), str(name or ""), max(5, limit)),
                )
                rows = await cur.fetchall()
            return "\n".join(f"- {r['content']}" for r in rows)
        except Exception:
            return ""

    def _bot_values_text(self) -> str:
        """她的价值观 / 底线，拿来跟别人比。"""
        p = self.current
        if p is None:
            return ""
        parts: list[str] = []
        try:
            vals = p.adaptations.values if p.adaptations else []
            if vals:
                parts.append("她在意：" + "、".join(vals))
            if p.core and p.core.boundaries:
                parts.append("她的底线：" + "；".join(p.core.boundaries[:4]))
            if p.core and p.core.existence_fear:
                parts.append("她怕：" + p.core.existence_fear)
            if p.schema and p.schema.self_schema:
                parts.append("她认定：" + "；".join(p.schema.self_schema[:2]))
        except Exception:
            pass
        return "\n".join(parts)

    async def _ensure_initial_rating(self, key: str, name: str) -> None:
        """第一次见一个人：按「他的价值观 vs 她的价值观」给一笔初始评价。

        契合度高 → 初始分直接给高（一大段）；契合度低 → 低。只做一次。
        """
        if self.store is None or not key:
            return
        if await self.store.get_rating(key) is not None:
            return
        if not bool(self.conf.get("initial_rating_by_values", True)):
            return
        try:
            profile = await self._person_profile_text(key, name)
            values = self._bot_values_text()
            provider = self.context.get_using_provider()
            if not profile or not values or provider is None:
                return
            _name = str(self.conf.get("bot_name") or "她").strip() or "她"
            prompt = (
                f"下面是「{_name}」的价值观、底线和在意的东西：\n"
                f"{values}\n\n"
                "下面是这个人说过/做过的事（从这些能看出他在意什么、是个什么人）：\n"
                f"{profile[:1800]}\n\n"
                f"判断：这个人的价值观和{_name}有多契合？0 到 1 之间。\n"
                "契合 = 尊重她的独立、看重答应的事、不把她当工具、愿意好好说话。\n"
                '只输出 JSON：{"align":0.0-1.0,"why":"一句话"}'
            )
            resp = await provider.text_chat(prompt=prompt, contexts=[])
            raw = str(getattr(resp, "completion_text", "") or "")
            m = re.search(r"\{.*\}", raw, re.S)
            obj = json.loads(m.group(0)) if m else {}
            align = max(0.0, min(1.0, float(obj.get("align") or 0.5)))
            # 契合度映射成初始分：0.5=50，1.0=80（增长一大段），0.0=20
            aff = round(50 + (align - 0.5) * 60, 1)
            att = round(50 + (align - 0.5) * 40, 1)
            await self.store.set_initial_rating(key, name, aff, att)
            logger.info(
                f"[hlp] 初始评价 {name or key}：契合 {align:.2f} → {aff}/{att}"
                + (f"（{obj.get('why')}）" if obj.get("why") else "")
            )
        except Exception as e:
            logger.debug(f"[hlp] 初始评价失败: {e!r}")

    async def _update_ratings(self) -> None:
        """扫 hlm 最近的 praise/scold 原子，更新两维评价。增量：按 atom id 只扫新的。"""
        if self.store is None or not self.memory_db:
            return
        if not bool(self.conf.get("rating_enabled", True)):
            return
        try:
            last = int(await self.store.get_state("last_rating_scan_id", "0") or 0)
            try:
                self._name_qq_map = await self._name_to_qq()
            except Exception:
                self._name_qq_map = {}
            uri = f"file:{self.memory_db.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute(
                    "SELECT id, nature, who_id, who_name, metadata FROM atoms "
                    "WHERE id > ? AND nature IN ('praise','scold') ORDER BY id ASC LIMIT 500",
                    (last,),
                )
                rows = await cur.fetchall()
            if not rows:
                return
            max_id = last
            for r in rows:
                who_id = str(r["who_id"] or "").strip()
                who_name = str(r["who_name"] or "").strip()
                # 优先 QQ 号（干净稳定）；没有 QQ 就查 people.db 把名字翻成 QQ，
                # 否则同一个人会按「名字」和「QQ」各存一套评价。
                if who_id and who_id.isdigit() and len(who_id) >= 5:
                    key, name = who_id, who_name
                elif who_name and 1 <= len(who_name) <= 8 and not re.search(r"[「」『』\"'（）()，。？、！\s]", who_name):
                    key, name = self._name_qq_map.get(who_name) or who_name, who_name
                else:
                    key = ""
                if not key:
                    max_id = max(max_id, int(r["id"]))
                    continue
                # 相关性权重：direct 全量，mention 半量，about 三成，unrelated/未知不动
                rel = ""
                try:
                    md = json.loads(r["metadata"] or "{}")
                    if isinstance(md, dict):
                        rel = str(md.get("relevance") or "")
                except Exception:
                    rel = ""
                w = {"direct": 1.0, "mention": 0.5, "about": 0.3}.get(rel, 0.0)
                if w <= 0:
                    max_id = max(max_id, int(r["id"]))
                    continue
                kind = "praise" if str(r["nature"]) == "praise" else "scold"
                # 第一次见这个人：先按价值观给一笔初始评价，再叠这次互动
                try:
                    await self._ensure_initial_rating(key, name)
                except Exception:
                    pass
                try:
                    await self.store.apply_interaction(key, kind, name=name, weight=w)
                except Exception as e:
                    logger.debug(f"[hlp] 更新「{name or key}」评价失败: {e!r}")
                max_id = max(max_id, int(r["id"]))
            await self.store.set_state("last_rating_scan_id", str(max_id))
        except Exception as e:
            logger.debug(f"[hlp] 更新评价失败: {e!r}")

    async def _drift_ratings(self) -> None:
        if self.store is None:
            return
        if not bool(self.conf.get("rating_enabled", True)):
            return
        try:
            days = float(self.conf.get("rating_drift_days", 30) or 30)
            n = await self.store.drift_ratings(days)
            if n:
                logger.info(f"[hlp] 评价漂移 {n} 人（长时间没联系）")
        except Exception as e:
            logger.debug(f"[hlp] 评价漂移失败: {e!r}")

    # ---------- 读记忆（只读，不写） ----------

    async def _load_atoms(self, limit: int) -> list[dict]:
        if not self.memory_db:
            return []
        try:
            uri = f"file:{self.memory_db.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute(
                    "SELECT id, content, layer, mtype, nature, nature_reason, evidence, "
                    "importance, who_name, person_ids, source, privacy, said_at "
                    "FROM atoms WHERE status IN ('active','candidate') "
                    "ORDER BY importance DESC, said_at DESC LIMIT ?",
                    (max(10, limit),),
                )
                return [dict(r) for r in await cur.fetchall()]
        except Exception as e:
            logger.warning(f"[hlp] 读记忆失败: {e!r}")
            return []

    async def _count_atoms(self) -> int:
        if not self.memory_db:
            return 0
        try:
            uri = f"file:{self.memory_db.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                cur = await db.execute("SELECT COUNT(*) FROM atoms")
                return int((await cur.fetchone())[0])
        except Exception:
            return 0

    async def _load_utterances(self, limit: int = 800) -> list[str]:
        """她真正说过的话——从 AstrBot 的消息历史读。

        为什么不用记忆库：记忆里 me_to_* 的原子是**叙述**（"他问我…"），
        不是原话。拿它统计算出来的口头禅会是"他让我"，完全不是她。
        """
        bot_qq = str(self.conf.get("bot_qq") or "").strip()
        if not bot_qq:
            # 没配就跳过说话风格统计——这一项只影响 voice 那几个字段，
            # 其他维度照常归纳，不能因为少个 QQ 号就整体不工作
            logger.info("[hlp] 没配 bot_qq，跳过说话风格统计")
            return []
        hist_db = self._find_history_db()
        if not hist_db:
            return []
        out: list[str] = []
        try:
            uri = f"file:{hist_db.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                cur = await db.execute(
                    "SELECT content FROM platform_message_history "
                    "WHERE sender_id = ? ORDER BY rowid DESC LIMIT ?",
                    (bot_qq, max(50, limit)),
                )
                for r in await cur.fetchall():
                    try:
                        arr = json.loads(r[0] or "[]")
                    except Exception:
                        continue
                    if not isinstance(arr, list):
                        continue
                    for seg in arr:
                        if isinstance(seg, dict) and seg.get("type") == "text":
                            t = str((seg.get("data") or {}).get("text") or "").strip()
                            if t:
                                out.append(t)
        except Exception as e:
            logger.debug(f"[hlp] 读消息历史失败: {e!r}")
        return out

    async def _texts_by_sender(self, sender_id: str, limit: int = 200) -> list[str]:
        """某个人说过的话（用于言语趋同）。"""
        hist_db = self._find_history_db()
        if not hist_db or not sender_id:
            return []
        out: list[str] = []
        try:
            uri = f"file:{hist_db.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                cur = await db.execute(
                    "SELECT content FROM platform_message_history WHERE sender_id = ? "
                    "ORDER BY rowid DESC LIMIT ?",
                    (str(sender_id), max(20, limit)),
                )
                for r in await cur.fetchall():
                    try:
                        arr = json.loads(r[0] or "[]")
                    except Exception:
                        continue
                    if not isinstance(arr, list):
                        continue
                    for seg in arr:
                        if isinstance(seg, dict) and seg.get("type") == "text":
                            t = str((seg.get("data") or {}).get("text") or "").strip()
                            if t:
                                out.append(t)
        except Exception as e:
            logger.debug(f"[hlp] 读某人消息失败: {e!r}")
        return out

    async def _update_adapt(self) -> None:
        """言语趋同：只学主人 + 评价与态度双高的人；AI 不学。"""
        if self.store is None:
            return
        if not bool(self.conf.get("adapt_enabled", True)):
            return
        try:
            last = float(await self.store.get_state("last_adapt_at", "0") or 0)
            if last and (time.time() - last) < 7 * 86400:
                return
            my_texts = await self._load_utterances(300)
            mine = adapt_mod.style_vector(my_texts)
            if not mine:
                return
            owner_qq = str(self.conf.get("owner_qq") or "").strip()
            ai_qqs = {x.strip() for x in str(self.conf.get("ai_qqs") or "").split(",") if x.strip()}
            ai_names = {x.strip() for x in str(self.conf.get("ai_names") or "").split(",") if x.strip()}
            ratings = await self.store.all_ratings()
            n = 0
            for r in ratings:
                key = str(r.get("person_key") or "")
                name = str(r.get("name") or "")
                if not key:
                    continue
                if adapt_mod.is_ai(key, name, ai_qqs, ai_names):
                    continue
                aff = float(r.get("affection") or 50)
                att = float(r.get("attitude") or 50)
                is_owner = bool(owner_qq) and key == owner_qq
                if not is_owner and not (aff >= 65 and att >= 60):
                    continue
                theirs = adapt_mod.style_vector(await self._texts_by_sender(key, 200))
                if not theirs:
                    continue
                intimacy = adapt_mod.intimacy_of(aff, att)
                existing = await self.store.get_adapt(key)
                base = mine
                if existing:
                    try:
                        base = json.loads(existing.get("vector") or "{}") or mine
                    except Exception:
                        base = mine
                new = adapt_mod.converge(base, theirs, intimacy=intimacy)
                await self.store.save_adapt(key, name, new, intimacy)
                n += 1
            await self.store.set_state("last_adapt_at", str(time.time()))
            if n:
                logger.info(f"[hlp] 言语趋同更新 {n} 人")
        except Exception as e:
            logger.debug(f"[hlp] 言语趋同失败: {e!r}")

    async def _scan_events(self) -> None:
        """扫新记忆里的事件（吵架/和好/关心/被夸/承诺），累积成性格偏移。"""
        if not self.memory_db or self.store is None:
            return
        if not bool(self.conf.get("event_drive_enabled", True)):
            return
        try:
            last = int(await self.store.get_state("last_event_scan_id", "0") or 0)
            uri = f"file:{self.memory_db.replace(os.sep, '/')}?mode=ro"
            # 第一次扫描：只把游标推到当前最大，不把历史事件一次性算进来
            if last <= 0:
                async with aiosqlite.connect(uri, uri=True) as db:
                    cur = await db.execute("SELECT MAX(id) FROM atoms")
                    row = await cur.fetchone()
                max_id = int((row or [0])[0] or 0)
                await self.store.set_state("last_event_scan_id", str(max_id))
                logger.info(f"[hlp] 事件扫描从当前最大 id {max_id} 开始，不回溯历史")
                return
            async with aiosqlite.connect(uri, uri=True) as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute(
                    "SELECT id, content, nature FROM atoms WHERE id > ? "
                    "AND status IN ('active','candidate') ORDER BY id ASC LIMIT 500",
                    (last,),
                )
                rows = await cur.fetchall()
            if not rows:
                return
            try:
                acc = json.loads(await self.store.get_state("pending_nudges", "{}") or "{}")
            except Exception:
                acc = {}
            n = 0
            for r in rows:
                kind = events_mod.detect_event(str(r["content"] or ""), str(r["nature"] or ""))
                if kind:
                    acc = events_mod.merge_nudges(acc, events_mod.nudges_for(kind))
                    n += 1
            if n:
                await self.store.set_state("pending_nudges", json.dumps(acc, ensure_ascii=False))
            await self.store.set_state(
                "last_event_scan_id", str(max(int(r["id"]) for r in rows))
            )
            if n:
                logger.info(f"[hlp] 记下 {n} 个事件，性格偏移待并入：{acc}")
        except Exception as e:
            logger.debug(f"[hlp] 事件扫描失败: {e!r}")

    async def _maybe_promote_shadow(self) -> None:
        """影子模式：够时间就转正。"""
        if self.store is None:
            return
        try:
            sv = int(await self.store.get_state("shadow_version", "0") or 0)
            if not sv:
                return
            since = float(await self.store.get_state("shadow_since", "0") or 0)
            hours = float(self.conf.get("shadow_hours", 48) or 48)
            if since and (time.time() - since) < hours * 3600:
                return
            await self._promote_shadow()
        except Exception as e:
            logger.debug(f"[hlp] 影子转正检查失败: {e!r}")

    async def _promote_shadow(self) -> int | None:
        if self.store is None:
            return None
        sv = int(await self.store.get_state("shadow_version", "0") or 0)
        if not sv:
            return None
        p = await self.store.get_version(sv)
        if p is None:
            return None
        self.current = p
        await self.store.set_state("shadow_version", "")
        await self.store.set_state("shadow_since", "")
        logger.info(f"[hlp] 影子版 v{sv} 转正")
        return sv

    async def _restore_version(self, version: int) -> int | None:
        """回滚：把某一版的内容重新存成最新版（可追溯，不删历史）。"""
        if self.store is None:
            return None
        old = await self.store.get_version(int(version))
        if old is None:
            return None
        new_v = await self.store.save(
            old,
            reason=f"回滚到 v{version}",
            changed_by="rollback",
        )
        await self._prune_snapshots()
        self.current = await self.store.latest()
        return new_v

    async def _change_summary(self, limit: int = 8) -> str:
        """最近的变化摘要（给 /人格 摘要 用）。"""
        if self.store is None:
            return "人格库还没准备好。"
        evs = await self.store.events(limit=limit)
        if not evs:
            return "还没有变化记录。"
        lines = ["最近变的："]
        for e in evs[:limit]:
            lines.append(
                f"v{e['version']} · {e['dimension']}：{str(e['old_value'])[:40]} → {str(e['new_value'])[:40]}"
            )
        return "\n".join(lines)

    def _find_history_db(self) -> str | None:
        """AstrBot 主库（有 platform_message_history）。"""
        cands = []
        # data_v4.db 在 AstrBot 的 data/ 下，和自己的 plugin_data 同级
        try:
            cands.append(
                os.path.join(os.path.dirname(self._plugin_data_dir()), "data_v4.db")
            )
        except Exception:
            pass
        try:
            here = os.path.abspath(__file__)
            for _ in range(6):
                here = os.path.dirname(here)
                cands.append(os.path.join(here, "data", "data_v4.db"))
        except Exception:
            pass
        cands.append(os.path.join(os.getcwd(), "data", "data_v4.db"))
        for p in cands:
            if os.path.isfile(p):
                return p
        return None

    def _find_people_db(self) -> str | None:
        """human-like memory 的人库（有 relations.tone）。"""
        explicit = str(self.conf.get("people_db_path") or "").strip()
        if explicit and os.path.isfile(explicit):
            return explicit
        # 和 memory.db 同目录
        mdb = self._find_memory_db()
        if mdb:
            p = os.path.join(os.path.dirname(mdb), "people.db")
            if os.path.isfile(p):
                return p
        return None

    async def _load_people(self, limit: int = 40) -> list[dict]:
        """读人库：「我」对每个人是什么底色——依恋层级要按人判，得有这个。"""
        pdb = self._find_people_db()
        if not pdb:
            return []
        out: list[dict] = []
        try:
            uri = f"file:{pdb.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute(
                    "SELECT r.b_id, r.rel_type, r.tone, r.confidence, "
                    "  (SELECT value FROM person_tags t WHERE t.person_id = r.b_id "
                    "   AND t.kind IN ('real_name','nickname','alias') "
                    "   AND t.value NOT GLOB '[0-9]*' "
                    "   ORDER BY CASE t.kind WHEN 'real_name' THEN 0 "
                    "            WHEN 'nickname' THEN 1 ELSE 2 END LIMIT 1) AS name "
                    "FROM relations r WHERE r.a_id = 'me' AND r.to_ts IS NULL "
                    "ORDER BY r.updated_at DESC LIMIT ?",
                    (max(5, limit),),
                )
                for r in await cur.fetchall():
                    name = str(r["name"] or r["b_id"] or "").strip()
                    if not name:
                        continue
                    out.append(
                        {
                            "name": name,
                            "person_id": str(r["b_id"] or ""),
                            "rel_type": str(r["rel_type"] or ""),
                            "tone": str(r["tone"] or ""),
                            "cooccur": 0,
                        }
                    )
        except Exception as e:
            logger.debug(f"[hlp] 读人库失败: {e!r}")
        return out

    async def _count_cooccur(self) -> dict[tuple[str, str], int]:
        """统计两个人同框出现几次——依恋层级光看底色不够，还得看互动频次。"""
        if not self.memory_db:
            return {}
        out: dict[tuple[str, str], int] = {}
        try:
            uri = f"file:{self.memory_db.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                cur = await db.execute(
                    "SELECT person_ids FROM atoms WHERE layer='other_to_other' "
                    "AND COALESCE(person_ids,'[]') != '[]'"
                )
                for r in await cur.fetchall():
                    try:
                        pids = json.loads(r[0] or "[]")
                    except Exception:
                        continue
                    uniq = sorted({str(p) for p in pids if p and str(p) != "me"})
                    for i in range(len(uniq)):
                        for j in range(i + 1, len(uniq)):
                            key = (uniq[i], uniq[j])
                            out[key] = out.get(key, 0) + 1
        except Exception as e:
            logger.debug(f"[hlp] 同框统计失败: {e!r}")
        return out

    def _format_people(self, people: list[dict]) -> str:
        if not people:
            return "（人库没读到，依恋层级只能按记忆里的名字推）"
        rows = []
        for p in people:
            tone = f" · 我对他的底色：{p['tone']}" if p.get("tone") else ""
            rt = f"（{p['rel_type']}）" if p.get("rel_type") else ""
            co = int(p.get("cooccur") or 0)
            co_s = f" · 同框 {co} 次" if co >= 3 else ""
            rows.append(f"- {p['name']}{rt}{tone}{co_s}")
        return "\n".join(rows)

    def _format_atoms(self, atoms: list[dict]) -> str:
        rows = []
        for a in atoms[: int(self.conf.get("source_atoms", 120) or 120)]:
            c = str(a.get("content") or "").strip()
            if not c:
                continue
            who = str(a.get("who_name") or "").strip()
            nature = str(a.get("nature") or "").strip()
            reason = str(a.get("nature_reason") or "").strip()
            ev = str(a.get("evidence") or "").strip()
            imp = float(a.get("importance") or 0)
            ev_tag = f"{ev}·" if ev else ""
            tag = f"[{ev_tag}{nature}|{imp:.1f}]" if nature else f"[{ev_tag}{imp:.1f}]"
            # 带上 memory 已经判过的依据——模型编不出这个
            why = f"（判据：{reason[:40]}）" if reason else ""
            rows.append(f"- {tag} {who + '：' if who else ''}{c[:160]}{why}")
        return "\n".join(rows) or "（没有可用的记忆）"

    def _provider(self):
        pid = str(self.conf.get("provider_id") or "").strip()
        try:
            if pid:
                mgr = getattr(self.context, "provider_manager", None)
                if mgr is not None:
                    for p in getattr(mgr, "providers", []) or []:
                        if getattr(p, "provider_id", "") == pid or getattr(p, "id", "") == pid:
                            return p
            return self.context.get_using_provider()
        except Exception:
            return None

    # ---------- 工具 ----------

    @filter.llm_tool(name="my_drives")
    async def my_drives(self, event: AstrMessageEvent):
        '''看看自己现在被什么推着（内驱/外驱）。主人问「你最近想干嘛」「你在意什么」时用。'''
        data = await self._drives()
        if not data:
            return "现在没什么特别想做的。"
        lines = []
        for scope, label in (("internal", "内驱"), ("external", "外驱")):
            for d in (data.get(scope) or [])[:3]:
                lines.append(
                    f"{label}·{d.get('name')}（{float(d.get('weight') or 0):.2f}）："
                    f"{d.get('reason') or ''}"
                    + (f"→ 想弄明白：{d.get('wants')}" if d.get("wants") else "")
                )
        return "我现在被这些推着：\n" + "\n".join(lines) if lines else "暂时没有。"

    @filter.llm_tool(name="who_am_i")
    async def who_am_i(self, event: AstrMessageEvent):
        '''主人问「你是谁 / 你觉得自己是什么样的人 / 你最近有什么变化」时用。

        返回你对自己的人格认知（特质、在意的东西、说话方式、自我叙事）。
        '''
        p = self.current
        if p is None and self.store is not None:
            p = await self.store.latest()
            self.current = p
        return build_self_report(p)

    @filter.llm_tool(name="reflect_on_myself")
    async def reflect_on_myself(self, event: AstrMessageEvent, hint: str = ""):
        '''主动反思一次，可能让你的人格画像更新。主人说「你想想自己」时用。

        Args:
            hint(string): 想反思的方向（比如「最近是不是太黏人了」），可空
        '''
        if self.store is None:
            return "人格库还没准备好。"
        v = await self._safe_evolve(reason=(hint or "主动反思")[:80])
        if v is None:
            return "想了想，还是原来那样——没有足够的新经历让我变。"
        p = self.current
        return f"想过了。现在是第 {v} 版：{build_self_report(p)[:400]}"

    # ---------- 命令 ----------

    @filter.command_group("人格")
    def persona_cmd(self):
        pass

    @filter.command("status", alias={"状态"})
    async def cmd_status(self, event: AstrMessageEvent):
        p = self.current or (await self.store.latest() if self.store else None)
        if p is None:
            yield event.plain_result("还没有人格画像。说 /人格 evolve 让我想一次。")
            return
        lines = [f"人格 第 {p.version} 版（基于 {p.total_atoms} 条记忆）", ""]
        t = p.traits
        lines.append(
            f"开放 {t.openness} / 尽责 {t.conscientiousness} / 外向 {t.extraversion} / "
            f"宜人 {t.agreeableness} / 神经质 {t.neuroticism}"
        )
        if p.adaptations.values:
            lines.append("在意：" + "、".join(p.adaptations.values))
        if p.adaptations.attachment_style:
            lines.append("依恋：" + p.adaptations.attachment_style)
        if p.voice.sentence_style:
            lines.append("说话：" + p.voice.sentence_style)
        if p.narrative:
            lines.append("")
            lines.append(p.narrative)
        yield event.plain_result("\n".join(lines))

    @filter.command("学说法", alias={"学说话"})
    async def cmd_learn_style(self, event: AstrMessageEvent):
        rules = await self._sync_persona()
        if not rules:
            yield event.plain_result("这次没学到，样本不够或者模型没给规则。")
            return
        yield event.plain_result("学了几条：" + "；".join(rules[:6]))

    @filter.command("evolve", alias={"演化", "想一次"})
    async def cmd_evolve(self, event: AstrMessageEvent):
        yield event.plain_result("让我想想我是谁…")
        v = await self._safe_evolve("主人让我想一次")
        if v is None:
            yield event.plain_result("想过了，但没变——证据还不够。")
            return
        yield event.plain_result(f"想完了，现在是第 {v} 版。用 /人格 status 看。")

    @filter.command("why", alias={"为什么", "原因"})
    async def cmd_why(self, event: AstrMessageEvent, version: int = 0):
        '''查「我是怎么变成现在这样的」——每个维度变了什么、被哪几条记忆推的。'''
        if self.store is None:
            yield event.plain_result("人格库还没准备好。")
            return
        evs = await self.store.events(limit=40)
        if not evs:
            yield event.plain_result("还没有变化记录（只有第 1 版时不产生变化）。")
            return
        want = int(version or 0)
        rows = [e for e in evs if not want or int(e["version"]) == want]
        if not rows:
            yield event.plain_result(f"第 {want} 版没有变化记录。")
            return
        lines = ["我是怎么变的："]
        for e in rows[:12]:
            v = e["version"]
            dim = e["dimension"]
            lines.append(f"\nv{v} · {dim}")
            lines.append(f"  从：{str(e['old_value'])[:60]}")
            lines.append(f"  到：{str(e['new_value'])[:60]}")
            why_txt = str(e.get("reason") or "").strip()
            if why_txt:
                lines.append(f"  为什么：{why_txt[:80]}")
            try:
                ids = json.loads(e.get("trigger_atom_ids") or "[]")
            except Exception:
                ids = []
            if ids:
                lines.append(f"  推我的记忆：{ids[:8]}")
        yield event.plain_result("\n".join(lines))

    @filter.command("history", alias={"历史"})
    async def cmd_history(self, event: AstrMessageEvent):
        if self.store is None:
            yield event.plain_result("人格库还没准备好。")
            return
        rows = await self.store.history(limit=12)
        if not rows:
            yield event.plain_result("还没有历史版本。")
            return
        lines = ["人格变化历史："]
        for r in rows:
            ts = time.strftime("%m-%d %H:%M", time.localtime(float(r["created_at"] or 0)))
            lines.append(
                f"  v{r['version']} · {ts} · {r['total_atoms']} 条记忆 · {r['reason'] or '—'}"
            )
        yield event.plain_result("\n".join(lines))


    @filter.command("摘要", alias={"summary"})
    async def cmd_summary(self, event: AstrMessageEvent):
        """最近这几版她变了什么。"""
        yield event.plain_result(await self._change_summary())

    @filter.command("回滚", alias={"rollback"})
    async def cmd_rollback(self, event: AstrMessageEvent, version: int = 0):
        """回滚到某一版（存成新的最新版，历史不丢）。"""
        if not version:
            yield event.plain_result("用法：/人格 回滚 版本号（用 /人格 history 看）")
            return
        v = await self._restore_version(int(version))
        if v is None:
            yield event.plain_result(f"第 {version} 版不存在。")
            return
        yield event.plain_result(f"已回滚到 v{version}，现在是 v{v}。")

    @filter.command("转正", alias={"promote"})
    async def cmd_promote(self, event: AstrMessageEvent):
        """把影子版转正。"""
        v = await self._promote_shadow()
        if v is None:
            yield event.plain_result("没有待转正的影子版。")
            return
        yield event.plain_result(f"影子版 v{v} 已转正。")

    @filter.command("统一", alias={"unify", "unified"})
    async def cmd_unify(self, event: AstrMessageEvent):
        '''报一遍三层（设定/成长/心情）各自现在是什么、有没有打架的地方。'''
        p = self.current or (await self.store.latest() if self.store else None)

        static = await self._read_static_persona(event)
        set_block = static[:500] if static else "（没读到静态人设）"
        grow_block = self._growth_summary(p)
        mood_block = self._mood_status()

        head = (
            "【设定层（人设里写的，你是谁）】\n" + set_block + "\n\n"
            "【成长层（从记忆里长出来的）】\n" + grow_block + "\n\n"
            "【心情层】\n" + mood_block
        )
        yield event.plain_result(head)
        yield event.plain_result("让我看看这几层有没有打架…")
        verdict = await self._detect_conflicts(static, grow_block)
        yield event.plain_result("【打架检测】\n" + verdict)

    # ---------- 统一命令的辅助 ----------

    async def _read_static_persona(self, event: AstrMessageEvent) -> str:
        """读静态人设（AstrBot 的 persona 层）。"""
        try:
            pm = getattr(self.context, "persona_manager", None)
            if pm is None:
                return ""
            persona = await pm.get_default_persona_v3(str(event.unified_msg_origin or ""))
            if isinstance(persona, dict):
                return str(persona.get("prompt") or "")
            return str(getattr(persona, "prompt", "") or "")
        except Exception as e:
            logger.debug(f"[hlp] 读静态人设失败: {e!r}")
            return ""

    def _mood_status(self) -> str:
        """心情层状态。fish_heart 关着就不去读它内部状态。"""
        try:
            meta = self.context.get_registered_star("astrbot_plugin_fish_heart")
            on = bool(meta and getattr(meta, "activated", False))
        except Exception:
            on = False
        return "已启用（用 /心 status 看此刻心情）" if on else "未启用（fish_heart 关着）"

    def _growth_summary(self, p) -> str:
        if p is None:
            return "还没有人格画像。"
        t = p.traits
        lines = [
            f"第 {p.version} 版（基于 {p.total_atoms} 条记忆）",
            f"大五：开放 {t.openness} / 尽责 {t.conscientiousness} / 外向 {t.extraversion} "
            f"/ 宜人 {t.agreeableness} / 神经质 {t.neuroticism}",
        ]
        if p.voice.sentence_style:
            lines.append("说话：" + p.voice.sentence_style)
        if p.adaptations.values:
            lines.append("在意：" + "、".join(p.adaptations.values[:3]))
        if p.narrative:
            lines.append("叙事：" + p.narrative[:120])
        return "\n".join(lines)

    async def _detect_conflicts(self, static: str, growth: str) -> str:
        if not static:
            return "没读到设定层，先确认人设里有内容。"
        if not growth or growth == "还没有人格画像。":
            return "成长层还没长出来，先 /人格 evolve 归纳一次。"
        provider = self._provider()
        if provider is None:
            return "没接上对话模型，没法判断。"
        try:
            resp = await provider.text_chat(
                prompt=(
                    "下面是一个 AI 角色的两层人格，判断它们有没有「打架」（性格上互相矛盾）的地方。\n\n"
                    "【设定层（人设里写的，她「应该」是什么样）】\n" + static[:1500] + "\n\n"
                    "【成长层（从记忆里长出来的，她「实际」是什么样）】\n" + growth + "\n\n"
                    "只找真正矛盾的性格点（比如人设说「话多」但成长层外向很低；"
                    "人设说「爱怼人」但宜人很高）。没明显矛盾就说没明显矛盾。"
                    "用两三句话说人话，别列 JSON，别复述全文。"
                ),
                contexts=[],
            )
            text = str(getattr(resp, "completion_text", "") or "").strip()
            return text or "（没想出来）"
        except Exception as e:
            logger.debug(f"[hlp] 打架检测失败: {e!r}")
            return "打架检测没做成。"


    @filter.command("评价", alias={"rating"})
    async def cmd_rating(self, event: AstrMessageEvent, name: str = ""):
        '''看「我」对某人的两维评价（好感 / 态度）。不带名字就列全部。'''
        if self.store is None:
            yield event.plain_result("人格库还没准备好。")
            return
        name = str(name or "").strip()
        if name:
            r = await self.store.find_rating(name)
            if not r:
                yield event.plain_result(f"还没对「{name}」形成评价。")
                return
            disp = str(r.get("name") or r.get("person_key") or name)
            lines = [f"「{disp}」的评价：", f"好感 {int(r['affection'])} / 态度 {int(r['attitude'])}"]
            note = str(r.get("note") or "").strip()
            if note:
                lines.append("备注：" + note)
            yield event.plain_result("\n".join(lines))
            return
        rows = await self.store.all_ratings()
        if not rows:
            yield event.plain_result("还没对任何人形成评价。")
            return
        lines = ["我对这些人的评价："]
        for r in rows[:15]:
            disp = str(r.get("name") or r.get("person_key") or "?")
            lines.append(f"  {disp}：好感 {int(r['affection'])} / 态度 {int(r['attitude'])}")
        yield event.plain_result("\n".join(lines))


__all__ = ["HumanLikePersonality"]
