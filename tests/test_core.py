"""Tests for the logic that could lose or leak something: auth, keys, model choice, reply parsing, the API flow."""
import asyncio
import time

import pytest
from starlette.testclient import TestClient

from opencode_admin import bench, security
from opencode_admin.app import Admin, create_app
from opencode_admin.runner import Runner, agents_config, clean_reply, flatten, is_free
from opencode_admin.store import Store


def test_password_and_session(tmp_path):
    stored = security.hash_password("correct horse")
    assert security.verify_password("correct horse", stored) and not security.verify_password("wrong", stored)
    secret = security.load_secret(tmp_path / "k")
    token = security.make_session(secret)
    assert security.check_session(secret, token)
    assert not security.check_session(secret, token[:-1] + ("0" if token[-1] != "0" else "1"))
    assert not security.check_session(secret, token, now=time.time() + security.SESSION_TTL + 5)
    assert not security.check_session(b"other", token)


def test_free_models_only():
    assert is_free("opencode/big-pickle") and is_free("opencode/x-free")
    assert not is_free("opencode/gpt-5") and not is_free("anthropic/x-free")
    runner = Runner(binary="none")
    runner.models = ["opencode/x-free"]
    assert runner.target("heavy") == ["--agent", "heavy"]
    assert runner.target("opencode/x-free") == ["--agent", "chat", "--model", "opencode/x-free"]
    with pytest.raises(ValueError):
        runner.target("opencode/gpt-5")  # paid or unknown
    assert all(a["permissions"][0]["effect"] == "deny" for a in agents_config({"light": "opencode/x-free"})["agents"].values())


def test_reply_and_prompt():
    assert clean_reply("\n> light · nemotron\nok\n") == "ok"
    assert clean_reply("plain") == "plain"
    prompt = flatten([{"role": "system", "content": "-be brief"}, {"role": "user", "content": [{"type": "text", "text": "hi"}]}])
    assert prompt.startswith("System: ") and "User: hi" in prompt  # never starts with '-', so it cannot pass as a CLI flag


def test_best_per_tier_and_cutoffs():
    row = lambda i, t, s, st, sec: {"id": i, "tier": t, "score": s, "status": st, "seconds": sec}
    rows = [row("a", "heavy", 80, "ok", 9), row("b", "heavy", 88, "timeout", 1), row("c", "heavy", 80, "ok", 4), row("e", "", 22, "ok", 1)]
    assert bench.best_per_tier(rows) == {"heavy": "c"}
    assert [bench.tier_of(s) for s in (22, 30, 55, 78, 90)] == ["", "light", "standard", "heavy", "extreme"]
    assert [bench.tier_of(bench.intel(m)[0]) for m in ("nemotron-3.5-lightning-free", "mimo-v2.6-flash-free", "deepseek-v4.1-flash-free", "big-pickle")] == [
        "standard", "heavy", "heavy", "extreme"]


class FakeRunner(Runner):
    def __init__(self):
        super().__init__(binary="none")
        self.models = ["opencode/a-free"]
        self.asked = []

    async def cli(self, *args, timeout=120):
        self.asked.append(args)
        return 0, "> chat · a-free\nhello" if args[:1] == ("run",) else (0, "")

    async def refresh_models(self):
        return self.models

    async def reload(self):
        pass


def test_admin_flow(tmp_path):
    runner = FakeRunner()
    admin = Admin(Store(str(tmp_path / "db")), runner, tmp_path, tmp_path / "home", {"light": "opencode/a-free"})
    json_header = {"Content-Type": "application/json"}
    with TestClient(create_app(admin)) as client:
        assert client.get("/health").text == "ok"
        assert client.get("/api/keys").status_code == 401  # closed until setup
        assert client.post("/api/setup", json={"code": "nope", "password": "longenough"}).status_code == 403
        assert client.post("/api/setup", json={"code": admin.setup_code, "password": "longenough"}).status_code == 200
        assert client.post("/api/keys", content=b"name=x", headers={"Content-Type": "text/plain"}).status_code == 415
        key = client.post("/api/keys", json={"name": "app"}).json()["key"]
        assert key not in client.get("/api/keys").text  # only the prefix is listed
        call = lambda k, **kw: client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {k}"},
                                           json={"model": "opencode/a-free", "messages": [{"role": "user", "content": "hi"}], **kw})
        assert call("ocs_bad").status_code == 401
        ok = call(key)
        assert ok.status_code == 200 and ok.json()["choices"][0]["message"]["content"] == "hello"
        assert call(key, stream=True).status_code == 400
        assert client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                           json={"model": "opencode/gpt-5", "messages": [{"role": "user", "content": "x"}]}).status_code == 400
        assert client.get("/api/keys").json()[0]["requests"] == 3  # every call with a live key counts, even one refused later
        client.delete("/api/keys/1", headers=json_header)
        assert call(key).status_code == 401  # revoked
        assert client.put("/api/tiers", json={"tiers": {"light": "opencode/paid"}}).json()["light"] == "opencode/a-free"  # not a free model: ignored


def test_zen_key(tmp_path):
    runner = FakeRunner()
    admin = Admin(Store(str(tmp_path / "db")), runner, tmp_path, tmp_path / "home", {})
    with TestClient(create_app(admin)) as client:
        assert client.put("/api/zen", json={"key": "abcdefghij"}).status_code == 401
        client.post("/api/setup", json={"code": admin.setup_code, "password": "longenough"})
        assert client.put("/api/zen", json={"key": "short"}).status_code == 400
        done = client.put("/api/zen", json={"key": "abcdefghij"}).json()
        assert done == {"connected": True, "tail": "ghij"} and ("auth", "login", "opencode", "--method", "key", "--answer", "key=abcdefghij") in runner.asked
        assert (tmp_path / "zen.key").read_text() == "abcdefghij" and "abcdefghij" not in client.get("/api/zen").text
        assert client.delete("/api/zen", headers={"Content-Type": "application/json"}).json()["connected"] is False and not (tmp_path / "zen.key").exists()
