# OpenCodeService

Installs the official OpenCode **CLI** only: `run.bat` on Windows, `install.sh` on Linux (the server). No web app, no Docker, no port.

## Agent instructions

Edit `AGENTS.md`; `CLAUDE.md` only imports it through `@AGENTS.md`.

## Rules

- CLI only. Do not add the web app, a gate, Docker or a server.
- Windows: install with pnpm (`pnpm add -g opencode-ai`), never npm. Linux: `install.sh` runs the official install script, because the server has no Node.
- Do not add an API or proxy that exposes OpenCode free models to other apps, client imitation, or rotation or fallback across free models.
- Never read or print `.env` or `data/`.
- Tiers live in `opencode.json`. `run.bat` and `install.sh` copy it to the user's `.config/opencode` and never overwrite an existing file.
