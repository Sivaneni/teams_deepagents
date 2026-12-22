"""Read-only access to message files in allow-listed folders (for copybook validation).

Configure in .env (separate entries with ";", optional "name=" alias per folder):

    MESSAGE_DIRS=dumps=D:\\mq_messages;share=\\\\fileserver\\mq\\exports
    MESSAGE_MAX_MB=10

Then refer to files as:
    dumps/2026-12-22/msg001.bin        (alias + relative path)
    D:\\mq_messages\\msg001.bin          (absolute path, must be inside an allowed folder)
    dumps/2026-12-22/*.bin             (wildcards -> several files)

Rules: only files inside MESSAGE_DIRS, resolved paths (no ".." or symlink escapes), read-only,
size-limited. A file is validated exactly as stored (e.g. a .txt message). Only .hex files - or
data_format="hex" - are decoded from hex text first.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

MAX_FILES = 50


class MessageFileError(ValueError):
    pass


@dataclass
class Root:
    alias: str
    path: Path


def roots() -> list[Root]:
    raw = os.environ.get("MESSAGE_DIRS", "").strip()
    out: list[Root] = []
    for n, entry in enumerate(p.strip() for p in raw.split(";")):
        if not entry:
            continue
        alias, sep, folder = entry.partition("=")
        if not sep:                                   # "D:\mq" -> no alias given
            alias, folder = f"dir{n + 1}", entry
        path = Path(folder.strip().strip('"')).expanduser()
        out.append(Root(alias.strip(), path.resolve()))
    return out


def max_bytes() -> int:
    return int(float(os.environ.get("MESSAGE_MAX_MB", "10")) * 1024 * 1024)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def describe_roots() -> str:
    rs = roots()
    if not rs:
        return ("No message folders are configured. Add MESSAGE_DIRS to .env, e.g. "
                "MESSAGE_DIRS=dumps=D:\\mq_messages, and restart the bot.")
    return "Allowed message folders: " + "; ".join(f"{r.alias} = {r.path}" for r in rs)


def resolve(ref: str) -> list[Path]:
    """Turn 'alias/rel/path', an absolute path, or a wildcard into allowed, existing files."""
    rs = roots()
    if not rs:
        raise MessageFileError(describe_roots())
    ref = ref.strip().strip('"').strip("'")
    if not ref:
        raise MessageFileError("no file path given")
    norm = ref.replace("\\", "/")
    candidates: list[tuple[Root, str]] = []
    first, _, rest = norm.partition("/")
    alias_hit = [r for r in rs if r.alias.lower() == first.lower()]
    if alias_hit:
        candidates = [(alias_hit[0], rest)]
    elif Path(ref).is_absolute() or re.match(r"^[A-Za-z]:[\\/]", ref) or ref.startswith(("\\\\", "//")):
        p = Path(ref).expanduser()
        owner = next((r for r in rs if _inside(Path(os.path.abspath(p)), r.path)), None)
        if owner is None:
            raise MessageFileError(f"{ref} is outside the allowed folders. {describe_roots()}")
        candidates = [(owner, Path(os.path.abspath(p)).relative_to(owner.path).as_posix())]
    else:
        candidates = [(r, norm) for r in rs]   # plain relative path: try every folder

    found: list[Path] = []
    for root, rel in candidates:
        if any(part == ".." for part in rel.split("/")):
            raise MessageFileError("'..' is not allowed in message paths")
        if any(ch in rel for ch in "*?["):
            matches = sorted(p for p in root.path.glob(rel) if p.is_file())
        else:
            p = root.path / rel
            matches = [p] if p.is_file() else []
        for m in matches:
            real = m.resolve()
            if not _inside(real, root.path):       # symlink / junction pointing outside
                continue
            found.append(real)
        if found and not any(ch in ref for ch in "*?["):
            break
    if not found:
        raise MessageFileError(f"no file matches {ref!r}. {describe_roots()}")
    if len(found) > MAX_FILES:
        raise MessageFileError(f"{len(found)} files match {ref!r}; narrow it down (max {MAX_FILES})")
    return found


def display(path: Path) -> str:
    for r in roots():
        if _inside(path, r.path):
            return f"{r.alias}/{path.relative_to(r.path).as_posix()}"
    return path.name


def read(path: Path, data_format: str = "auto") -> tuple[bytes, str]:
    """Return (bytes, how_it_was_read).

    data_format: auto (= as stored, except *.hex files) | as-is | hex.
    """
    size = path.stat().st_size
    if size > max_bytes():
        raise MessageFileError(f"{display(path)} is {size:,} bytes; limit is {max_bytes():,} (MESSAGE_MAX_MB)")
    raw = path.read_bytes()
    is_hex = data_format == "hex" or (data_format == "auto" and path.suffix.lower() == ".hex")
    if is_hex:
        clean = re.sub(rb"0[xX]|[^0-9A-Fa-f]", b"", raw)
        if len(clean) % 2:
            raise MessageFileError(f"{display(path)}: hex text has an odd number of digits")
        return bytes.fromhex(clean.decode()), "hex text"
    return raw, "as stored"


def listing(folder: str = "", pattern: str = "*", limit: int = 100) -> str:
    rs = roots()
    if not rs:
        return describe_roots()
    lines = []
    targets = rs
    sub = ""
    if folder:
        f = folder.replace("\\", "/").strip("/")
        first, _, sub = f.partition("/")
        targets = [r for r in rs if r.alias.lower() == first.lower()]
        if not targets:
            return f"unknown folder {folder!r}. {describe_roots()}"
        if any(part == ".." for part in sub.split("/")):
            return "'..' is not allowed"
    for r in targets:
        base = (r.path / sub) if sub else r.path
        if not base.is_dir():
            lines.append(f"{r.alias}/{sub}: not a folder")
            continue
        files = sorted((p for p in base.rglob(pattern) if p.is_file() and _inside(p.resolve(), r.path)),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        lines.append(f"{r.alias} = {r.path}  ({len(files)} file(s) matching {pattern!r}, newest first)")
        for p in files[:limit]:
            st = p.stat()
            from datetime import datetime
            lines.append(f"  {display(p.resolve()):<60} {st.st_size:>9,} bytes  "
                         f"{datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M}")
        if len(files) > limit:
            lines.append(f"  ... {len(files) - limit} more")
    return "\n".join(lines)
