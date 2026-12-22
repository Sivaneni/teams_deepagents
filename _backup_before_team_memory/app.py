"""Teams bot host for a self-hosted LangChain deep agent (Microsoft 365 Agents SDK, aiohttp).

Flow per message (thread_id = Teams conversation id):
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

load_dotenv()  # must run before the SDK reads the environment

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

from agent import build_agent, open_checkpointer  # noqa: E402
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
AGENT = None  # built at startup with the Postgres (or in-memory) checkpointer
STORE = "?"
LOCKS: dict[str, asyncio.Lock] = {}   # one run at a time per conversation
BACKGROUND: set[asyncio.Task] = set()  # keep task references alive


def _lock(thread_id: str) -> asyncio.Lock:
    return LOCKS.setdefault(thread_id, asyncio.Lock())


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


async def compute_reply(thread_id: str, payload):
    """Run the deep agent; return a text reply or an approval card."""
    config = {"configurable": {"thread_id": thread_id}}
    async with _lock(thread_id):
        try:
            result = await AGENT.ainvoke(payload, config=config)
            interrupts = result.get("__interrupt__") or []
            if interrupts:
                return approval_card(thread_id, interrupts[0].value["action_requests"])
            content = result["messages"][-1].content
            if isinstance(content, list):  # some models return content blocks
                content = "".join(b.get("text", "") for b in content if isinstance(b, dict))
            return MessageFactory.text(content or "(no response)")
        except Exception as exc:  # report to the user instead of failing silently
            log.exception("agent run failed")
            return MessageFactory.text(f"Sorry, the agent failed: {exc}")


async def _run_in_background(ref, identity, thread_id, payload) -> None:
    out = await compute_reply(thread_id, payload)
    try:
        await send_proactive(ref, identity, out)
    except Exception:
        log.exception("could not deliver the reply to the conversation")


async def dispatch(ctx: TurnContext, thread_id: str, payload, ack: str) -> None:
    if BACKGROUND_REPLIES:
        # Real Teams: return the HTTP call fast, reply later as a proactive message.
        await ctx.send_activity(ack)
        ref = ctx.activity.get_conversation_reference()
        task = asyncio.create_task(_run_in_background(ref, ctx.identity, thread_id, payload))
        BACKGROUND.add(task)
        task.add_done_callback(BACKGROUND.discard)
    else:
        # Anonymous / Playground: the SDK can't send proactive messages, so reply in-turn.
        await ctx.send_activity(Activity(type=ActivityTypes.typing))
        await ctx.send_activity(await compute_reply(thread_id, payload))


# ---------------------------------------------------------------- handlers
@APP.conversation_update("membersAdded")
async def on_members_added(ctx: TurnContext, _state: TurnState):
    for member in ctx.activity.members_added or []:
        if member.id != ctx.activity.recipient.id:
            await ctx.send_activity(
                "Hi! I'm a deep agent. Try: `hello`, `notify alice deploy is done` "
                "(approval card) or `slow question` (long run)."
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
    """Open the checkpointer (Postgres pool) on startup, close it on shutdown."""
    global AGENT, STORE
    async with open_checkpointer() as (checkpointer, STORE):
        AGENT = build_agent(checkpointer)
        log.info("Conversation store: %s", STORE)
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
