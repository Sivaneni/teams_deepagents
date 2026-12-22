# teams-deepagent

A self-hosted LangChain **deep agent** running as a **Microsoft Teams bot**, built on the
Microsoft 365 Agents SDK (Python). No LangSmith Fleet.

Level 1 (this guide): test everything locally with **Microsoft 365 Agents Playground**.
You don't need Azure, a Teams tenant or an admin.

```
Agents Playground (localhost:56150)  ──POST──►  app.py  /api/messages (localhost:3978)
                                                  │
                                                  ▼
                                   agent.py  create_deep_agent(...)  thread_id = conversation.id
```

## Files

| File | What it does |
|---|---|
| `app.py` | aiohttp server, Agents SDK wiring, message and approval handlers, reply modes |
| `agent.py` | The deep agent. **Swap in your own `create_deep_agent(...)` here.** |
| `cards.py` | Approve/Reject Adaptive Card for interrupts (`interrupt_on`) |
| `fake_model.py` | Scripted model, so you can test without an LLM key (`MODEL=fake`) |
| `.env.example` | All settings, with Level 1 and Level 2 notes |

## Prerequisites (Windows)

```powershell
winget install astral-sh.uv          # or: powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
winget install OpenJS.NodeJS.LTS     # needed for the playground
npm install -g @microsoft/m365agentsplayground   # or: winget install agentsplayground
```

## Run (Level 1)

**Terminal 1: the bot**
```powershell
cd teams-deepagent
uv sync                     # creates .venv from uv.lock (Python 3.12)
copy .env.example .env      # MODEL=fake + ANONYMOUS_ALLOWED=true by default
uv run app.py
# INFO ... Bot on http://localhost:3978/api/messages | ANONYMOUS (local testing only) | replies: inline
```

**Terminal 2: the playground**
```powershell
agentsplayground -e http://localhost:3978/api/messages -c msteams
# opens http://localhost:56150
```

## What to try in the playground

| Type | Expected |
|---|---|
| `hello`, then `hello again` | Echo plus a growing message count, which shows memory per conversation |
| `notify alice deploy is done` | An **Approval needed** card for `send_notification` |
| Any text while the card is open | "Please Approve or Reject the pending request first." |
| Click **Approve** | `Done. Tool result: Notification sent to alice ...` |
| `notify bob test`, type a reason, click **Reject** | The agent gets "User rejected ... with reason: ..." |
| Switch the playground to **Group chat** or **Team** and `@mention` the bot | The `@Bot` text is stripped before it reaches the agent |
| `slow question` | Takes about 20 s (simulates a long deep-agent run) |

## Use a real model

Edit `.env` and restart `uv run app.py`:

```dotenv
# OpenAI
MODEL=openai:gpt-4o-mini
OPENAI_API_KEY=sk-...

# OpenRouter
MODEL=openai:anthropic/claude-sonnet-4.5
OPENAI_BASE_URL=https://openrouter.ai/api/v1
OPENAI_API_KEY=sk-or-...

# Local vLLM / Ollama
MODEL=openai:qwen2.5:7b
OPENAI_BASE_URL=http://localhost:11434/v1
OPENAI_API_KEY=ollama
```

## Plug in your own deep agent

In `agent.py`, keep the function name `build_agent()` and return your graph. Two rules:

1. **Compile with a checkpointer.** Memory and interrupts both depend on it.
2. Put tools that need a human decision in `interrupt_on`, with `allowed_decisions` set to
   `["approve", "reject"]`. The card only offers those two.

```python
def build_agent():
    return create_deep_agent(
        model=build_model(),
        tools=[...your tools...],
        subagents=[...],
        system_prompt="...",
        interrupt_on={"send_rfq_reply": {"allowed_decisions": ["approve", "reject"]}},
        checkpointer=InMemorySaver(),
    )
```

New dependency? Run `uv add <package>`.

## Reply modes (handled for you)

| Mode | When | Behaviour |
|---|---|---|
| `inline` | No App ID (Playground) | The agent runs inside the request and replies directly. |
| `background` | App ID set (real Azure Bot) | Sends "Working on it..." right away, then delivers the answer or card as a **proactive message**. This avoids Teams' request timeout on long runs. |

Override with `REPLY_MODE=inline` or `REPLY_MODE=background`. The SDK (v1.11) can't send
proactive messages in anonymous mode, which is why the Playground uses inline.

## Moving to Level 2 (real Azure Bot + dev tunnel)

1. In `.env`, **delete** `CONNECTIONS__SERVICE_CONNECTION__SETTINGS__ANONYMOUS_ALLOWED=true` and fill in
   `CLIENTID`, `CLIENTSECRET` and `TENANTID`.
2. `devtunnel host -p 3978 --allow-anonymous`, then set the Azure Bot messaging endpoint to
   `https://<tunnel>/api/messages`.
3. `uv run app.py` should log `authenticated | replies: background + proactive`. Calls without a
   valid Bot Connector token now get **401**.
4. Test in the Azure Bot's **Test in Web Chat**.

The code doesn't change between levels. Only `.env` does.

## Before production

- Replace `InMemorySaver` with Postgres (`uv add langgraph-checkpoint-postgres`, `AsyncPostgresSaver`).
- Move `PENDING` and `LOCKS` in `app.py` to Redis or Postgres if you run more than one replica.
- Never set `ANONYMOUS_ALLOWED=true` on a public endpoint.
