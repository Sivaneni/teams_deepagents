---
name: copybook-validator
description: Validate or decode mainframe/MQ record data against a COBOL copybook (what people use RFHUtil for). Use when someone asks whether a message, hex dump or record matches a copybook, or why fields decode wrongly.
---

# Copybook validator

Use the tools; do not run shell commands for this.

| Tool | Use for |
|---|---|
| `copybook_layout(copybook)` | Field offsets/lengths. Run it first to confirm the copybook and its total length |
| `validate_copybook_data(copybook, data_hex or data_text, codepage, mq_encoding, record, skip_rfh2, prefer, only_errors)` | Validate the data field by field |

`copybook` can be:
- the copybook text pasted in the chat, or
- the name of a copybook stored in team memory, e.g. `CUSTREC` → `/memories/copybooks/CUSTREC.cpy`.
  Run `ls /memories/copybooks/` to see which ones exist.

## 1. Collect the inputs (ask only for what is missing)
- **Copybook**: pasted, or a stored name.
- **Data**: a hex string (from RFHUtil, MQ Explorer, a dump or a log) in `data_hex`; spaces and `0x`
  are ignored. For plain-text records use `data_text`.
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
1. Verdict first: **VALID / INVALID**, with error and warning counts.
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
