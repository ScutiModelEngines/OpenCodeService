"""SQLite storage: settings, API keys and model test results. All calls are async."""
import json
from datetime import datetime

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS api_keys(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, prefix TEXT NOT NULL, hash TEXT NOT NULL UNIQUE,
  created TEXT NOT NULL, last_used TEXT, requests INTEGER NOT NULL DEFAULT 0, revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS tests(
  id TEXT PRIMARY KEY, tier TEXT, score INTEGER, status TEXT, seconds REAL, detail TEXT, tested_at TEXT);
"""
DEFAULTS = {"timeout_s": 120, "parallel": 2, "default_model": "standard", "proxy_url": "", "proxy_mode": "proton"}


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str):
        self.path, self.db = path, None

    async def open(self) -> "Store":
        self.db = await aiosqlite.connect(self.path)
        self.db.row_factory = aiosqlite.Row
        await self.db.executescript(SCHEMA)
        await self.db.commit()
        return self

    async def close(self) -> None:
        await self.db.close()

    async def get(self, key: str, default=None):
        async with self.db.execute("SELECT value FROM settings WHERE key=?", (key,)) as cur:
            row = await cur.fetchone()
        return json.loads(row["value"]) if row else DEFAULTS.get(key, default)

    async def put(self, key: str, value) -> None:
        await self.db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                              (key, json.dumps(value)))
        await self.db.commit()

    async def add_key(self, name: str, prefix: str, digest: str) -> int:
        cur = await self.db.execute("INSERT INTO api_keys(name,prefix,hash,created) VALUES(?,?,?,?)", (name, prefix, digest, now()))
        await self.db.commit()
        return cur.lastrowid

    async def keys(self) -> list[dict]:
        async with self.db.execute("SELECT id,name,prefix,created,last_used,requests,revoked FROM api_keys ORDER BY id DESC") as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def revoke_key(self, key_id: int) -> None:
        await self.db.execute("UPDATE api_keys SET revoked=1 WHERE id=?", (key_id,))
        await self.db.commit()

    async def use_key(self, digest: str) -> bool:
        """Count one request for a live key. False when the key is unknown or revoked."""
        cur = await self.db.execute("UPDATE api_keys SET requests=requests+1,last_used=? WHERE hash=? AND revoked=0", (now(), digest))
        await self.db.commit()
        return cur.rowcount == 1

    async def save_tests(self, rows: list[dict]) -> None:
        await self.db.executemany(
            "INSERT INTO tests(id,tier,score,status,seconds,detail,tested_at) VALUES(:id,:tier,:score,:status,:seconds,:detail,:tested_at) "
            "ON CONFLICT(id) DO UPDATE SET tier=excluded.tier,score=excluded.score,status=excluded.status,"
            "seconds=excluded.seconds,detail=excluded.detail,tested_at=excluded.tested_at", rows)
        await self.db.commit()

    async def tests(self) -> dict[str, dict]:
        async with self.db.execute("SELECT * FROM tests") as cur:
            return {r["id"]: dict(r) for r in await cur.fetchall()}
