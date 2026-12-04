"""主动发言的运行层：挂在人格插件上跑。

动机判断在 core/initiative.py（纯函数），这里负责取数据、截图、问模型、发消息。
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import sqlite3
import sys
import time

from astrbot.api import logger

from . import initiative as core


class InitiativeRunner:
    def __init__(self, plugin) -> None:
        self.p = plugin
        self.state_path = os.path.join(plugin._plugin_data_dir(), "initiative_state.json")

    # ---------- 配置 ----------

    def _cfg(self, key: str, default):
        raw = self.p.conf.get(key, default)
        return default if raw is None else raw

    def _int(self, key: str, default: int) -> int:
        try:
            return int(self._cfg(key, default) or default)
        except (TypeError, ValueError):
            return default

    def _float(self, key: str, default: float) -> float:
        try:
            return float(self._cfg(key, default) or default)
        except (TypeError, ValueError):
            return default

    @property
    def enabled(self) -> bool:
        return bool(self._cfg("initiative_enabled", True))

    # ---------- 状态 ----------

    def _load_state(self) -> dict:
        try:
            if os.path.isfile(self.state_path):
                with open(self.state_path, "r", encoding="utf-8") as f:
                    return json.load(f)
        except Exception:
            pass
        return {}

    def _save_state(self, state: dict) -> None:
        try:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            with open(self.state_path, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.debug(f"[hlp] 存主动发言状态失败: {e!r}")

    # ---------- 取素材 ----------

    def _mem_db(self) -> str:
        return str(getattr(self.p, "memory_db", "") or "")

    def _per_db(self) -> str:
        return str(getattr(self.p, "db_path", "") or "")

    def _ro(self, path: str):
        return sqlite3.connect(f"file:{path.replace(os.sep, '/')}?mode=ro", uri=True)

    def _recent(self, limit: int = 8) -> str:
        path = self._mem_db()
        if not path or not os.path.isfile(path):
            return ""
        try:
            con = self._ro(path)
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT content, create_time FROM atoms WHERE status='active' "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            con.close()
        except Exception:
            return ""
        out = []
        for r in rows:
            t = time.strftime("%m-%d", time.localtime(r["create_time"] or 0))
            out.append(f"- [{t}] {str(r['content'])[:70]}")
        return "\n".join(out)

    def _spark(self) -> str:
        path = self._mem_db()
        if not path or not os.path.isfile(path):
            return ""
        try:
            con = self._ro(path)
            row = con.execute(
                "SELECT a.content FROM activations ac JOIN atoms a ON a.id = ac.atom_id "
                "WHERE ac.enabled = 1 AND a.status = 'active' "
                "ORDER BY ac.spark DESC, RANDOM() LIMIT 1"
            ).fetchone()
            con.close()
            return str(row[0])[:80] if row else ""
        except Exception:
            return ""

    def _idle_hours(self) -> float:
        path = self._mem_db()
        if not path or not os.path.isfile(path):
            return 999.0
        try:
            con = self._ro(path)
            row = con.execute("SELECT MAX(create_time) FROM atoms").fetchone()
            con.close()
            ts = float((row or [0])[0] or 0)
            if ts <= 0:
                return 999.0
            return max(0.0, (time.time() - ts) / 3600.0)
        except Exception:
            return 999.0

    def _mood_valence(self) -> float:
        path = self._per_db()
        if not path or not os.path.isfile(path):
            return 0.0
        try:
            con = self._ro(path)
            row = con.execute(
                "SELECT valence FROM mood_history ORDER BY at DESC LIMIT 1"
            ).fetchone()
            con.close()
            return float((row or [0])[0] or 0.0)
        except Exception:
            return 0.0

    def _platform(self) -> str:
        """从配置或最近一次会话推平台 ID。"""
        p = str(self._cfg("initiative_platform", "") or "").strip()
        if p:
            return p
        ev = getattr(self.p, "_last_event", None)
        umo = str(getattr(ev, "unified_msg_origin", "") or "")
        if ":" in umo:
            return umo.split(":", 1)[0]
        return ""

    def _hours_since_owner(self) -> float:
        owner = str(self._cfg("initiative_owner_name", "") or "").strip()
        if not owner:
            return 0.0
        path = self._mem_db()
        if not path or not os.path.isfile(path):
            return 999.0
        try:
            con = self._ro(path)
            row = con.execute(
                "SELECT MAX(create_time) FROM atoms WHERE content LIKE ?",
                (f"%{owner}%",),
            ).fetchone()
            con.close()
            ts = float((row or [0])[0] or 0)
            if ts <= 0:
                return 999.0
            return max(0.0, (time.time() - ts) / 3600.0)
        except Exception:
            return 999.0

    def _has_unfinished(self) -> bool:
        p = getattr(self.p, "current", None)
        try:
            g = getattr(p, "gestalt", None)
            items = getattr(g, "unfinished", None) or []
            return bool(items)
        except Exception:
            return False

    def _has_curiosity(self) -> bool:
        path = self._mem_db()
        if not path or not os.path.isfile(path):
            return False
        try:
            con = self._ro(path)
            row = con.execute(
                "SELECT COUNT(*) FROM atoms WHERE status='active' AND nature='question' "
                "AND create_time > ?",
                (time.time() - 86400,),
            ).fetchone()
            con.close()
            return int((row or [0])[0] or 0) > 0
        except Exception:
            return False

    def _task_done_recent(self) -> bool:
        path = self._mem_db()
        if not path or not os.path.isfile(path):
            return False
        try:
            con = self._ro(path)
            row = con.execute(
                "SELECT COUNT(*) FROM atoms WHERE create_time > ? AND ("
                "content LIKE '%做完了%' OR content LIKE '%弄好了%' OR "
                "content LIKE '%搞定了%' OR content LIKE '%跑通了%' OR "
                "content LIKE '%完成了%')",
                (time.time() - 5400,),
            ).fetchone()
            con.close()
            return int((row or [0])[0] or 0) > 0
        except Exception:
            return False

    # ---------- 屏幕 ----------

    def _vision_provider(self):
        want = str(self._cfg("initiative_vision_provider_id", "") or "").strip()
        try:
            mgr = getattr(self.p.context, "provider_manager", None)
            providers = list(getattr(mgr, "providers", []) or []) if mgr else []
        except Exception:
            providers = []
        if want:
            for prov in providers:
                cfg = getattr(prov, "provider_config", {}) or {}
                if str(cfg.get("id") or "") == want:
                    return prov
            return None
        for prov in providers:
            cfg = getattr(prov, "provider_config", {}) or {}
            if "image" in (cfg.get("modalities") or []):
                return prov
        return None

    async def _peek_screen(self) -> str:
        if not bool(self._cfg("initiative_screen_peek", True)):
            return ""
        provider = self._vision_provider()
        if provider is None:
            return ""
        path = ""
        try:
            from PIL import ImageGrab

            img = ImageGrab.grab(all_screens=False)
            if img.mode != "RGB":
                img = img.convert("RGB")
            w, h = img.size
            if w > 1280:
                img = img.resize((1280, max(1, round(h * 1280 / w))))
            data_dir = self.p._plugin_data_dir()
            os.makedirs(data_dir, exist_ok=True)
            path = os.path.join(data_dir, f"peek-{int(time.time())}.jpg")
            img.save(path, "JPEG", quality=70, optimize=True)
        except Exception as e:
            logger.debug(f"[hlp] 截图失败: {e!r}")
            return ""
        try:
            resp = await asyncio.wait_for(
                provider.text_chat(
                    prompt="用一句话说屏幕上的人在干什么（别猜身份、别评价）。看不出来就说看不清。",
                    contexts=[],
                    image_urls=[path],
                ),
                timeout=45,
            )
            return str(getattr(resp, "completion_text", "") or "").strip()[:150]
        except Exception as e:
            logger.debug(f"[hlp] 看屏幕失败: {e!r}")
            return ""
        finally:
            try:
                if path and os.path.isfile(path):
                    os.remove(path)
            except Exception:
                pass

    # ---------- 主循环 ----------

    async def loop(self) -> None:
        await asyncio.sleep(random.uniform(60, 180))
        while True:
            try:
                if self.enabled:
                    await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"[hlp] 主动发言出错: {e!r}")
            wait = max(60, self._int("initiative_check_minutes", 10) * 60)
            await asyncio.sleep(wait + random.uniform(-30, 30))

    async def tick(self) -> None:
        now = time.time()
        state = self._load_state()

        idle_min = self._int("initiative_idle_minutes", 25)
        if idle_min > 0 and self._idle_hours() * 60 < idle_min:
            logger.debug("[hlp] 刚有人说话，不插嘴")
            return

        ok, why = core.should_speak(
            state,
            now,
            quiet_hours=str(self._cfg("initiative_quiet_hours", "1-8") or "1-8"),
            min_interval_minutes=self._int("initiative_min_interval_minutes", 120),
            max_per_day=self._int("initiative_max_per_day", 4),
            probability=self._float("initiative_probability", 0.5),
        )
        if not ok:
            logger.debug(f"[hlp] 主动发言跳过：{why}")
            return

        provider = self.p._provider()
        if provider is None:
            return

        facts = {
            "mood_valence": self._mood_valence(),
            "idle_hours": self._idle_hours(),
            "hours_since_owner": self._hours_since_owner(),
            "has_unfinished": self._has_unfinished(),
            "has_curiosity": self._has_curiosity(),
            "task_done_recent": self._task_done_recent(),
        }
        motive = core.pick_motive(facts)

        screen = await self._peek_screen()
        if (
            screen
            and bool(self._cfg("initiative_busy_skip", True))
            and core.is_busy_screen(screen)
            and motive.get("key") not in ("task_done", "miss")
        ):
            logger.debug(f"[hlp] 他在忙（{screen[:30]}），不打扰")
            return

        try:
            persona = await self._persona()
        except Exception:
            persona = ""
        try:
            drives = core.format_drives(await self.p._drives())
        except Exception:
            drives = ""
        hour = int(time.localtime(now).tm_hour)
        prompt = core.build_prompt(
            persona=persona,
            recent=self._recent(8),
            spark=self._spark(),
            drives=drives,
            hour=hour,
            quiet=core.in_quiet_hours(
                hour, str(self._cfg("initiative_quiet_hours", "1-8") or "1-8")
            ),
            motive=motive,
            screen=screen,
        )
        try:
            resp = await asyncio.wait_for(
                provider.text_chat(prompt=prompt, system_prompt=persona or None, contexts=[]),
                timeout=60,
            )
            raw = str(getattr(resp, "completion_text", "") or "")
        except Exception as e:
            logger.debug(f"[hlp] 主动发言生成失败: {e!r}")
            return

        decision = core.parse_decision(raw)
        if decision["action"] != "speak":
            logger.debug(f"[hlp] 这次不说：{decision.get('reason')}")
            return

        msg = self._deslop(decision["message"])
        msg = msg[: self._int("initiative_message_max_chars", 300)].strip()
        if not msg:
            return
        recent_msgs = [str(x) for x in (state.get("recent_msgs") or [])]
        if msg in recent_msgs[-5:]:
            return

        if bool(self._cfg("initiative_dry_run", False)):
            logger.info(f"[hlp] 主动发言干跑：{msg[:60]}")
        else:
            await self._send(msg)

        state["last_spoke_at"] = now
        state["day"] = core.day_key(now)
        state["today"] = core.today_count(state, now) + 1
        state["last_reason"] = decision.get("reason") or ""
        state["last_motive"] = motive.get("key") or ""
        state["last_screen"] = screen[:100]
        recent_msgs.append(msg[:200])
        state["recent_msgs"] = recent_msgs[-10:]
        self._save_state(state)
        logger.info(
            f"[hlp] 主动开口（{motive.get('label')}｜屏幕：{screen[:16]}）：{msg[:40]}"
        )

    async def _persona(self) -> str:
        pid = str(self._cfg("persona_id", "") or "").strip()
        try:
            mgr = getattr(self.p.context, "persona_manager", None)
            if mgr is None:
                return ""
            if pid:
                p = await mgr.get_persona(pid)
                return str(getattr(p, "system_prompt", "") or "")
            p = await mgr.get_default_persona_v3()
            return str(p.get("prompt") or "") if isinstance(p, dict) else ""
        except Exception as e:
            logger.debug(f"[hlp] 取人设失败: {e!r}")
            return ""

    def _deslop(self, text: str) -> str:
        try:
            from .deslop import deslop

            return deslop(text)
        except Exception:
            return text

    async def _send(self, msg: str) -> bool:
        group = str(self._cfg("initiative_group_id", "") or "").strip()
        platform = self._platform()
        if not platform:
            logger.warning("[hlp] 推不出平台 ID（还没见过消息），这次不发")
            return False
        if group:
            session = f"{platform}:GroupMessage:{group}"
        else:
            qq = str(self._cfg("initiative_target_qq", "") or "").strip()
            if not qq:
                logger.warning("[hlp] 没配 initiative_target_qq")
                return False
            session = f"{platform}:FriendMessage:{qq}"
        try:
            from astrbot.api.event import MessageChain
            from astrbot.api.message_components import Plain

            ok = await self.p.context.send_message(session, MessageChain([Plain(text=msg)]))
            logger.info(f"[hlp] 主动发言（{'成功' if ok else '失败'}）：{msg[:40]}")
            return bool(ok)
        except Exception as e:
            logger.warning(f"[hlp] 主动发言发送失败: {e!r}")
            return False
