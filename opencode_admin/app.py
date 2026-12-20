"""The admin web app and the key-protected chat API. One process, one SQLite file."""
import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import bench, security, warp
from .runner import TIERS, Runner, RunnerError, write_config
from .store import Store
from .vpnkeys import VpnKeys
from .toolprompt import parse_reply, render_messages, validate_tools

DEFAULT_PROXY = "http://gluetun:8888"  # the compose vpn profile; used when the proxy box is blank
WARP_PROXY = "http://127.0.0.1:40000"
log = logging.getLogger("opencode_admin")
WEB = Path(__file__).resolve().parent.parent / "web"
COOKIE = "oc_session"
MAX_FAILS, LOCK_S = 5, 30


def reply(data, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


def fail(message: str, status: int) -> JSONResponse:
    return reply({"error": message}, status)


class Admin:
    """Holds the shared state and the route handlers."""

    def __init__(self, store: Store, runner: Runner, data: Path, home: Path, seed: dict[str, str], owner: str | None = None):
        self.store, self.runner, self.data, self.home, self.seed, self.owner = store, runner, data, home, seed, owner
        self.secret = security.load_secret(data / "secret.key")
        self.setup_code = ""
        self.zen_file = data / "zen.key"  # /data is root-only; the key never goes into the database or a config file
        self.vpn = VpnKeys(data / "vpn")  # gluetun reads its pick from here
        self.warp_socket = os.environ.get("WARP_CONTROL_SOCKET")
        self.warp_proxy = warp.PROXY if self.warp_socket else WARP_PROXY
        self.slots = asyncio.Semaphore(2)
        self.slot_size = 2
        self.fails: dict[str, tuple[int, float]] = {}
        self.job = {"running": False, "done": 0, "total": 0}

    # ---- state ----
    async def start(self) -> None:
        await self.store.open()  # opened here so the connection lives in the server's event loop
        if not await self.store.get("password_hash"):
            self.setup_code = secrets.token_hex(4)
            log.warning("FIRST RUN: open the page and enter setup code %s", self.setup_code)
        self.runner.proxy = await self.proxy_target()
        self.runner.warp = (await self.store.get("proxy_mode")) == "warp"
        quota = await self.store.get("quota_until", 0.0)
        self.runner.quota_until = quota["until"] if isinstance(quota, dict) else quota
        self.runner.quota_reported = bool(quota.get("reported")) if isinstance(quota, dict) else False
        self.runner.on_quota = lambda until, reported: self.store.put("quota_until", {"until": until, "reported": reported})
        if self.zen_file.exists():  # /home/oc is wiped on every rebuild, so log in again from the saved key
            key = self.zen_file.read_text().strip()
            if key and (await self.runner.zen_login(key))[0]:
                self.runner.zen_key = key
        await self.sync_config()
        await self.runner.refresh_models()
        await self.resize()

    async def tiers(self) -> dict[str, str]:
        saved = await self.store.get("tiers") or {}
        return {t: saved.get(t) or self.seed.get(t, "") for t in TIERS}

    async def sync_config(self) -> None:
        write_config(self.home, {t: m for t, m in (await self.tiers()).items() if m}, self.owner)
        await self.runner.reload()

    async def resize(self) -> None:
        size = max(1, min(8, int(await self.store.get("parallel"))))
        if size != self.slot_size:
            self.slots, self.slot_size = asyncio.Semaphore(size), size

    async def complete(self, model: str, messages: list[dict], tools: list[dict] | None = None, tool_choice=None) -> tuple[str, str, float]:
        async with self.slots:
            prompt = render_messages(messages, tools, tool_choice)
            return await self.runner.ask(model, prompt, float(await self.store.get("timeout_s")))

    # ---- SSE chat chunks ----
    def _sse(self, data: dict) -> str:
        return "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"

    def _chat_chunk(self, id_: str, model: str, created: int, delta: dict, finish_reason=None) -> dict:
        return {"id": id_, "object": "chat.completion.chunk", "created": created, "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}

    async def _stream_chat(self, model: str, prompt: str, tools: list[dict] | None, timeout: float):
        slots = self.slots
        await slots.acquire()
        try:
            iterator = self.runner.stream(model, prompt, timeout)
            first = await iterator.__anext__()
        except StopAsyncIteration:
            first = ""
        except ValueError as error:
            slots.release()
            return self.api_error(str(error), 400)
        except RunnerError as error:
            slots.release()
            return self.model_error(error.status, error.text)
        except BaseException:
            slots.release()
            raise

        id_ = "chatcmpl-" + secrets.token_hex(8)
        created = int(time.time())

        async def gen():
            try:
                if tools:
                    parts = [first] if first else []
                    try:
                        async for delta in iterator:
                            parts.append(delta)
                    except RunnerError as error:
                        yield self._sse({"error": {"message": f"model {error.status}: {error.text[:200]}", "type": "invalid_request_error"}})
                        return
                    text = "".join(parts)
                    content, tool_calls = parse_reply(text, tools)
                    yield self._sse(self._chat_chunk(id_, model, created, {"role": "assistant"}))
                    if content:
                        yield self._sse(self._chat_chunk(id_, model, created, {"content": content}))
                    for index, tc in enumerate(tool_calls):
                        yield self._sse(self._chat_chunk(id_, model, created, {
                            "tool_calls": [{"index": index, "id": tc["id"], "type": "function",
                                            "function": {"name": tc["function"]["name"], "arguments": tc["function"]["arguments"]}}]}))
                    yield self._sse(self._chat_chunk(id_, model, created, {}, "tool_calls" if tool_calls else "stop"))
                    yield "data: [DONE]\n\n"
                else:
                    yield self._sse(self._chat_chunk(id_, model, created, {"role": "assistant"}))
                    if first:
                        yield self._sse(self._chat_chunk(id_, model, created, {"content": first}))
                    try:
                        async for delta in iterator:
                            yield self._sse(self._chat_chunk(id_, model, created, {"content": delta}))
                    except RunnerError as error:
                        yield self._sse({"error": {"message": f"model {error.status}: {error.text[:200]}", "type": "invalid_request_error"}})
                        return
                    yield self._sse(self._chat_chunk(id_, model, created, {}, "stop"))
                    yield "data: [DONE]\n\n"
            finally:
                try:
                    await iterator.aclose()
                finally:
                    slots.release()

        return StreamingResponse(gen(), media_type="text/event-stream")

    # ---- auth ----
    def authed(self, request: Request) -> bool:
        token = request.cookies.get(COOKIE, "")
        return bool(token) and security.check_session(self.secret, token)

    async def guard(self, request: Request) -> JSONResponse | None:
        if not self.authed(request):
            return fail("sign in first", 401)
        if request.method != "GET" and not request.headers.get("content-type", "").startswith("application/json"):
            return fail("JSON only", 415)  # a cross-site form cannot send this, so it doubles as CSRF protection
        return None

    def session(self, request: Request, response: Response) -> Response:
        response.set_cookie(COOKIE, security.make_session(self.secret), max_age=security.SESSION_TTL, httponly=True,
                            samesite="lax", secure=request.url.scheme == "https", path="/")
        return response

    async def state(self, request: Request):
        authed = self.authed(request)
        state = {"setup": bool(self.setup_code), "authed": authed}
        if authed:
            state["quota"] = {"expires_at": self.runner.quota_until, "server_time": time.time(),
                              "reported": self.runner.quota_reported}
        return reply(state)

    async def setup(self, request: Request):
        body = await request.json()
        if not self.setup_code or not hmac.compare_digest(str(body.get("code", "")), self.setup_code):
            return fail("wrong setup code", 403)
        password = str(body.get("password", ""))
        if len(password) < 8:
            return fail("password needs at least 8 characters", 400)
        await self.store.put("password_hash", await asyncio.to_thread(security.hash_password, password))
        self.setup_code = ""
        return self.session(request, reply({"ok": True}))

    async def login(self, request: Request):
        ip = request.client.host if request.client else "?"
        count, until = self.fails.get(ip, (0, 0.0))
        if count >= MAX_FAILS and time.time() < until:
            return fail(f"too many tries, wait {int(until - time.time())} s", 429)
        stored = await self.store.get("password_hash")
        body = await request.json()
        if not stored or not await asyncio.to_thread(security.verify_password, str(body.get("password", "")), stored):
            self.fails[ip] = (count + 1, time.time() + LOCK_S)
            return fail("wrong password", 401)
        self.fails.pop(ip, None)
        return self.session(request, reply({"ok": True}))

    async def logout(self, request: Request):
        response = reply({"ok": True})
        response.delete_cookie(COOKIE, path="/")
        return response

    async def password(self, request: Request):
        if denied := await self.guard(request):
            return denied
        body = await request.json()
        stored = await self.store.get("password_hash")
        if not await asyncio.to_thread(security.verify_password, str(body.get("current", "")), stored):
            return fail("current password is wrong", 403)
        new = str(body.get("password", ""))
        if len(new) < 8:
            return fail("password needs at least 8 characters", 400)
        await self.store.put("password_hash", await asyncio.to_thread(security.hash_password, new))
        return reply({"ok": True})

    # ---- admin api ----
    async def playground(self, request: Request):
        if denied := await self.guard(request):
            return denied
        body = await request.json()
        try:
            status, text, seconds = await self.complete(str(body.get("model", "")), [{"role": "user", "content": str(body.get("prompt", ""))}])
        except ValueError as error:
            return fail(str(error), 400)
        return reply({"status": status, "text": text, "seconds": seconds})

    async def keys(self, request: Request):
        if denied := await self.guard(request):
            return denied
        if request.method == "POST":
            name = str((await request.json()).get("name", "")).strip()[:64]
            if not name:
                return fail("name the key", 400)
            key, prefix, digest = security.new_api_key()
            await self.store.add_key(name, prefix, digest)
            return reply({"key": key})  # shown once: only the hash is kept
        return reply(await self.store.keys())

    async def revoke(self, request: Request):
        if denied := await self.guard(request):
            return denied
        await self.store.revoke_key(int(request.path_params["id"]))
        return reply({"ok": True})

    async def models(self, request: Request):
        if denied := await self.guard(request):
            return denied
        if request.query_params.get("refresh"):
            await self.runner.refresh_models()
        tests = await self.store.tests()
        rows = []
        for model in self.runner.models:
            t = tests.get(model, {})
            score = t.get("score") or bench.intel(model.split("/", 1)[-1].lower())[0]
            rows.append({"id": model, "tier": t.get("tier") or bench.tier_of(score), "score": score, "status": t.get("status", ""),
                         "seconds": t.get("seconds"), "detail": t.get("detail", ""), "tested_at": t.get("tested_at", "")})
        return reply({"models": rows, "tiers": await self.tiers(), "job": self.job})

    async def run_bench(self, request: Request):
        if denied := await self.guard(request):
            return denied
        if self.job["running"]:
            return fail("a benchmark is already running", 409)
        models = list(self.runner.models)
        if not models:
            return fail("no free models found", 409)
        self.job.update(running=True, done=0, total=len(models))
        asyncio.create_task(self.bench_task(models))
        return reply({"ok": True})

    async def bench_task(self, models: list[str]) -> None:
        def progress(row: dict, done: int, total: int) -> None:
            self.job["done"] = done

        try:
            rows = await bench.run_all(self.runner, models, int(await self.store.get("parallel")),
                                       float(await self.store.get("timeout_s")), progress)
            await self.store.save_tests(rows)
        except Exception:
            log.exception("benchmark failed")
        finally:
            self.job["running"] = False

    async def set_tiers(self, request: Request):
        """Save the tier -> model map. `apply: true` takes the best working model of each tier from the last test."""
        if denied := await self.guard(request):
            return denied
        body = await request.json()
        tiers = await self.tiers()
        if body.get("apply"):
            tiers.update(bench.best_per_tier(list((await self.store.tests()).values())))
        else:
            for tier, model in (body.get("tiers") or {}).items():
                if tier in TIERS and model in self.runner.models:
                    tiers[tier] = model
        await self.store.put("tiers", tiers)
        await self.sync_config()
        return reply(tiers)

    async def proxy_target(self) -> str:
        """The VPN proxy the CLI always uses: the typed URL, or the default when the box is blank."""
        default = self.warp_proxy if await self.store.get("proxy_mode") == "warp" else DEFAULT_PROXY
        return await self.store.get("proxy_url") or default

    async def proxy_settings(self) -> dict:
        mode = await self.store.get("proxy_mode")
        return {"proxy_mode": mode, "proxy_url": await self.store.get("proxy_url"),
                "proxy_default": self.warp_proxy if mode == "warp" else DEFAULT_PROXY,
                "warp_managed": bool(self.warp_socket)}

    async def save_proxy(self, body: dict) -> None:
        proxy = str(body.get("proxy_url", await self.store.get("proxy_url"))).strip()
        mode = body.get("proxy_mode", await self.store.get("proxy_mode"))
        if mode not in ("proton", "warp"):
            raise ValueError("unknown proxy mode")
        if proxy and not re.fullmatch(r"https?://[\w.-]+(:\d{1,5})?", proxy):
            raise ValueError("proxy must look like http://gluetun:8888")
        await self.store.put("proxy_url", proxy)
        await self.store.put("proxy_mode", mode)
        self.runner.proxy = await self.proxy_target()
        self.runner.warp = mode == "warp"
        self.runner._warp_checked = 0

    async def vpn_settings(self, request: Request):
        if denied := await self.guard(request):
            return denied
        if request.method == "PUT":
            try:
                body = await request.json()
                if not isinstance(body, dict):
                    return fail("JSON object required", 400)
                await self.save_proxy(body)
            except ValueError as error:
                return fail(str(error), 400)
        return reply(await self.proxy_settings())

    async def settings(self, request: Request):
        if denied := await self.guard(request):
            return denied
        if request.method == "PUT":
            body = await request.json()
            try:
                timeout, parallel = int(body["timeout_s"]), int(body["parallel"])
            except (KeyError, ValueError, TypeError):
                return fail("timeout and parallel must be numbers", 400)
            default = str(body.get("default_model", ""))
            if not 10 <= timeout <= 600 or not 1 <= parallel <= 8:
                return fail("timeout 10-600 s, parallel 1-8", 400)
            if default not in TIERS and default not in self.runner.models:
                return fail("default model is not a tier or a free model", 400)
            if "proxy_mode" in body or "proxy_url" in body:
                try:
                    await self.save_proxy(body)
                except ValueError as error:
                    return fail(str(error), 400)
            for key, value in (("timeout_s", timeout), ("parallel", parallel), ("default_model", default)):
                await self.store.put(key, value)
            await self.resize()
        keys = ("timeout_s", "parallel", "default_model")
        return reply({**{k: await self.store.get(k) for k in keys}, **await self.proxy_settings()})

    async def warp_control(self, request: Request):
        if denied := await self.guard(request):
            return denied
        if not self.warp_socket:
            return fail("WARP sidecar is not configured", 409)
        body = {} if request.method == "GET" else await request.json()
        if not isinstance(body, dict):
            return fail("JSON object required", 400)
        action = "status" if request.method == "GET" else body.get("action")
        if action not in ("status", "connect", "disconnect", "register"):
            return fail("unknown WARP action", 400)
        if action == "register" and body.get("accept_terms") is not True:
            return fail("Accept the Cloudflare terms before registering", 400)
        try:
            result = await warp.request(Path(self.warp_socket), action)
        except (OSError, TimeoutError, ValueError):
            return fail("WARP sidecar unavailable. Check that its container is running.", 503)
        if action != "status":
            self.runner._warp_checked = 0
        if not result.get("ok"):
            return fail(result.get("error", "WARP command failed"), 502)
        return reply(result)

    async def zen(self, request: Request):
        """GET: connection state. PUT {key}: save and test the key. DELETE: disconnect."""
        if denied := await self.guard(request):
            return denied
        if request.method == "PUT":
            key = str((await request.json()).get("key", "")).strip()
            if not 8 <= len(key) <= 300 or any(c.isspace() for c in key):
                return fail("that does not look like an API key", 400)
            valid, text = await self.runner.zen_check(key)
            if not valid:
                return fail(f"Zen key failed: {text}", 400)
            await self.runner.zen_login(key)
            await self.runner.refresh_models()
            self.zen_file.touch(mode=0o600)
            self.zen_file.write_text(key)
        elif request.method == "DELETE":
            self.zen_file.unlink(missing_ok=True)
            self.runner.zen_key = ""
            await self.runner.zen_logout()
            await self.runner.refresh_models()
        key = self.runner.zen_key
        return reply({"connected": bool(key), "tail": key[-4:] if key else ""})

    async def ip(self, request: Request):
        """Public IP seen directly and through the VPN proxy (when set), so the page can show the VPN works."""
        if denied := await self.guard(request):
            return denied
        target = await self.proxy_target()
        out: dict = {"proxy": target}
        for name, proxy in (("direct", ""), ("vpn", target)):
            try:
                out[name] = await self.runner.public_ip(proxy)
            except OSError as error:
                out[name + "_error"] = str(error)
        out["changed"] = bool(out.get("vpn") and out.get("direct") and out["vpn"] != out["direct"])
        if self.runner.warp:
            try:
                await self.runner.warp_health(force=True)
                out["warp_connected"] = True
            except RunnerError as error:
                out.update(warp_connected=False, warp_error=error.text)
        return reply(out)

    async def vpn_reconnect(self, request: Request):
        if denied := await self.guard(request):
            return denied
        if self.runner.warp:
            return fail("Manage WARP connections in Cloudflare One Client", 409)
        if nxt := self.vpn.next_in_region():  # several keys in this region: switch key, the container restarts itself
            self.vpn.use(nxt)
            return reply({"ok": True, "restarting": True})
        try:
            await self.runner.vpn_reconnect(await self.proxy_target())
        except OSError as error:
            return fail(f"VPN reconnect failed: {error}", 502)
        return reply({"ok": True})

    async def vpn_keys(self, request: Request):
        """GET: saved WireGuard keys (secrets never sent back). POST {label, region, key}: add one."""
        if denied := await self.guard(request):
            return denied
        if request.method == "POST":
            body = await request.json()
            try:
                self.vpn.add(str(body.get("label", "")), str(body.get("region", "")), str(body.get("key", "")))
            except ValueError as error:
                return fail(str(error), 400)
        return reply(self.vpn.listing())

    async def vpn_key_item(self, request: Request):
        """DELETE removes a key. POST .../use makes it the active one; the container restarts itself."""
        if denied := await self.guard(request):
            return denied
        key_id = request.path_params["id"]
        try:
            if request.method == "DELETE":
                self.vpn.remove(key_id)
            else:
                self.vpn.use(key_id)
        except ValueError as error:
            return fail(str(error), 404)
        return reply(self.vpn.listing())

    # ---- public chat api (Bearer key) ----
    async def v1_models(self, request: Request):
        if denied := await self.api_auth(request):
            return denied
        ids = TIERS + self.runner.models
        return JSONResponse({"object": "list", "data": [{"id": i, "object": "model", "owned_by": "opencode"} for i in ids]})

    async def v1_chat(self, request: Request):
        if denied := await self.api_auth(request):
            return denied
        try:
            body = await request.json()
            messages = body["messages"]
            assert isinstance(messages, list) and messages
        except (ValueError, KeyError, AssertionError):
            return self.api_error("body needs a non-empty messages list", 400)
        stream = body.get("stream")
        model = str(body.get("model") or await self.store.get("default_model"))
        tools = body.get("tools")
        tool_choice = body.get("tool_choice")
        try:
            validate_tools(tools, tool_choice)
        except ValueError as error:
            return self.api_error(str(error), 400)
        prompt = render_messages(messages, tools, tool_choice)
        timeout = float(await self.store.get("timeout_s"))
        if stream:
            return await self._stream_chat(model, prompt, tools if tool_choice != "none" else None, timeout)
        try:
            status, text, _ = await self.complete(model, messages, tools, tool_choice)
        except ValueError as error:
            return self.api_error(str(error), 400)
        if status != "ok":
            return self.model_error(status, text)
        if tools and tool_choice != "none":
            content, tool_calls = parse_reply(text, tools)
            if tool_calls:
                return JSONResponse({"id": "chatcmpl-" + secrets.token_hex(8), "object": "chat.completion", "created": int(time.time()), "model": model,
                                     "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": content or None, "tool_calls": tool_calls}}]})
            return JSONResponse({"id": "chatcmpl-" + secrets.token_hex(8), "object": "chat.completion", "created": int(time.time()), "model": model,
                                 "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content or None}}]})
        return JSONResponse({"id": "chatcmpl-" + secrets.token_hex(8), "object": "chat.completion", "created": int(time.time()), "model": model,
                             "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}]})

    def api_error(self, message: str, status: int) -> JSONResponse:
        return JSONResponse({"error": {"message": message, "type": "invalid_request_error"}}, status_code=status)

    def model_error(self, status: str, text: str) -> JSONResponse:
        response = self.api_error(f"model {status}: {text[:200]}", {"quota": 429, "timeout": 504, "unavailable": 503}.get(status, 502))
        if status == "quota":
            response.headers["Retry-After"] = str(self.runner.retry_after)
        return response

    async def api_auth(self, request: Request) -> JSONResponse | None:
        header = request.headers.get("authorization", "")
        key = header[7:] if header.lower().startswith("bearer ") else ""
        if not key or not await self.store.use_key(security.hash_key(key)):
            return self.api_error("invalid API key", 401)
        return None


def create_app(admin: Admin) -> Starlette:
    async def health(request: Request):
        return PlainOk()

    async def index(request: Request):
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    routes = [
        Route("/health", health),
        Route("/", index),
        Route("/api/state", admin.state),
        Route("/api/setup", admin.setup, methods=["POST"]),
        Route("/api/login", admin.login, methods=["POST"]),
        Route("/api/logout", admin.logout, methods=["POST"]),
        Route("/api/password", admin.password, methods=["POST"]),
        Route("/api/playground", admin.playground, methods=["POST"]),
        Route("/api/keys", admin.keys, methods=["GET", "POST"]),
        Route("/api/keys/{id:int}", admin.revoke, methods=["DELETE"]),
        Route("/api/models", admin.models),
        Route("/api/bench", admin.run_bench, methods=["POST"]),
        Route("/api/tiers", admin.set_tiers, methods=["PUT"]),
        Route("/api/settings", admin.settings, methods=["GET", "PUT"]),
        Route("/api/zen", admin.zen, methods=["GET", "PUT", "DELETE"]),
        Route("/api/vpn-reconnect", admin.vpn_reconnect, methods=["POST"]),
        Route("/api/vpn-settings", admin.vpn_settings, methods=["GET", "PUT"]),
        Route("/api/warp", admin.warp_control, methods=["GET", "POST"]),
        Route("/api/ip", admin.ip, methods=["GET"]),
        Route("/api/vpn-keys", admin.vpn_keys, methods=["GET", "POST"]),
        Route("/api/vpn-keys/{id}", admin.vpn_key_item, methods=["DELETE"]),
        Route("/api/vpn-keys/{id}/use", admin.vpn_key_item, methods=["POST"]),
        Route("/v1/models", admin.v1_models),
        Route("/v1/chat/completions", admin.v1_chat, methods=["POST"]),
        Mount("/static", StaticFiles(directory=WEB), name="static"),
    ]
    @asynccontextmanager
    async def lifespan(app):
        await admin.start()
        yield
        await admin.store.close()

    return Starlette(routes=routes, lifespan=lifespan)


def PlainOk() -> Response:
    return Response("ok", media_type="text/plain")
