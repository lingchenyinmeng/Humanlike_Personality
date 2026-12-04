"""人格面板后端 API。

页面在 views/dashboard/，通过 AstrBot 的 plugin view 机制加载；
调这里的接口拿数据。路由前缀 /Humanlike_Personality/page
"""
from __future__ import annotations

import time
from typing import Any

from astrbot.api import logger
from astrbot.api.web import json_response, request

PLUGIN_NAME = "Humanlike_Personality"
PAGE_API_PREFIX = f"/{PLUGIN_NAME}/page"


def _fmt_ts(ts: Any) -> str:
    try:
        t = float(ts or 0)
    except (TypeError, ValueError):
        return "-"
    if t <= 0:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


class PageApi:
    def __init__(self, plugin) -> None:
        self.plugin = plugin

    def register_routes(self) -> None:
        register = self.plugin.context.register_web_api
        register(f"{PAGE_API_PREFIX}/overview", self.overview, ["GET"], "HLP overview")
        register(f"{PAGE_API_PREFIX}/self", self.self_profile, ["GET"], "HLP self profile")
        register(f"{PAGE_API_PREFIX}/drives", self.drives, ["GET"], "HLP drives")
        register(
            f"{PAGE_API_PREFIX}/drives/refresh",
            self.refresh_drives,
            ["POST"],
            "HLP drives refresh",
        )
        register(f"{PAGE_API_PREFIX}/ratings", self.ratings, ["GET"], "HLP ratings")
        register(f"{PAGE_API_PREFIX}/history", self.history, ["GET"], "HLP history")

    # ---------- 接口 ----------

    async def overview(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        try:
            p = self.plugin.current or await store.latest()
            stats = await store.stats()
            data: dict[str, Any] = {"stats": stats}
            if p is None:
                data["personality"] = None
            else:
                data["personality"] = {
                    "version": p.version,
                    "created_text": _fmt_ts(p.created_at),
                    "reason": p.reason,
                    "changed_by": p.changed_by,
                    "source_atoms": p.source_atoms,
                    "total_atoms": p.total_atoms,
                    "traits": p.traits.to_dict(),
                    "adaptations": p.adaptations.to_dict(),
                    "narrative": p.narrative,
                    "voice": p.voice.to_dict() if hasattr(p.voice, "to_dict") else {},
                    "core": p.core.to_dict() if hasattr(p.core, "to_dict") else {},
                    "gestalt": p.gestalt.to_dict() if hasattr(p.gestalt, "to_dict") else {},
                    "schema": p.schema.to_dict() if hasattr(p.schema, "to_dict") else {},
                }
            data["drives"] = await store.get_drives()
            return json_response({"status": "ok", "data": data})
        except Exception as e:
            logger.warning(f"[hlp] 面板概览失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def self_profile(self):
        try:
            data = await self.plugin._self_profile()
            data = dict(data or {})
            try:
                store = getattr(self.plugin, "store", None)
                if store is not None:
                    data["conflicts"] = await store.unresolved_conflicts(5)
            except Exception:
                data["conflicts"] = []
            return json_response({"status": "ok", "data": data})
        except Exception as e:
            logger.warning(f"[hlp] 面板自我模型失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def drives(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        try:
            data = await self.plugin._drives()
            return json_response({"status": "ok", "data": data or {}})
        except Exception as e:
            logger.warning(f"[hlp] 面板驱动力失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def refresh_drives(self):
        try:
            data = await self.plugin._update_drives()
            return json_response(
                {"status": "ok", "data": data or {}, "message": "已重算"}
            )
        except Exception as e:
            logger.warning(f"[hlp] 重算驱动力失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def ratings(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        try:
            rows = await store.all_ratings()
            items = []
            for r in rows:
                items.append(
                    {
                        "name": r.get("name") or r.get("person_key") or "?",
                        "warmth": r.get("warmth"),
                        "trust": r.get("trust"),
                        "familiarity": r.get("familiarity"),
                        "note": r.get("note") or "",
                        "updated_text": _fmt_ts(r.get("updated_at")),
                    }
                )
            items.sort(key=lambda x: float(x.get("warmth") or 0), reverse=True)
            return json_response({"status": "ok", "data": {"items": items}})
        except Exception as e:
            logger.warning(f"[hlp] 面板评价失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def history(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        try:
            rows = await store.history(20)
            items = []
            for r in rows:
                items.append(
                    {
                        "version": r.get("version"),
                        "text": _fmt_ts(r.get("created_at")),
                        "reason": r.get("reason") or "",
                        "changed_by": r.get("changed_by") or "",
                    }
                )
            return json_response({"status": "ok", "data": {"items": items}})
        except Exception as e:
            logger.warning(f"[hlp] 面板历史失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)
