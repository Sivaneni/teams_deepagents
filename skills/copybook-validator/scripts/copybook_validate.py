#!/usr/bin/env python3
"""Validate record data against a COBOL copybook (no RFHUtil, Python stdlib only).

Usage (see --help for all options):
  python copybook_validate.py layout   COPYBOOK.cpy
  python copybook_validate.py validate COPYBOOK.cpy DATAFILE [--codepage cp037] [--endian big]
  python copybook_validate.py validate COPYBOOK.cpy --hex "F0F0F1C3..." --codepage cp037

Exit codes: 0 = data valid (warnings allowed), 1 = data errors found, 2 = copybook/usage error.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import struct
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

# ============================================================================ code pages
EBCDIC_ALIASES = {
    "ebcdic": "cp037", "37": "cp037", "037": "cp037", "ibm037": "cp037", "cp037": "cp037",
    "500": "cp500", "ibm500": "cp500", "cp500": "cp500",
    "1140": "cp1140", "ibm1140": "cp1140", "cp1140": "cp1140",
    "273": "cp273", "cp273": "cp273", "875": "cp875", "cp875": "cp875",
    "1026": "cp1026", "cp1026": "cp1026", "424": "cp424", "cp424": "cp424",
    "1047": "cp1047", "ibm1047": "cp1047", "ibm-1047": "cp1047", "cp1047": "cp1047",
}
ASCII_ALIASES = {
    "ascii": "latin-1", "819": "latin-1", "iso-8859-1": "latin-1", "latin-1": "latin-1",
    "latin1": "latin-1", "1252": "cp1252", "cp1252": "cp1252", "windows-1252": "cp1252",
    "1208": "utf-8", "utf-8": "utf-8", "utf8": "utf-8", "437": "cp437", "cp437": "cp437",
}


class Codepage:
    """Byte <-> text conversion plus knowledge of EBCDIC vs ASCII digit/sign bytes."""

    def __init__(self, name: str):
        key = name.lower().replace("_", "-")
        if key in EBCDIC_ALIASES:
            self.name, self.ebcdic = EBCDIC_ALIASES[key], True
        elif key in ASCII_ALIASES:
            self.name, self.ebcdic = ASCII_ALIASES[key], False
        else:
            raise ValueError(f"unknown code page {name!r}; try cp037, cp500, cp1047, cp1140, ascii, cp1252, utf-8")
        if self.name == "cp1047":  # not in Python's stdlib: cp037 with the IBM-1047 swaps
            table = list(bytes(range(256)).decode("cp037"))
            for pos, ch in {0x5F: "^", 0xB0: "\u00ac", 0xAD: "[", 0xBD: "]", 0xBA: "\u00dd",
                            0xBB: "\u00a8", 0x15: "\n", 0x25: "\x85"}.items():
                table[pos] = ch
            self._table = table
        else:
            self._table = None
        self.space = self.encode(" ")
        self.plus, self.minus = self.encode("+"), self.encode("-")

    def decode(self, data: bytes) -> str:
        if self._table:
            return "".join(self._table[b] for b in data)
        return data.decode(self.name, errors="replace")

    def encode(self, text: str) -> bytes:
        if self._table:
            rev = {c: i for i, c in enumerate(self._table)}
            return bytes(rev[c] for c in text)
        return text.encode(self.name)

    def __str__(self):
        return f"{self.name} ({'EBCDIC' if self.ebcdic else 'ASCII'})"


def guess_codepage(data: bytes) -> tuple[str, str]:
    """Heuristic: EBCDIC text is full of 0x40 (space) and 0xC1-0xF9; ASCII of 0x20-0x7E."""
    if not data:
        return "cp037", "no data - defaulted to cp037"
    sample = data[:4096]
    ebc = sum(1 for b in sample if b == 0x40 or 0xC1 <= b <= 0xF9 or 0x81 <= b <= 0xA9)
    asc = sum(1 for b in sample if b == 0x20 or 0x30 <= b <= 0x39 or 0x41 <= b <= 0x5A or 0x61 <= b <= 0x7A)
    if ebc > asc:
        return "cp037", f"guessed EBCDIC ({ebc} EBCDIC-like vs {asc} ASCII-like bytes) - pass --codepage to be sure"
    return "latin-1", f"guessed ASCII ({asc} ASCII-like vs {ebc} EBCDIC-like bytes) - pass --codepage to be sure"


# ============================================================================ copybook model
USAGE_MAP = {
    "DISPLAY": "display", "COMP": "binary", "COMPUTATIONAL": "binary", "COMP-4": "binary",
    "COMPUTATIONAL-4": "binary", "BINARY": "binary", "COMP-5": "comp5", "COMPUTATIONAL-5": "comp5",
    "COMP-3": "packed", "COMPUTATIONAL-3": "packed", "PACKED-DECIMAL": "packed",
    "COMP-1": "float4", "COMPUTATIONAL-1": "float4", "COMP-2": "float8", "COMPUTATIONAL-2": "float8",
    "NATIONAL": "national", "DISPLAY-1": "dbcs", "INDEX": "index", "POINTER": "pointer",
    "PROCEDURE-POINTER": "procptr", "FUNCTION-POINTER": "pointer",
}
CLAUSE_WORDS = {"PIC", "PICTURE", "USAGE", "REDEFINES", "OCCURS", "VALUE", "VALUES", "SIGN",
                "LEADING", "TRAILING", "SYNC", "SYNCHRONIZED", "JUST", "JUSTIFIED", "BLANK",
                "GLOBAL", "EXTERNAL", "RENAMES", "IS", "DEPENDING", "INDEXED", "ASCENDING",
                "DESCENDING", "TIMES", "TO"} | set(USAGE_MAP)
FIGURATIVE = {"SPACE": " ", "SPACES": " ", "ZERO": "0", "ZEROS": "0", "ZEROES": "0",
              "LOW-VALUE": "\x00", "LOW-VALUES": "\x00", "HIGH-VALUE": "\xff",
              "HIGH-VALUES": "\xff", "QUOTE": '"', "QUOTES": '"'}


@dataclass
class Item:
    level: int
    name: str
    line: int
    pic: str | None = None
    usage: str | None = None
    redefines: str | None = None
    occurs_min: int | None = None
    occurs_max: int | None = None
    depending_on: str | None = None
    values: list = field(default_factory=list)       # 88: [(lo, hi|None)], elementary: [(v,None)]
    sign_leading: bool | None = None
    sign_separate: bool | None = None
    sync: bool = False
    blank_zero: bool = False
    children: list["Item"] = field(default_factory=list)
    conditions: list["Item"] = field(default_factory=list)
    parent: "Item | None" = None
    # computed
    eff_usage: str = "display"
    category: str = "group"   # group|alphanumeric|alphabetic|numeric|numeric-edited|national|dbcs|float|pointer
    digits: int = 0
    scale: int = 0
    signed: bool = False
    size: int = 0             # bytes for ONE occurrence (max for groups with ODO inside)

    @property
    def is_group(self) -> bool:
        return bool(self.children) or (self.pic is None and self.eff_usage in ("display", "national")
                                        and self.category == "group")

    @property
    def key(self) -> str:
        return self.name.upper()


class CopybookError(Exception):
    pass


def preprocess(text: str, fmt: str, warnings: list[str]) -> list[tuple[int, str]]:
    """Return [(line_no, content)] with sequence area / indicator / comments removed."""
    lines = text.replace("\t", "    ").splitlines()
    if fmt == "auto":
        fixed = True
        for ln in lines:
            if not ln.strip():
                continue
            head = ln[:6]
            if not all(c.isdigit() or c == " " for c in head) or (len(ln) > 6 and ln[6] not in " *-/Dd"):
                fixed = False
                break
        fmt = "fixed" if fixed else "free"
    out: list[tuple[int, str]] = []
    for no, ln in enumerate(lines, 1):
        if fmt == "fixed":
            ind = ln[6] if len(ln) > 6 else " "
            body = ln[7:]
            if len(body) > 65:
                main, tail = body[:65], body[65:].strip()
                looks_like_code = (tail and not tail.startswith("*>") and not main.rstrip().endswith(".")
                                   and (tail.endswith(".") or re.search(r"\b(PIC|VALUE|OCCURS)\b", tail)))
                if looks_like_code:
                    warnings.append(f"line {no}: text after column 72 kept (looks like code, not a sequence number)")
                else:
                    body = main
            if ind in "*/":
                continue
            if ind in "Dd":
                continue
            if ind == "-" and out:
                cont = body.lstrip()
                prev_no, prev = out[-1]
                if cont[:1] in "\"'":
                    out[-1] = (prev_no, prev.rstrip("\n") + cont[1:])
                else:
                    out[-1] = (prev_no, prev + " " + cont)
                continue
        else:
            body = ln
            if body.lstrip().startswith("*"):
                continue
        # inline comment *> (outside quotes)
        body = _strip_inline_comment(body)
        out.append((no, body))
    return out


def _strip_inline_comment(s: str) -> str:
    q = None
    for i, ch in enumerate(s):
        if q:
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif s.startswith("*>", i):
            return s[:i]
    return s


def split_statements(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    stmts, buf, start, q = [], [], None, None
    for no, body in lines:
        for i, ch in enumerate(body):
            if start is None and not ch.isspace():
                start = no
            buf.append(ch)
            if q:
                if ch == q:
                    q = None
                continue
            if ch in "\"'":
                q = ch
            elif ch == "." and (i + 1 >= len(body) or body[i + 1].isspace()):
                text = "".join(buf)[:-1].strip()
                if text:
                    stmts.append((start, text))
                buf, start = [], None
        buf.append(" ")
    rest = "".join(buf).strip()
    if rest:
        stmts.append((start or 0, rest))
    return stmts


TOKEN_RE = re.compile(r"""[XxZzNnGg]?'(?:[^']|'')*'|[XxZzNnGg]?"(?:[^"]|"")*"|[^\s;]+""")


def tokenize(stmt: str) -> list[str]:
    # "," / ";" are separators only when followed by a space (so PIC ZZ,ZZ9.99 stays intact)
    out = []
    for t in TOKEN_RE.findall(stmt):
        if t[:1] not in "\"'" and len(t) > 1 and t[-1] == ",":
            t = t[:-1]
        if t != ",":
            out.append(t)
    return out


def parse_literal(tok: str):
    t = tok.upper()
    if t in FIGURATIVE:
        return ("fig", FIGURATIVE[t])
    if tok[:1] in "\"'":
        return ("str", tok[1:-1].replace(tok[0] * 2, tok[0]))
    if tok[:1] in "Xx" and tok[1:2] in "\"'":
        return ("hex", bytes.fromhex(tok[2:-1]))
    try:
        return ("num", Decimal(tok.replace(",", "")))
    except Exception:
        return ("str", tok)


def parse_copybook(text: str, fmt: str = "auto") -> tuple[Item, list[str]]:
    warnings: list[str] = []
    stmts = split_statements(preprocess(text, fmt, warnings))
    root = Item(level=0, name="(copybook)", line=0)
    stack: list[Item] = [root]
    last: Item | None = None
    for line, stmt in stmts:
        toks = tokenize(stmt)
        if not toks or not toks[0].isdigit():
            word = toks[0].upper() if toks else ""
            if word in ("COPY", "INCLUDE", "++INCLUDE"):
                warnings.append(f"line {line}: {word} statement not expanded - paste the member in")
            elif word not in ("EJECT", "SKIP1", "SKIP2", "SKIP3", "TITLE", "REPLACE"):
                warnings.append(f"line {line}: skipped non-data statement: {stmt[:60]}")
            continue
        level = int(toks[0])
        i = 1
        name = "FILLER"
        if i < len(toks) and toks[i].upper() not in CLAUSE_WORDS:
            name = toks[i]
            i += 1
        item = Item(level=level, name=name, line=line)
        if level == 66:
            warnings.append(f"line {line}: 66-level RENAMES {name} ignored (alias only, no storage)")
            continue
        _parse_clauses(item, toks, i, warnings)
        if level == 88:
            if last is None:
                warnings.append(f"line {line}: 88 {name} has no parent field - ignored")
            else:
                last.conditions.append(item)
            continue
        if level == 77:
            level = item.level = 1
        if not (1 <= level <= 49):
            warnings.append(f"line {line}: unsupported level {level} for {name} - ignored")
            continue
        while stack[-1].level >= level:
            stack.pop()
        item.parent = stack[-1]
        stack[-1].children.append(item)
        stack.append(item)
        last = item
    if not root.children:
        raise CopybookError("no data items found in copybook")
    _resolve(root, None, None, None, warnings)
    return root, warnings


def _parse_clauses(item: Item, toks: list[str], i: int, warnings: list[str]) -> None:
    def upper(k):
        return toks[k].upper() if k < len(toks) else ""

    while i < len(toks):
        w = upper(i)
        if w in ("PIC", "PICTURE"):
            i += 1
            if upper(i) == "IS":
                i += 1
            pic = toks[i] if i < len(toks) else ""
            while i + 1 < len(toks) and toks[i + 1].startswith("("):  # "9 (5)"
                pic += toks[i + 1]
                i += 1
            item.pic = pic.upper()
            i += 1
        elif w == "USAGE":
            i += 1
            if upper(i) == "IS":
                i += 1
            item.usage = USAGE_MAP.get(upper(i), "display")
            i += 1
        elif w in USAGE_MAP:
            item.usage = USAGE_MAP[w]
            i += 1
        elif w == "REDEFINES":
            item.redefines = toks[i + 1].upper()
            i += 2
        elif w == "OCCURS":
            n1 = int(toks[i + 1])
            i += 2
            if upper(i) == "TO":
                item.occurs_min, item.occurs_max = n1, int(toks[i + 1])
                i += 2
            else:
                item.occurs_min = item.occurs_max = n1
            if upper(i) == "TIMES":
                i += 1
            if upper(i) == "DEPENDING":
                i += 1
                if upper(i) == "ON":
                    i += 1
                item.depending_on = toks[i].upper()
                i += 1
            while upper(i) in ("ASCENDING", "DESCENDING", "INDEXED", "KEY", "IS", "BY") or (
                    i < len(toks) and upper(i - 1) in ("IS", "BY", "KEY") and upper(i) not in CLAUSE_WORDS):
                i += 1
        elif w in ("VALUE", "VALUES"):
            i += 1
            if upper(i) in ("IS", "ARE"):
                i += 1
            while i < len(toks) and (upper(i) not in CLAUSE_WORDS or upper(i) in ("ZERO", "SPACE")):
                if upper(i) == "ALL":
                    i += 1
                lo = parse_literal(toks[i])
                hi = None
                if upper(i + 1) in ("THRU", "THROUGH"):
                    hi = parse_literal(toks[i + 2])
                    i += 2
                item.values.append((lo, hi))
                i += 1
        elif w in ("SIGN", "LEADING", "TRAILING"):
            if w == "SIGN":
                i += 1
                if upper(i) == "IS":
                    i += 1
            item.sign_leading = upper(i) == "LEADING"
            i += 1
            if upper(i) == "SEPARATE":
                item.sign_separate = True
                i += 1
                if upper(i) == "CHARACTER":
                    i += 1
            else:
                item.sign_separate = False
        elif w in ("SYNC", "SYNCHRONIZED"):
            item.sync = True
            i += 1
            if upper(i) in ("LEFT", "RIGHT"):
                i += 1
        elif w in ("JUST", "JUSTIFIED"):
            i += 1
            if upper(i) == "RIGHT":
                i += 1
        elif w == "BLANK":
            item.blank_zero = True
            i += 1
            while upper(i) in ("WHEN", "ZERO", "ZEROS", "ZEROES"):
                i += 1
        elif w in ("GLOBAL", "EXTERNAL", "IS"):
            i += 1
        else:
            warnings.append(f"line {item.line}: {item.name}: unrecognised word {toks[i]!r} ignored")
            i += 1


def expand_pic(pic: str) -> str:
    return re.sub(r"(.)\((\d+)\)", lambda m: m.group(1) * int(m.group(2)), pic.upper())


def _resolve(item: Item, usage: str | None, sign_lead: bool | None, sign_sep: bool | None,
             warnings: list[str]) -> None:
    """Compute usage inheritance, category, digits, scale and size (static, max occurs)."""
    item.eff_usage = item.usage or usage or "display"
    lead = item.sign_leading if item.sign_leading is not None else sign_lead
    sep = item.sign_separate if item.sign_separate is not None else sign_sep
    item.sign_leading, item.sign_separate = bool(lead), bool(sep)
    if item.children:
        if item.pic:
            warnings.append(f"line {item.line}: group {item.name} has a PIC - PIC ignored")
        for c in item.children:
            _resolve(c, item.eff_usage, lead, sep, warnings)
        item.category = "group"
        _group_size(item, warnings)
        return
    u = item.eff_usage
    if u in ("float4", "float8"):
        item.category, item.size = "float", 4 if u == "float4" else 8
        return
    if u in ("index", "pointer", "procptr"):
        item.category, item.size = "pointer", 8 if u == "procptr" else 4
        return
    if not item.pic:
        if item.level == 1 or item.parent is None:
            raise CopybookError(f"line {item.line}: {item.name} has no PIC and no subordinate items")
        warnings.append(f"line {item.line}: elementary {item.name} has no PIC - treated as 0 bytes")
        item.category, item.size = "group", 0
        return
    p = expand_pic(item.pic)
    item.signed = "S" in p
    if set(p) <= set("S9VP"):
        item.category = "numeric"
        item.digits = p.count("9")
        if "V" in p:
            item.scale = p.split("V", 1)[1].count("9") + p.split("V", 1)[1].count("P")
        elif p.rstrip("P") != p:
            item.scale = -(len(p) - len(p.rstrip("P")))
        elif p.replace("S", "").startswith("P"):
            item.scale = p.count("P") + item.digits
    elif set(p) <= set("A"):
        item.category = "alphabetic"
    elif "N" in p:
        item.category = "national"
    elif "G" in p:
        item.category = "dbcs"
    elif set(p) <= set("XA9"):
        item.category = "alphanumeric"
    else:
        item.category = "numeric-edited"
        item.digits = sum(p.count(c) for c in "9Z*")
    if item.category == "numeric":
        if u in ("display", "national"):
            item.size = item.digits + (1 if item.signed and item.sign_separate else 0)
            if u == "national":
                item.size *= 2
        elif u == "packed":
            item.size = item.digits // 2 + 1
        elif u in ("binary", "comp5"):
            item.size = 2 if item.digits <= 4 else 4 if item.digits <= 9 else 8
        else:
            item.size = item.digits
    elif item.category in ("national", "dbcs"):
        item.size = 2 * len(p.replace("N", "X").replace("G", "X"))
    else:
        if u not in ("display",):
            warnings.append(f"line {item.line}: {item.name} USAGE {u} on non-numeric PIC - treated as DISPLAY")
            item.eff_usage = "display"
        item.size = len(p) - p.count("V") - p.count("P") - p.count("S")


def _group_size(group: Item, warnings: list[str]) -> None:
    cursor, max_end, starts = 0, 0, {}
    for c in group.children:
        if c.redefines:
            start = starts.get(c.redefines)
            if start is None:
                warnings.append(f"line {c.line}: {c.name} REDEFINES {c.redefines} - target not a previous sibling")
                start = cursor
        else:
            start = cursor
        total = c.size * (c.occurs_max or 1)
        starts[c.key] = start
        if c.redefines:
            target = next((s for s in group.children if s.key == c.redefines), None)
            if target and total > target.size * (target.occurs_max or 1) and group.level > 0:
                warnings.append(f"line {c.line}: {c.name} ({total} bytes) is larger than {c.redefines} it REDEFINES")
        else:
            cursor = start + total
        max_end = max(max_end, start + total)
    group.size = max_end


# ============================================================================ validation
@dataclass
class FieldResult:
    path: str
    level: int
    offset: int
    length: int
    kind: str
    hex: str
    value: object
    status: str = "OK"             # OK | INFO | WARN | ERROR | MISSING
    messages: list = field(default_factory=list)   # [(level, text)]

    def add(self, level: str, text: str) -> None:
        self.messages.append((level, text))
        rank = {"OK": 0, "INFO": 1, "ALT": 1, "WARN": 2, "ERROR": 3, "MISSING": 3}
        if rank[level] > rank[self.status]:
            self.status = level


@dataclass
class Options:
    codepage: Codepage
    endian: str = "big"
    float_format: str = "hfp"
    strict_text: bool = False
    strict_88: bool = False
    spaces_numeric: str = "error"   # error | warn
    redefines: str = "best"         # best | all
    prefer: tuple = ()


class Validator:
    def __init__(self, data: bytes | None, opts: Options):
        self.data = data
        self.o = opts
        self.results: list[FieldResult] = []
        self.counters: dict[str, int] = {}
        self.record_messages: list[tuple[str, str]] = []

    # ------------------------------------------------------------------ walking
    def walk(self, item: Item, offset: int, path: str) -> int:
        """Decode/validate ONE occurrence of item at offset. Returns bytes consumed."""
        if item.children:
            if item.level > 0:
                self.results.append(FieldResult(path, item.level, offset, 0, "group", "", None))
                gi = len(self.results) - 1
            cursor, max_end, starts, ranges = offset, offset, {}, {}
            for c in item.children:
                if c.redefines:
                    start = starts.get(c.redefines, cursor)
                else:
                    start = cursor
                if c.sync and c.eff_usage in ("binary", "comp5", "float4", "float8", "pointer", "index"):
                    align = 8 if c.size == 8 else 4 if c.size == 4 else 2
                    start += (-start) % align
                count = self._occurs(c, path)
                r0 = len(self.results)
                pos = start
                for n in range(count):
                    cpath = f"{path}.{c.name}" if item.level > 0 else c.name
                    if c.occurs_max:
                        cpath += f"({n + 1})"
                    pos += self.walk(c, pos, cpath)
                ranges.setdefault(c.redefines or c.key, []).append((c, r0, len(self.results)))
                starts[c.key] = start
                if not c.redefines:
                    cursor = pos
                max_end = max(max_end, pos)
            self._pick_redefines(ranges)
            length = max_end - offset
            if item.level > 0:
                self.results[gi].length = length
                self.results[gi].hex = self._hex(offset, length)
            return length
        return self._elementary(item, offset, path)

    def _occurs(self, c: Item, path: str) -> int:
        if not c.occurs_max:
            return 1
        if not c.depending_on:
            return c.occurs_max
        if self.data is None:
            return c.occurs_max
        val = self.counters.get(c.depending_on)
        if val is None:
            self.record_messages.append(("ERROR", f"{c.name}: OCCURS DEPENDING ON {c.depending_on} - counter "
                                                  f"not found or not numeric; assumed {c.occurs_max}"))
            return c.occurs_max
        lo = c.occurs_min or 0
        if not lo <= val <= c.occurs_max:
            self.record_messages.append(("ERROR", f"{c.name}: {c.depending_on} = {val} outside OCCURS {lo} TO "
                                                  f"{c.occurs_max}; clamped"))
            return max(lo, min(val, c.occurs_max))
        return val

    def _pick_redefines(self, ranges: dict) -> None:
        """For each REDEFINES set keep errors on the best-matching view; others become ALT."""
        for views in ranges.values():
            if len(views) < 2:
                continue
            def errs(v):
                return sum(1 for r in self.results[v[1]:v[2]] if r.status in ("ERROR", "MISSING"))
            forced = [v for v in views if v[0].key in self.o.prefer]
            best = forced[0] if forced else min(views, key=lambda v: (errs(v), views.index(v)))
            names = " / ".join(v[0].name for v in views)
            for v in views:
                if v is best or self.o.redefines == "all":
                    if v is best and len(views) > 1:
                        r = self.results[v[1]] if v[1] < v[2] else None
                        if r:
                            r.messages.append(("INFO", f"REDEFINES view used for validation ({names})"))
                    continue
                for r in self.results[v[1]:v[2]]:
                    if r.status in ("ERROR", "WARN"):
                        r.messages = [("ALT", "alternate REDEFINES view - " + t) if lv in ("ERROR", "WARN")
                                      else (lv, t) for lv, t in r.messages]
                        r.status = "ALT"

    # ------------------------------------------------------------------ elementary
    def _hex(self, off: int, length: int) -> str:
        if self.data is None:
            return ""
        return self.data[off:off + length].hex().upper()

    def _elementary(self, it: Item, off: int, path: str) -> int:
        size = it.size
        kind = self._kind(it)
        if self.data is None:
            self.results.append(FieldResult(path, it.level, off, size, kind, "", None))
            return size
        raw = self.data[off:off + size]
        r = FieldResult(path, it.level, off, size, kind, raw.hex().upper(), None)
        self.results.append(r)
        if len(raw) < size:
            r.add("MISSING", f"record too short: needs bytes {off + 1}-{off + size}, data ends at {len(self.data)}")
            if not raw:
                return size
            return size
        try:
            if it.category == "numeric":
                self._numeric(it, raw, r)
            elif it.category == "float":
                r.value = self._float(raw)
            elif it.category == "pointer":
                r.value = "0x" + raw.hex().upper()
            elif it.category in ("national", "dbcs"):
                r.value = raw.decode("utf-16-be", errors="replace")
            else:
                self._text(it, raw, r)
        except Exception as exc:  # never crash on bad data
            r.add("ERROR", f"cannot decode: {exc}")
        self._check_88(it, raw, r)
        return size

    @staticmethod
    def _kind(it: Item) -> str:
        u = {"display": "", "packed": " COMP-3", "binary": " COMP", "comp5": " COMP-5",
             "national": " NATIONAL"}.get(it.eff_usage, f" {it.eff_usage.upper()}")
        if it.category == "float":
            return "COMP-1" if it.size == 4 else "COMP-2"
        if it.category == "pointer":
            return it.eff_usage.upper()
        return f"PIC {it.pic}{u}"

    def _text(self, it: Item, raw: bytes, r: FieldResult) -> None:
        text = self.o.codepage.decode(raw)
        r.value = text
        if raw == b"\x00" * len(raw):
            r.add("INFO", "LOW-VALUES (X'00')")
            return
        bad = [i + 1 for i, ch in enumerate(text) if (ord(ch) < 0x20 or 0x7F <= ord(ch) < 0xA0)]
        if bad:
            r.add("ERROR" if self.o.strict_text else "WARN",
                  f"non-printable byte(s) at position(s) {_ranges(bad)} - wrong code page or binary data?")
        if it.category == "alphabetic":
            badc = [i + 1 for i, ch in enumerate(text) if not (ch.isalpha() or ch == " ")]
            if badc:
                r.add("ERROR", f"PIC A allows letters and spaces only; bad position(s) {_ranges(badc)}")
        elif it.category == "numeric-edited":
            allowed = set("0123456789 ") | set(expand_pic(it.pic)) - set("9ZV")
            badc = [i + 1 for i, ch in enumerate(text) if ch not in allowed]
            if badc:
                r.add("WARN", f"character(s) not expected for edited PIC at position(s) {_ranges(badc)}")

    def _numeric(self, it: Item, raw: bytes, r: FieldResult) -> None:
        u = it.eff_usage
        if u == "packed":
            value = self._packed(it, raw, r)
        elif u in ("binary", "comp5"):
            value = int.from_bytes(raw, "big" if self.o.endian == "big" else "little", signed=it.signed)
            if u == "binary" and abs(value) >= 10 ** it.digits:
                r.add("WARN", f"binary value {value} exceeds PIC {it.digits} digit(s) "
                              "(OK only with TRUNC(BIN) / COMP-5)")
        else:
            value = self._zoned(it, raw, r)
        if value is None:
            return
        r.value = Decimal(value).scaleb(-it.scale) if it.scale else value
        self.counters[it.key] = int(value)

    def _blank_or_low(self, it: Item, raw: bytes, r: FieldResult) -> bool:
        if raw == self.o.codepage.space * len(raw):
            if it.blank_zero:
                r.value = 0
                r.add("INFO", "spaces = zero (BLANK WHEN ZERO)")
                return True
            r.add("ERROR" if self.o.spaces_numeric == "error" else "WARN",
                  "numeric field contains SPACES (not initialised / moved as text?)")
            r.value = "<spaces>"
            return True
        if raw == b"\x00" * len(raw):
            r.add("ERROR", "numeric field contains LOW-VALUES (X'00') - not initialised")
            r.value = "<low-values>"
            return True
        return False

    def _zoned(self, it: Item, raw: bytes, r: FieldResult) -> int | None:
        if self._blank_or_low(it, raw, r):
            return None
        cp, ebc = self.o.codepage, self.o.codepage.ebcdic
        body, negative, problems = bytearray(raw), False, []
        if it.signed and it.sign_separate:
            sign_byte = raw[:1] if it.sign_leading else raw[-1:]
            body = bytearray(raw[1:] if it.sign_leading else raw[:-1])
            if sign_byte == cp.minus:
                negative = True
            elif sign_byte != cp.plus:
                r.add("ERROR", f"separate sign byte X'{sign_byte.hex().upper()}' is not '+' or '-'")
        digits, bad_pos = [], []
        sign_pos = None if (it.sign_separate and it.signed) else (0 if it.sign_leading else len(body) - 1)
        for i, b in enumerate(body):
            if i == sign_pos:
                d, neg, msg = _zoned_sign_byte(b, ebc, it.signed)
                if msg:
                    problems.append((i, msg))
                if d is None:
                    continue
                negative = negative or neg
                digits.append(d)
                continue
            if ebc and 0xF0 <= b <= 0xF9:
                digits.append(b - 0xF0)
            elif not ebc and 0x30 <= b <= 0x39:
                digits.append(b - 0x30)
            else:
                bad_pos.append(i)
        if bad_pos:
            shown = "".join(cp.decode(bytes([body[i]])) for i in bad_pos[:12])
            what = "space(s)" if all(bytes([body[i]]) == cp.space for i in bad_pos) else f"'{shown}'"
            problems.append((bad_pos[0], f"non-digit byte(s) at position(s) {_ranges([i + 1 for i in bad_pos])}: "
                                         f"X'{bytes(body[i] for i in bad_pos[:12]).hex().upper()}' = {what}"))
        for _pos, msg in problems:
            lvl = "WARN" if msg.startswith("note:") else "ERROR"
            r.add(lvl, msg.replace("note: ", ""))
        if any(not m.startswith("note:") for _, m in problems):
            r.value = cp.decode(raw)
            return None
        value = int("".join(map(str, digits)) or "0")
        return -value if negative else value

    def _packed(self, it: Item, raw: bytes, r: FieldResult) -> int | None:
        if self._blank_or_low(it, raw, r):
            return None
        nibbles = [n for b in raw for n in (b >> 4, b & 0xF)]
        sign, dig = nibbles[-1], nibbles[:-1]
        bad = [i + 1 for i, n in enumerate(dig) if n > 9]
        ok = True
        if bad:
            r.add("ERROR", f"invalid packed digit nibble(s) at digit position(s) {_ranges(bad)}")
            ok = False
        if sign in (0xC, 0xA, 0xE):
            neg = False
            if not it.signed:
                r.add("WARN", f"sign nibble {sign:X} in unsigned field (expected F)")
        elif sign == 0xF:
            neg = False
        elif sign in (0xD, 0xB):
            neg = True
            if not it.signed:
                r.add("ERROR", "negative sign nibble D in an unsigned PIC")
        else:
            r.add("ERROR", f"invalid sign nibble {sign:X} (expected C, D or F)")
            ok = False
        extra = len(dig) - it.digits
        if extra > 0 and any(dig[:extra]):
            r.add("WARN", f"value has more digits than PIC {it.pic} allows (high-order pad nibble not 0)")
        if not ok:
            return None
        value = int("".join(map(str, dig)) or "0")
        return -value if neg else value

    def _float(self, raw: bytes):
        if self.o.float_format == "ieee":
            fmt = ("<" if self.o.endian == "little" else ">") + ("f" if len(raw) == 4 else "d")
            return struct.unpack(fmt, raw)[0]
        b = raw if self.o.endian == "big" else raw[::-1]   # IBM hexadecimal floating point
        sign = -1 if b[0] & 0x80 else 1
        exp = (b[0] & 0x7F) - 64
        frac = int.from_bytes(b[1:], "big") / float(1 << (8 * (len(b) - 1)))
        return sign * frac * (16.0 ** exp)

    def _check_88(self, it: Item, raw: bytes, r: FieldResult) -> None:
        if not it.conditions or r.status in ("ERROR", "MISSING"):
            return
        text = self.o.codepage.decode(raw)
        true = []
        for cond in it.conditions:
            for lo, hi in cond.values:
                if _matches(lo, hi, r.value, text, raw, it):
                    true.append(cond.name)
                    break
        if true:
            r.add("INFO", "88-level TRUE: " + ", ".join(true))
        else:
            names = ", ".join(c.name for c in it.conditions)
            r.add("ERROR" if self.o.strict_88 else "WARN", f"value matches none of the 88-levels ({names})")


def _zoned_sign_byte(b: int, ebcdic: bool, signed: bool) -> tuple[int | None, bool, str | None]:
    """Decode the byte holding an embedded (overpunched) sign. Returns (digit, negative, message)."""
    if ebcdic:
        zone, d = b >> 4, b & 0xF
        if d > 9:
            return None, False, f"sign byte X'{b:02X}' digit nibble {d:X} is not 0-9"
        if zone == 0xF:
            return d, False, None
        if zone in (0xC, 0xA, 0xE):
            return d, False, None if signed else f"note: sign zone {zone:X} (positive) in unsigned field, expected F"
        if zone in (0xD, 0xB):
            return d, True, None if signed else "negative sign zone D in an unsigned PIC"
        return None, False, f"sign byte X'{b:02X}' zone {zone:X} is not C, D or F"
    if 0x30 <= b <= 0x39:
        return b - 0x30, False, None
    ch = chr(b)
    if ch == "{":
        return 0, False, None if signed else "note: positive overpunch in unsigned field"
    if "A" <= ch <= "I":
        return ord(ch) - 64, False, None if signed else "note: positive overpunch in unsigned field"
    if ch == "}":
        return 0, True, None if signed else "negative overpunch in an unsigned PIC"
    if "J" <= ch <= "R":
        return ord(ch) - 73, True, None if signed else "negative overpunch in an unsigned PIC"
    if 0x70 <= b <= 0x79:   # Micro Focus / some ASCII conversions: 'p'-'y' = negative 0-9
        return b - 0x70, True, None if signed else "negative sign (X'7n') in an unsigned PIC"
    return None, False, f"sign byte X'{b:02X}' ({ch!r}) is not a digit or overpunch sign"


def _matches(lo, hi, value, text: str, raw: bytes, it: Item) -> bool:
    def norm(lit):
        kind, v = lit
        if kind == "fig":
            return ("fig", v)
        if kind == "hex":
            return ("hex", v)
        return (kind, v)
    lo, hi = norm(lo), norm(hi) if hi else None
    if lo[0] == "hex":
        return raw == lo[1]
    if lo[0] == "fig":
        if lo[1] == "\x00":
            return raw == b"\x00" * len(raw)
        if lo[1] == "\xff":
            return raw == b"\xff" * len(raw)
        if lo[1] == "0" and isinstance(value, (int, Decimal)):
            return value == 0
        return text == lo[1] * len(text)
    if isinstance(value, (int, Decimal)) and lo[0] == "num":
        if hi:
            return Decimal(lo[1]) <= Decimal(value) <= Decimal(hi[1])
        return Decimal(value) == Decimal(lo[1])
    s = str(lo[1])
    if hi:
        return s <= text.rstrip() <= str(hi[1])
    return text.rstrip() == s.rstrip() or text == s.ljust(len(text))


def _ranges(nums: list[int]) -> str:
    out, start, prev = [], None, None
    for n in nums:
        if start is None:
            start = prev = n
        elif n == prev + 1:
            prev = n
        else:
            out.append(f"{start}" if start == prev else f"{start}-{prev}")
            start = prev = n
    if start is not None:
        out.append(f"{start}" if start == prev else f"{start}-{prev}")
    return ",".join(out[:10]) + (" ..." if len(out) > 10 else "")


# ============================================================================ records & reports
def select_record(root: Item, name: str | None) -> Item:
    level1 = [c for c in root.children if c.level == 1]
    if name:
        for c in root.children:
            if c.key == name.upper():
                return c
        raise CopybookError(f"record {name} not found; available: {', '.join(c.name for c in root.children)}")
    if len(root.children) == 1:
        return root.children[0]
    if level1 and len(level1) == len(root.children):
        return level1[0]
    return root  # copybook without an 01 (starts at 05/10 ...): treat everything as one record


def skip_rfh2_header(data: bytes, endian: str) -> tuple[int, str]:
    if data[:4] in (b"RFH ", bytes.fromhex("D9C6C840")):
        order = "big" if endian == "big" else "little"
        length = int.from_bytes(data[8:12], order)
        if not 36 <= length <= len(data):
            other = int.from_bytes(data[8:12], "little" if order == "big" else "big")
            if 36 <= other <= len(data):
                length = other
        return length, f"skipped MQRFH2 header ({length} bytes)"
    return 0, "no MQRFH2 header found (nothing skipped)"


def run_validation(record: Item, data: bytes, o: Options, split: str, max_records: int):
    records = []
    if split == "newline":
        chunks, pos = [], 0
        for raw_line in data.split(b"\n"):
            line = raw_line[:-1] if raw_line.endswith(b"\r") else raw_line
            if line:
                chunks.append((pos, line))
            pos += len(raw_line) + 1
        for n, (pos, chunk) in enumerate(chunks[:max_records], 1):
            records.append(_one(record, chunk, o, n, pos))
        return records
    pos, n = 0, 0
    while pos < len(data) and n < max_records:
        n += 1
        v_len = Validator(data[pos:], o)
        v_len.walk(record, 0, record.name)
        length = max((r.offset + r.length for r in v_len.results), default=record.size)
        chunk = data[pos:pos + length] if split == "fixed" else data[pos:]
        records.append(_one(record, chunk, o, n, pos, expected=length))
        if split != "fixed":
            break
        pos += length
    return records


def _one(record: Item, chunk: bytes, o: Options, n: int, pos: int, expected: int | None = None) -> dict:
    v = Validator(chunk, o)
    used = v.walk(record, 0, record.name)
    used = max((r.offset + r.length for r in v.results), default=used)
    msgs = list(v.record_messages)
    if len(chunk) < used:
        msgs.append(("ERROR", f"record is {len(chunk)} bytes but the layout needs {used}"))
    elif len(chunk) > used:
        msgs.append(("WARN", f"{len(chunk) - used} trailing byte(s) after the layout ({used} bytes) "
                             "- wrong copybook, extra header, or several records (--split fixed)?"))
    leaf = [r for r in v.results if r.kind != "group"]
    missing = [r for r in leaf if r.status == "MISSING"]
    if missing:
        msgs.append(("INFO", f"{len(missing)} field(s) missing from {missing[0].path} (start {missing[0].offset + 1}) "
                             "onwards because the record is short"))
    errors = sum(1 for r in leaf if r.status == "ERROR") + sum(1 for lv, _ in msgs if lv == "ERROR")
    warns = sum(1 for r in leaf if r.status == "WARN") + sum(1 for lv, _ in msgs if lv == "WARN")
    return {"record": n, "file_offset": pos, "data_length": len(chunk), "layout_length": used,
            "status": "INVALID" if errors else "VALID", "errors": errors, "warnings": warns,
            "messages": msgs, "fields": v.results}


def fmt_value(v) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return "'" + "".join(ch if 0x20 <= ord(ch) < 0x7F or ord(ch) >= 0xA0 else "." for ch in v) + "'"
    if isinstance(v, float):
        return f"{v:.10g}"
    return str(v)


def print_layout(record: Item, warnings: list[str], out=None) -> None:
    out = out or sys.stdout
    v = Validator(None, Options(Codepage("cp037")))
    v.walk(record, 0, record.name)
    items = {}
    _index(record, items)
    print(f"Record {record.name}: {record.size} bytes (maximum; ODO tables at max occurs)\n", file=out)
    print(f"{'START':>6} {'END':>6} {'LEN':>5}  {'LVL':>3} {'FIELD':<44} {'TYPE':<26} NOTES", file=out)
    for r in v.results:
        if "(" in r.path and not re.search(r"\(1\)", r.path):
            continue  # show only the first occurrence of tables
        name = r.path.split(".")[-1]
        it = items.get(name.split("(")[0].upper())
        notes = []
        if it:
            if it.occurs_max:
                notes.append(f"OCCURS {it.occurs_min} TO {it.occurs_max} DEPENDING ON {it.depending_on}"
                             if it.depending_on else f"OCCURS {it.occurs_max}")
            if it.redefines:
                notes.append(f"REDEFINES {it.redefines}")
            if it.conditions:
                notes.append("88: " + ", ".join(c.name for c in it.conditions)[:40])
        indent = "  " * max(0, r.level // 5 if r.level < 50 else 0)
        kind = "GROUP" if r.kind == "group" else r.kind
        print(f"{r.offset + 1:>6} {r.offset + r.length:>6} {r.length:>5}  {r.level:02d}  "
              f"{(indent + name)[:44]:<44} {kind[:26]:<26} {'; '.join(notes)}", file=out)
    for w in warnings:
        print(f"WARN  {w}", file=out)


def _index(item: Item, out: dict) -> None:
    for c in item.children:
        out[c.key] = c
        _index(c, out)


def print_report(info: dict, records: list[dict], only_errors: bool, out=None) -> None:
    out = out or sys.stdout
    root = info["record"] + "."
    print(f"Copybook : {info['copybook']}   record: {info['record']} ({info['layout_size']} bytes max)", file=out)
    print(f"Data     : {info['data']} ({info['data_length']} bytes)   code page: {info['codepage']}   "
          f"binary: {info['endian']}-endian   float: {info['float']}", file=out)
    for note in info["notes"]:
        print(f"Note     : {note}", file=out)
    for w in info["copybook_warnings"]:
        print(f"Copybook warning: {w}", file=out)
    for rec in records:
        print(f"\n=== Record {rec['record']} (file offset {rec['file_offset']}, {rec['data_length']} bytes, "
              f"layout {rec['layout_length']} bytes): {rec['status']} - {rec['errors']} error(s), "
              f"{rec['warnings']} warning(s)", file=out)
        print(f"{'START':>6} {'LEN':>4}  {'FIELD':<40} {'TYPE':<22} {'HEX':<20} {'VALUE':<24} STATUS", file=out)
        shown_missing = False
        for r in rec["fields"]:
            if only_errors and r.status not in ("ERROR", "MISSING", "WARN"):
                continue
            if r.status == "MISSING" or (r.kind == "group" and shown_missing):
                if shown_missing:
                    continue
                shown_missing = True
            name = r.path[len(root):] if r.path.startswith(root) else r.path
            name = name if len(name) <= 40 else "..." + name[-37:]
            if r.kind == "group":
                if not only_errors:
                    print(f"{r.offset + 1:>6} {r.length:>4}  {name:<40} {'GROUP':<22}", file=out)
                continue
            hx = r.hex if len(r.hex) <= 20 else r.hex[:17] + "..."
            print(f"{r.offset + 1:>6} {r.length:>4}  {name:<40} {r.kind[:22]:<22} {hx:<20} "
                  f"{fmt_value(r.value)[:24]:<24} {r.status}", file=out)
            for lv, text in r.messages:
                if only_errors and lv in ("INFO",):
                    continue
                print(f"{'':>13}{lv}: {text}", file=out)
        for lv, text in rec["messages"]:
            print(f"  RECORD {lv}: {text}", file=out)
    total_e = sum(r["errors"] for r in records)
    total_w = sum(r["warnings"] for r in records)
    bad = sum(1 for r in records if r["status"] == "INVALID")
    print(f"\nSUMMARY: {len(records)} record(s), {len(records) - bad} valid, {bad} invalid, "
          f"{total_e} error(s), {total_w} warning(s)", file=out)


def to_json(info: dict, records: list[dict]) -> str:
    def conv(v):
        if isinstance(v, Decimal):
            return str(v)
        return v
    out = dict(info)
    out["records"] = [{**{k: v for k, v in rec.items() if k != "fields"},
                       "fields": [{"path": f.path, "level": f.level, "start": f.offset + 1, "length": f.length,
                                   "type": f.kind, "hex": f.hex, "value": conv(f.value), "status": f.status,
                                   "messages": [{"level": lv, "text": t} for lv, t in f.messages]}
                                  for f in rec["fields"]]} for rec in records]
    out["summary"] = {"records": len(records), "invalid": sum(1 for r in records if r["status"] == "INVALID"),
                      "errors": sum(r["errors"] for r in records), "warnings": sum(r["warnings"] for r in records)}
    return json.dumps(out, indent=2, default=str)


# ============================================================================ library API
MQ_ENCODINGS = {273: ("big", "ieee"), 785: ("big", "hfp"), 546: ("little", "ieee"), 1: ("big", "hfp"),
                2: ("little", "ieee")}


def validate_bytes(copybook_text: str, data: bytes, *, codepage: str = "auto", endian: str | None = None,
                   mq_encoding: int | None = None, float_format: str | None = None, skip: int = 0,
                   skip_rfh2: bool = False, split: str = "auto", max_records: int = 1000, prefer=(),
                   redefines: str = "best", strict_text: bool = False, strict_88: bool = False,
                   spaces_in_numeric: str = "error", record: str | None = None,
                   source_format: str = "auto", copybook_name: str = "(copybook)",
                   data_name: str = "(data)") -> tuple[dict, list[dict]]:
    """Validate bytes against copybook text. Returns (info, records); raises CopybookError/ValueError."""
    root, cb_warn = parse_copybook(copybook_text, source_format)
    rec = select_record(root, record)
    notes = []
    if codepage == "auto":
        codepage, why = guess_codepage(data[skip:])
        notes.append(why)
    cp = Codepage(codepage)
    e, flt = "big", ("hfp" if cp.ebcdic else "ieee")
    if mq_encoding is not None:
        if mq_encoding not in MQ_ENCODINGS:
            raise ValueError(f"unknown MQ encoding {mq_encoding}; use 273, 785 or 546")
        e, flt = MQ_ENCODINGS[mq_encoding]
    opts = Options(cp, endian or e, float_format or flt, strict_text, strict_88, spaces_in_numeric, redefines,
                   tuple(p.upper() for p in prefer))
    body = data[skip:]
    if skip_rfh2:
        n, why = skip_rfh2_header(body, opts.endian)
        body = body[n:]
        notes.append(why)
    elif body[:4] in (b"RFH ", bytes.fromhex("D9C6C840")):
        notes.append("data starts with an MQRFH2 header - rerun with skip_rfh2")
    if split == "auto":
        if b"\n" in body and not cp.ebcdic:   # a text file: one record per line (CR/LF stripped)
            split = "newline"
            notes.append("text with line breaks - validating one record per line")
        elif not _has_odo(rec) and rec.size and len(body) > rec.size and len(body) % rec.size == 0:
            split = "fixed"
            notes.append(f"data is {len(body) // rec.size} x {rec.size} bytes - validating as fixed-length records")
        else:
            split = "single"
    records = run_validation(rec, body, opts, split, max_records)
    info = {"copybook": copybook_name, "record": rec.name, "layout_size": rec.size, "data": data_name,
            "data_length": len(body), "codepage": str(cp), "endian": opts.endian, "float": opts.float_format,
            "notes": notes, "copybook_warnings": cb_warn}
    return info, records


def report_text(info: dict, records: list[dict], only_errors: bool = False) -> str:
    buf = io.StringIO()
    print_report(info, records, only_errors, out=buf)
    return buf.getvalue()


def layout_text(copybook_text: str, record: str | None = None, source_format: str = "auto") -> str:
    root, warn = parse_copybook(copybook_text, source_format)
    buf = io.StringIO()
    print_layout(select_record(root, record), warn, out=buf)
    return buf.getvalue()


# ============================================================================ CLI


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Validate data against a COBOL copybook (RFHUtil-style, no RFHUtil).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    lay = sub.add_parser("layout", help="print field offsets/lengths from the copybook")
    lay.add_argument("copybook")
    lay.add_argument("--record", help="01-level to use when the copybook has several")
    lay.add_argument("--source-format", choices=["auto", "fixed", "free"], default="auto")
    lay.add_argument("--json", action="store_true")

    va = sub.add_parser("validate", help="validate a data file / hex string against the copybook")
    va.add_argument("copybook")
    va.add_argument("data", nargs="?", help="binary data file (e.g. saved MQ message body)")
    va.add_argument("--hex", help="data as a hex string instead of a file")
    va.add_argument("--hex-file", help="file containing hex text (spaces/newlines ignored)")
    va.add_argument("--text", help="data as literal text (encoded with --codepage)")
    va.add_argument("--record", help="01-level to use when the copybook has several")
    va.add_argument("--source-format", choices=["auto", "fixed", "free"], default="auto")
    va.add_argument("--codepage", default="auto",
                    help="cp037 (default EBCDIC), cp500, cp1047, cp1140, cp273, ascii/latin-1, cp1252, utf-8, auto")
    va.add_argument("--endian", choices=["big", "little"], help="binary (COMP) byte order; default big")
    va.add_argument("--mq-encoding", type=int, help="MQMD Encoding: 273/785 = big-endian (mainframe), 546 = little")
    va.add_argument("--float", dest="float_format", choices=["hfp", "ieee"],
                    help="COMP-1/COMP-2 format: hfp (IBM hex float, mainframe) or ieee; default by code page")
    va.add_argument("--skip", type=int, default=0, help="skip N bytes before the record (e.g. a header)")
    va.add_argument("--skip-rfh2", action="store_true", help="detect and skip an MQRFH2 header")
    va.add_argument("--split", choices=["auto", "single", "fixed", "newline"], default="auto",
                    help="how the data holds records (default auto: fixed when length is a multiple)")
    va.add_argument("--max-records", type=int, default=1000)
    va.add_argument("--prefer", action="append", default=[],
                    help="REDEFINES view to validate strictly (field name); repeatable")
    va.add_argument("--redefines", choices=["best", "all"], default="best",
                    help="best: errors only on the best-fitting REDEFINES view; all: validate every view")
    va.add_argument("--strict-text", action="store_true", help="non-printable bytes in PIC X are errors")
    va.add_argument("--strict-88", action="store_true", help="value outside all 88-levels is an error")
    va.add_argument("--spaces-in-numeric", choices=["error", "warn"], default="error")
    va.add_argument("--only-errors", action="store_true", help="show only fields with errors/warnings")
    va.add_argument("--json", action="store_true", help="machine-readable output")
    a = ap.parse_args(argv)

    try:
        text = Path(a.copybook).read_text(encoding="utf-8", errors="replace")
        root, cb_warn = parse_copybook(text, a.source_format)
        record = select_record(root, a.record)
    except (OSError, CopybookError, ValueError) as exc:
        print(f"COPYBOOK ERROR: {exc}", file=sys.stderr)
        return 2

    if a.cmd == "layout":
        if a.json:
            v = Validator(None, Options(Codepage("cp037")))
            v.walk(record, 0, record.name)
            print(json.dumps({"record": record.name, "size": record.size, "warnings": cb_warn,
                              "fields": [{"path": r.path, "level": r.level, "start": r.offset + 1,
                                          "length": r.length, "type": r.kind} for r in v.results]}, indent=2))
        else:
            print_layout(record, cb_warn)
        return 0

    try:
        if a.hex or a.hex_file:
            hx = a.hex if a.hex else Path(a.hex_file).read_text()
            data = bytes.fromhex(re.sub(r"[^0-9A-Fa-f]", "", hx.replace("0x", "")))
            src = "hex input"
        elif a.text is not None:
            cp_name = "cp037" if a.codepage == "auto" else a.codepage
            data, src = Codepage(cp_name).encode(a.text), "text input"
            a.codepage = cp_name
        elif a.data:
            data, src = Path(a.data).read_bytes(), a.data
        else:
            print("give a data file, --hex, --hex-file or --text", file=sys.stderr)
            return 2
        info, records = validate_bytes(
            text, data, codepage=a.codepage, endian=a.endian, mq_encoding=a.mq_encoding,
            float_format=a.float_format, skip=a.skip, skip_rfh2=a.skip_rfh2, split=a.split,
            max_records=a.max_records, prefer=a.prefer, redefines=a.redefines, strict_text=a.strict_text,
            strict_88=a.strict_88, spaces_in_numeric=a.spaces_in_numeric, record=a.record,
            source_format=a.source_format, copybook_name=a.copybook, data_name=src)
    except (OSError, ValueError, CopybookError) as exc:
        print(f"DATA ERROR: {exc}", file=sys.stderr)
        return 2
    if a.json:
        print(to_json(info, records))
    else:
        print_report(info, records, a.only_errors)
    return 1 if any(r["status"] == "INVALID" for r in records) else 0


def _has_odo(item: Item) -> bool:
    return bool(item.depending_on) or any(_has_odo(c) for c in item.children)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:  # e.g. piped into `head`
        sys.stderr.close()
        sys.exit(0)
