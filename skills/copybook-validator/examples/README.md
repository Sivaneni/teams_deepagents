# Examples

| File | What it is |
|---|---|
| `CUSTREC.cpy` | Fixed-format copybook: zoned, COMP-3, COMP, 88-levels, OCCURS, REDEFINES, OCCURS DEPENDING ON |
| `customer_good_ebcdic.bin` | Valid EBCDIC (cp037) record with 2 orders (143 bytes) |
| `customer_bad_ebcdic.bin` | Same record with an unknown code, spaces in COMP-3, a negative sign in an unsigned field, and a bad ODO counter |
| `customer_with_rfh2.bin` | The good record behind a 36-byte MQRFH2 header |

Run from the skill folder:

```bash
python scripts/copybook_validate.py layout   examples/CUSTREC.cpy
python scripts/copybook_validate.py validate examples/CUSTREC.cpy examples/customer_good_ebcdic.bin --codepage cp037
python scripts/copybook_validate.py validate examples/CUSTREC.cpy examples/customer_bad_ebcdic.bin  --codepage cp037 --only-errors
python scripts/copybook_validate.py validate examples/CUSTREC.cpy examples/customer_with_rfh2.bin  --codepage cp037 --skip-rfh2
```

Expected: good → `VALID` (exit 0); bad → `INVALID - 4 error(s), 1 warning(s)` (exit 1);
RFH2 → `VALID` once `--skip-rfh2` is given.
