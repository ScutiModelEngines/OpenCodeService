# OpenCodeService

Installs the official [OpenCode](https://opencode.ai/docs/) CLI on this PC. CLI only: no web app, no Docker, no port.

It is not an API for other apps. OpenCode limits free chat models to its own client ([docs](https://opencode.ai/docs/zen/), [terms](https://opencode.ai/legal/terms-of-service)).

## Install on Windows

Run `run.bat`:

1. **Install or update the OpenCode CLI**: `pnpm add -g opencode-ai@latest`.
2. **Copy tier config**: puts `opencode.json` in `%USERPROFILE%\.config\opencode`. An existing file is kept; merge by hand.

Then run `opencode` in a project folder and connect your account.

## Install on Linux

Run `./install.sh`. It runs the official install script from opencode.ai (no Node needed), then copies `opencode.json` to `~/.config/opencode`. An existing file is kept. Update the server copy with `git pull`.

## Tiers

`opencode.json` defines one agent per tier. Switch agents by hand. There is no rotation or automatic fallback.

| Agent | Model |
|---|---|
| `light` | `nemotron-3.5-lightning-free` |
| `standard` (default) | `mimo-v2.6-flash-free` |
| `heavy` | `deepseek-v4.1-flash-free` |
| `extreme` | `big-pickle` |

Free models change often. Edit `opencode.json` when one goes away. The tier choice is a first guess and is not benchmarked.

Several free models keep prompts or use them for training. Keep secrets and private code out of prompts.
