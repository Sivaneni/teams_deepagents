"""The deep agent. Replace build_agent() with your own create_deep_agent(...) setup.

Rules for anything you plug in here:
  * compile with a checkpointer  -> memory per Teams conversation + interrupts work
  * tools you want approved go in interrupt_on -> Teams shows an Approve / Reject card
"""

import os
from datetime import datetime, timezone

from deepagents import create_deep_agent
from langchain.chat_models import init_chat_model
from langgraph.checkpoint.memory import InMemorySaver


def get_current_time() -> str:
    """Return the current UTC time."""
    return datetime.now(timezone.utc).isoformat()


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


def build_agent():
    return create_deep_agent(
        model=build_model(),
        tools=[get_current_time, send_notification],
        system_prompt=(
            "You are a helpful assistant used from Microsoft Teams. "
            "Keep answers short and use Markdown sparingly."
        ),
        interrupt_on={"send_notification": {"allowed_decisions": ["approve", "reject"]}},
        # Level 1: in-memory. Production: langgraph-checkpoint-postgres (AsyncPostgresSaver).
        checkpointer=InMemorySaver(),
    )
