"""跨插件参数：别家插件可以调我的参数（比如人格插件调记忆的遗忘参数）。

存一份共享 SQLite：plugin_data/_shared/params.db
表 params(scope, key, value, updated_by, reason, updated_at)

参数先按各自配置的默认值跑，共享库里有值就覆盖；
类型和范围按 SPECS 校验，越界会被夹回去，不会把插件调崩。
"""
from __future__ import annotations

import json
import os
import time

import aiosqlite

SCOPE_MEMORY = "memory"
SCOPE_PERSONALITY = "personality"
SCOPE_LEARNING = "learning"

# 三个插件对外开放的参数（工具里也用这份做校验）
SPECS: dict[str, dict[str, dict]] = {
    SCOPE_MEMORY: {
        "inject_max_chars": {"type": "int", "min": 200, "max": 8000, "default": 1500,
                             "desc": "每轮记忆注入的字数上限"},
        "recall_top_k": {"type": "int", "min": 1, "max": 30, "default": 8,
                         "desc": "回忆时最多取几条"},
        "hot_memory_count": {"type": "int", "min": 0, "max": 10, "default": 3,
                             "desc": "每轮常驻热记忆条数"},
        "archive_keep_days": {"type": "int", "min": 7, "max": 3650, "default": 180,
                              "desc": "遗忘库保留天数"},
        "staging_ttl_hours": {"type": "int", "min": 1, "max": 720, "default": 48,
                              "desc": "暂存区最多放多久"},
        "ttl_scale": {"type": "float", "min": 0.3, "max": 5.0, "default": 1.0,
                      "desc": "记忆寿命倍率：越大忘得越慢"},
    },
    SCOPE_PERSONALITY: {
        "inject_max_chars": {"type": "int", "min": 200, "max": 8000, "default": 1450,
                             "desc": "人格注入字数上限"},
        "drives_inject_chars": {"type": "int", "min": 40, "max": 800, "default": 160,
                                "desc": "驱动力注入字数上限"},
    },
    SCOPE_LEARNING: {
        "need_threshold": {"type": "float", "min": 0.1, "max": 1.0, "default": 0.6,
                           "desc": "求知欲到多少才去学"},
        "growth_per_hour": {"type": "float", "min": 0.005, "max": 0.5, "default": 0.05,
                            "desc": "求知欲每小时涨多少"},
        "daily_cap": {"type": "int", "min": 1, "max": 30, "default": 3,
                      "desc": "每天最多学几次"},
        "inject_count": {"type": "int", "min": 1, "max": 5, "default": 2,
                         "desc": "每轮注入几条学过的"},
    },
}

_TTL = 30.0


def shared_db() -> str:
    """共享参数库路径（从当前插件数据目录推）。"""
    base = os.environ.get("ASTRBOT_PARAMS_DB", "")
    if base:
        return base
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # here = <plugin_dir>/core → 再上两级是 plugin_data? 由调用方传更好
    return os.path.join(here, "params.db")


def shared_db_from(plugin_data_dir: str) -> str:
    try:
        root = os.path.dirname(plugin_data_dir)
        return os.path.join(root, "_shared", "params.db")
    except Exception:
        return ""


def coerce(scope: str, key: str, value):
    """按 SPECS 校验并夹取范围；不认识就抛错。"""
    spec = (SPECS.get(scope) or {}).get(key)
    if not spec:
        raise KeyError(f"{scope}.{key} 不是可调参数")
    t = spec["type"]
    if t == "int":
        v = int(float(value))
    elif t == "float":
        v = float(value)
    elif t == "bool":
        v = str(value).lower() in ("1", "true", "yes", "on")
    else:
        v = str(value)
    if t in ("int", "float"):
        v = max(spec["min"], min(spec["max"], v))
    return v


class ParamStore:
    """读写共享参数。每个插件各持一个实例，用 scope 区分。"""

    def __init__(self, plugin_data_dir: str, scope: str) -> None:
        self.path = shared_db_from(plugin_data_dir)
        self.scope = scope
        self._cache: dict = {}
        self._ts = 0.0

    async def load(self, *, force: bool = False) -> dict:
        now = time.time()
        if not force and self._cache and now - self._ts < _TTL:
            return self._cache
        if not self.path:
            return self._cache or {}
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            async with aiosqlite.connect(self.path) as db:
                await db.execute(
                    "CREATE TABLE IF NOT EXISTS params ("
                    "scope TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, "
                    "updated_by TEXT DEFAULT '', reason TEXT DEFAULT '', "
                    "updated_at REAL DEFAULT 0, PRIMARY KEY(scope, key))"
                )
                cur = await db.execute(
                    "SELECT key, value FROM params WHERE scope = ?", (self.scope,)
                )
                rows = await cur.fetchall()
            data: dict = {}
            for k, v in rows:
                try:
                    data[str(k)] = json.loads(v)
                except Exception:
                    data[str(k)] = v
            self._cache = data
            self._ts = now
        except Exception:
            return self._cache or {}
        return self._cache

    async def get(self, key: str, default=None):
        data = await self.load()
        return data.get(key, default)

    async def set(self, key: str, value, *, by: str = "", reason: str = "") -> tuple[bool, str, object]:
        try:
            v = coerce(self.scope, key, value)
        except KeyError as e:
            return False, str(e), None
        except (TypeError, ValueError):
            return False, f"{key} 的值不合法", None
        if not self.path:
            return False, "共享参数库路径算不出来", None
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            async with aiosqlite.connect(self.path) as db:
                await db.execute(
                    "CREATE TABLE IF NOT EXISTS params ("
                    "scope TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, "
                    "updated_by TEXT DEFAULT '', reason TEXT DEFAULT '', "
                    "updated_at REAL DEFAULT 0, PRIMARY KEY(scope, key))"
                )
                await db.execute(
                    "INSERT INTO params(scope, key, value, updated_by, reason, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(scope, key) DO UPDATE SET "
                    "value = excluded.value, updated_by = excluded.updated_by, "
                    "reason = excluded.reason, updated_at = excluded.updated_at",
                    (self.scope, key, json.dumps(v, ensure_ascii=False),
                     str(by or "")[:40], str(reason or "")[:200], time.time()),
                )
                await db.commit()
        except Exception as e:
            return False, f"写共享参数失败：{e}", None
        await self.load(force=True)
        return True, "ok", v

    async def all_effective(self, config: dict | None = None) -> dict:
        """把共享值盖到配置上，得到实际生效的参数。"""
        cfg = dict(config or {})
        data = await self.load()
        for key, spec in (SPECS.get(self.scope) or {}).items():
            base = cfg.get(key, spec["default"])
            if key in data:
                try:
                    base = coerce(self.scope, key, data[key])
                except Exception:
                    pass
            cfg[key] = base
        return cfg


__all__ = [
    "ParamStore",
    "SPECS",
    "SCOPE_MEMORY",
    "SCOPE_PERSONALITY",
    "SCOPE_LEARNING",
    "coerce",
    "shared_db_from",
]
