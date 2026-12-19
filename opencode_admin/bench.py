"""Benchmark the OpenCode free models and group them into the four tiers.

usage: python -m opencode_admin.bench [check]

Sends one tiny prompt to every free `opencode/` model through the CLI, logs ok/seconds, groups each model into
light, standard, heavy or extreme by name (tiers.py, same rules as OmniRouteService), then asks before setting
each tier's agent in opencode.json to its best working model. Nothing is disabled or removed.
It sends real requests, so it uses free-model quota. Paid models are never tested.
The admin page runs the same code (`run_all`) and stores the rows in its database.
"""
import asyncio
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

from .runner import TIERS, Runner, is_free
from .tiers import intel

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / ".analysis" / "_opencode_tests.csv"
FIELDS = ["id", "tier", "score", "status", "seconds", "detail", "tested_at"]
PROMPT = "User: Reply with the word OK."


def tier_of(score: int) -> str:
    """Same cut-offs as OmniRouteService. A score under 30 is a guard or tiny model and gets no tier."""
    return "" if score < 30 else "extreme" if score >= 90 else "heavy" if score >= 78 else "standard" if score >= 55 else "light"


def best_per_tier(rows: list[dict]) -> dict[str, str]:
    """Best working model of each tier: highest score, then fastest. A tier with no working model is absent."""
    best: dict[str, dict] = {}
    for r in rows:
        if r["status"] != "ok" or not r["tier"]:
            continue
        key = (-int(r["score"]), float(r["seconds"]))
        if r["tier"] not in best or key < best[r["tier"]]["key"]:
            best[r["tier"]] = {"key": key, "id": r["id"]}
    return {t: v["id"] for t, v in best.items()}


async def probe(runner: Runner, model: str, timeout: float) -> dict:
    status, text, seconds = await runner.ask(model, PROMPT, timeout)
    score = intel(model.split("/", 1)[-1].lower())[0]
    return {"id": model, "tier": tier_of(score), "score": score, "status": status, "seconds": seconds,
            "detail": "" if status == "ok" else " ".join(text.split())[-200:],
            "tested_at": datetime.now().isoformat(timespec="seconds")}


async def run_all(runner: Runner, models: list[str], parallel: int, timeout: float, on_row=None) -> list[dict]:
    """Test every model, `parallel` at a time. `on_row(row, done, total)` is called as each result arrives."""
    slots, rows = asyncio.Semaphore(parallel), []

    async def one(model: str) -> dict:
        async with slots:
            return await probe(runner, model, timeout)

    for done, task in enumerate(asyncio.as_completed([one(m) for m in models]), 1):
        row = await task
        rows.append(row)
        if on_row:
            on_row(row, done, len(models))
    return rows


async def main() -> None:
    runner = Runner(agent=None)  # on a PC the user's own agents apply; the container uses the `chat` agent
    models = await runner.refresh_models()
    if not models:
        sys.exit("No free models found. Is `opencode` installed and on PATH?")
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, FIELDS)
        writer.writeheader()

        def show_row(row: dict, done: int, total: int) -> None:
            writer.writerow(row)
            file.flush()
            print(f"[{done}/{total}] {row['status']:<8} {row['seconds']:>5}s  {row['tier'] or '-':<8} {row['id']}")

        rows = await run_all(runner, models, 2, 120, show_row)
    print("\nTier groups:")
    for tier in TIERS:
        names = [f"{r['id']} ({r['status']})" for r in sorted(rows, key=lambda r: -int(r["score"])) if r["tier"] == tier]
        print(f"  {tier}: {', '.join(names) or 'none'}")
    if input("Set each tier's agent to its best working model in opencode.json? [y/N] ").strip().lower() == "y":
        path = ROOT / "opencode.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        for tier, model in best_per_tier(rows).items():
            if tier in config.get("agents", {}):
                config["agents"][tier]["model"] = model
                print(f"  {tier} -> {model}")
        path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        print("Tiers with no working model keep their old model. Copy opencode.json to ~/.config/opencode to use it.")


def check() -> None:
    row = lambda i, t, s, st, sec: {"id": i, "tier": t, "score": s, "status": st, "seconds": sec}
    rows = [row("a", "heavy", 80, "ok", 9), row("b", "heavy", 88, "timeout", 1), row("c", "heavy", 80, "ok", 4),
            row("d", "light", 40, "error", 1), row("e", "", 22, "ok", 1)]
    assert best_per_tier(rows) == {"heavy": "c"}
    assert [tier_of(s) for s in (22, 30, 55, 78, 90)] == ["", "light", "standard", "heavy", "extreme"]
    assert is_free("opencode/big-pickle") and is_free("opencode/x-free") and not is_free("opencode/gpt-5") and not is_free("other/x-free")
    print("ok")


if __name__ == "__main__":
    check() if sys.argv[1:] == ["check"] else asyncio.run(main())
