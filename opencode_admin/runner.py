"""Run the OpenCode CLI for one prompt. Only free models and the four tiers can be asked for."""
import asyncio
import json
import os
import re
import shutil
import time
from pathlib import Path

TIERS = ["light", "standard", "heavy", "extreme"]
CHAT_AGENT = "chat"  # an agent that may not use tools: a prompt cannot make it read files or run commands
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
FREE_EXTRA = {"big-pickle"}  # free models whose id does not end in -free
DENY_ALL = [{"action": "*", "resource": "*", "effect": "deny"}]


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


class Runner:
    """Runs `opencode` as a child process. In a container started as root, the child drops to `user`."""

    def __init__(self, binary: str | None = None, user: str | None = None, home: Path | None = None, agent: str | None = CHAT_AGENT):
        self.binary = binary or shutil.which("opencode") or str(Path.home() / ".opencode" / "bin" / "opencode")
        self.user, self.home, self.agent = user, home, agent
        self.models: list[str] = []
        self.zen_key = ""  # the saved OpenCode Zen key; the CLI keeps its own copy through `auth login`

    def _env(self) -> dict:
        keep = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "TERM")}
        return {**keep, "HOME": str(self.home)} if self.home else dict(os.environ)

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
        """Store a Zen API key in the CLI. The form field name differs between versions, so try each."""
        text = ""
        for field in ("key", "apiKey"):
            code, text = await self.cli("auth", "login", "opencode", "--method", "key", "--answer", f"{field}={key}", timeout=60)
            if code == 0 and "Unknown form field" not in text:
                return True, text
        return False, text

    async def zen_logout(self) -> None:
        await self.cli("auth", "logout", "opencode", timeout=60)

    async def refresh_models(self) -> list[str]:
        code, text = await self.cli("models", timeout=60)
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
        """Return (status, text, seconds). Status is ok, error, timeout or empty."""
        flags = self.target(model)
        start = time.monotonic()
        code, text = await self.cli("run", *flags, prompt, timeout=timeout)
        status = "timeout" if code == -1 else "error" if code else "ok"
        reply = clean_reply(text) if status == "ok" else text
        if status == "ok" and not reply:
            status = "empty"
        return status, reply, round(time.monotonic() - start, 1)


def write_config(home: Path, tiers: dict[str, str], owner: str | None = None) -> Path:
    path = home / ".config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(agents_config(tiers), indent=2) + "\n", encoding="utf-8")
    if owner and os.name == "posix" and os.geteuid() == 0:
        for p in (path, path.parent, path.parent.parent):
            shutil.chown(p, owner, owner)
    return path
