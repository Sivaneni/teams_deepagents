"""Scripted chat model so you can test the Teams plumbing with no LLM / API key.

Behaviour:
  * message contains "notify"  -> calls the send_notification tool (triggers the approval card)
  * message contains "slow"    -> sleeps 20s first (tests the background / proactive reply path)
  * "remember <text>"          -> save_team_note (approval card) into shared team memory
  * "scribble <text>"          -> write_file straight into /memories/ (must be DENIED)
  * "layout <copybook>"        -> copybook_layout
  * "check <copybook> <hex>"   -> validate_copybook_data (cp037)
  * "read <path>"              -> read_file (e.g. read /skills/copybook-validator/SKILL.md)
  * "checkfile <copybook> <p>" -> validate_copybook_data with data_path (file / wildcard)
  * "files [folder]"           -> list_message_files
  * "mailreq <claim>"          -> send_datacopy_request (approval card)
  * "mailcheck <claim>"        -> check_datacopy_reply
  * "recall <word>"            -> greps the shared team memory for <word>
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

        last_text = str(getattr(last, "content", ""))
        if isinstance(last, HumanMessage) and "summar" in last_text.lower() and len(last_text) > 1500:
            # deepagents' summarisation call: answer briefly like a real model would
            return ChatResult(generations=[ChatGeneration(message=AIMessage(
                content="(fake summary) Earlier turns: the user pasted long hex data several times."))])
        if isinstance(last, ToolMessage):
            msg = AIMessage(content=f"Done. Tool result: {last.content}")
        else:
            text = str(humans[-1].content) if humans else ""
            if "slow" in text.lower():
                time.sleep(20)
            low = text.lower().strip()
            if low.startswith("remember "):
                note = text.strip()[len("remember "):]
                topic = " ".join(note.split()[:3])
                msg = AIMessage(content="", tool_calls=[{
                    "name": "save_team_note",
                    "args": {"topic": topic, "note": note},
                    "id": f"call_{uuid.uuid4().hex[:8]}",
                }])
            elif low.startswith("layout "):
                msg = _call("copybook_layout", {"copybook": text.split(None, 1)[1]})
            elif low.startswith("mailreq "):
                msg = _call("send_datacopy_request", {"claim_id": text.split()[1]})
            elif low.startswith("mailcheck "):
                msg = _call("check_datacopy_reply", {"claim_id": text.split()[1]})
            elif low.startswith("checkfile "):
                parts = text.split(None, 2)
                msg = _call("validate_copybook_data", {"copybook": parts[1], "data_path": parts[2] if len(parts) > 2 else "",
                                                       "codepage": "cp037"})
            elif low == "files" or low.startswith("files "):
                msg = _call("list_message_files", {"folder": text[6:].strip()})
            elif low.startswith("check "):
                parts = text.split(None, 2)
                msg = _call("validate_copybook_data", {"copybook": parts[1], "data_hex": parts[2] if len(parts) > 2 else "",
                                                       "codepage": "cp037"})
            elif low.startswith("read "):
                msg = _call("read_file", {"file_path": text.split(None, 1)[1]})
            elif low.startswith("scribble "):
                rest = text[9:].strip()
                target = rest.split()[0] if rest.startswith("/") else "/memories/notes/hack.md"
                msg = AIMessage(content="", tool_calls=[{
                    "name": "write_file",
                    "args": {"file_path": target, "content": rest},
                    "id": f"call_{uuid.uuid4().hex[:8]}",
                }])
            elif low.startswith("recall"):
                word = text.strip()[len("recall"):].strip() or "."
                msg = AIMessage(content="", tool_calls=[{
                    "name": "grep",
                    "args": {"pattern": word, "path": "/memories/", "output_mode": "content"},
                    "id": f"call_{uuid.uuid4().hex[:8]}",
                }])
            elif "notify" in text.lower():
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


def _call(name: str, args: dict) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call_{uuid.uuid4().hex[:8]}"}])
