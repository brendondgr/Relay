<!-- gaifa-setup
id = "relay"
title = "LLM Relay"
models = []
scan = []
summary = "LLM Relay: one OpenAI-compatible endpoint for every chat model, local or remote, with usage charts"
gpu = false
disk_gb = 0.35
needs = ["uv"]
after = []                     # not opencode, though the relay starts after it: OpenCode is optional (setup `after` brings a setup along)
recommended = true   # offered first for chat (GAIFA capability-enablement 1.4)
check = "gaifa check relay --start"

[[steps]]
run = "gaifa install relay"
what = "makes web/backend/.venv/ from uv.lock (about 51 MB) and, when npm is on PATH, builds the dashboard (about 290 MB of node_modules/, a few minutes); without npm it skips the build, and the relay runs without its page"

[[variants]]                    # plan 39.1: no GPU work, so one variant everywhere; tested on Linux
accel = "cpu"
os = ["linux", "wsl", "darwin"]
tested = ["linux"]
-->

# LLM Relay: setup

**The easy way:** paste the text of `gaifa setup --prompt relay` into your coding agent (Claude Code, Codex): it reads this doc, runs the same commands and checks, and can fix what goes wrong. Or run `gaifa setup relay` yourself.

The format is in [docs/mods.md §9](../../../docs/mods.md#9-setup-docs).

## What it is

The `relay` mod (port 4000) is the LLM Relay, formerly DashLLM: an OpenAI-compatible proxy with routing, SSH tunnels and usage analytics. It runs no model itself. Every chat model in GAIFA goes through it: the agent, the Auto judge and Chat call `http://127.0.0.1:4000/v1`, and the `lcpp` and `vllm` mods publish their running models to it. It has two parts: a FastAPI backend in `web/backend/.venv/`, and an Astro + React dashboard built once into `web/frontend/dist/`, which the backend serves at `/` (the mod's page in GAIFA).

**Its own repository:** this folder is [brendondgr/Relay](https://github.com/brendondgr/Relay) (`main`), a git submodule of GAIFA. `gaifa setup relay` checks it out when the clone didn't (`git clone --recurse-submodules` does), and `gaifa repos update relay` brings in what's new (GAIFA's [mods.md §10](../../../docs/mods.md#10-mods-with-their-own-repository)).

## Tested with

Read from this machine on 2026-10-21:

| Part | Version |
|---|---|
| Relay | 0.4.2 |
| Python | 3.12.13 (uv-managed), in `web/backend/.venv/` from `web/backend/uv.lock` |
| fastapi, uvicorn, httpx | 0.139.0, 0.49.0, 0.28.1 |
| pydantic, pydantic-settings | 2.13.4, 2.14.2 |
| Node, npm | 22.23.1, 10.9.8 (host packages; only for the build) |
| astro, @astrojs/react, react, echarts | 5.18.2, 4.4.2, 19.2.7, 5.6.0 (from `web/frontend/package-lock.json`) |

## Prerequisites

- [The hub](../../../docs/setup/hub.md), and `uv` on `PATH`.
- Node 22 and npm, for the dashboard build ([host.md §3](../../../docs/setup/host.md#3-packages)). They're optional, so the block's `needs` leaves npm out: without npm, `gaifa install relay` skips the build, and the backend installs and runs (the API, `/v1` and every endpoint work); only the page is missing until you build it (below).
- No GPU, no models, no account.
- Optional: [OpenCode](../../opencode/setup/opencode.md), installed first, if you want the `agent` endpoint.

## Install

```bash
gaifa install relay
```

Runs `gaifa-install.sh`:
1. `uv sync --python 3.12` in `web/backend/` makes `.venv/` from `uv.lock` (about 51 MB).
2. If `web/frontend/dist/` doesn't exist and `npm` is on `PATH`: `npm ci && npm run build` in `web/frontend/` (about 290 MB of `node_modules/` from the npm registry; the built `dist/` is small).

After changing the dashboard's source, rebuild it by hand:

```bash
cd services/relay/web/frontend && npm ci && npm run build
```

### A new machine starts with no upstreams

The relay's endpoints live in its database, `data/databases/relay.db` (gitignored). A fresh one has none. They come from:
- **lcpp**: each llama.cpp instance registers itself as `lcpp:<port>` when it's ready, under its catalog id and nicknames (`<your-model>`; on the machine these docs were written on, for example, `gemma4-26B`), and is removed when it stops. See [llama.cpp](../../lcpp/setup/llama-cpp.md).
- **vllm**: the loaded profile registers under its `alias` (`Qwen3-0.6B-vLLM`, …). See [vLLM](../../vllm/setup/vllm.md).
- **OpenCode**: at start the relay adds an `opencode` endpoint (alias `agent`) when `OPENCODE_ENABLED` is on and it finds the Basic credential that the opencode mod mints. Without the credential it logs a warning and adds nothing.
- **By hand**: the Endpoints view on the relay's page, or `POST /admin/endpoints` (any OpenAI-compatible server, local, hosted or behind an SSH tunnel; see [Adding a hosted provider](#adding-a-hosted-provider)).

On the machine these docs were written on, for example, there is also `skynet`: a remote vLLM box reached through an SSH tunnel (`ssh -N -L 127.0.0.1:9090:localhost:9090 skynet`). It exists only there; yours would be a tunnel to your own host, under your own name. Tunnels aren't connected at start; they're connected from the Endpoints view.

## Choosing models

The relay runs no model and downloads none, so it has no suggestions. Which models it lists is up to you: any OpenAI-compatible server works, local or remote. For local ones, pick models in [llama.cpp](../../lcpp/setup/llama-cpp.md) (any GGUF) or [vLLM](../../vllm/setup/vllm.md) (Hugging Face repos), and they appear here while they run; for hosted ones, add an endpoint (below) or use [OpenCode](../../opencode/setup/opencode.md)'s free models. Each model is listed under its alias, the name clients send as `model`.

### Adding Claude, OpenAI or Gemini

The quickest way to a cloud model: **Settings → LLMs → Add a server** in GAIFA. Pick **Anthropic (Claude)**, **OpenAI** or **Google Gemini**, paste your key, and **Add server**. The relay fills in the URL and a short name (`claude`, `openai`, `gemini`), reads the provider's model list with your key (never a hardcoded list; a rejected key shows its error on the server's card), and lists each model as `<short name>/<model>`, for example `claude/claude-opus-5-5`, in the Chat page's model menu under **Cloud**. **Models** on the card hides the ones you don't want in the menu.

Cloud models answer **chats only**: the relay refuses a request to them that doesn't say it's a chat (`RELAY_CLOUD_REQUIRES_PURPOSE=1`, set by GAIFA), so the Auto judge, page screening and other background work never reach a paid provider. Every chat turn on them is billed by the provider.

With the API (read the key without echoing it):

```bash
read -rs KEY
```

```bash
curl -s -X POST http://127.0.0.1:4000/admin/endpoints -H 'content-type: application/json' \
  -d '{"name": "Claude", "preset": "anthropic", "upstream_key": "'"$KEY"'"}'
```

Expect `201` with `"kind": "cloud"`, `"has_key": true` and `"key_hint"` (the key's last four characters; the key itself is never returned). `preset` is `anthropic`, `openai` or `gemini`. Then `curl -s http://127.0.0.1:4000/admin/endpoints/<id>/models` lists what the key can use. How each provider is translated: `docs/cloud.md`.

### Adding a hosted provider

Any other OpenAI-compatible API (OpenRouter, a hosted vLLM):

With no local LLM (or no GPU), a hosted API gives Chat and the agent a model. `protocol` on an endpoint is the only field the relay dispatches on: **`anthropic`** and **`gemini`** (the presets above), **`openai`**, any OpenAI-compatible server (llama.cpp, vLLM, Ollama, or a hosted API such as OpenAI or OpenRouter), and **`opencode`**, the OpenCode agent server, which the relay adds by itself (above). A hosted provider is an `openai` endpoint:

| Field on the page | API field | Value |
|---|---|---|
| name | `name` | any label, such as `openrouter` |
| type | `server_type` | **OpenAI-compat** (`openai`); it's only a label, `protocol` (`openai`, the default) is what counts |
| URL | `base_url` | the provider's base URL, with `/v1`: `https://api.openai.com/v1` (OpenAI) or `https://openrouter.ai/api/v1` (OpenRouter). The relay adds `/models` and `/chat/completions` to it |
| api key | `upstream_key` | your key from the provider. The relay sends it upstream as `Authorization: Bearer <key>`; callers of the relay never see it, and the API only reports `has_key`. It's kept as plain text in `data/databases/relay.db` (and so in `gaifa backup`'s archive) |
| available models | `available_models` | the provider's model ids you want, one per line: each is listed in the relay's `/v1/models` and reaches this endpoint with that exact id. Leave none and only the alias is listed |
| alias | `alias` | optional: one extra name for the endpoint; a request for it goes to `model_override` (API only) or else the first model the provider lists, so prefer naming models |

Model ids are the provider's own: OpenRouter's are `provider/model`, listed publicly by `curl -s https://openrouter.ai/api/v1/models`; OpenAI's by `curl -s https://api.openai.com/v1/models -H "Authorization: Bearer $KEY"`. An id must be unique across the relay: one that another endpoint already serves or uses as its alias is refused (`422`, naming that endpoint).

**On the page:** Endpoints → **+ Add endpoint**, fill in the fields above, **Save endpoint**. The relay probes it at once (`GET <base_url>/models` with the key), and again every 15 s (`RELAY_PROBE_INTERVAL`); a wrong key or URL shows in its health and its last error.

**With the API** (from this machine; read the key without echoing it, so it stays out of your shell history):

```bash
read -rs KEY
```

```bash
curl -s -X POST http://127.0.0.1:4000/admin/endpoints -H 'content-type: application/json' \
  -d '{"name": "openrouter", "base_url": "https://openrouter.ai/api/v1", "server_type": "openai", "protocol": "openai",
       "upstream_key": "'"$KEY"'", "available_models": ["<model id>", "<another model id>"]}'
```

Expect `201` with the endpoint (`"kind": "remote_direct"`, `"has_key": true`, `"health"` after the first probe). The body is `EndpointCreate` in `web/backend/app/schemas/__init__.py`; `PATCH /admin/endpoints/<id>` changes one field, and `DELETE` removes it. Then `curl -s http://127.0.0.1:4000/v1/models` lists the ids, and Chat and the agent can use them (`AGENT_MODEL` in [the agent's doc](../../agent/setup/agent.md#choosing-models)). Every request to them is billed by the provider.

## Configuration

`service.toml` `[run.env]` sets these; it wins over `.env` (architecture §4.4):

| Key | Value | Meaning |
|---|---|---|
| `RELAY_HOST` | `127.0.0.1` | loopback only (the relay has no API key) |
| `RELAY_PORT` | `{port}` (4000) | |
| `RELAY_DB_PATH` | `{databases}/relay.db` | endpoints, settings, request history |
| `RELAY_LOG_DIR` | `web/backend/logs` | the relay's own JSON logs |
| `OPENCODE_AUTH_FILE` | `services/opencode/opencode-auth.env` | the credential the opencode mod mints |

`.env` in this folder (gitignored) is optional: copy `.env.example` only to change something. The backend reads it directly too. The keys that matter under GAIFA:

| Key | Required | Meaning |
|---|---|---|
| `OPENCODE_ENABLED` | optional | `1` (default) registers the OpenCode endpoint; `0` if you skip OpenCode |
| `OPENCODE_PORT` | optional | 4096 |
| `OPENCODE_SERVER_USERNAME`, `OPENCODE_SERVER_PASSWORD` | optional | set both only if you set them in the opencode mod's `.env` too; they must match. Unset, the relay reads `OPENCODE_AUTH_FILE` |
| `OPENCODE_ENDPOINT_NAME`, `OPENCODE_ALIAS` | optional | `opencode` and `agent`: the endpoint's name and the model name clients send |
| `RELAY_LOG_LEVEL`, `RELAY_MAX_CONCURRENCY`, `RELAY_QUEUE_LIMIT`, `RELAY_READ_TIMEOUT`, … | optional | the other fields of `Config` in `web/backend/app/config.py`, with the `RELAY_` prefix |

`.env.example` also lists `OPENCODE_PROJECT_DIR` and `OPENCODE_API_KEY`: those are read by the opencode mod, from its own `.env`, not by the relay. The rest (routing, retention, the proxy) is set on the page and kept in the database.

## Check

```bash
gaifa check relay --start
```

Starts the relay if it's stopped (a stopped mod's live checks are skipped), then checks it. Expect `relay: all checks passed`. One `warn` line is expected today: `page calls fetch(); use ctx.call / ctx.api …`.

```bash
curl -s http://127.0.0.1:7000/api/s/relay/health
```

Expect `{"status":"ok","version":"0.4.2","uptime_s":…}` (seen on 2026-11-16).

```bash
curl -s http://127.0.0.1:7000/api/s/relay/v1/models
```

Lists every name you can send as `model`. A fresh install lists only `auto` until an upstream is added; then `auto`, your models (`<your-model>`), and with OpenCode `agent` and its free models. An lcpp model appears only while its instance runs. (On the machine these docs were written on, for example, 2026-10-21: `auto`, `skynet`, `agent` and OpenCode's free models, plus `gemma4-26B` while its lcpp instance ran.)

```bash
curl -s http://127.0.0.1:7000/api/s/relay/admin/endpoints
```

The endpoints with `kind`, `base_url`, `health` and `owner`.

The unit tests (a fake upstream, no network):

```bash
cd services/relay/web/backend && .venv/bin/python -m pytest -q
```

Expect `189 passed` (2026-10-21).

## When it fails

| What you see | What to check | The fix |
|---|---|---|
| `/v1/models` lists only `auto`; Chat has no model | `curl -s "$(gaifa url api/s/relay/admin/endpoints)"` (no endpoint, or none `healthy`) | add a server in Settings → LLMs (a provider key or a URL), start an lcpp instance, or `gaifa setup opencode` |
| an endpoint's `health` is `failed` | its row in Settings → LLMs (the error), `gaifa logs relay` | a cloud server: Key… with a working key; a local one: start its engine (`gaifa start lcpp`) |
| the `agent` endpoint is missing | `gaifa status` (opencode stopped when the relay started) | `gaifa start opencode`, then `gaifa restart relay` |
| the relay's page is blank | `ls services/relay/web/frontend/dist` | build the frontend (Install above), then reload |
| `gaifa status` shows relay `not set up` | `ls services/relay/web/backend/.venv` | `gaifa setup relay` (or the Set up dialog) |
| `gaifa status` shows relay `failed` | `gaifa logs relay` (the last lines say why; port 4000 taken?) | fix what the log names, then `gaifa start relay`; still failing: `gaifa setup --prompt relay` for your coding agent |
| relay is off (Settings → Services shows its switch off) | Settings → Services | turn its switch on, or ask GAIFA's agent to turn it on |

## What to look for

- **No models in Chat.** The relay has no upstream yet: start an lcpp instance, load a vllm profile, or add an endpoint on the page.
- **The `agent` endpoint is missing.** OpenCode wasn't running when the relay started, so no credential was found. Start `opencode`, then `gaifa restart relay` (the relay starts after opencode).
- **The page is blank.** `web/frontend/dist/` wasn't built (no npm during install). Run the build above.
- **Don't bind it to `0.0.0.0`.** There is no API key, and the OpenCode endpoint runs shell commands for whoever calls it. GAIFA keeps it on `127.0.0.1`.
- `web/backend/data/relay.db` is the standalone DashLLM's default database path. Under GAIFA it isn't used (`RELAY_DB_PATH` points to `data/databases/`), but the unit tests may touch it.

## Known gaps

- The endpoints of an existing machine aren't exported or restored by anything but `gaifa backup` (it copies `data/databases/`).
- `gaifa install relay` doesn't check for Node; without it the dashboard is silently skipped.
