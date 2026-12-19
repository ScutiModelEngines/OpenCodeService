"""usage: python -m opencode_admin [serve | reset-password] [--port N] [--data DIR]

serve           start the admin page (default)
reset-password  remove the admin password; the next start prints a new setup code in the log
Startup overrides (all optional): DATA_DIR, OC_HOME, OC_USER, PORT.
"""
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from .app import Admin, create_app
from .runner import Runner
from .store import Store

ROOT = Path(__file__).resolve().parent.parent


def seed_tiers() -> dict[str, str]:
    """Tier -> model from the tracked opencode.json: the first values before anyone edits them in the page."""
    agents = json.loads((ROOT / "opencode.json").read_text(encoding="utf-8")).get("agents", {})
    return {t: a["model"] for t, a in agents.items() if "model" in a}


async def open_store(data: Path) -> Store:
    data.mkdir(parents=True, exist_ok=True)
    return await Store(str(data / "admin.db")).open()


async def reset_password(data: Path) -> None:
    store = await open_store(data)
    await store.db.execute("DELETE FROM settings WHERE key='password_hash'")
    await store.db.commit()
    await store.close()
    print("Password removed. Start the service and use the setup code printed in its log.")


def serve() -> None:
    import uvicorn

    data = Path(os.environ.get("DATA_DIR", ROOT / "data"))
    home = Path(os.environ.get("OC_HOME", data / "oc-home"))
    user = os.environ.get("OC_USER") or None
    home.mkdir(parents=True, exist_ok=True)

    data.mkdir(parents=True, exist_ok=True)
    data.chmod(0o700)  # the CLI child runs as another user and must not read the database or keys
    admin = Admin(Store(str(data / "admin.db")), Runner(user=user, home=home), data, home, seed_tiers(), user)
    uvicorn.run(create_app(admin), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), log_level="info")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = sys.argv[1:]
    for flag, name in (("--port", "PORT"), ("--data", "DATA_DIR")):
        if flag in args:
            i = args.index(flag)
            os.environ[name] = args[i + 1]
            del args[i:i + 2]
    command = args[0] if args else "serve"
    if command == "reset-password":
        asyncio.run(reset_password(Path(os.environ.get("DATA_DIR", ROOT / "data"))))
    elif command == "serve":
        serve()
    else:
        sys.exit(__doc__)
