---
name: copybook-validator
description: Validate or decode mainframe/MQ record data against a COBOL copybook (what people use RFHUtil for). Use when someone asks whether a message, hex dump or record matches a copybook, or why fields decode wrongly.
---

# Copybook validator

Use the tools; do not run shell commands for this.

| Tool | Use for |
|---|---|
| `copybook_layout(copybook)` | Field offsets/lengths. Run it first to confirm the copybook and its total length |
| `validate_copybook_data(copybook, data_path or data_hex or data_text, codepage, mq_encoding, record, skip_rfh2, prefer, only_errors)` | Validate the data field by field |
| `list_message_files(folder, pattern)` | See which message files the bot may read (newest first) |

`copybook` can be:
- the copybook text pasted in the chat, or
- the name of a copybook stored in team memory, e.g. `CUSTREC` → `/memories/copybooks/CUSTREC.cpy`.
  If the name is wrong, the tool's error lists the stored copybooks (the user can also type `/memory`).

## 1. Collect the inputs (ask only for what is missing)
- **Copybook**: pasted, or a stored name.
- **Data**, either of:
  - a **file path** on the bot server in `data_path` (like browsing to the saved message in RFHUtil):
    `dumps/2026-12-22/msg001.txt`, an absolute path inside an allowed folder, or a wildcard
    (`dumps/2026-12-22/*.txt`) for several files. The file is validated exactly as saved. A text
    file with several lines is validated one record per line. Only `.hex` files are decoded from hex. If the user names only a folder or "the latest message", call
    `list_message_files` first. Only folders configured in MESSAGE_DIRS can be read; if a path is
    refused, tell the user which folders are allowed.
  - a hex string pasted in the chat (from RFHUtil, MQ Explorer, a dump or a log) in `data_hex`;
    spaces and `0x` are ignored. For plain-text records use `data_text`.
- **Code page** from the MQ CCSID: 37 → `cp037`, 500 → `cp500`, 1047 → `cp1047`, 1140 → `cp1140`,
  819 → `ascii`, 1208 → `utf-8`, 1252 → `cp1252`. Unknown → `auto`, and say in the answer that it was guessed.
- **MQ Encoding**: 273/785 = mainframe big-endian (default); 546 = x86 little-endian → `mq_encoding=546`.
- **Headers**: the data starts with `RFH ` / `D9C6C840` → `skip_rfh2=true`.
- **Which 01-level** when the copybook has several → `record`.
- **REDEFINES** chosen by a type code → `prefer=["VIEW-NAME"]`.

## 2. Run
1. `copybook_layout`: compare its total length with the data length (hex characters / 2).
   If they differ by about 36 bytes or more, suspect an MQRFH2 header.
2. `validate_copybook_data` with `only_errors=true` (the default). Use `only_errors=false` only
   when the user wants every field decoded.

### Keep the conversation small
The LLM gateway may allow only about 50k tokens per minute, and every model call re-sends the whole conversation.
- **Prefer `data_path`** (a file) over pasted data. A long record pasted into the chat stays in the
  history for every later turn. Teams also collapses repeated spaces and wraps lines, which shifts
  fixed-length fields. Ask the user to save it as a file in a message folder.
- Never `read_file` a copybook. Stored copybooks are only readable by the copybook tools.
- "How does the copybook look?": call `copybook_layout` once, then **summarise** (total length,
  top-level groups and their offsets, OCCURS/REDEFINES). Show the detail of one group only if asked.
- Call `validate_copybook_data` once per question, with `only_errors=true`. Don't re-run it to "double check".
- If the user hits a 429 / limit error, suggest `/reset` (clears this chat) and a file path.

## 3. Interpret
| Finding | Likely cause |
|---|---|
| Errors from one offset to the end | Wrong copybook version, a missing or extra field, or a header before the record |
| All numerics wrong, text garbled | Wrong code page, or MQ converted binary/packed bytes as text (MQGMO_CONVERT with Format MQSTR) |
| `numeric field contains SPACES` / `LOW-VALUES` | Producer didn't initialise the field |
| `invalid packed digit nibble` / `invalid sign nibble` | Misaligned offset, or packed data corrupted by a text conversion |
| `negative sign ... in an unsigned PIC` | Producer uses `S9`, consumer copybook uses `9` |
| `binary value exceeds PIC digits` | TRUNC(BIN) / COMP-5 on the producer side. Usually acceptable |
| `matches none of the 88-levels` | A code that isn't in the copybook list |
| `trailing byte(s) after the layout` | Newer, longer layout, padding, or several records |
| `OCCURS DEPENDING ON ... outside` | Bad counter; every later offset is off too. Fix the counter first |
| `ALT` status | The alternate REDEFINES view. Not an error |

Byte-level details: read `/skills/copybook-validator/references/cobol-data-formats.md`.

## 4. Answer in Teams
1. Verdict first: **VALID / INVALID**, with error and warning counts. For several files, give the
   summary table first, then the problems of the failing files.
2. A short table of the failing fields: start (1-based), field, PIC/usage, hex, problem.
3. The most likely root cause, and whether it's a data, copybook or code-page/encoding problem.
4. The settings you used (copybook, code page, encoding, skip), so others can reproduce the check.

Keep it short. Quote only the failing fields, never whole records: they can contain customer or
patient data. Don't save record contents to team memory. A recurring root cause and its fix is a
good `save_team_note` candidate.

## Limits
- `COPY` members aren't expanded. Ask for the member's text.
- 66-level RENAMES are ignored.
- DBCS (X'0E'/X'0F') inside PIC X is checked as text only.
