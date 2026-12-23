# teams-deepagent

A **self-hosted LangChain deep agent** that people use from **Microsoft Teams**, built on the
**Microsoft 365 Agents SDK** (Python, aiohttp). It runs without LangSmith Fleet or any other
managed bot platform; you host the service yourself.

```
Teams / Agents Playground
        │  HTTPS POST (Bot Framework activity, JWT signed by Microsoft)
        ▼
Azure Bot (Bot Connector) ──► https://<your-host>/api/messages ──► app.py (aiohttp + Agents SDK)
                                                                      │
                                                                      ▼
                                                    agent.py  create_deep_agent(...)
                                                      ├── thread memory  → Postgres checkpoints
                                                      │     (one per Teams conversation)
                                                      └── team memory    → Postgres store
                                                            /memories/ shared per Teams team
```

**Features**
- Chat in personal chats, channels (with @mention) and group chats.
- **Thread memory**: each Teams conversation keeps its own history and survives restarts.
- **Shared team memory** (`/memories/`): SOPs that people load, plus notes the agent saves **only after approval**.
- **Human-in-the-loop**: Approve/Reject Adaptive Cards for sensitive tools, which also work after a restart.
- **Long runs**: with a real Azure Bot, the bot replies "Working on it..." right away and sends the answer when ready.
- **Skills**: `skills/` is mounted read-only at `/skills/`. Included: **copybook-validator**, which
  validates mainframe/MQ data against a COBOL copybook, RFHUtil-style.
- `MODEL=fake` lets you test everything without an LLM key.

---

## Contents
1. [Files](#1-files)
2. [Quick start: local, no Azure (Level 1)](#2-quick-start-local-no-azure-level-1)
3. [Configuration (.env)](#3-configuration-env)
4. [How it works](#4-how-it-works)
5. [Shared team memory and SOPs](#5-shared-team-memory-and-sops)
6. [Plug in your own deep agent](#6-plug-in-your-own-deep-agent)
   - [Skills: copybook validator](#skills-copybook-validator)
7. [Real Azure Bot + dev tunnel (Level 2)](#7-real-azure-bot--dev-tunnel-level-2)
8. [Install in Microsoft Teams (Level 3)](#8-install-in-microsoft-teams-level-3)
9. [Troubleshooting](#9-troubleshooting)
10. [Moving to the client environment / production](#10-moving-to-the-client-environment--production)
11. [Background: related Microsoft pieces](#11-background-related-microsoft-pieces)

---

## 1. Files

| File | Purpose |
|---|---|
| `app.py` | aiohttp server, Agents SDK wiring, message and approval handlers, reply modes, `/memory` command |
| `agent.py` | The deep agent: model, tools, system prompt, `/memories/` routing, write protection, Postgres setup |
| `cards.py` | Approve/Reject Adaptive Card shown when a tool needs approval |
| `fake_model.py` | Scripted model for testing (`MODEL=fake`), no API key needed |
| `docker-compose.yml` | Postgres 17 on `127.0.0.1:5433` for thread memory and team memory |
| `mail_bridge.py` | Data copy request mail + reply lookup (Outlook desktop via COM, or a folder for tests) |
| `mail_check.py` | Checks the Outlook mail setup on Windows (`uv run mail_check.py`) |
| `message_files.py` | Read-only access to message files in the allow-listed `MESSAGE_DIRS` folders |
| `seed_memory.py` | Loads SOPs into `/memories/sops/`, or copybooks into `/memories/copybooks/` (`--into copybooks`) |
| `show_threads.py` | Lists stored conversations and team memory, and prints one conversation |
| `build_teams_app.py` | Builds the Teams app package (`manifest.json` + icons → ZIP) |
| `sops_example/` | A sample SOP to try `seed_memory.py` with |
| `skills/copybook-validator/` | Skill: `SKILL.md`, COBOL format reference, validator script + tests, examples |
| `teams_app/` | Created by `build_teams_app.py`: manifest, icons, ZIPs (ZIPs are git-ignored) |
| `.env.example` | All settings, with comments. Copy it to `.env` |

---

## 2. Quick start: local, no Azure (Level 1)

Microsoft 365 Agents Playground emulates Teams locally. You don't need Azure, a Teams tenant or an admin.

### Prerequisites (Windows, one time)
```powershell
winget install astral-sh.uv
winget install OpenJS.NodeJS.LTS
winget install Docker.DockerDesktop          # then start Docker Desktop
npm install -g @microsoft/m365agentsplayground
```

### Run
```bash
cd /d/LLM_Projects/teams_deepagent           # PowerShell: cd D:\LLM_Projects\teams_deepagent

docker compose up -d                         # Postgres
docker compose ps                            # wait for (healthy)

uv sync                                      # creates .venv from uv.lock (Python 3.12)
cp .env.example .env                         # PowerShell: copy .env.example .env
uv run app.py
```
Expected log:
```
Bot on http://localhost:3978/api/messages | ANONYMOUS (local testing only) | replies: inline
Thread memory + team memory: postgres (127.0.0.1:5433/agent) | default team: default
```

Second terminal:
```bash
agentsplayground -e http://localhost:3978/api/messages -c msteams
# opens http://localhost:56150
```

### Things to try (`MODEL=fake`)

| Send | Expected |
|---|---|
| `hello`, then `hello again` | Echo plus a growing message count (thread memory) |
| `notify alice deploy is done` | **Approval card** for `send_notification`. Approve runs it; Reject (with a reason) cancels it |
| Any text while a card is open | "Please Approve or Reject the pending request first." |
| `/context` (or `/usage`) | Size of this conversation's history in tokens |
| `/reset` | Clears this conversation's history and pending approvals (team memory is kept) |
| `@Bot hi` in the Team/Group scope | The mention is stripped before the agent sees it |
| `slow question` | Takes about 20 s (simulates a long run) |
| `recall rollout` (after [seeding](#load-sops--runbooks)) | Finds the SOP line in `/memories/sops/rfq-poller.md` |
| `remember VPN drops on hotel wifi: use TCP 443 profile` | **Approval card** for `save_team_note`; Approve saves it to `/memories/notes/` |
| `scribble anything` | `permission denied` (the agent can't write `/memories/` directly) |
| `recall hotel` from a **new** conversation | Finds the approved note (shared team memory) |
| `/memory` | Lists this team's memory files |
| `read /skills/copybook-validator/SKILL.md` | Shows the skill (mounted read-only) |
| `layout CUSTREC` (after [loading copybooks](#skills-copybook-validator)) | Field layout of the stored copybook |
| `check CUSTREC F1F2F3...` | Validates the hex against the copybook (cp037) |

---

## 3. Configuration (.env)

`.env` is loaded with **`override=True`**, so it wins over variables already set in Windows or
your shell profile. This prevents a stale system `OPENAI_API_KEY` from being used. See the
LiteLLM 401 entry in [Troubleshooting](#9-troubleshooting).

| Variable | Example | Notes |
|---|---|---|
| `MODEL` | `fake` / `openai:gpt-4o-mini` | `fake` = scripted test model. Keep only **one** `MODEL=` line |
| `OPENAI_API_KEY` | `sk-...` | For any OpenAI-compatible endpoint |
| `OPENAI_BASE_URL` | `https://openrouter.ai/api/v1` | OpenRouter, KodeKloud gateway, vLLM, Ollama (`http://localhost:11434/v1`) |
| `DATABASE_URL` | `postgresql://agent:agent@127.0.0.1:5433/agent` | Unset = in-memory (lost on restart). Use `127.0.0.1`, not `localhost`, on Windows |
| `MESSAGE_DIRS` | `dumps=D:\mq_messages;share=\\srv\mq` | Folders the bot may read message files from (read-only). Optional `alias=` prefix per folder |
| `MESSAGE_MAX_MB` | `10` | Largest message file the bot will read |
| `MODEL_MAX_INPUT_TOKENS` | `16000` | Token budget per model call; older conversation is summarised at 85%. Keep it at about 1/3 of your gateway's tokens-per-minute limit |
| `MODEL_MAX_RETRIES` | `5` | Retries with back-off on 429 / transient errors |
| `MEMORY_DEFAULT_TEAM` | `default` | Team-memory scope for personal chats, group chats and the Playground |
| `PORT` / `HOST` | `3978` / `localhost` | Where the bot listens |
| `REPLY_MODE` | `inline` / `background` | Default: `inline` without an App ID, `background` with one |
| `LOG_LEVEL` | `INFO` | |
| `CONNECTIONS__SERVICE_CONNECTION__SETTINGS__ANONYMOUS_ALLOWED` | `true` | **Level 1 only.** Remove it for Level 2+. Never on a public endpoint |
| `CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID` | GUID | Azure Bot **Microsoft App ID** (Level 2+) |
| `CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTSECRET` | secret | Client secret **Value**, not the Secret ID (Level 2+) |
| `CONNECTIONS__SERVICE_CONNECTION__SETTINGS__TENANTID` | GUID | **App Tenant ID** (Level 2+), not a domain name |

### Model examples
```dotenv
# OpenAI
MODEL=openai:gpt-4o-mini
OPENAI_API_KEY=sk-...

# OpenRouter
MODEL=openai:anthropic/claude-sonnet-4.5
OPENAI_BASE_URL=https://openrouter.ai/api/v1

# KodeKloud AI gateway (LiteLLM). Keys are time-limited
MODEL=openai:deepseek/deepseek-v4.1-flash
OPENAI_BASE_URL=https://api.ai.kodekloud.com/v1

# Local Ollama
MODEL=openai:qwen2.5:7b
OPENAI_BASE_URL=http://localhost:11434/v1
OPENAI_API_KEY=ollama
```

---

## 4. How it works

### Message flow
1. Teams (or the Playground) POSTs an activity to `/api/messages`.
2. `jwt_authorization_middleware` validates Microsoft's token. In anonymous mode, unsigned calls are allowed.
3. `on_message` strips the @mention, handles `/memory`, blocks new text while an approval is pending,
   and allows only one run at a time per conversation.
4. The deep agent runs with `thread_id = conversation.id` and `context = TeamsContext(team_id, user_name)`.
5. The reply is either text or an **approval card** (when the agent hits an `interrupt_on` tool).
6. A card click (`Action.Submit`) resumes the graph with `Command(resume={"decisions": [...]})`.

### Reply modes
| Mode | When | Behaviour |
|---|---|---|
| `inline` | No App ID (Playground) | The agent runs inside the request and replies directly |
| `background` | App ID set (real Azure Bot) | Sends "Working on it..." immediately, then the answer or card as a **proactive message**. This avoids Teams' request timeout on long runs |

The SDK (v1.11) can't send proactive messages in anonymous mode, which is why the Playground uses `inline`.

### Two kinds of memory
| | Scope | Stored in | Example |
|---|---|---|---|
| **Thread memory** | One Teams conversation | `checkpoints*` tables (`AsyncPostgresSaver`) | "what did I ask 5 minutes ago" |
| **Team memory** | All conversations of one Teams team | `store` table (`AsyncPostgresStore`), namespace `teams.<team>.memories` | "how do we restart the RFQ poller" |

**Pending approvals are read from the saved state**, so you can restart the bot while a card is
open and clicking it afterwards still works.

### Which team a message belongs to
- **Channel message:** `channelData.team.aadGroupId` (the M365 group GUID), otherwise `team.id`.
- **Personal chat, group chat, Playground:** `MEMORY_DEFAULT_TEAM`.
- Dots are replaced with `_` in the stored namespace (`19:abc@thread.tacv2` → `19:abc@thread_tacv2`),
  because the LangGraph store forbids `.` in namespace parts.

---

## 5. Shared team memory and SOPs

| Folder | Written by | How | Agent can |
|---|---|---|---|
| `/memories/sops/` | **People** | `uv run seed_memory.py <team> <folder>` | Read only |
| `/memories/notes/` | **The agent** | `save_team_note` tool, **only after Approve** on a Teams card | Read, and propose new notes |

- `write_file`, `edit_file` and `delete` on `/memories/**` are **denied in code**
  (`FilesystemPermission(operations=["write"], paths=["/memories/**"], mode="deny")`).
  The approved `save_team_note` is the only way the agent can change team memory.
- `save_team_note(topic, note)` appends to `/memories/notes/<topic>.md` with the date and the user's name.
- **Reject with a reason** (e.g. "no secrets in team memory"). The agent is told why, and nothing is saved.
- The system prompt (`SYSTEM_PROMPT` in `agent.py`) tells the agent to search `/memories/` and follow
  the SOPs first, and **never** to save secrets or personal or patient data.
- With a real LLM, the card shows the agent's own wording of the note. **Read it before you approve.**

### Load SOPs / runbooks
```bash
uv run seed_memory.py default ./sops_example --dry-run   # preview
uv run seed_memory.py default ./sops_example             # load .md / .txt (re-run anytime = update)
uv run seed_memory.py default ./sops_example --prune     # also remove SOPs deleted from the folder
uv run seed_memory.py "19:abc@thread.tacv2" ./sops       # for a real Teams team
```
- Subfolders are kept: `sops/network/vpn.md` → `/memories/sops/network/vpn.md`.
- `--prune` only touches `sops/`. Agent-saved `notes/` are never removed by it.
- Files over 200 KB are skipped. Use one procedure per file; the agent searches those better.
- Find a team's ID with `uv run show_threads.py --memory`, `/memory` in Teams, or the bot log.

### Inspect / manage
```bash
uv run show_threads.py                          # list conversations (thread memory)
uv run show_threads.py <thread_id>              # print one conversation
uv run show_threads.py --memory                 # number of memory files per team
uv run show_threads.py --memory default         # memory contents for one team

docker exec -it teams-deepagent-pg psql -U agent -d agent -c "SELECT prefix, key, updated_at FROM store ORDER BY 1,2;"
docker exec -it teams-deepagent-pg psql -U agent -d agent -c "DELETE FROM store WHERE prefix='teams.default.memories' AND key LIKE '/notes/%';"
```
Checkpoint message contents are serialized (msgpack), so use `show_threads.py` rather than plain SQL.

| Postgres task | Command |
|---|---|
| Stop (keep data) / start | `docker compose stop` / `docker compose start` |
| Wipe **everything** | `docker compose down -v` |
| Port 5433 taken | Change `"5433:5432"` in `docker-compose.yml` and the port in `DATABASE_URL` |

---

## 6. Plug in your own deep agent

Edit `build_agent()` in `agent.py`. Change the model, `tools`, `subagents` and prompt freely, but **keep**:

1. `backend=backend, store=store, context_schema=TeamsContext, checkpointer=checkpointer`
   (thread memory, team memory and interrupts depend on them)
2. The `permissions=[FilesystemPermission(... "/memories/**" ... "deny")]` rule
3. `save_team_note` in `tools` **and** in `interrupt_on`
4. `SYSTEM_PROMPT`. Add your instructions **after** it
5. The `/skills/` route, `skills=["/skills/"]`, and the copybook tools, if you want the skill

```python
def build_agent(checkpointer, store=None):
    store = store or InMemoryStore()
    backend = CompositeBackend(default=StateBackend(), routes={MEMORY_DIR: StoreBackend(
        store=store, namespace=lambda rt: team_namespace(rt.context.team_id))})
    return create_deep_agent(
        model=build_model(),
        tools=[save_team_note, my_rfq_tool, ...],
        subagents=[...],
        system_prompt=SYSTEM_PROMPT + "\n\n## RFQ handling\n...",
        interrupt_on={
            "save_team_note": {"allowed_decisions": ["approve", "reject"]},
            "send_rfq_reply": {"allowed_decisions": ["approve", "reject"]},
        },
        permissions=[FilesystemPermission(operations=["write"], paths=[f"{MEMORY_DIR}**"], mode="deny")],
        backend=backend, store=store, context_schema=TeamsContext, checkpointer=checkpointer,
    )
```
- The approval card offers **Approve / Reject** only, so use `allowed_decisions: ["approve", "reject"]`.
- A tool that needs the team or user can take `runtime: ToolRuntime[TeamsContext]` (see `save_team_note`).
- New dependency? Run `uv add <package>`.

### Skills: copybook validator

`skills/` is mounted read-only at `/skills/` (`FilesystemBackend` route) and loaded with
`skills=["/skills/"]`. The agent sees each skill's name and description in its prompt and reads
`SKILL.md` when a question matches. Writes to `/skills/**` are denied.

**copybook-validator** checks mainframe/MQ record data against a COBOL copybook, field by field
(zoned, COMP-3, COMP, COMP-1/2, EBCDIC/ASCII, OCCURS/ODO, REDEFINES, 88-levels, MQRFH2). The
agent calls two in-process tools, so no shell access is involved:

| Tool | What it does |
|---|---|
| `copybook_layout(copybook, record?)` | Start, end, length and PIC of every field |
| `list_message_files(folder?, pattern?)` | Message files the bot may read, newest first |
| `validate_copybook_data(copybook, data_path \| data_hex \| data_text, codepage, mq_encoding, record, skip_rfh2, prefer, only_errors)` | Validates and returns a report (only problem fields by default, capped at 7,000 chars). A wildcard `data_path` validates several files: a summary table plus details of the failing ones |

`copybook` is either the copybook text pasted in the chat, or the name of a stored copybook.
Store copybooks once per team:
```bash
uv run seed_memory.py default ./copybooks --into copybooks            # *.cpy *.cbl *.cob *.copy *.txt
uv run seed_memory.py "19:abc@thread.tacv2" ./copybooks --into copybooks
```
After that, people in Teams can write: *"check this against CUSTREC, CCSID 37: F1F2F3F4..."*.
The agent looks up `/memories/copybooks/CUSTREC.cpy`. The name is case-insensitive; `.cpy`/`.cbl`/`.cob` are optional.

#### Validate files by path (instead of pasting the data)
Allow-list the folders that hold your message files in `.env` and restart the bot:
```dotenv
MESSAGE_DIRS=dumps=D:\mq_messages;share=\\fileserver\mq\exports
```
Then in Teams:
- *"Validate dumps/2026-12-22/msg001.txt against PCLM_ACF, it's ASCII"*
- *"Check every .txt file in dumps/2026-12-22 against PCLM_ACF"* → wildcard → a summary table
- *"Validate the latest message in dumps against PCLM_ACF"* → the agent lists the files first
- *"Validate D:\mq_messages\msg001.txt ..."* → absolute paths work if they're inside an allowed folder

This is the same as RFHUtil's "browse to the saved message, apply the copybook". The file is
validated **exactly as saved**, whatever its extension (`.txt` normally). A text file with several
lines is validated one record per line (CR/LF stripped). Only `.hex` files (a hex dump as text)
are decoded from hex first. The `.bin` files under `skills/copybook-validator/examples/` are just
EBCDIC test samples.

**Safety:** the bot reads **only** inside `MESSAGE_DIRS`, read-only. It refuses `..`, paths
outside the folders, and symlinks or junctions that point outside. The size limit is
`MESSAGE_MAX_MB` (default 10), and a wildcard can match at most 50 files. The paths are on the
**machine that runs the bot**, not on the user's PC. In production, point it at a shared or
mounted folder that the bot's service account can read.

#### Pasted data
Data can also come in as a **hex string** pasted in the chat (from RFHUtil, MQ Explorer or a dump),
up to 1 MB. The skill tells the agent which inputs to ask for (code page from the CCSID, MQ Encoding,
RFH2 header), how to read the findings, and to quote only the failing fields, never whole
records (customer/patient data).

The same validator also runs from the command line, outside Teams:
```bash
python skills/copybook-validator/scripts/copybook_validate.py layout   skills/copybook-validator/examples/CUSTREC.cpy
python skills/copybook-validator/scripts/copybook_validate.py validate skills/copybook-validator/examples/CUSTREC.cpy \
       skills/copybook-validator/examples/customer_bad_ebcdic.bin --codepage cp037 --only-errors
python skills/copybook-validator/scripts/test_copybook_validate.py      # 12/12 passed
```

**Add another skill:** create `skills/<name>/SKILL.md` with `name:` and `description:` frontmatter
(the name must match the folder name). Add a tool in `agent.py` if the skill needs to run code;
the agent has no shell.

### Mail: data copy request (Missing BO SOP) – Outlook POC

Two tools for SOP step 7. The agent sends the request mail **only after Approve** on a card that
shows To / From / Subject, then checks the shared mailbox for the answer:

| Tool | What it does |
|---|---|
| `send_datacopy_request(claim_id, details?)` | Mails `MAIL_DATACOPY_TO` with subject `[MISSING-BO][<claim>] Data copy request PROD -> PFIX` (approval card) |
| `check_datacopy_reply(claim_id)` | Finds mails in the shared Inbox whose subject contains `[MISSING-BO][<claim>]`, from `MAIL_REPLY_FROM` only |

**POC backend = the Outlook app on the bot's Windows machine** (pywin32 / COM). No app
registration or admin consent is needed, but:
- Outlook must be **open and signed in**, under the **same Windows user** that runs `uv run app.py`
  (not as a Windows service).
- The CHC shared mailbox must be added in Outlook, or you need Full Access to it.
- Sending as the DL needs **Send As / Send on Behalf** permission on the DL.
- Some companies show an Outlook "a program is trying to send e-mail" prompt (Object Model Guard).
  If you see it, ask IT, or use the Graph/Power Automate route later.

```bash
uv sync                                         # installs pywin32 on Windows
# .env: MAIL_BACKEND=outlook, MAIL_SHARED_MAILBOX=..., MAIL_DATACOPY_TO=..., (MAIL_SEND_ON_BEHALF=..., MAIL_REPLY_FROM=...)
uv run mail_check.py                            # opens the shared Inbox, shows the newest 5 mails
uv run mail_check.py --find CLM123456           # replies for a claim
uv run mail_check.py --send-test CLM123456      # sends a real TEST request (asks first)
```

A reply only means someone answered. The SOP must still verify in PFIX (DB2) that the data is
there before dropping the message. Test without Outlook: `MAIL_BACKEND=folder`, then
`mailreq CLM1` / `mailcheck CLM1` with `MODEL=fake`. Simulate a reply by dropping
`{"from": "...", "subject": "RE: [MISSING-BO][CLM1] ...", "body": "done"}` as a `.json` file into
`./mailbox/inbox/`.

---

## 7. Real Azure Bot + dev tunnel (Level 2)

Use your **own** Azure account for this, not client credentials on a personal laptop.

### 7.1 Create the Azure Bot and get the 3 values

**Portal:** search **Azure Bot** → **Create**
- Bot handle: unique, e.g. `prasanna-deepagent-dev`
- Pricing tier: **Free (F0)**
- Type of App: **Single Tenant**
- Creation type: **Create new Microsoft App ID**

Then open the bot → **Configuration**:

| `.env` key | Copy from |
|---|---|
| `...CLIENTID` | **Microsoft App ID** |
| `...TENANTID` | **App Tenant ID** (GUID) |
| `...CLIENTSECRET` | **Manage Password** → New client secret → copy the **Value** (shown once) |

**Or with the Azure CLI:**
```powershell
az login
$RG="rg-teams-deepagent"; $BOT="prasanna-deepagent-dev"
az group create -n $RG -l centralindia
$APPID  = az ad app create --display-name $BOT --sign-in-audience AzureADMyOrg --query appId -o tsv
$TENANT = az account show --query tenantId -o tsv
$SECRET = az ad app credential reset --id $APPID --display-name dev --years 1 --query password -o tsv
az bot create -g $RG -n $BOT --app-type SingleTenant --appid $APPID --tenant-id $TENANT --sku F0
"CLIENTID=$APPID"; "TENANTID=$TENANT"; "CLIENTSECRET=$SECRET"
```

### 7.2 Switch `.env` to authenticated mode
```dotenv
# delete this line:
# CONNECTIONS__SERVICE_CONNECTION__SETTINGS__ANONYMOUS_ALLOWED=true
CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID=<Microsoft App ID>
CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTSECRET=<secret Value>
CONNECTIONS__SERVICE_CONNECTION__SETTINGS__TENANTID=<App Tenant ID>
```
Then `uv run app.py`. The log should say `authenticated | replies: background + proactive`.

### 7.3 Public HTTPS with a dev tunnel
```bash
winget install Microsoft.devtunnel     # new terminal afterwards
devtunnel user login

# one time: a persistent tunnel (same URL every run)
devtunnel create teams-deepagent --allow-anonymous
devtunnel port create teams-deepagent -p 3978

# every session
devtunnel host teams-deepagent
# -> Connect via browser:     https://abcd1234-3978.inc1.devtunnels.ms
# -> Inspect network activity: https://abcd1234-3978-inspect.inc1.devtunnels.ms
```
`--allow-anonymous` only lets Azure reach the tunnel. The bot still validates Microsoft's JWT on every request.

### 7.4 Set the messaging endpoint
Azure Bot → **Configuration** → **Messaging endpoint** → paste exactly:
```
https://abcd1234-3978.inc1.devtunnels.ms/api/messages
```
→ **Apply**. Or: `az bot update -g $RG -n $BOT --endpoint "https://.../api/messages"`.
Use no trailing slash; it must be exactly `/api/messages`.

### 7.5 Test
```bash
curl -i -X POST "https://abcd1234-3978.inc1.devtunnels.ms/api/messages" -H "Content-Type: application/json" -d "{}"
```
| Result | Meaning |
|---|---|
| `401` | ✅ Tunnel and bot are fine, and auth is on |
| `404` | Wrong path, or the tunnel isn't forwarding (see Troubleshooting) |
| `502` | `app.py` isn't running on 3978 |
| `200/202` | `ANONYMOUS_ALLOWED=true` is still in `.env`. Remove it |

Then Azure Bot → **Test in Web Chat** → `hello`. Expect "Working on it..." followed by the reply.

Keep all three running while you test: `uv run app.py`, `devtunnel host ...`, and the browser.

---

## 8. Install in Microsoft Teams (Level 3)

Requires a Microsoft 365 work tenant where you may **upload custom apps**. Free personal Teams can't.

### 8.1 Turn on the Teams channel
Azure Bot → **Channels** → **Microsoft Teams** → accept the terms → **Messaging** tab: pick your cloud
(Commercial) → **Apply**. Confirm it shows **Healthy**. Do this again for any new or replacement bot.

### 8.2 Build the app package
```bash
uv run build_teams_app.py                         # first build: 1.0.0, later builds bump 1.0.1, 1.0.2 ...
uv run build_teams_app.py --name "RFQ Agent"      # set the name shown in Teams (max 30 chars)
uv run build_teams_app.py --scopes personal,team  # limit where it can be installed
uv run build_teams_app.py --no-bump               # rebuild with the same version
```
Output: `teams_app/teams-app-<version>.zip`, containing `manifest.json`, `color.png` and `outline.png` **at the ZIP root**.

What the script handles:
- `bots[0].botId` = `CLIENTID` from `.env`. This **must** equal the Azure Bot's App ID, otherwise you get `InvalidUserId`.
- The Teams app `id` is generated once and kept in `teams_app/manifest.json`. Don't change it, or Teams treats the next upload as a new app.
- `version` goes up on every build. Teams needs a higher version to update an installed app.
- Icons are generated if missing. To use your own, put a 192×192 `color.png` and a 32×32 white-on-transparent `outline.png` in `teams_app/`.
- The package is validated before zipping: GUIDs, scopes, https URLs, name length, icon sizes.
  The generated manifest also passes Microsoft's official v1.19 schema.
- To change the developer name, URLs or descriptions, edit `teams_app/manifest.json`. The next build keeps your edits.

Optional check: **Teams Developer Portal** (dev.teams.microsoft.com) → **Apps** → **Import app** → pick the ZIP.

### 8.3 Upload
Teams → **Apps** → **Manage your apps** → **Upload an app** → **Upload a custom app** → pick the ZIP
→ **Add** (personal), or **Add to a team** / **Add to a chat**.
- In channels and group chats, **@mention** the bot.
- To update: build again (the version goes up) and upload the new ZIP the same way.
- If you recreate the Azure Bot with a new App ID, update `.env` and rebuild. Never reuse a package from a deleted bot.

---

## 9. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ValueError: No service connection configuration provided` | No connection settings at all | Level 1: keep `...ANONYMOUS_ALLOWED=true`. Level 2: set CLIENTID/SECRET/TENANTID |
| `401` from `/api/messages` in the Playground | Anonymous mode is off | Add `...ANONYMOUS_ALLOWED=true` (Level 1 only) |
| `store: in-memory` / `'InMemorySaver' object has no attribute 'conn'` | `DATABASE_URL` is missing from `.env` | Add `DATABASE_URL=postgresql://agent:agent@127.0.0.1:5433/agent` |
| `PoolTimeout: pool initialization incomplete after 15 sec` / `Cannot connect to Postgres` | Postgres not running, wrong port, or `localhost` → IPv6 | `docker compose ps` (healthy?), use `127.0.0.1`, `netstat -ano \| findstr :5433` |
| psycopg error about `ProactorEventLoop` | Windows' default event loop | Already handled: the scripts switch to `WindowsSelectorEventLoopPolicy` |
| Web Chat: `Failed to send activity: bot returned an error`, `httpStatusCode: 404` | Endpoint isn't exactly `/api/messages`, an old tunnel URL, or the tunnel isn't forwarding | Fix the endpoint and click **Apply**. `devtunnel show teams-deepagent` (port 3978?). Check the **Inspect** URL |
| `401` on Web Chat traffic in the tunnel inspector | Credentials don't match the bot | CLIENTID/TENANTID from this bot's Configuration page, secret **Value**, restart the app |
| Teams `InvalidUserId` / "Incorrect bot configuration" | `botId` ≠ App ID, Teams channel off, or wrong cloud | Rebuild the package from the correct `.env`, enable the Teams channel, Single Tenant app |
| `429 - Rate limit exceeded ... Limit type: tokens`, then every later message in that chat fails too | The gateway's tokens-per-minute limit (KodeKloud: 50,000/min). Every model call re-sends the whole conversation, so a long pasted message or a big copybook/layout in the chat makes each call huge, and the chat stays "poisoned" | Type **`/reset`** in that chat. Give messages as a **file path** (`data_path`), not pasted text. Keep `MODEL_MAX_INPUT_TOKENS` at about 1/3 of the per-minute limit (16000 for 50k). Ask for a higher limit for real use |
| `Sorry, the agent failed: Error code: 401 ... Invalid proxy server token ... LiteLLM_VerificationTokenTable` | The LLM gateway (LiteLLM, e.g. KodeKloud) rejected the API key. Often a **stale `OPENAI_API_KEY` in Windows/shell** overrode `.env` (now fixed with `override=True`), or the key expired | `echo "${OPENAI_API_KEY: -4}"` vs `.env`. Get a fresh key. Test: `curl $OPENAI_BASE_URL/models -H "Authorization: Bearer <key>"` |
| `Invalid namespace label ... cannot contain periods` | Teams IDs contain `.` | Already handled in `safe_component()` |
| `copybook 'X' not found. Stored for this team: ...` | Copybook not loaded for this team (or a different team ID) | `uv run seed_memory.py <team> <folder> --into copybooks`, or paste the copybook text |
| `hex data has an odd number of digits` | Hex was cut when it was copied | Copy the full hex again |
| `No message folders are configured` | `MESSAGE_DIRS` is missing | Add `MESSAGE_DIRS=dumps=D:\mq_messages` to `.env`, restart |
| `... is outside the allowed folders` / `no file matches` | The path isn't under `MESSAGE_DIRS`, or a typo/alias mismatch | Ask the agent to list the files (`list_message_files`), or add the folder to `MESSAGE_DIRS` |
| Copybook validation: everything wrong from one offset | Header before the record, or a different copybook version | `skip_rfh2`, compare `layout` with the producer's copybook |
| `permission denied for write on /memories/...` | Expected: the agent may not write team memory directly | It must use `save_team_note` (approval) |
| Agent never saves notes (real model) | That's the model's choice; small models follow instructions less reliably | Ask it explicitly ("save this for the team"), or use a stronger model |

Useful checks:
```bash
printenv | grep -iE "openai|database|connections__" | sed -E 's/=(.{4}).*/=\1****/'   # masked env vars
echo "${OPENAI_API_KEY: -4}"                                                          # last 4 chars only
docker compose logs --tail 20 postgres
devtunnel list
```

---

## 10. Moving to the client environment / production

Code doesn't change between environments; only `.env` and the hosting do.

**Access to request** (usually from different teams):
1. **Entra ID**: a single-tenant app registration (or the Application Developer role); a client secret in Key Vault, or a managed identity
2. **Azure**: Contributor on a resource group; the `Microsoft.BotService` provider registered; F0/S1 tier; data residency decision
3. **Teams admin**: custom app upload for dev/test; publishing to **Built for your org**; allowed scopes; Teams channel terms
4. **Network**: a public HTTPS `https://<host>/api/messages` (DNS + TLS, reachable by Azure Bot Service, service tag `AzureBotService`); outbound to `login.microsoftonline.com`, `*.botframework.com`, `smba.trafficmanager.net`, the LLM endpoint
5. **InfoSec / AI governance**: data flow to the LLM, retention, PHI/PII handling, who can use the bot
6. **Identity policy question**: "Do AI agents/bots need an **Entra Agent ID**, or is a standard app registration acceptable?"

**Before production**
- `DATABASE_URL` → managed Postgres (Azure Database for PostgreSQL / RDS), with the password from Key Vault.
- Remove `ANONYMOUS_ALLOWED`. Keep `.env` out of git (it already is in `.gitignore`).
- More than one replica: `LOCKS` in `app.py` is per process, so use a Postgres advisory lock or Redis.
- Retention: checkpoints grow with every step. Delete old threads with `await checkpointer.adelete_thread(thread_id)`.
- Team memory is visible to the whole team. Review it (`show_threads.py --memory <team>`) like a wiki.
- Rotate the client secret before it expires. Teams messages fail with 401 once it does.
- Don't paste API keys or full error lines that contain key hashes into shared places.

---

## 11. Background: related Microsoft pieces

| Piece | What it is | Relation to this project |
|---|---|---|
| **LangSmith Fleet → Teams** | Managed hosting: Fleet's webhook receives Teams messages | Not used. This project is the self-hosted equivalent |
| **Teams Workflows** (Power Automate) | No-code flows triggered by events, posting as "Flow bot" | For one-way **notifications** (POST an Adaptive Card to a workflow webhook). Not conversational |
| **Azure Bot** | Registration + Bot Connector that routes Teams traffic to your endpoint | Required for Level 2+ |
| **Teams app package** | Manifest + icons; `bots[].botId` links to the Azure Bot | `build_teams_app.py` |
| **Entra Agent ID / My Account → Manage Agents** | Governance of **agent identities** (owners, sponsors, enable/disable/extend, lifecycle) | This bot uses a normal app registration, so it doesn't appear there. Becomes relevant if your organization requires Agent IDs |
| **Microsoft 365 Agents SDK** | Successor to the Bot Framework SDK (`microsoft-agents-*` packages) | What `app.py` is built on (v1.11) |
