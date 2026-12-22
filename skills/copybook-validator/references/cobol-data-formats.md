# COBOL data formats: byte-level cheat sheet

Use this to explain a finding to the user ("why is X'40' in a COMP-3 field an error?").

## Storage size per PIC / USAGE
| USAGE | Bytes | Example |
|---|---|---|
| DISPLAY numeric | 1 per digit (+1 with SIGN SEPARATE) | `S9(5)V99` → 7 |
| COMP-3 / PACKED-DECIMAL | `digits // 2 + 1` | `S9(7)V99` → 5 |
| COMP / COMP-4 / BINARY / COMP-5 | 1-4 digits → 2, 5-9 → 4, 10-18 → 8 | `S9(4) COMP` → 2 |
| COMP-1 / COMP-2 | 4 / 8 | |
| PIC X(n), A(n) | n | |
| NATIONAL N(n) | 2n (UTF-16) | |
| Edited (`ZZ,ZZ9.99-`) | one byte per symbol (CR/DB = 2) | 10 |

`V` (implied decimal point) and `S` (embedded sign) take no storage. `P` positions are scaling only.

## Zoned decimal (USAGE DISPLAY numeric)
EBCDIC: each digit is `X'Fn'`. The sign sits in the **zone nibble of the last byte**
(or the first byte with SIGN LEADING):

| Zone | Meaning |
|---|---|
| F | Unsigned / positive |
| C (also A, E) | Positive |
| D (also B) | Negative |

Example: `S9(5)V99` value -123.45 → `F0 F0 F1 F2 F3 F4 D5`.

ASCII overpunch (last byte):
| Positive 0-9 | `{ A B C D E F G H I` |
|---|---|
| Negative 0-9 | `} J K L M N O P Q R` |

Some ASCII systems (Micro Focus) use `X'70'-X'79'` (`p`-`y`) for negative.
SIGN SEPARATE: an extra `+` / `-` character (EBCDIC `X'4E'` / `X'60'`, ASCII `X'2B'` / `X'2D'`).

## Packed decimal (COMP-3)
Two digits per byte; the last nibble is the sign (C = +, D = -, F = unsigned).
`S9(7)V99` value 1234567.89 → `12 34 56 78 9C`; -9.99 as `S9(5)V99` → `00 00 99 9D`.
With an even digit count, the first nibble is a pad and must be 0.
Typical corruption:
- `X'40404040'`: spaces moved in
- `X'00...00'`: uninitialised
- Valid-looking bytes but a bad sign nibble: misaligned offset, or the message was converted as text

## Binary (COMP / COMP-5)
Two's complement. Mainframe = big-endian (MQ Encoding 273/785). x86 = little-endian (546).
`S9(4) COMP` value 42 → `00 2A` (big) / `2A 00` (little).
COMP is limited to the PIC digits under TRUNC(STD). COMP-5 / TRUNC(BIN) can use the full binary range.

## Floating point
COMP-1 / COMP-2 on z/OS = IBM hexadecimal floating point:
sign bit, 7-bit exponent (excess 64, base 16), then the fraction.
`41 10 00 00` = 1.0. `C1 40 00 00 00 00 00 00` = -4.0. Distributed platforms use IEEE (`--float ieee`).

## Common EBCDIC bytes (cp037)
| Char | EBCDIC | ASCII |
|---|---|---|
| space | 40 | 20 |
| 0-9 | F0-F9 | 30-39 |
| A-I | C1-C9 | 41-49 |
| J-R | D1-D9 | 4A-52 |
| S-Z | E2-E9 | 53-5A |
| a-z | 81-89, 91-99, A2-A9 | 61-7A |
| . , + - | 4B 6B 4E 60 | 2E 2C 2B 2D |
| [ ] (cp037) | BA BB | 5B 5D |
| [ ] (cp1047) | AD BD | 5B 5D |

Spotting the wrong code page: EBCDIC data read as ASCII shows lots of `@` (X'40') and accented
characters. ASCII data read as EBCDIC shows text turning into control characters and odd symbols.

## MQ notes
- MQMD.CodedCharSetId (CCSID) → code page; MQMD.Encoding → binary byte order and float format.
- MQRFH2 header: starts with `RFH ` (`52 46 48 20` ASCII, `D9 C6 C8 40` EBCDIC). StrucLength is at
  bytes 9-12. `--skip-rfh2` handles it.
- MQGMO_CONVERT on a message whose Format is MQSTR converts **every** byte as text, which corrupts
  COMP and COMP-3 fields. Mixed text/binary records need a non-string Format, or a data-conversion exit.
