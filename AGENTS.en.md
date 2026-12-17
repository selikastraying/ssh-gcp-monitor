# AGENTS.md — Steps for AI agents

[日本語](AGENTS.md) | [繁體中文](AGENTS.zh-TW.md) | **English**

This file gives AI agents such as Claude Code the steps to **install this repository, make the user's VMs readable, and answer later questions**.
The guide for people is in [README.en.md](README.en.md).

Reply to the user in the language the user is using.

## 0. Rules (read first)

1. **This tool is read-only.** It has no way to change VMs. When the user asks for work that changes a VM (restart, stop, config changes, closing ports etc.),
   treat it as work outside this tool: **show the lines to change and the commands to run first, and get the user's clear approval** before doing it, one VM at a time.
   Back up files before changing them, and afterwards check and report the effect (e.g. the route's response).
2. **Never ask for, show or copy the contents of private keys.** Ask the user only for "the path to the key file".
3. **The user checks the host key fingerprint.** For a new VM, `hostctl.py` shows the fingerprint. Show it to the user,
   and add `--trust-new` only if they say they confirmed it matches (e.g. in the cloud console). Never add it on your own judgment.
4. **Do not copy secrets found in logs (passwords, tokens, keys, personal data) into answers.** Logs through MCP are masked, but leaks are possible. Logs from the HTTP API called directly are not masked.
5. Never enter, guess or try passwords (SSH uses key authentication only).
6. **Starting and stopping in Google Cloud (`gcp_action`, `POST /api/gcp/action`) changes the user's cloud.** Use it only when the user clearly names the target (project, resource name) and the action,
   and confirms once more right before it runs. You may suggest it as a response to a finding, but never run it on your own judgment.
7. The user signs in to Google themselves in the browser. Never show or copy tokens, or the contents of `data/gcp/` or ADC files.
8. **Installation on this machine goes through `bootstrap.sh`.** First run the check only and show the user "what will be installed and which commands will run"; get approval once, then run `--install`.
   Steps that need a password (sudo, installing Homebrew) or on-screen consent are run by the user from the command shown. Never ask for or enter passwords.
9. **The API key for the AI on the log page (`LV_ANTHROPIC_API_KEY`, `LV_AI_KEY`) is written into `.env` by the user themselves. Agents do not ask for, enter or show the key.**
   Do not print the contents of `.env`, and do not create or obtain keys. When helping with setup, only show the variable names and the shape of the values (e.g. `LV_AI=anthropic`).

## 1. Install

Even from a machine with nothing installed (macOS / Linux), you can get it running in this order.
Confirm the working folder with the user (unless told otherwise, `vm-log-viewer` under the home folder).

**1-1. Get it.** If git is available, clone it.

```bash
git clone <repository URL> ~/vm-log-viewer && cd ~/vm-log-viewer
```

Without git (e.g. macOS without the developer tools), download and extract the tar.gz from GitHub (`curl -fsSL <repository URL>/archive/refs/heads/main.tar.gz | tar -xz`).
To be able to update later, you may clone again after installing git in 1-2.

**1-2. Check what is missing (changes nothing).**

```bash
./bootstrap.sh
```

Add `--gcloud` if Google Cloud will be used too (also checks for the gcloud CLI). Exit codes: 0 nothing missing / 4 something missing / 3 the user must act.
Show the user "what will be installed" and "the commands to run", and get approval (0-8).

**1-3. Install and start.**

```bash
./bootstrap.sh --install
```

- macOS: installs git, Python and Docker with Homebrew. For Docker it starts Docker Desktop if present, otherwise installs and starts colima (headless, no license needed).
  Without Homebrew it stops with exit code 3 and shows the Homebrew install command. It needs the Mac password, so ask the user to run it in a terminal, then run the same command again.
- Linux (apt / dnf / yum): installs packages and Docker with Docker's official installer (get.docker.com), starts Docker and adds the user to the docker group.
  Without passwordless sudo it stops with exit code 3; ask the user to run `sudo ./bootstrap.sh --install`, then run it again without sudo.
  The docker group takes effect only after logging in again, but `hostctl.py` goes through `sg docker` automatically, so you can continue.
- Finally it runs `python3 hostctl.py setup` (build and start). This takes time, so run it with a long timeout (10 minutes).
- If Docker is merely stopped (e.g. after a reboot), `./bootstrap.sh --install` starts it.
- On success the page opens at `http://127.0.0.1:8765`. If port 8765 is in use, write `LV_PORT=<another number>` in `.env` and add `LV_PORT=<number>` to later commands too.

## 2. Add VMs

Ask the user for the following (all at once):
- The VM's **IP (or host name)**
- The **SSH user name** (e.g. `ubuntu` for Ubuntu on OCI, `ec2-user` for Amazon Linux on AWS)
- The **path to the private key file** (e.g. `~/.ssh/id_ed25519`; the contents are not needed)

For each VM, first run only the check.

```bash
python3 hostctl.py check <IP> --key <key path> --user <user>
```

- For a new VM it shows the fingerprint and stops (it is non-interactive). **Show the fingerprint to the user and ask them to confirm it.** Once confirmed, run the same command again with `--trust-new`.
- VMs without `python3` cannot be added (tell the user). `docker: no permission` is a warning (whether to add that user to the docker group is the user's decision; doing so changes the VM, so follow 0-1).

If there are no problems, add it (`add` also runs the scan).

```bash
python3 hostctl.py add <IP> --key <key path> --user <user> [--label <display name>]
```

- Add several VMs with `add` one at a time. When done, show the list with `python3 hostctl.py list`.
- Health checks and usage are collected by the daily scheduled run. If needed right away, run them with the MCP `refresh` tool (or the HTTP API below).

## 3. Register the MCP server

For Claude Code:

```bash
python3 hostctl.py mcp --register claude
```

For other AI tools (Claude Desktop, Cursor, Gemini CLI, Codex CLI), `python3 hostctl.py mcp` shows example settings; show them to the user, confirm which tool to register with, then add them to its settings file.

MCP descriptions and results are in the language of `LV_LANG` (`ja` / `zh-TW` / `en`; if unset, taken from `LANG`). If the user uses a language other than Japanese, add `LV_LANG` to the server's environment when registering it (for Claude Code, `LV_LANG=en python3 hostctl.py mcp --register claude` registers it with `-e LV_LANG=en`).

**A newly registered MCP server is not loaded into the session that is open now.** Tell the user it is available from a new session.
If you need to keep investigating in the same session, use the HTTP API below with `curl`.

## 4. Google Cloud (optional)

If the user wants to see Google Cloud resources too (VMs, Cloud Run, Cloud SQL, Cloud Storage):

```bash
python3 hostctl.py gcp login
```

- Without the gcloud CLI, install it with `./bootstrap.sh --install --gcloud` (follow 0-8).
- `gcp login` opens a browser; **the user signs in themselves.** It does not return until the sign-in finishes, so run it with a long timeout (10 minutes).
- On a machine without a browser (e.g. a server over SSH), the URL must be opened in a local browser and a code pasted. In that case `gcp login` stops with instructions; ask the user to run it in their own terminal.
- If start/stop will not be used, add `--readonly` (ask the user if unsure).
- When done, confirm "signed in" with `python3 hostctl.py gcp status`, and show the visible projects with the MCP `gcp_projects` tool.

## 4-2. AI on the log page (optional)

If the user wants to use "Ask AI" on the page (README, "Asking an AI"):

- `LV_AI` is `none` (default) / `anthropic` / `openai-compatible`. Confirm with the user which one to use and whether logs may be sent to an external API.
- `anthropic` uses an API key. Do not copy the `ant auth login` token into the container (out of scope).
- To use an LLM on the same machine (Ollama etc.) with `openai-compatible`: `LV_AI_BASE_URL=http://host.docker.internal:<port>/v1`.
- Following 0-9, the user writes the key into `.env` themselves. Then run `docker compose up -d` and check that `enabled` is true in `GET /api/ai/status` (the key is not returned).
- The AI is given no tools. Do not add features that change VMs or Google Cloud (see 7).

## 4-3. Display language

- The page language (日本語 / 繁體中文 / English) is chosen by the user at the top right of the page (saved per browser). Messages from the server are translated to the same language.
- `hostctl.py`, `mcp_server.py` and notifications use `LV_LANG` (`ja` / `zh-TW` / `en`). For notifications, write `LV_LANG` in `.env` and run `docker compose up -d`.

## 5. Usage (answering questions)

| The user's question | Tool to use |
|---|---|
| Which VMs and containers are there | `list_vms` (with `vm` for details) |
| Look at errors of X / has anything been odd lately | `read_logs` (narrow with `errors_only=true` or `grep`; set the range with `since`, `until`) |
| Overall health and problems | `health_report` (`include_acked=true` also shows "known") |
| Which systems are used / unused | `usage_summary` → `container_access` for those of interest |
| Is memory or disk growing | `metrics` (with `container` for one container) |
| Certificate expiry / are domains alive | `domains` |
| Are we being attacked or probed | `probers`, and the intrusion and login failure findings in `health_report` |
| Google Cloud resources and problems | `gcp_projects` → `gcp_inventory` → `gcp_logs` if needed |
| Stop / start a Google Cloud VM or SQL | `gcp_action` (follow 0-6) |
| What does this system do | `code_doc` (if generated); otherwise say clearly that you are guessing from the image names in `list_vms` and the logs |
| Refresh to the latest state | `refresh` (`health` / `usage` / `metrics` / `discover`) |

- Refer to VMs by IP (the tools also accept the id or hostname).
- When answering with a guess, say that it is a guess and give the evidence (which line of which log).
- Acting on health check findings (closing ports, stopping containers etc.) changes the VM. Follow 0-1.

### HTTP API (when MCP is not available)

The viewer accepts the following at `http://127.0.0.1:8765` (`<id>` is the id from `hostctl.py list`).
Server messages are in the language of the `lv_lang` cookie (`ja` / `zh-TW` / `en`; without it `LV_LANG`, and Japanese if that is unset too).

| Method and path | Details |
|---|---|
| `GET /api/hosts` | VMs and the targets whose logs can be read (`kind` and `target` in groups → items) |
| `GET /api/logs?host=<id>&kind=<docker\|journal\|file>&target=<name>&lines=<100\|500\|2000\|5000>[&since=&until=]` | Logs (not masked; ranges as `2h`, `3d` or ISO 8601) |
| `GET /api/health` | Latest health check |
| `GET /api/access/summary` | Usage |
| `GET /api/access?host=<id>&target=<container name>` | Access per container |
| `POST /api/discover?host=<id or all>` | Rescan (waits until finished) |
| `POST /api/health/run` → `GET /api/health/status` | Run a health check and wait until `running` is false |
| `POST /api/access/run` → `GET /api/access/status` | Usage count |
| `GET /api/metrics?host=<id>[&container=<name>][&days=7]` | Resource trends and forecasts |
| `GET /api/probers` | IPs probing several VMs |
| `GET /api/overview` | Data for the overview page |
| `GET /api/gcp/status` `projects` `inventory?project=` `logs?project=&kind=&name=` | Google Cloud (read) |
| `POST /api/gcp/action` (JSON: project, kind, action, name, zone, confirm) | Start / stop in Google Cloud (0-6) |
| `GET /api/ai/status` | AI settings of the page (provider, model, destination host; no key) |
| `POST /api/ai/chat` (JSON: host, kind, target, question, lines, selected, history) | Ask the AI (SSE: `meta`, `text`, `done`, `fail`; it costs money, so only when the user asks) |

## 6. Update and remove

```bash
git pull && python3 hostctl.py setup
```

Uninstall (after confirming with the user):
- `claude mcp remove --scope user vm-log-viewer`
- `python3 hostctl.py gcp off` (if Google Cloud was used)
- `docker compose down`
- Delete the folder (tell them the results in `config/` and `data/` are deleted too)

Lines added to `~/.ssh/known_hosts` remain (to remove them, `ssh-keygen -R <IP>`).

## 7. Development

- The server is written with the Python standard library only (do not add dependencies). Scripts that run on the VMs (`app/*_remote.py`) run on the VM's `python3`, so write them to work on old Python (3.8).
- Commands sent to VMs are read-only. Do not add writes, starts or stops. When adding Google Cloud actions, add them to `gcp.ACTIONS` and always go through the name confirmation and the audit record.
- The page is ES modules in `app/static/` (no build, no external libraries; CSP blocks external scripts).
- Write displayed strings in Japanese source text, and add translations keyed by the same source text to `app/static/i18n/zh-TW.json` and `en.json` (insert values with `{0}` `{1}`).
  Wrap them with `T("…{0}…", value)` (`i18n.js`) on the page and `T()` (`app/i18n.py`) in the CLI and MCP. Server code returns Japanese, and when an API response is returned, `i18n.localize` matches it against the dictionary's source text and translates it to the language of the `lv_lang` cookie (log text is not touched). Strings without a translation stay Japanese.
- Asking an AI (`app/ai.py`) calls each provider's HTTP API directly with the standard library's `urllib` (no SDK). Logs sent always go through `redact.py` with limits, and the AI is given no tools.
  Test without real keys: run a fake server locally that returns Anthropic-style and OpenAI-compatible SSE, and point `LV_ANTHROPIC_BASE_URL` and `LV_AI_BASE_URL` at it. Treat empty responses as failures.
- After changes, apply them with `docker compose up -d --build` and check the page and MCP (stream JSON-RPC to `python3 mcp_server.py`).
- Do not commit what `.gitignore` lists, such as `config/`, `data/`, `docs/` and `.env`; they contain IPs, internal names and tokens.
