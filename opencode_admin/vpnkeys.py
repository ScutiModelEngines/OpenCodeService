"""WireGuard keys for the gluetun container: many keys, each tagged with a region, one active.

The active pick is written to `active.env` (key + country). The container's start script
(`vpn/gluetun-run.sh`) reads it and restarts gluetun when the file changes, so no Docker socket is needed.
"""
import json
import os
import re
import secrets
from pathlib import Path

KEY = re.compile(r"[A-Za-z0-9+/]{43}=")
REGION = re.compile(r"[A-Za-z][A-Za-z ,.-]{1,60}")  # no quote: the value goes inside '...' in a shell file


class VpnKeys:
    def __init__(self, folder: Path):
        self.folder, self.file, self.env = folder, folder / "keys.json", folder / "active.env"

    def _load(self) -> dict:
        return json.loads(self.file.read_text()) if self.file.exists() else {"keys": [], "active": ""}

    def _write(self, path: Path, text: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.touch(mode=0o600)
        tmp.write_text(text)
        os.replace(tmp, path)

    def _save(self, data: dict) -> None:
        self._write(self.file, json.dumps(data))
        active = next((k for k in data["keys"] if k["id"] == data["active"]), None)
        if active:
            self._write(self.env, f"WIREGUARD_PRIVATE_KEY='{active['key']}'\nSERVER_COUNTRIES='{active['region']}'\n")
        else:
            self.env.unlink(missing_ok=True)

    def listing(self) -> dict:
        """Keys without their secret: id, label, region, last 4 characters."""
        data = self._load()
        return {"active": data["active"], "keys": [{"id": k["id"], "label": k["label"], "region": k["region"], "tail": k["key"][-5:-1]} for k in data["keys"]]}

    def add(self, label: str, region: str, key: str) -> str:
        label, region, key = label.strip()[:40], region.strip(), key.strip()
        if not label or not REGION.fullmatch(region) or not KEY.fullmatch(key):
            raise ValueError("need a name, a region such as Netherlands, and a WireGuard private key (44 characters ending in =)")
        data = self._load()
        item = {"id": secrets.token_hex(4), "label": label, "region": region, "key": key}
        data["keys"].append(item)
        data["active"] = data["active"] or item["id"]
        self._save(data)
        return item["id"]

    def remove(self, key_id: str) -> None:
        data = self._load()
        data["keys"] = [k for k in data["keys"] if k["id"] != key_id]
        if data["active"] == key_id:
            data["active"] = data["keys"][0]["id"] if data["keys"] else ""
        self._save(data)

    def use(self, key_id: str) -> None:
        data = self._load()
        if not any(k["id"] == key_id for k in data["keys"]):
            raise ValueError("unknown key")
        data["active"] = key_id
        self._save(data)

    def next_in_region(self) -> str | None:
        """The next key after the active one in the same region (wraps round), or None when it is the only one."""
        data = self._load()
        keys = data["keys"]
        active = next((k for k in keys if k["id"] == data["active"]), None)
        if not active:
            return None
        same = [k for k in keys if k["region"].lower() == active["region"].lower()]
        if len(same) < 2:
            return None
        return same[(same.index(active) + 1) % len(same)]["id"]
