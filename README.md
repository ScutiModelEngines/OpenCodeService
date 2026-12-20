# OpenCodeService

Self-hosted admin page for the official [OpenCode](https://opencode.ai/docs/) CLI, plus the scripts that install the CLI. It does not use OpenCode's own web UI.

The page has five views: **Playground** (send one prompt to a tier or free model), **API keys** (keys that let other apps call the models), **Models and tiers** (benchmark and tier groups), **VPN** (provider, connection, registration, keys and IP checks), and **Settings** (default model, time limit, parallel prompts, admin password). Port `29655`.

OpenCode limits free chat models to its own client ([docs](https://opencode.ai/docs/zen/), [terms](https://opencode.ai/legal/terms-of-service)). The API calls the CLI, not an imitation of it, but check the terms before you give a key to another app.

## Run on the server

The server folder is a git clone. From the project folder run `run.bat` and choose **4**, or on the server:

```bash
cd /media/ZimaOS-HD/Apps/ModelEngines/OpenCodeService
git pull && docker compose up -d --build
```

1. Read the setup code in the log: `docker compose logs admin | grep "setup code"`.
2. Open `http://scutiserver1.local:29655`, enter the code and choose an admin password.
3. Open **API keys**, create a key (shown once) and use it:

```bash
curl http://scutiserver1.local:29655/v1/chat/completions -H "Authorization: Bearer <key>" -H "Content-Type: application/json" -d '{"model":"heavy","messages":[{"role":"user","content":"hi"}]}'
```

`model` is `light`, `standard`, `heavy`, `extreme` or a free model id such as `opencode/big-pickle`. Paid models are refused. `stream: true` and `tools` work: the CLI gives whole text parts, so a stream is coarse (usually one content chunk). Tools are emulated: the model is asked to answer with `<tool_call>{...}</tool_call>`, which becomes `tool_calls`; the CLI never runs a tool. With `tools` the reply is held until complete. Quality depends on the model. No token usage in replies. `GET /v1/models` lists what is allowed.

Forgot the password: `docker compose exec admin python -m opencode_admin reset-password`, restart, and use the new setup code from the log.

Back up `data/` (`admin.db` holds keys, tiers, settings; `secret.key` signs sessions). Do not expose this port to the internet over plain HTTP. Add it to ServiceHub by hand with `http://host.docker.internal:29655`; the page uses relative URLs, so the `/s/<id>/` proxy should work (not tested).

Upgrade the CLI inside the image: change `OPENCODE_VERSION` in `Dockerfile` and rebuild. The prompt runs as an unprivileged user with every tool denied, so it can chat but cannot read files or run commands.

## Use the CLI directly

### Windows

Run `run.bat`:

1. **Install or update the OpenCode CLI**: official install script, pinned to 2.6.5 (needs Git bash).
2. **Copy tier config**: puts `opencode.json` in `%USERPROFILE%\.config\opencode`. An existing file is kept; merge by hand.

5. **Run the admin page on this PC**: no Docker, open `http://localhost:29655`. Use the **VPN** page to configure an installed local WARP client or another reachable VPN proxy.

Then run `opencode` in a project folder and connect your account.

### Linux

Run `./install.sh`. It runs the official install script from opencode.ai (no Node needed), then copies `opencode.json` to `~/.config/opencode`. An existing file is kept. Update the server copy with `git pull`.

## VPN (optional, ProtonVPN Free)

Routes only the OpenCode CLI's traffic through a `gluetun` container, so opencode.ai sees the VPN's IP.

1. In your Proton account make a WireGuard config for a free server. On the **VPN** page, add its `PrivateKey` with a name and a region (country). Add as many keys as you like, in any regions.
2. `docker compose --profile vpn up -d`.
3. Select ProtonVPN on the **VPN** page. Its default proxy is `http://gluetun:8888` when the box is blank. Keep the vpn profile running when using ProtonVPN.
4. **Use** picks the active key and region. The container restarts itself within seconds (its start script watches `data/vpn/active.env`; no Docker socket). **Reconnect VPN** switches to the next key of the same region, or just reconnects when the region has one key.

Keys are stored in `data/vpn/keys.json` (mode 600, never sent back to the page). The VPN hides your IP from opencode.ai only. The Zen key still identifies you. Not tested against a real Proton account.

## Cloudflare WARP

The standard Docker deployment starts a sidecar using the official [Cloudflare client](https://developers.cloudflare.com/warp-client/get-started/). Open the **VPN** page, select **Cloudflare WARP**, clear any old proxy override, and save. In the WARP card, accept Cloudflare's terms and click **Register** once, then use **Connect** and **Disconnect**. The registration persists in the `warp-state` Docker volume and is reused when the container restarts. The proxy and control socket are private to the Compose deployment.

When running the admin service directly without Docker, install and connect the official desktop client in Local proxy mode. The blank proxy field uses `http://127.0.0.1:40000`.

Check IP verifies WARP's connection using Cloudflare's trace endpoint. Chat requests check tunnel health before starting and return an unavailable error if the check fails. Each subsequent request rechecks a failed connection, allowing service to resume when the Cloudflare client recovers. Manual disconnect is respected. The service sets proxy variables only for its CLI subprocesses.

When OpenCode reports a free-quota error, the service uses the upstream retry interval or reset timestamp when available, saves the cooldown to SQLite, and returns HTTP 429 with `Retry-After` for new chat requests. Streaming and benchmark requests share the cooldown. The admin UI shows a live countdown and the local expiry date and time. When OpenCode supplies no retry time, the service uses a one-hour estimated cooldown and labels it as an estimate.

## Tiers

`opencode.json` defines one agent per tier. It seeds the admin page; after that the page's tier map wins. Name-based groups: `light` none yet (it keeps the old model), `standard` lightning, `heavy` mimo, deepseek, nemotron super-vl, `extreme` big-pickle. Switch agents by hand. There is no rotation or automatic fallback.

| Agent | Model |
|---|---|
| `light` | `nemotron-3.5-lightning-free` |
| `standard` (default) | `nemotron-3.5-lightning-free` |
| `heavy` | `deepseek-v4.1-flash-free` |
| `extreme` | `big-pickle` |

## Benchmark

Run `run.bat` and choose **3** (or `run.bat bench`; on Linux `python3 -m opencode_admin.bench`). It:

1. Lists the free models (`opencode models`: ids ending in `-free`, plus `big-pickle`). Paid models are never tested.
2. Sends each one a tiny prompt with `opencode run --model` (2 at a time, 120 s limit) and logs `ok`, `error`, `timeout` or `empty` with the seconds to `.analysis/_opencode_tests.csv` (ignored by Git).
3. Groups every model into a tier by name and size (`opencode_admin/tiers.py`, the rules OmniRouteService uses): score 90+ `extreme`, 78+ `heavy`, 55+ `standard`, 30+ `light`. Below 30 gets no tier.
4. Asks **Set each tier's agent to its best working model?** Yes sets each agent's `model` in `opencode.json` to the highest-scoring working model of its group (fastest on a tie). A tier with no working model keeps its old model.

Nothing is disabled or removed: a failing model stays listed and is retested next run. It does not test tool calls. It sends real requests, so it uses free-model quota. The page runs the same benchmark from **Models and tiers**.

Free models change often. Edit `opencode.json` when one goes away. The tier choice is a first guess and is not benchmarked.

Several free models keep prompts or use them for training. Keep secrets and private code out of prompts.
