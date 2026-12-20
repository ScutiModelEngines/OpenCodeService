# OpenCodeService

Two parts: the official OpenCode **CLI** (installed by `run.bat` on Windows, `install.sh` on Linux) and an **admin web page** (`opencode_admin/` + `web/`, Docker, port `29655`) with Playground, API keys, Models and tiers, VPN, and Settings.

## Agent instructions

Edit `AGENTS.md`; `CLAUDE.md` only imports it through `@AGENTS.md`.

## Rules

- Never use OpenCode's own web UI (`opencode web`, `opencode serve` pages, the old `ghcr.io/anomalyco/opencode` image). The admin page is ours and drives the CLI (`opencode run`).
- CLI install: the official script, pinned to the version in the `Dockerfile` (`run.bat` option 1 on Windows through Git bash, `install.sh` on Linux, the image the same way). npm and pnpm only ship the 1.x line, which lacks `--standalone`. The page runs `opencode run --standalone` so each call sees the current proxy and key.
- Other apps may call the models through the admin page's key-protected API (`/v1/chat/completions`, owner's decision 2026-12-20). Only free models and the four tiers; no client imitation; no rotation or fallback across models; keys stay hashed.
- Settings and secrets live in the SQLite database under `data/` and are edited in the page. `.env` holds only startup overrides (`SERVICE_PORT`, `SERVICE_BIND`). First admin password: setup code printed in the log. `python -m opencode_admin reset-password` removes it.
- The CLI child runs as the unprivileged user `oc` with agents that deny all tools, in a container where `/data` is root-only. Keep it that way: a prompt must not be able to read the database or run commands.
- ServiceHub: bind `0.0.0.0`, `GET /health` without sign-in, relative URLs only, `extra_hosts` in Compose.
- Never read or print `.env` or `data/`.
- `opencode.json` seeds the tiers (first start, and `run.bat`/`install.sh` copy it to a PC or server user's `.config/opencode`, never overwriting). After that the page's tier map in the database wins.
- `python -m opencode_admin.bench` tests only free models and groups them into tiers. It never disables or removes a model.
- `opencode_admin/tiers.py` is the same scoring file as in `AI/ModelEngines/OmniRouteService/tools/`, plus rules for `deepseek-v4.1-flash` and `big-pickle`. Keep the shared rules in step.
- Tests: `tests/test_core.py` (menu 5 in `run.bat`). The Docker image and the real CLI are not tested by it.
