"""The deep agent. Replace build_agent() with your own create_deep_agent(...) setup.

Rules for anything you plug in here:
  * use the checkpointer you are given -> memory per Teams conversation + interrupts work
  * tools you want approved go in interrupt_on -> Teams shows an Approve / Reject card
"""

import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from deepagents import create_deep_agent
from langchain.chat_models import init_chat_model
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver


def get_current_time() -> str:
    """Return the current UTC time."""
    return datetime.now(UTC).isoformat()


def send_notification(to: str, message: str) -> str:
    """Send a notification to a person or team. Needs human approval."""
    # Replace with a real call (email, ServiceNow, Teams workflow webhook, ...)
    return f"Notification sent to {to}: {message[:80]}"


def build_model():
    name = os.getenv("MODEL", "fake")
    if name == "fake":
        from fake_model import FakeDeepAgentModel
        return FakeDeepAgentModel()
    # "openai:..." honours OPENAI_API_KEY / OPENAI_BASE_URL (OpenRouter, vLLM, Ollama, ...)
    return init_chat_model(name)


def build_agent(checkpointer: BaseCheckpointSaver):
    return create_deep_agent(
        model=build_model(),
        tools=[get_current_time, send_notification],
        system_prompt=(
            "You are a helpful assistant used from Microsoft Teams. "
            "Keep answers short and use Markdown sparingly."
        ),
        interrupt_on={"send_notification": {"allowed_decisions": ["approve", "reject"]}},
        checkpointer=checkpointer,
    )


@asynccontextmanager
async def open_checkpointer():
    """Postgres if DATABASE_URL is set, otherwise in-memory (lost on restart)."""
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        yield InMemorySaver(), "in-memory (lost on restart)"
        return

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    import psycopg
    try:  # fail fast with the real reason instead of a silent 15s pool timeout
        probe = await psycopg.AsyncConnection.connect(db_url, connect_timeout=5)
        await probe.close()
    except Exception as exc:
        host = db_url.rsplit("@", 1)[-1]
        raise RuntimeError(f"Cannot connect to Postgres at {host}: {exc}") from exc

    pool = AsyncConnectionPool(
        db_url,
        min_size=1,
        max_size=int(os.getenv("DB_POOL_MAX", "10")),
        open=False,
        # settings AsyncPostgresSaver needs on every connection
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    await pool.open(wait=True, timeout=15)
    try:
        saver = AsyncPostgresSaver(pool)
        await saver.setup()  # creates/migrates checkpoint tables; safe to run every start
        host = db_url.rsplit("@", 1)[-1]
        yield saver, f"postgres ({host})"
    finally:
        await pool.close()
