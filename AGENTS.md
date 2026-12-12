# OpenCodeService

The official OpenCode web app in Docker on port **29655**. Configuration plus a small sign-in page.

## Agent instructions

Edit `AGENTS.md`; `CLAUDE.md` only imports it through `@AGENTS.md`.

## Rules

- Run the official image unmodified.
- `Caddyfile` and `login.html` are a sign-in gate only: OpenCode still checks the password. Keep it that way.
- Do not add an API or proxy that exposes OpenCode free models to other apps, client imitation, or rotation or fallback across free models.
- Never read or print `.env` or `data/`.
- `.env` holds startup values only. `OPENCODE_PASSWORD` is secret.
- Tiers live in `opencode.json`.
- The image has no documented base path. Register it in ServiceHub with `new_tab`. `GET /health` returns 200 without sign-in on `2.4.5` (undocumented).
