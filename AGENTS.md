# OpenCodeService

Installs the official OpenCode **CLI** only, via `run.bat`. No web app, no Docker, no port.

## Agent instructions

Edit `AGENTS.md`; `CLAUDE.md` only imports it through `@AGENTS.md`.

## Rules

- CLI only. Do not add the web app, a gate, Docker or a server.
- Install with pnpm (`pnpm add -g opencode-ai`), never npm.
- Do not add an API or proxy that exposes OpenCode free models to other apps, client imitation, or rotation or fallback across free models.
- Never read or print `.env` or `data/`.
- Tiers live in `opencode.json`. `run.bat` copies it to `%USERPROFILE%\.config\opencode` and never overwrites an existing file.
