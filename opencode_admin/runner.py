"""Run the OpenCode CLI for one prompt. Only free models and the four tiers can be asked for."""
import asyncio
import json
import math
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

TIERS = ["light", "standard", "heavy", "extreme"]
CHAT_AGENT = "chat"  # an agent that may not use tools: a prompt cannot make it read files or run commands
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
FREE_EXTRA = {"big-pickle"}  # free models whose id does not end in -free
DENY_ALL = [{"action": "*", "resource": "*", "effect": "deny"}]
QUOTA = re.compile(r"free (?:usage |model )?limit reached|free usage exceeded|FreeUsageLimitError|quota-?exceeded", re.I)
DURATION = r"(\d+(?:\.\d+)?)\s*(days?|hours?|minutes?|seconds?|[dhms])"
RETRY = re.compile(rf"(?:retry(?:ing)?|reset(?:s)?)\s+(?:in|after)\s+((?:{DURATION}\s*)+)", re.I)
QUOTA_FALLBACK = 3600


def _retry_value(key: str, value, now: float) -> int | None:
    """Read an upstream retry interval or an unambiguous reset timestamp."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
    try:
        if key in {"resetat", "reset_at"}:
            if isinstance(value, str) and not value.replace(".", "", 1).isdigit():
                reset = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if reset.tzinfo is None:
                    return None
                delay = reset.timestamp() - now
            else:
                stamp = float(value)
                delay = stamp / 1000 - now if stamp >= 1e12 else stamp - now
        elif key == "retry-after" and isinstance(value, str) and not value.replace(".", "", 1).isdigit():
            reset = parsedate_to_datetime(value)
            if reset.tzinfo is None:
                return None
            delay = reset.timestamp() - now
        else:
            delay = float(value)
            if key in {"retryafterms", "retry-after-ms"}:
                delay /= 1000
            if delay < 0:
                return None
        return max(1, math.ceil(delay)) if math.isfinite(delay) else None
    except (AttributeError, TypeError, ValueError, OverflowError, OSError):
        return None


def reported_quota_delay(text: str, now: float | None = None) -> int | None:
    """Prefer the structured retry fields emitted by OpenCode over human-readable text."""
    now = time.time() if now is None else now
    try:
        event = json.loads(text)
    except (ValueError, RecursionError):
        event = None
    pending = [event]
    delays = []
    keys = {"retryafterms", "retry-after-ms", "retry-after", "retry_after_seconds", "resetat", "reset_at"}
    while pending:
        current = pending.pop()
        if not isinstance(current, dict):
            continue
        for key, value in current.items():
            if isinstance(value, dict):
                pending.append(value)
            elif key.lower() in keys:
                delay = _retry_value(key.lower(), value, now)
                if delay is not None:
                    delays.append(delay)
    if delays:
        return max(delays)
    header = re.search(r"\bretry-after(-ms)?\s*:\s*(\d+(?:\.\d+)?)", text, re.I)
    if header:
        return _retry_value("retry-after-ms" if header[1] else "retry-after", header[2], now)
    match = RETRY.search(text)
    if not match:
        return None
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    delay = sum(float(n) * units[u[0].lower()] for n, u in re.findall(DURATION, match[1], re.I))
    return max(1, math.ceil(delay)) if math.isfinite(delay) else None


def quota_delay(text: str) -> int:
    return (reported_quota_delay(text) or QUOTA_FALLBACK) if QUOTA.search(text) else 0


def is_free(model: str) -> bool:
    name = model.split("/", 1)[-1]
    return model.startswith("opencode/") and (name.endswith("-free") or name in FREE_EXTRA)


def clean_reply(text: str) -> str:
    """Drop the `> agent · model` header line the CLI prints before the reply."""
    lines = text.strip().splitlines()
    for i, line in enumerate(lines[:3]):
        if line.startswith("> "):
            return "\n".join(lines[i + 1:]).strip()
    return text.strip()


def flatten(messages: list[dict]) -> str:
    """Turn chat messages into one prompt. Every line starts with a role label, so it never starts with '-'."""
    out = []
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        out.append(f"{str(m.get('role', 'user')).capitalize()}: {content}")
    return "\n\n".join(out)


def agents_config(tiers: dict[str, str]) -> dict:
    """The opencode.json the container uses: one agent per tier plus `chat`, all without tools."""
    agents = {t: {"mode": "primary", "model": m, "permissions": DENY_ALL} for t, m in tiers.items()}
    agents[CHAT_AGENT] = {"mode": "primary", "permissions": DENY_ALL}
    return {"$schema": "https://opencode.ai/config.json", "default_agent": CHAT_AGENT, "agents": agents}


ZEN_MODELS = "https://opencode.ai/zen/v1/models"


class Runner:
    """Runs `opencode` as a child process. In a container started as root, the child drops to `user`."""

    def __init__(self, binary: str | None = None, user: str | None = None, home: Path | None = None, agent: str | None = CHAT_AGENT):
        self.binary = binary or shutil.which("opencode") or str(Path.home() / ".opencode" / "bin" / "opencode")
        self.user, self.home, self.agent = user, home, agent
        self.models: list[str] = []
        self.proxy = ""
        self.warp = False
        self.quota_until = 0.0
        self.quota_reported = False
        self.on_quota = None
        self._warp_checked = 0.0
        self._warp_lock = asyncio.Lock()
        self.zen_key = ""  # the saved OpenCode Zen key, passed to the CLI as OPENCODE_API_KEY

    def _env(self) -> dict:
        keep = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "TERM")}
        env = {**keep, "HOME": str(self.home)} if self.home else dict(os.environ)
        if self.zen_key:
            env["OPENCODE_API_KEY"] = self.zen_key
        if self.proxy:  # the VPN sidecar's HTTP proxy; only the CLI child uses it, never the admin page
            for key in tuple(env):
                if key.lower() in {"https_proxy", "http_proxy", "all_proxy", "no_proxy"}:
                    env.pop(key)
            env.update(HTTPS_PROXY=self.proxy, HTTP_PROXY=self.proxy, ALL_PROXY=self.proxy, NO_PROXY="localhost,127.0.0.1")
        return env

    @property
    def retry_after(self) -> int:
        return max(0, math.ceil(self.quota_until - time.time()))

    async def remember_quota(self, detail: str) -> bool:
        if not QUOTA.search(detail):
            return False
        now = time.time()
        delay = reported_quota_delay(detail, now)
        if delay is not None:
            self.quota_until = max(self.quota_until, now + delay) if self.quota_reported else now + delay
            self.quota_reported = True
        elif self.quota_until <= now:
            self.quota_until = now + QUOTA_FALLBACK
            self.quota_reported = False
        if self.on_quota:
            await self.on_quota(self.quota_until, self.quota_reported)
        return True

    def quota_message(self) -> str:
        source = "retry in" if self.quota_reported else "no retry time reported; estimated cooldown"
        return f"Free limit reached; {source} {self.retry_after}s"

    async def warp_health(self, force: bool = False) -> None:
        async with self._warp_lock:
            if not force and time.monotonic() < self._warp_checked:
                return
            proxy = self.proxy
            def check():
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": proxy}))
                with opener.open("https://www.cloudflare.com/cdn-cgi/trace", timeout=5) as response:
                    return response.read(4096).decode().splitlines()
            try:
                lines = await asyncio.to_thread(check)
                if not any(line in ("warp=on", "warp=plus") for line in lines):
                    raise OSError("WARP tunnel is disconnected")
            except OSError as error:
                self._warp_checked = 0
                raise RunnerError("unavailable", f"WARP proxy unavailable: {error}") from error
            self._warp_checked = time.monotonic() + 15

    async def cli(self, *args: str, timeout: float = 120) -> tuple[int, str]:
        extra = {"user": self.user, "group": self.user} if self.user and os.name == "posix" and os.geteuid() == 0 else {}
        try:
            proc = await asyncio.create_subprocess_exec(
                self.binary, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL, env=self._env(), cwd=self.home, **extra)
        except OSError as error:
            return 127, str(error)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            proc.kill()
            return -1, f"no reply in {timeout:g}s"
        return proc.returncode, ANSI.sub("", out.decode(errors="replace")).strip()

    async def zen_login(self, key: str) -> tuple[bool, str]:
        """Use a Zen API key. `opencode auth login` cannot take a key without a terminal, so the child gets OPENCODE_API_KEY."""
        self.zen_key = key
        return True, ""

    async def zen_check(self, key: str) -> tuple[bool, str]:
        """Ask Zen's model list with the key: 401 means a wrong key. A chat test would fail on a busy free model."""
        def call() -> tuple[bool, str]:
            req = urllib.request.Request(ZEN_MODELS, headers={"Authorization": f"Bearer {key}", "User-Agent": "opencode-admin"})
            try:
                urllib.request.urlopen(req, timeout=20).close()
                return True, ""
            except urllib.error.HTTPError as error:
                return False, "Zen rejected this key" if error.code in (401, 403) else f"Zen answered HTTP {error.code}"
            except OSError as error:
                return False, f"cannot reach Zen: {error}"
        return await asyncio.to_thread(call)

    async def public_ip(self, proxy: str = "") -> str:
        """The IP a website sees, direct or through the proxy. Raises OSError when unreachable."""
        def call() -> str:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {}))
            with opener.open(urllib.request.Request("https://api.ipify.org", headers={"User-Agent": "opencode-admin"}), timeout=15) as r:
                return r.read(64).decode().strip()
        return await asyncio.to_thread(call)

    async def vpn_reconnect(self, proxy: str) -> None:
        """Stop and start the VPN through gluetun's control server (same host as the proxy, port 8000): a new exit server, a new IP."""
        base = f"http://{urllib.parse.urlsplit(proxy).hostname}:8000/v1/vpn/status"

        def call(method: str, status: str = "") -> str:
            data = json.dumps({"status": status}).encode() if status else None
            req = urllib.request.Request(base, data=data, method=method, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.read(200).decode()

        def run() -> None:
            call("PUT", "stopped")
            time.sleep(2)
            call("PUT", "running")
            for _ in range(30):  # the tunnel needs a few seconds to come back
                time.sleep(1)
                if '"running"' in call("GET"):
                    time.sleep(3)
                    return
            raise OSError("the VPN did not come back in 30 s")
        await asyncio.to_thread(run)

    async def zen_logout(self) -> None:
        self.zen_key = ""

    async def refresh_models(self) -> list[str]:
        if self.warp:
            try:
                await self.warp_health()
            except RunnerError:
                return self.models
        code, text = await self.cli("models", "--standalone", timeout=60)
        self.models = [m for m in text.split() if is_free(m)] if code == 0 else []
        return self.models

    async def reload(self) -> None:
        await self.cli("reload", timeout=30)

    def target(self, model: str) -> list[str]:
        """CLI flags for a tier name or a free model id. Raises ValueError for anything else."""
        if model in TIERS:
            return ["--agent", model]
        if is_free(model) and model in self.models:
            return (["--agent", self.agent] if self.agent else []) + ["--model", model]
        raise ValueError(f"unknown or paid model: {model}")

    async def ask(self, model: str, prompt: str, timeout: float) -> tuple[str, str, float]:
        """Collect the same structured CLI events used by streaming chat."""
        start = time.monotonic()
        try:
            reply = "".join([part async for part in self.stream(model, prompt, timeout)])
            status = "ok" if reply else "empty"
        except RunnerError as error:
            status, reply = error.status, error.text
        return status, reply, round(time.monotonic() - start, 1)

    async def stream(self, model: str, prompt: str, timeout: float) -> AsyncIterator[str]:
        """Yield assistant text events from the CLI.

        The pinned CLI emits completed text parts, not live token deltas.
        Raises ValueError for unknown/paid models and RunnerError on CLI failure
        or timeout. Kills the child when the generator closes or is cancelled.
        """
        flags = self.target(model)  # raises ValueError before starting
        if self.retry_after:
            raise RunnerError("quota", self.quota_message())
        if self.warp:
            await self.warp_health()
        extra = {"user": self.user, "group": self.user} if self.user and os.name == "posix" and os.geteuid() == 0 else {}
        try:
            proc = await asyncio.create_subprocess_exec(
                self.binary, "run", "--standalone", *flags, "--format", "json", prompt,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL, env=self._env(), cwd=self.home, **extra)
        except OSError as error:
            raise RunnerError("error", str(error))

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        def kill_child():
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass

        timeout_handle = loop.call_at(deadline, kill_child)
        try:
            got_text = False
            error_text = ""
            buffer = bytearray()
            assert proc.stdout is not None
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise RunnerError("timeout", f"timeout after {timeout:g}s")
                try:
                    chunk = await asyncio.wait_for(proc.stdout.read(65536), timeout=remaining)
                except TimeoutError:
                    raise RunnerError("timeout", f"timeout after {timeout:g}s")
                buffer.extend(chunk if chunk else b"\n")
                while (end := buffer.find(b"\n")) >= 0:
                    if loop.time() >= deadline:
                        raise RunnerError("timeout", f"timeout after {timeout:g}s")
                    line = bytes(buffer[:end])
                    del buffer[:end + 1]
                    event = _parse_event(line.decode(errors="replace").strip())
                    if event:
                        if event.get("type") == "error":
                            error = event.get("error")
                            error_text = str(error.get("message") or error.get("data") or "CLI error") if isinstance(error, dict) else str(error or "CLI error")
                            if await self.remember_quota(json.dumps(event)):
                                raise RunnerError("quota", self.quota_message())
                        delta = _extract_text(event)
                        if delta:
                            got_text = True
                            yield delta
                if not chunk:
                    break
            try:
                await asyncio.wait_for(proc.wait(), max(0, deadline - loop.time()))
            except TimeoutError:
                raise RunnerError("timeout", f"timeout after {timeout:g}s")
            if loop.time() >= deadline:
                raise RunnerError("timeout", f"timeout after {timeout:g}s")
            if proc.returncode != 0 or error_text:
                raise RunnerError("error", error_text or f"CLI exited {proc.returncode}")
            if not got_text:
                raise RunnerError("empty", "CLI produced no text")
        finally:
            timeout_handle.cancel()
            kill_child()


class RunnerError(Exception):
    """CLI failure. .status is "error", "timeout" or "empty". .text has details."""

    def __init__(self, status: str, text: str = ""):
        super().__init__(f"Runner error ({status}): {text}" if text else f"Runner error ({status})")
        self.status = status
        self.text = text


def _parse_event(line: str) -> dict | None:
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return event if isinstance(event, dict) else None


def _extract_text(event: dict) -> str:
    """Return the assistant text delta in a JSON event, or "". Only text parts carry it."""
    part = event.get("part")
    if not isinstance(part, dict) or part.get("type") != "text":
        return ""
    text = part.get("text")
    return text if isinstance(text, str) else ""


def write_config(home: Path, tiers: dict[str, str], owner: str | None = None) -> Path:
    path = home / ".config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(agents_config(tiers), indent=2) + "\n", encoding="utf-8")
    if owner and os.name == "posix" and os.geteuid() == 0:
        for p in (path, path.parent, path.parent.parent):
            shutil.chown(p, owner, owner)
    return path
