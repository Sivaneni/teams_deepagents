"""Scripted chat model so you can test the Teams plumbing with no LLM / API key.

Behaviour:
  * message contains "notify"  -> calls the send_notification tool (triggers the approval card)
  * message contains "slow"    -> sleeps 20s first (tests the background / proactive reply path)
  * anything else              -> echoes back, so you can check per-conversation memory
"""

import re
import time
import uuid
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class FakeDeepAgentModel(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "fake-deepagent"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "FakeDeepAgentModel":
        return self  # tools are "known" by name only

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
        last = messages[-1]
        humans = [m for m in messages if isinstance(m, HumanMessage)]

        if isinstance(last, ToolMessage):
            msg = AIMessage(content=f"Done. Tool result: {last.content}")
        else:
            text = str(humans[-1].content) if humans else ""
            if "slow" in text.lower():
                time.sleep(20)
            if "notify" in text.lower():
                m = re.search(r"notify\s+(\S+)", text, re.I)
                to = m.group(1) if m else "team"
                msg = AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "send_notification",
                        "args": {"to": to, "message": text},
                        "id": f"call_{uuid.uuid4().hex[:8]}",
                    }],
                )
            else:
                msg = AIMessage(
                    content=f"(fake model) You said: {text!r}. "
                            f"This conversation has {len(humans)} user message(s) so far."
                )
        return ChatResult(generations=[ChatGeneration(message=msg)])
