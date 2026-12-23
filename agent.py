"""The deep agent. Replace the tools / prompt in build_agent() with your own.

Rules for anything you plug in here:
  * use the checkpointer + store you are given -> thread memory, team memory and interrupts work
  * tools you want approved go in interrupt_on -> Teams shows an Approve / Reject card

Two kinds of memory:
  * Thread memory   (checkpointer) : the chat history of ONE Teams conversation.
  * Team memory     (store)        : files under /memories/ shared by EVERY conversation of
                                     the same Teams team -> runbook notes, learned workarounds.

Skills (folder ./skills, mounted read-only at /skills/):
  * copybook-validator -> tools copybook_layout / validate_copybook_data (COBOL copybook vs data)

Who writes team memory:
  * the agent, ONLY via save_team_note -> needs Approve on a Teams card (interrupt_on)
    (write_file / edit_file on /memories/** are denied by FilesystemPermission)
  * people, via seed_memory.py         -> SOPs / runbooks loaded into /memories/sops/
"""

import importlib.util
import os
import re
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, StateBackend, StoreBackend
from deepagents.middleware.filesystem import FilesystemPermission
from langchain.chat_models import init_chat_model
from langchain.tools import ToolRuntime
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore

import mail_bridge
import message_files

MEMORY_DIR = "/memories/"
SKILLS_DIR = Path(__file__).parent / "skills"
MAX_TOOL_OUTPUT = 7000  # keep tool results readable for the model and Teams


def _load_copybook_validator():
    path = SKILLS_DIR / "copybook-validator" / "scripts" / "copybook_validate.py"
    spec = importlib.util.spec_from_file_location("copybook_validate", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses need the module registered before it runs
    spec.loader.exec_module(module)
    return module


CV = _load_copybook_validator()


@dataclass
class TeamsContext:
    """Per-run context passed by app.py: AGENT.ainvoke(..., context=TeamsContext(...))."""
    team_id: str            # Teams team id, or MEMORY_DEFAULT_TEAM outside a team
    user_name: str = ""


def team_namespace(team_id: str) -> tuple[str, ...]:
    return ("teams", safe_component(team_id), "memories")


def slugify(text: str, max_len: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:max_len].strip("-") or "note"


async def write_team_file(store: BaseStore, team_id: str, rel_path: str, text: str,
                          append: bool = False) -> None:
    """Write a /memories/ file in the same format deepagents' StoreBackend uses.

    rel_path is relative to /memories/, e.g. "/notes/vpn.md".
    """
    ns = team_namespace(team_id)
    now = datetime.now(UTC).isoformat()
    existing = await store.aget(ns, rel_path)
    created = existing.value.get("created_at", now) if existing else now
    if append and existing:
        text = existing.value.get("content", "").rstrip("\n") + "\n\n" + text
    await store.aput(ns, rel_path, {
        "content": text, "encoding": "utf-8", "created_at": created, "modified_at": now,
    })


def safe_component(value: str) -> str:
    # deepagents allows [A-Za-z0-9-_.@+:~]; the LangGraph store also forbids "." (it joins
    # namespace parts with dots). Teams ids look like "19:abc@thread.tacv2" -> "19:abc@thread_tacv2"
    return re.sub(r"[^A-Za-z0-9\-_@+:~]", "_", value) or "default"


# ---------------------------------------------------------------- tools
def get_current_time() -> str:
    """Return the current UTC time."""
    return datetime.now(UTC).isoformat()


def send_notification(to: str, message: str) -> str:
    """Send a notification to a person or team. Needs human approval."""
    # Replace with a real call (email, ServiceNow, Teams workflow webhook, ...)
    return f"Notification sent to {to}: {message[:80]}"


async def save_team_note(topic: str, note: str, runtime: ToolRuntime[TeamsContext]) -> str:
    """Save a durable fix, workaround or fact to the SHARED team memory (needs approval).

    Args:
        topic: short subject, e.g. "vpn" or "rfq-poller". Notes on the same topic are
            appended to /memories/notes/<topic>.md.
        note: self-contained note: problem, fix/steps, and any caveats. No secrets or
            personal/patient data.
    """
    path = f"/notes/{slugify(topic)}.md"
    who = runtime.context.user_name or "unknown"
    entry = f"## {datetime.now(UTC):%Y-%m-%d} - {who}\n{note.strip()}\n"
    await write_team_file(runtime.store, runtime.context.team_id, path, entry, append=True)
    return f"Saved to /memories{path}"


# ---------------------------------------------------------------- copybook validator tools
COPYBOOK_EXTS = ("", ".cpy", ".cbl", ".cob", ".copy", ".txt")


async def _resolve_copybook(ref: str, runtime: ToolRuntime[TeamsContext]) -> tuple[str, str]:
    """Pasted copybook text, or the name/path of one stored in /memories/copybooks/."""
    ref = ref.strip()
    if "\n" in ref or re.search(r"\bPIC(TURE)?\b", ref, re.IGNORECASE):
        return ref, "(copybook pasted in chat)"
    want = ref.removeprefix("/memories").strip("/").lower()
    if not want.startswith("copybooks/") and "/" not in want:
        want = "copybooks/" + want
    items = await runtime.store.asearch(team_namespace(runtime.context.team_id), limit=1000)
    by_key = {it.key.strip("/").lower(): it for it in items}
    for ext in COPYBOOK_EXTS:
        if want + ext in by_key:
            it = by_key[want + ext]
            return it.value.get("content", ""), f"/memories{it.key}"
    stored = sorted(it.key for k, it in by_key.items() if k.startswith("copybooks/"))
    raise ValueError(f"copybook {ref!r} not found. Stored for this team: "
                     f"{', '.join('/memories' + k for k in stored) or 'none'}. "
                     "Paste the copybook text, or load it with: "
                     "uv run seed_memory.py <team> <folder> --into copybooks")


def _cap(text: str) -> str:
    if len(text) <= MAX_TOOL_OUTPUT:
        return text
    return text[:MAX_TOOL_OUTPUT] + f"\n... output truncated ({len(text)} chars). Use only_errors=true."


async def copybook_layout(copybook: str, runtime: ToolRuntime[TeamsContext], record: str = "") -> str:
    """Show the field layout (start, end, length, PIC/usage) of a COBOL copybook.

    Args:
        copybook: copybook text pasted by the user, or the name of a stored copybook
            (e.g. "CUSTREC" -> /memories/copybooks/CUSTREC.cpy).
        record: 01-level name when the copybook has several (optional).
    """
    try:
        text, source = await _resolve_copybook(copybook, runtime)
        return _cap(f"source: {source}\n" + CV.layout_text(text, record or None))
    except (ValueError, CV.CopybookError) as exc:
        return f"ERROR: {exc}"


def list_message_files(folder: str = "", pattern: str = "*") -> str:
    """List message files the bot may read (allow-listed MESSAGE_DIRS), newest first.

    Args:
        folder: an allowed folder alias, optionally with a sub-folder, e.g. "dumps" or
            "dumps/2026-12-22". Empty = all allowed folders.
        pattern: file name pattern, e.g. "*.bin" or "ORDER*". Default "*".
    """
    try:
        return _cap(message_files.listing(folder, pattern or "*"))
    except OSError as exc:
        return f"ERROR: {exc}"


async def validate_copybook_data(
    copybook: str,
    runtime: ToolRuntime[TeamsContext],
    data_hex: str = "",
    data_path: str = "",
    data_format: str = "auto",
    data_text: str = "",
    codepage: str = "auto",
    mq_encoding: int | None = None,
    record: str = "",
    skip_rfh2: bool = False,
    prefer: list[str] | None = None,
    only_errors: bool = True,
) -> str:
    """Validate record data against a COBOL copybook, field by field (RFHUtil-style).

    Args:
        copybook: copybook text pasted by the user, or the name of a stored copybook
            (e.g. "CUSTREC" -> /memories/copybooks/CUSTREC.cpy).
        data_hex: the record bytes as hex pasted in the chat (spaces / 0x / newlines allowed).
        data_path: a message file on the bot server instead of pasted data: "alias/sub/file.bin",
            an absolute path inside an allowed folder, or a wildcard ("dumps/today/*.bin")
            to validate several files. See list_message_files.
        data_format: for data_path: auto (the file as stored, e.g. a .txt message; .hex files are
            decoded from hex), or hex to force hex decoding.
        data_text: the record as plain text, used only when no hex is available.
        codepage: cp037, cp500, cp1047, cp1140, ascii, cp1252, utf-8, or auto (guess).
        mq_encoding: MQMD Encoding: 273 or 785 = big-endian mainframe (default), 546 = little-endian.
        record: 01-level name when the copybook has several.
        skip_rfh2: true if the data starts with an MQRFH2 header ("RFH ").
        prefer: REDEFINES view names to validate strictly.
        only_errors: true = list only fields with problems (default); false = every field.
    """
    try:
        text, source = await _resolve_copybook(copybook, runtime)
        note = ""
        if data_path.strip():
            files = message_files.resolve(data_path)
            return _cap(_validate_files(text, source, files, data_format, codepage=codepage,
                                        mq_encoding=mq_encoding, record=record or None,
                                        skip_rfh2=skip_rfh2, prefer=prefer or (), only_errors=only_errors))
        if data_hex.strip():
            clean = re.sub(r"[^0-9A-Fa-f]", "", data_hex.replace("0x", "").replace("0X", ""))
            if len(clean) % 2:
                return "ERROR: hex data has an odd number of digits - part of a byte is missing"
            data, name = bytes.fromhex(clean), "hex from chat"
        elif data_text:
            cp_name = "latin-1" if codepage == "auto" else codepage
            data, name, codepage = CV.Codepage(cp_name).encode(data_text), "text from chat", cp_name
            note = ("NOTE: data was pasted as text. Teams can collapse repeated spaces and wrap lines, "
                    "which shifts every later field. If errors start at an offset, ask for a file "
                    "(data_path) or hex instead.\n")
        else:
            return "ERROR: give data_path (a file), data_hex (pasted hex) or data_text"
        if len(data) > 1_000_000:
            return "ERROR: data larger than 1 MB - validate it outside Teams with the CLI script"
        info, records = CV.validate_bytes(
            text, data, codepage=codepage, mq_encoding=mq_encoding, record=record or None,
            skip_rfh2=skip_rfh2, prefer=prefer or (), copybook_name=source, data_name=name, max_records=200)
        return _cap((note if data_text and not data_hex.strip() else "")
                    + CV.report_text(info, records, only_errors=only_errors))
    except (ValueError, CV.CopybookError, OSError) as exc:
        return f"ERROR: {exc}"


def _validate_files(copybook_text: str, source: str, files: list, data_format: str, *, only_errors: bool,
                    **opts) -> str:
    """One file: full report. Several files: a summary table, then details of the failing ones."""
    reports, rows = [], []
    for f in files:
        name = message_files.display(f)
        try:
            data, how = message_files.read(f, data_format)
            info, records = CV.validate_bytes(copybook_text, data, copybook_name=source,
                                              data_name=f"{name} ({how})", max_records=200, **opts)
        except (ValueError, CV.CopybookError, OSError) as exc:
            rows.append(f"| {name} | - | - | ERROR: {exc} |")
            reports.append(f"### {name}\nERROR: {exc}")
            continue
        bad = sum(1 for r in records if r["status"] == "INVALID")
        errs, warns = sum(r["errors"] for r in records), sum(r["warnings"] for r in records)
        rows.append(f"| {name} | {len(data):,} | {len(records)} | "
                    f"{'INVALID' if bad else 'VALID'} ({errs} err, {warns} warn) |")
        if len(files) == 1 or bad:
            reports.append(CV.report_text(info, records, only_errors=only_errors))
    if len(files) == 1:
        return reports[0]
    head = [f"Validated {len(files)} file(s) against {source}", "",
            "| File | Bytes | Records | Result |", "|---|---|---|---|", *rows]
    if reports:
        head += ["", "Details of failing files:", *reports]
    return "\n".join(head)


# ---------------------------------------------------------------- mail (Missing BO data copy)
async def send_datacopy_request(claim_id: str, details: str = "") -> str:
    """Mail the data copy request (PROD -> PFIX) for a claim. A person must approve it first.

    Args:
        claim_id: the claim, e.g. "CLM123456". It goes into the subject token [MISSING-BO][claim_id].
        details: optional extra lines for the mail body (e.g. which tables / what was found).
    """
    import asyncio
    try:
        return await asyncio.to_thread(mail_bridge.send_datacopy_request, claim_id, details)
    except Exception as exc:  # COM / config problems -> tell the user
        return f"ERROR: could not send the mail: {exc}"


async def check_datacopy_reply(claim_id: str) -> str:
    """Look in the shared mailbox for a reply to the data copy request of a claim.

    A reply only means someone answered. Read the preview to see if they say the copy is done,
    and never treat it as proof that the data is in PFIX.
    """
    import asyncio
    try:
        r = await asyncio.to_thread(mail_bridge.find_datacopy_replies, claim_id)
    except Exception as exc:
        return f"ERROR: could not read the mailbox: {exc}"
    if not r["replies"]:
        extra = f" (ignored replies from non-approved senders: {', '.join(r['ignored_senders'])})" \
            if r["ignored_senders"] else ""
        return f"No reply yet for {r['token']}{extra}."
    lines = [f"{len(r['replies'])} reply/replies for {r['token']} (newest first):"]
    for m in r["replies"]:
        preview = " ".join(m["preview"].split())[:300]
        lines.append(f"- {m['received']} from {m['from']}: {m['subject']}\n  {preview}")
    return "\n".join(lines)


SYSTEM_PROMPT = f"""You are a helpful assistant used from Microsoft Teams.
Keep answers short and use Markdown sparingly.

## Shared team memory ({MEMORY_DIR})
Files under {MEMORY_DIR} are shared by everyone in this Teams team and persist across all
conversations. Treat them as the team runbook:
- {MEMORY_DIR}sops/   : official SOPs and runbooks loaded by the team (read-only for you).
- {MEMORY_DIR}notes/  : fixes and workarounds saved from earlier conversations.
- Before working on a problem, search {MEMORY_DIR} (grep, ls, read_file) and follow the
  SOPs you find. Say which file you used.
- You cannot write files under {MEMORY_DIR} directly. When you learn something durable and
  useful to the team (a working fix, a workaround, a system owner, a gotcha), call
  save_team_note. A person must approve it, so keep the note short and self-contained.
- Never save secrets, passwords, tokens, customer/patient data or other personal data.
- Do not save small talk or one-off questions.

## Copybook validation
For COBOL copybook / mainframe / MQ record questions, follow the copybook-validator skill and use
the copybook_layout and validate_copybook_data tools. Copybooks may be stored in
{MEMORY_DIR}copybooks/. When the user points to a message file or folder instead of pasting
data, pass it as data_path (list_message_files shows what's there).
Keep the conversation small: never paste a whole copybook, layout or record back to the user,
and summarise long tool results.
"""


def build_model():
    name = os.getenv("MODEL", "fake")
    if name == "fake":
        from fake_model import FakeDeepAgentModel
        return FakeDeepAgentModel()
    # "openai:..." honours OPENAI_API_KEY / OPENAI_BASE_URL (OpenRouter, vLLM, Ollama, ...)
    model = init_chat_model(name, max_retries=int(os.getenv("MODEL_MAX_RETRIES", "5")))  # backs off on 429
    # deepagents summarises old conversation at 85% of max_input_tokens. Unknown models (e.g. via a
    # LiteLLM gateway) default to 170k tokens - far above a 50k tokens/min key. Cap it explicitly.
    budget = int(os.getenv("MODEL_MAX_INPUT_TOKENS", "16000"))
    model.profile = {**(model.profile or {}), "max_input_tokens": budget}
    return model


def build_agent(checkpointer: BaseCheckpointSaver, store: BaseStore | None = None):
    store = store or InMemoryStore()
    backend = CompositeBackend(
        default=StateBackend(),  # scratch files: per conversation, like before
        routes={
            MEMORY_DIR: StoreBackend(
                store=store,
                
                namespace=lambda rt: team_namespace(rt.context.team_id),
            ),
            "/skills/": FilesystemBackend(root_dir=SKILLS_DIR, virtual_mode=True),  # read-only below
        },
    )
    return create_deep_agent(
        model=build_model(),
        tools=[get_current_time, send_notification, save_team_note,
               copybook_layout, validate_copybook_data, list_message_files,
               send_datacopy_request, check_datacopy_reply],
        skills=["/skills/"],
        system_prompt=SYSTEM_PROMPT,
        interrupt_on={
            "send_notification": {"allowed_decisions": ["approve", "reject"]},
            "save_team_note": {"allowed_decisions": ["approve", "reject"]},
            "send_datacopy_request": {"allowed_decisions": ["approve", "reject"]},
        },
        # built-in file tools may READ team memory but never WRITE it
        permissions=[
            FilesystemPermission(operations=["write"], paths=[f"{MEMORY_DIR}**", "/skills/**"], mode="deny"),
            # copybooks can be huge: the copybook tools read them directly, never via read_file/grep
            FilesystemPermission(operations=["read"], paths=[f"{MEMORY_DIR}copybooks/**"], mode="deny"),
        ],
        backend=backend,
        store=store,
        context_schema=TeamsContext,
        checkpointer=checkpointer,
    )


# ---------------------------------------------------------------- persistence
@asynccontextmanager
async def open_persistence():
    """Yield (checkpointer, store, label).

    Postgres for both when DATABASE_URL is set, otherwise in-memory (lost on restart).
    """
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        yield InMemorySaver(), InMemoryStore(), "in-memory (lost on restart)"
        return

    import psycopg
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from langgraph.store.postgres.aio import AsyncPostgresStore
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    host = db_url.rsplit("@", 1)[-1]
    try:  # fail fast with the real reason instead of a silent 15s pool timeout
        probe = await psycopg.AsyncConnection.connect(db_url, connect_timeout=5)
        await probe.close()
    except Exception as exc:
        raise RuntimeError(f"Cannot connect to Postgres at {host}: {exc}") from exc

    pool = AsyncConnectionPool(
        db_url,
        min_size=1,
        max_size=int(os.getenv("DB_POOL_MAX", "10")),
        open=False,
        # settings AsyncPostgresSaver / AsyncPostgresStore need on every connection
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    await pool.open(wait=True, timeout=15)
    try:
        saver = AsyncPostgresSaver(pool)
        store = AsyncPostgresStore(pool)
        await saver.setup()  # checkpoint tables (thread memory)
        await store.setup()  # store table (team memory)
        yield saver, store, f"postgres ({host})"
    finally:
        await pool.close()


@asynccontextmanager
async def open_checkpointer():
    """Backwards-compatible: yield (checkpointer, label)."""
    async with open_persistence() as (saver, _store, label):
        yield saver, label
