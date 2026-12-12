# OpenCodeService

The official [OpenCode](https://opencode.ai/docs/web/) web app, self-hosted in Docker for one person with their own account. Port `29655`.

It is not an API for other apps. OpenCode limits free chat models to its own client ([docs](https://opencode.ai/docs/zen/), [terms](https://opencode.ai/legal/terms-of-service)).

## Deploy

On Windows, run `run.bat` and choose **1 Deploy**. It copies the project files to `lex@scutiserver1.local:/media/ZimaOS-HD/Apps/ModelEngines/OpenCodeService` and starts nothing.

## First run on the server

1. Copy `.env.example` to `.env`, set `OPENCODE_PASSWORD`, and run `chmod 600 .env`.
2. Run `docker compose up -d`.
3. Open `http://scutiserver1.local:29655` and enter that password on the sign-in page. API clients can still use Basic auth as `opencode`.
4. Connect your OpenCode account in the app.

Do not expose this port to the internet over plain HTTP. The app can run commands inside the container. The only public route is the Funnel port below, which adds TLS.

## Tiers

`opencode.json` defines one agent per tier. Switch agents by hand. There is no rotation or automatic fallback.

| Agent | Model |
|---|---|
| `light` | `nemotron-3.5-lightning-free` |
| `standard` (default) | `mimo-v2.6-flash-free` |
| `heavy` | `deepseek-v4.1-flash-free` |
| `extreme` | `big-pickle` |

Free models change often. Edit `opencode.json` and restart the container when one goes away. The tier choice is a first guess and is not benchmarked.

Several free models keep prompts or use them for training. Keep secrets and private code out of `workspace/`.

## Data

Back up `data/` (sessions, account sign-in, settings) and `workspace/` (your projects).

## ServiceHub

Add the service by hand with `http://host.docker.internal:29655` and turn on `new_tab`. OpenCode documents no base path, so the `/s/<id>/` proxy is not expected to work. `GET /health` returned 200 without sign-in on `2.4.5`, although OpenCode does not document that path.

## Public access with Tailscale Funnel

Funnel serves OpenCode on its own port, next to Ember on 443: `https://<server>.<tailnet>.ts.net:8443` (`tailscale funnel status` prints it). Funnel allows only 443, 8443 and 10000. OpenCode has no base path, so it cannot share Ember's port under a path.

Anyone on the internet can reach the sign-in page, and a signed-in user can run commands in the container. Before turning it on, set a long random `OPENCODE_PASSWORD` in `.env` (`docker compose up -d` to apply), and keep secrets out of `workspace/`.

On the server (drop the `docker exec tailscale` prefix if Tailscale runs on the host):

```
docker exec tailscale tailscale funnel --bg --https=8443 29655
docker exec tailscale tailscale funnel status
```

Turn it off with `docker exec tailscale tailscale funnel --https=8443 off`. This leaves Ember's Funnel on 443 alone.
