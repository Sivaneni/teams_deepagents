"""Teams bot host for a self-hosted LangChain deep agent (Microsoft 365 Agents SDK, aiohttp).

Memory:
  * thread memory : thread_id = Teams conversation id (checkpointer)
  * team memory   : /memories/ files shared by all conversations of the same Teams team
                    (team id from channelData; personal/group chats use MEMORY_DEFAULT_TEAM)

Flow per message:
  * Anonymous / Agents Playground: run the agent inside the turn and reply directly.
  * Real Azure Bot (App ID set): ack "Working on it...", run in the background and send
    the answer (or an Approve/Reject card on interrupt) as a proactive message, so long
    deep-agent runs don't hit the Teams request timeout.
"""

import asyncio
import logging
import re
import sys
import traceback
from os import environ

from dotenv import load_dotenv

load_dotenv(override=True)  # .env wins over stale OS variables; must run before the SDK reads env

from aiohttp.web import Application, Request, run_app  # noqa: E402
from langgraph.types import Command  # noqa: E402
from microsoft_agents.activity import (  # noqa: E402
    Activity,
    ActivityTypes,
    ConversationReference,
    load_configuration_from_env,
)
from microsoft_agents.authentication.msal import MsalConnectionManager  # noqa: E402
from microsoft_agents.hosting.aiohttp import (  # noqa: E402
    CloudAdapter,
    jwt_authorization_middleware,
    start_agent_process,
)
from microsoft_agents.hosting.core import (  # noqa: E402
    AgentApplication,
    Authorization,
    ClaimsIdentity,
    MemoryStorage,
    MessageFactory,
    TurnContext,
    TurnState,
)

from agent import TeamsContext, build_agent, open_persistence, team_namespace  # noqa: E402
from cards import approval_card  # noqa: E402

logging.basicConfig(level=environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("teams-deepagent")

# ---------------------------------------------------------------- SDK wiring
CONFIG = load_configuration_from_env(environ)
STORAGE = MemoryStorage()
CONNECTION_MANAGER = MsalConnectionManager(config=CONFIG)
ADAPTER = CloudAdapter(connection_manager=CONNECTION_MANAGER)
AUTHORIZATION = Authorization(STORAGE, CONNECTION_MANAGER, config=CONFIG)
APP = AgentApplication[TurnState](
    storage=STORAGE, adapter=ADAPTER, authorization=AUTHORIZATION, **CONFIG
)
APP_ID = environ.get("CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID", "")
# Background run + proactive reply needs a real App ID. Override with REPLY_MODE=inline|background.
BACKGROUND_REPLIES = environ.get("REPLY_MODE", "background" if APP_ID else "inline") == "background"

# ---------------------------------------------------------------- agent state
AGENT = None         # built at startup with the Postgres (or in-memory) checkpointer + store
MEMORY_STORE = None  # LangGraph store holding the shared /memories/ files
STORE_LABEL = "?"
DEFAULT_TEAM = environ.get("MEMORY_DEFAULT_TEAM", "default")
LOCKS: dict[str, asyncio.Lock] = {}   # one run at a time per conversation
BACKGROUND: set[asyncio.Task] = set()  # keep task references alive


def _lock(thread_id: str) -> asyncio.Lock:
    return LOCKS.setdefault(thread_id, asyncio.Lock())


def team_of(activity) -> str:
    """Teams team for this message, used as the shared-memory scope.

    Channel messages carry channelData.team (aadGroupId = the M365 group GUID, else the
    team's 19:...@thread id). Personal and group chats have no team -> MEMORY_DEFAULT_TEAM.
    """
    data = activity.channel_data
    if data is not None and not isinstance(data, dict):
        data = data.model_dump(by_alias=True) if hasattr(data, "model_dump") else vars(data)
    team = (data or {}).get("team") or {}
    return team.get("aadGroupId") or team.get("id") or DEFAULT_TEAM


def context_of(activity) -> TeamsContext:
    user = activity.from_property
    return TeamsContext(team_id=team_of(activity), user_name=(user.name if user else "") or "")


async def list_team_memory(team_id: str) -> str:
    items = await MEMORY_STORE.asearch(team_namespace(team_id), limit=100)
    if not items:
        return f"No shared memory saved yet for team `{team_id}`."
    lines = [f"Shared memory for team `{team_id}` ({len(items)} file(s)):"]
    for it in sorted(items, key=lambda i: i.key):
        lines.append(f"- /memories{it.key if it.key.startswith('/') else '/' + it.key}"
                     f"  (updated {it.updated_at:%Y-%m-%d %H:%M} UTC)")
    return "\n".join(lines)


async def pending_actions(thread_id: str) -> int:
    """How many tool calls are waiting for approval, read from the checkpoint.

    Stored in Postgres, so a pending card still works after the bot restarts.
    """
    state = await AGENT.aget_state({"configurable": {"thread_id": thread_id}})
    return sum(len((i.value or {}).get("action_requests", [])) for i in state.interrupts)


async def send_proactive(ref: ConversationReference, identity: ClaimsIdentity, activity) -> None:
    """Post into the conversation after the original HTTP request has finished.

    Reuses the identity of the turn that started the run, so this works both in
    anonymous mode (Playground) and with a real Azure Bot (claims carry the App ID).
    """
    async def _callback(ctx: TurnContext):
        await ctx.send_activity(activity)

    await ADAPTER.continue_conversation_with_claims(
        identity, ref.get_continuation_activity(), _callback
    )


def friendly_error(exc: Exception) -> str:
    text = str(exc)
    if "429" in text or "rate limit" in text.lower() or "RateLimit" in type(exc).__name__:
        return ("The LLM gateway's rate/token limit was hit (HTTP 429). Wait a minute and try again. "
                "If this keeps happening in this chat, the conversation has grown too large: type "
                "`/reset` to start it fresh. For big messages, use a file path instead of pasting.")
    if ("ContextOverflow" in type(exc).__name__ or "input budget" in text
            or ("context" in text.lower() and ("length" in text.lower() or "too long" in text.lower()))):
        return "The conversation is too long for the model. Type `/reset` to start it fresh."
    return f"Sorry, the agent failed: {text[:500]}"


async def conversation_size(thread_id: str) -> str:
    from langchain_core.messages.utils import count_tokens_approximately
    state = await AGENT.aget_state({"configurable": {"thread_id": thread_id}})
    msgs = state.values.get("messages", []) if state.values else []
    tokens = count_tokens_approximately(msgs) if msgs else 0
    return (f"This conversation: {len(msgs)} message(s), about {tokens:,} tokens of history "
            f"(+ ~5,000 tokens of instructions and tools on every model call). "
            "Type `/reset` to clear it.")


async def compute_reply(thread_id: str, payload, context: TeamsContext):
    """Run the deep agent; return a text reply or an approval card."""
    config = {"configurable": {"thread_id": thread_id}}
    async with _lock(thread_id):
        try:
            result = await AGENT.ainvoke(payload, config=config, context=context)
            interrupts = result.get("__interrupt__") or []
            if interrupts:
                return approval_card(thread_id, interrupts[0].value["action_requests"])
            content = result["messages"][-1].content
            if isinstance(content, list):  # some models return content blocks
                content = "".join(b.get("text", "") for b in content if isinstance(b, dict))
            return MessageFactory.text(content or "(no response)")
        except Exception as exc:  # report to the user instead of failing silently
            log.exception("agent run failed")
            return MessageFactory.text(friendly_error(exc))


async def _run_in_background(ref, identity, thread_id, payload, context) -> None:
    out = await compute_reply(thread_id, payload, context)
    try:
        await send_proactive(ref, identity, out)
    except Exception:
        log.exception("could not deliver the reply to the conversation")


async def dispatch(ctx: TurnContext, thread_id: str, payload, ack: str) -> None:
    if BACKGROUND_REPLIES:
        # Real Teams: return the HTTP call fast, reply later as a proactive message.
        await ctx.send_activity(ack)
        ref = ctx.activity.get_conversation_reference()
        task = asyncio.create_task(
            _run_in_background(ref, ctx.identity, thread_id, payload, context_of(ctx.activity))
        )
        BACKGROUND.add(task)
        task.add_done_callback(BACKGROUND.discard)
    else:
        # Anonymous / Playground: the SDK can't send proactive messages, so reply in-turn.
        await ctx.send_activity(Activity(type=ActivityTypes.typing))
        await ctx.send_activity(await compute_reply(thread_id, payload, context_of(ctx.activity)))


# ---------------------------------------------------------------- handlers
@APP.conversation_update("membersAdded")
async def on_members_added(ctx: TurnContext, _state: TurnState):
    for member in ctx.activity.members_added or []:
        if member.id != ctx.activity.recipient.id:
            await ctx.send_activity(
                "Hi! I'm a deep agent with shared team memory. I can also check mainframe/MQ "
                "data against a COBOL copybook: paste the copybook (or name a stored one) and the hex. "
                "Commands: `/memory` (team notes and copybooks), `/context` (conversation size), "
                "`/reset` (clear this conversation)."
            )


@APP.activity("message")
async def on_message(ctx: TurnContext, _state: TurnState):
    activity = ctx.activity
    thread_id = activity.conversation.id
    value = activity.value if isinstance(activity.value, dict) else None

    # --- Approve / Reject button on the approval card
    if value and value.get("action") == "hitl":
        thread_id = value.get("thread_id", thread_id)
        count = await pending_actions(thread_id)
        if not count:
            await ctx.send_activity("Nothing is waiting for approval here.")
            return
        decision = {"type": value.get("decision", "reject")}
        if decision["type"] == "reject" and value.get("reason"):
            decision["message"] = value["reason"]
        label = "Approved" if decision["type"] == "approve" else "Rejected"
        await dispatch(ctx, thread_id, Command(resume={"decisions": [decision] * count}),
                       ack=f"{label}. Continuing...")
        return

    # --- Normal text message (strip "@Bot" in channels / group chats)
    text = activity.remove_recipient_mention() or activity.text or ""
    text = re.sub(r"<at>.*?</at>", "", text).strip()  # fallback if no mention entity
    if not text:
        return
    if text.lower() in ("/memory", "memory"):
        await ctx.send_activity(await list_team_memory(team_of(activity)))
        return
    if text.lower() in ("/reset", "/clear", "/new"):
        if _lock(thread_id).locked():
            await ctx.send_activity("A run is still in progress here; try `/reset` again in a moment.")
            return
        await AGENT.checkpointer.adelete_thread(thread_id)
        await ctx.send_activity("Conversation cleared: history and pending approvals are gone. "
                                "Team memory and copybooks are kept.")
        return
    if text.lower() in ("/context", "/usage", "/size"):
        await ctx.send_activity(await conversation_size(thread_id))
        return
    if await pending_actions(thread_id):
        await ctx.send_activity("Please Approve or Reject the pending request first.")
        return
    if _lock(thread_id).locked():
        await ctx.send_activity("Still working on your previous message. One moment...")
        return

    await dispatch(ctx, thread_id, {"messages": [{"role": "user", "content": text}]},
                   ack="Working on it...")


@APP.error
async def on_error(ctx: TurnContext, error: Exception):
    print(f"\n[on_turn_error] {error}", file=sys.stderr)
    traceback.print_exc()
    await ctx.send_activity("The bot hit an error.")


# ---------------------------------------------------------------- web server
async def messages(request: Request):
    return await start_agent_process(request, APP, ADAPTER)


async def agent_lifecycle(_web: Application):
    """Open the checkpointer + store (Postgres pool) on startup, close them on shutdown."""
    global AGENT, MEMORY_STORE, STORE_LABEL
    async with open_persistence() as (checkpointer, store, STORE_LABEL):
        MEMORY_STORE = store
        AGENT = build_agent(checkpointer, store)
        log.info("Thread memory + team memory: %s | default team: %s", STORE_LABEL, DEFAULT_TEAM)
        yield
        if BACKGROUND:  # let in-flight runs finish writing their checkpoints
            await asyncio.wait(BACKGROUND, timeout=30)


def main() -> None:
    if sys.platform == "win32":
        # psycopg's async driver can't use Windows' default Proactor event loop
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    web = Application(middlewares=[jwt_authorization_middleware])
    web.cleanup_ctx.append(agent_lifecycle)
    web.router.add_post("/api/messages", messages)
    web["agent_configuration"] = CONFIG  # full config: JWT validator reads Connections + TokenValidation
    web["agent_app"] = APP
    web["adapter"] = ADAPTER
    mode = "authenticated" if APP_ID else "ANONYMOUS (local testing only)"
    replies = "background + proactive" if BACKGROUND_REPLIES else "inline"
    log.info("Bot on http://localhost:%s/api/messages | %s | replies: %s",
             environ.get("PORT", "3978"), mode, replies)
    run_app(web, host=environ.get("HOST", "localhost"), port=int(environ.get("PORT", "3978")))


if __name__ == "__main__":
    main()
