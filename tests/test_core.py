"""Tests for the logic that could lose or leak something: auth, keys, model choice, reply parsing, the API flow."""
import asyncio
import json
import time

import pytest
from starlette.testclient import TestClient

from opencode_admin import bench, security, warp
from opencode_admin.app import Admin, create_app
from opencode_admin import toolprompt
from opencode_admin.runner import Runner, RunnerError, agents_config, clean_reply, flatten, is_free, quota_delay, reported_quota_delay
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

    async def zen_check(self, key):
        return True, ""

    async def cli(self, *args, timeout=120):
        self.asked.append(args)
        return 0, "> chat · a-free\nhello" if args[:1] == ("run",) else (0, "")

    async def stream(self, model, prompt, timeout):
        self.target(model)
        self.prompts = [*getattr(self, "prompts", []), prompt]
        for part in self.parts:
            yield part
        if self.fail:
            raise RunnerError("error", "boom")

    parts = ["hel", "lo"]
    fail = False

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
        streamed = call(key, stream=True)
        assert streamed.status_code == 200 and streamed.text.endswith('data: [DONE]\n\n')
        chunks = [json.loads(f[6:]) for f in streamed.text.split('\n\n') if f.startswith('data: {')]
        assert "".join(c['choices'][0]['delta'].get('content', '') for c in chunks) == 'hello' and chunks[-1]['choices'][0]['finish_reason'] == 'stop'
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
        assert done == {"connected": True, "tail": "ghij"}
        assert (tmp_path / "zen.key").read_text() == "abcdefghij" and "abcdefghij" not in client.get("/api/zen").text
        assert client.delete("/api/zen", headers={"Content-Type": "application/json"}).json()["connected"] is False and not (tmp_path / "zen.key").exists()


def test_vpn_keys(tmp_path):
    admin = Admin(Store(str(tmp_path / "db")), FakeRunner(), tmp_path, tmp_path / "home", {})
    j = {"Content-Type": "application/json"}
    k1, k2, k3 = ("A" * 43 + "=", "B" * 43 + "=", "C" * 43 + "=")
    with TestClient(create_app(admin)) as client:
        client.post("/api/setup", json={"code": admin.setup_code, "password": "longenough"})
        assert client.post("/api/vpn-keys", json={"label": "x", "region": "Neth'erlands", "key": k1}).status_code == 400
        assert client.post("/api/vpn-keys", json={"label": "x", "region": "Netherlands", "key": "nope"}).status_code == 400
        for label, region, key in (("nl1", "Netherlands", k1), ("nl2", "Netherlands", k2), ("jp", "Japan", k3)):
            got = client.post("/api/vpn-keys", json={"label": label, "region": region, "key": key}).json()
        assert [k["label"] for k in got["keys"]] == ["nl1", "nl2", "jp"] and k1 not in str(got)
        ids = [k["id"] for k in got["keys"]]
        env = (tmp_path / "vpn" / "active.env")
        assert got["active"] == ids[0] and f"'{k1}'" in env.read_text() and "SERVER_COUNTRIES='Netherlands'" in env.read_text()
        assert client.post("/api/vpn-reconnect", headers=j).json()["restarting"] is True  # nl1 -> nl2, same region
        assert f"'{k2}'" in env.read_text()
        client.post(f"/api/vpn-keys/{ids[2]}/use", headers=j)
        assert "SERVER_COUNTRIES='Japan'" in env.read_text()
        assert client.delete(f"/api/vpn-keys/{ids[2]}", headers=j).json()["active"] == ids[0]
        assert client.post("/api/vpn-keys/nope/use", headers=j).status_code == 404


def test_ip(tmp_path):
    runner = FakeRunner()
    admin = Admin(Store(str(tmp_path / "db")), runner, tmp_path, tmp_path / "home", {})

    async def fake(proxy=""):
        return "9.9.9.9" if proxy else "1.1.1.1"
    runner.public_ip = fake
    with TestClient(create_app(admin)) as client:
        client.post("/api/setup", json={"code": admin.setup_code, "password": "longenough"})
        got = client.get("/api/ip").json()  # switch off: still tests the default proxy
        assert got["vpn"] == "9.9.9.9" and got["changed"] is True

        async def reconnect(proxy):
            seen.append(proxy)
        seen: list = []
        runner.vpn_reconnect = reconnect
        assert client.post("/api/vpn-reconnect", headers={"Content-Type": "application/json"}).json() == {"ok": True} and seen == ["http://gluetun:8888"]


def test_proxy_setting(tmp_path):
    runner = FakeRunner()
    admin = Admin(Store(str(tmp_path / "db")), runner, tmp_path, tmp_path / "home", {})
    with TestClient(create_app(admin)) as client:
        client.post("/api/setup", json={"code": admin.setup_code, "password": "longenough"})
        body = {"timeout_s": 120, "parallel": 2, "default_model": "standard"}
        assert client.put("/api/settings", json={**body, "proxy_url": "socks://x; rm"}).status_code == 400
        assert client.put("/api/settings", json={**body, "proxy_url": "http://other:1080"}).status_code == 200
        assert runner._env()["HTTPS_PROXY"] == "http://other:1080"
        client.put("/api/settings", json={**body, "proxy_url": ""})
        assert runner._env()["HTTPS_PROXY"] == "http://gluetun:8888"  # blank uses the default


def test_quota_delay():
    assert quota_delay("Free limit reached — retrying in 21h 48m attempt #1") == 78480
    assert quota_delay("Free usage limit reached; retry in 2 minutes 30 seconds") == 150
    assert quota_delay("Free usage exceeded") == 3600
    assert quota_delay("connection failed, retrying in 2s") == 0
    assert quota_delay(json.dumps({"type": "error", "error": {"kind": "quota-exceeded", "retryAfterMs": 84692000}})) == 84692
    assert quota_delay(json.dumps({"error": {"type": "FreeUsageLimitError", "data": {"responseHeaders": {"Retry-After": "47331"}}}})) == 47331
    assert reported_quota_delay('{"error":{"resetAt":"2026-12-20T12:01:00Z"}}', 1797768000) == 60
    assert reported_quota_delay('{"error":{"responseHeaders":{"Retry-After":"Sun, 20 Dec 2026 12:02:00 GMT"}}}', 1797768000) == 120
    assert reported_quota_delay("Free usage exceeded") is None


def test_quota_and_warp(tmp_path, monkeypatch):

    runner = FakeRunner()
    runner.stream = Runner.stream.__get__(runner)
    admin = Admin(Store(str(tmp_path / "db")), runner, tmp_path, tmp_path / "home", {})
    with TestClient(create_app(admin)) as client:
        assert "quota" not in client.get("/api/state").json()
        client.post("/api/setup", json={"code": admin.setup_code, "password": "longenough"})
        key = client.post("/api/keys", json={"name": "test"}).json()["key"]
        client.put("/api/settings", json={"timeout_s": 120, "parallel": 2, "default_model": "standard", "proxy_mode": "warp", "proxy_url": ""})
        assert runner.proxy == "http://127.0.0.1:40000"

        async def broken(force=False):
            raise RunnerError("unavailable", "WARP disconnected")

        monkeypatch.setattr(runner, "warp_health", broken)
        headers = {"Authorization": f"Bearer {key}"}
        body = {"model": "standard", "messages": [{"role": "user", "content": "hello"}]}
        assert client.post("/v1/chat/completions", headers=headers, json=body).status_code == 503
        client.portal.call(runner.remember_quota, "Free limit reached, retrying in 2h")
        quota = client.get("/api/state").json()["quota"]
        assert quota["expires_at"] == runner.quota_until and quota["reported"] is True
        assert 7190 <= quota["expires_at"] - quota["server_time"] <= 7200

        admin.warp_socket = str(tmp_path / "warp.sock")
        vpn_ip = "192.0.2.1"

        async def warp_command(socket, action):
            nonlocal vpn_ip
            if action == "connect":
                vpn_ip = "192.0.2.2"
            return {"ok": True, "status": action}

        async def public_ip(proxy=""):
            return vpn_ip if proxy else "198.51.100.1"

        monkeypatch.setattr(warp, "request", warp_command)
        monkeypatch.setattr(runner, "public_ip", public_ip)
        assert client.get("/api/ip").json()["vpn"] == "192.0.2.1"
        assert client.post("/api/warp", json={"action": "disconnect"}).status_code == 200
        assert client.post("/api/warp", json={"action": "connect"}).status_code == 200
        assert client.get("/api/ip").json()["vpn"] == "192.0.2.2"
        assert client.get("/api/state").json()["quota"]["expires_at"] == quota["expires_at"]
        for streaming in (False, True):
            response = client.post("/v1/chat/completions", headers=headers, json={**body, "stream": streaming})
            assert response.status_code == 429
            assert 7190 <= int(response.headers["Retry-After"]) <= 7200
        assert client.portal.call(admin.store.get, "quota_until") == {"until": runner.quota_until, "reported": True}


TOOLS = [{"type": "function", "function": {"name": "get_time", "description": "time", "parameters": {"type": "object"}}}]


def test_toolprompt():
    messages = [{"role": "user", "content": "hi"}]
    assert toolprompt.render_messages(messages, None, None) == flatten(messages)
    prompt = toolprompt.render_messages(messages, TOOLS, "required")
    assert prompt.startswith("System: ") and "get_time" in prompt and "Call at least one tool" in prompt
    assert "get_time" not in toolprompt.render_messages(messages, TOOLS, "none")
    history = [{"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "function": {"name": "get_time", "arguments": "{}"}}]},
               {"role": "tool", "tool_call_id": "c1", "content": "noon"}]
    rendered = toolprompt.render_messages(history, TOOLS, None)
    assert '<tool_call>{"name": "get_time", "arguments": {}}</tool_call>' in rendered and "Tool result (c1): noon" in rendered
    for bad in ([{"type": "x"}], "no", [TOOLS[0], TOOLS[0]]):
        with pytest.raises(ValueError):
            toolprompt.validate_tools(bad, None)
    with pytest.raises(ValueError):
        toolprompt.validate_tools(TOOLS, {"type": "function", "function": {"name": "other"}})


def test_parse_reply():
    text = 'ok <tool_call>{"name": "get_time", "arguments": {"tz": "UTC"}}</tool_call> <tool_call>{"name": "nope", "arguments": {}}</tool_call> end'
    content, calls = toolprompt.parse_reply(text, TOOLS)
    assert len(calls) == 1 and calls[0]["function"] == {"name": "get_time", "arguments": '{"tz": "UTC"}'} and calls[0]["id"].startswith("call_")
    assert "nope" in content and "get_time" not in content  # an unknown tool stays text
    assert toolprompt.parse_reply("<tool_call>{bad", TOOLS) == ("<tool_call>{bad", [])


def test_tools_and_stream_api(tmp_path):
    runner = FakeRunner()
    runner.parts = ['<tool_call>{"name": "get_time", "arguments": {}}', "</tool_call>"]
    admin = Admin(Store(str(tmp_path / "db")), runner, tmp_path, tmp_path / "home", {})
    with TestClient(create_app(admin)) as client:
        client.post("/api/setup", json={"code": admin.setup_code, "password": "longenough"})
        auth = {"Authorization": "Bearer " + client.post("/api/keys", json={"name": "app"}).json()["key"]}
        body = {"model": "opencode/a-free", "messages": [{"role": "user", "content": "time?"}], "tools": TOOLS}
        post = lambda **kw: client.post("/v1/chat/completions", headers=auth, json={**body, **kw})
        assert post(tools=[{"type": "x"}]).status_code == 400
        # tools + stream: the reply is held, then sent as a tool call
        frames = [json.loads(f[6:]) for f in post(stream=True).text.split("\n\n") if f.startswith("data: {")]
        call = frames[1]["choices"][0]["delta"]["tool_calls"][0]
        assert call["function"] == {"name": "get_time", "arguments": "{}"} and frames[-1]["choices"][0]["finish_reason"] == "tool_calls"
        # error after the first part: an error frame, no [DONE]
        runner.parts, runner.fail = ["a"], True
        text = post(stream=True, tools=None).text
        assert '"error"' in text and "[DONE]" not in text
        assert admin.slots._value == admin.slot_size  # every slot released
