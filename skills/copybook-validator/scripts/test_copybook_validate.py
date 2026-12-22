"""Self-test for copybook_validate.py:  python test_copybook_validate.py   (or: pytest)

Test data is built with an encoder written here, independently of the validator.
"""
import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import copybook_validate as cv  # noqa: E402

TMP = Path(tempfile.mkdtemp())

CUSTOMER_CPY = """\
000100*----------------------------------------------------------------*
000200* CUSTOMER RECORD - test copybook (fixed format, seq numbers)     *
000300*----------------------------------------------------------------*
000400 01  CUSTOMER-RECORD.                                             CUST0001
000500     05  CUST-ID                 PIC 9(8).                        CUST0002
000600     05  CUST-TYPE               PIC X.
000700         88  CUST-RETAIL         VALUE 'R'.
000800         88  CUST-CORPORATE      VALUE 'C'.
000900     05  CUST-NAME               PIC X(30).
001000     05  BALANCE                 PIC S9(7)V99 COMP-3.
001100     05  CREDIT-LIMIT            PIC 9(7)V99.
001200     05  LAST-TXN-AMT            PIC S9(5)V99.
001300     05  TXN-COUNT               PIC S9(4) COMP.
001400     05  ADDRESS-INFO.
001500         10  ADDR-LINE           PIC X(20) OCCURS 2 TIMES.
001600         10  POSTCODE            PIC X(6).
001700     05  CONTACT-DATA            PIC X(12).
001800     05  CONTACT-PHONE REDEFINES CONTACT-DATA.
001900         10  PHONE-AREA          PIC 9(3).
002000         10  PHONE-NUM           PIC 9(9).
002100     05  ORDER-COUNT             PIC 9(2).
002200     05  ORDERS OCCURS 0 TO 5 TIMES DEPENDING ON ORDER-COUNT.
002300         10  ORDER-ID            PIC X(6).
002400         10  ORDER-AMT           PIC S9(5)V99 COMP-3.
002500     05  STATUS-FLAG             PIC X.                           *> end
"""


# ------------------------------------------------------------------ independent encoder
def ebc(s, n=None):
    s = s if n is None else s.ljust(n)[:n]
    return s.encode("cp037")


def asc(s, n=None):
    s = s if n is None else s.ljust(n)[:n]
    return s.encode("latin-1")


def zoned(v, digits, signed, ebcdic=True, scale=0):
    i = int(Decimal(v).scaleb(scale))
    s = str(abs(i)).rjust(digits, "0")
    if ebcdic:
        b = bytearray(0xF0 + int(c) for c in s)
        if signed:
            b[-1] = (0xD0 if i < 0 else 0xC0) + int(s[-1])
        return bytes(b)
    b = bytearray(s.encode())
    if signed:
        b[-1] = ord(("}JKLMNOPQR" if i < 0 else "{ABCDEFGHI")[int(s[-1])])
    return bytes(b)


def packed(v, digits, signed, scale=0):
    i = int(Decimal(v).scaleb(scale))
    s = str(abs(i)).rjust(digits, "0")
    if digits % 2 == 0:
        s = "0" + s
    sign = ("D" if i < 0 else "C") if signed else "F"
    return bytes.fromhex(s + sign)


def binary(v, size, signed=True, endian="big"):
    return int(v).to_bytes(size, endian, signed=signed)


def customer(ebcdic=True, orders=(("A00001", "150.25"), ("A00002", "-9.99")), **over):
    e = ebc if ebcdic else asc
    f = {
        "id": zoned(12345678, 8, False, ebcdic),
        "type": e("R"),
        "name": e("JOHN SMITH", 30),
        "bal": packed("1234567.89", 9, True, 2),
        "credit": zoned("5000.00", 9, False, ebcdic, 2),
        "last": zoned("-123.45", 7, True, ebcdic, 2),
        "count": binary(42, 2),
        "addr": e("1 MAIN STREET", 20) + e("SPRINGFIELD", 20) + e("AB1234"),
        "contact": e("JOHN@MAIL.CO", 12),
        "ocount": zoned(len(orders), 2, False, ebcdic),
        "orders": b"".join(e(oid, 6) + packed(amt, 7, True, 2) for oid, amt in orders),
        "status": e("A"),
    }
    f.update(over)
    return b"".join(f.values())


def run(args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cv.main(args)
    return rc, buf.getvalue()


def write(name, content):
    p = TMP / name
    (p.write_bytes if isinstance(content, bytes) else p.write_text)(content)
    return str(p)


def validate_json(cpy, data, *extra):
    rc, out = run(["validate", cpy, write("d.bin", data), "--json", *extra])
    return rc, json.loads(out)


def field(js, path, rec=0):
    for f in js["records"][rec]["fields"]:
        if f["path"] == path:
            return f
    raise KeyError(path)


CPY = write("customer.cpy", CUSTOMER_CPY)


# ------------------------------------------------------------------ tests
def test_layout():
    root, warn = cv.parse_copybook(CUSTOMER_CPY)
    rec = cv.select_record(root, None)
    assert rec.name == "CUSTOMER-RECORD"
    assert rec.size == 8 + 1 + 30 + 5 + 9 + 7 + 2 + 46 + 12 + 2 + 50 + 1 == 173, rec.size
    assert not warn, warn
    rc, out = run(["layout", CPY])
    assert rc == 0 and "173 bytes" in out and "REDEFINES CONTACT-DATA" in out
    assert "OCCURS 0 TO 5 DEPENDING ON ORDER-COUNT" in out


def test_good_ebcdic_record():
    data = customer()
    assert len(data) == 173 - 3 * 10
    rc, js = validate_json(CPY, data, "--codepage", "cp037")
    rec = js["records"][0]
    assert rc == 0 and rec["status"] == "VALID", [f for f in rec["fields"] if f["status"] not in ("OK", "INFO", "ALT")]
    assert field(js, "CUSTOMER-RECORD.CUST-ID")["value"] == 12345678
    assert field(js, "CUSTOMER-RECORD.BALANCE")["value"] == "1234567.89"
    assert field(js, "CUSTOMER-RECORD.CREDIT-LIMIT")["value"] == "5000.00"
    assert field(js, "CUSTOMER-RECORD.LAST-TXN-AMT")["value"] == "-123.45"
    assert field(js, "CUSTOMER-RECORD.TXN-COUNT")["value"] == 42
    assert field(js, "CUSTOMER-RECORD.ORDERS(2).ORDER-AMT")["value"] == "-9.99"
    assert field(js, "CUSTOMER-RECORD.STATUS-FLAG")["value"] == "A"      # after ODO table
    assert field(js, "CUSTOMER-RECORD.STATUS-FLAG")["start"] == 143
    assert "88-level TRUE: CUST-RETAIL" in str(field(js, "CUSTOMER-RECORD.CUST-TYPE")["messages"])
    # REDEFINES: phone view of 'JOHN@MAIL.CO' is not numeric -> only ALT, record still VALID
    assert field(js, "CUSTOMER-RECORD.CONTACT-PHONE.PHONE-AREA")["status"] == "ALT"


def test_redefines_prefers_phone_when_numeric():
    rc, js = validate_json(CPY, customer(contact=ebc("040123456789")), "--codepage", "cp037")
    assert rc == 0
    assert field(js, "CUSTOMER-RECORD.CONTACT-PHONE.PHONE-NUM")["value"] == 123456789


def test_bad_record():
    bad = customer(
        id=ebc("1234 678"),                                  # space in numeric
        type=ebc("X"),                                       # no 88 matches
        bal=bytes.fromhex("12345A789C"),                     # invalid nibble A
        credit=zoned("5000.00", 9, True, True, 2)[:-1] + b"\xD0",  # D sign on unsigned
        count=binary(32000, 2),                              # > 4 digits
        ocount=zoned(7, 2, False),                           # ODO > 5
    )
    rc, js = validate_json(CPY, bad, "--codepage", "cp037")
    assert rc == 1 and js["records"][0]["status"] == "INVALID"
    assert field(js, "CUSTOMER-RECORD.CUST-ID")["status"] == "ERROR"
    assert "non-digit byte(s) at position(s) 5" in str(field(js, "CUSTOMER-RECORD.CUST-ID")["messages"])
    assert field(js, "CUSTOMER-RECORD.CUST-TYPE")["status"] == "WARN"
    assert field(js, "CUSTOMER-RECORD.BALANCE")["status"] == "ERROR"
    assert "negative sign zone D in an unsigned PIC" in str(field(js, "CUSTOMER-RECORD.CREDIT-LIMIT")["messages"])
    assert field(js, "CUSTOMER-RECORD.TXN-COUNT")["status"] == "WARN"
    assert "ORDER-COUNT = 7 outside OCCURS 0 TO 5" in str(js["records"][0]["messages"])
    rc, js = validate_json(CPY, bad, "--codepage", "cp037", "--strict-88")
    assert field(js, "CUSTOMER-RECORD.CUST-TYPE")["status"] == "ERROR"


def test_spaces_and_low_values_and_short_record():
    rec = customer(bal=b"\x40" * 5, last=b"\x00" * 7)
    rc, js = validate_json(CPY, rec[:100], "--codepage", "cp037")
    assert "SPACES" in str(field(js, "CUSTOMER-RECORD.BALANCE")["messages"])
    assert "LOW-VALUES" in str(field(js, "CUSTOMER-RECORD.LAST-TXN-AMT")["messages"])
    assert field(js, "CUSTOMER-RECORD.STATUS-FLAG")["status"] == "MISSING"
    assert "layout needs" in str(js["records"][0]["messages"])


def test_trailing_bytes_and_codepage_guess():
    rc, js = validate_json(CPY, customer() + ebc("EXTRA"))
    assert "guessed EBCDIC" in js["notes"][0]
    assert "5 trailing byte(s)" in str(js["records"][0]["messages"])


def test_ascii_overpunch_newline_records():
    r1 = customer(ebcdic=False)
    r2 = customer(ebcdic=False, last=zoned("12.34", 7, True, False, 2), orders=())
    r3 = customer(ebcdic=False, id=asc("ABCDEFGH"))
    data = r1 + b"\r\n" + r2 + b"\n" + r3 + b"\n"
    rc, js = validate_json(CPY, data, "--codepage", "ascii", "--split", "newline")
    assert [r["status"] for r in js["records"]] == ["VALID", "VALID", "INVALID"]
    assert field(js, "CUSTOMER-RECORD.LAST-TXN-AMT", 0)["value"] == "-123.45"
    assert field(js, "CUSTOMER-RECORD.LAST-TXN-AMT", 1)["value"] == "12.34"


def test_fixed_multi_records_no_odo_free_format_no_01():
    cpy = write("free.cpy", """
      * free format, starts at 05 (no 01)
      05 ACCT-NO      PIC X(10).
      05 AMOUNT       PIC S9(9)V99 COMP-3.
      05 RATE         PIC SV9(5) COMP-3.
      05 QTY          PIC 9(9) BINARY.
      05 CCY          PIC X(3) VALUE 'EUR'.
         88 CCY-OK    VALUES 'EUR' 'USD' 'GBP'.
""")
    one = asc("ACC0000001") + packed("-1000.50", 11, True, 2) + packed("0.12345", 5, True, 5) \
        + binary(7, 4, False, "little") + asc("USD")
    two = asc("ACC0000002") + packed("1", 11, True, 2) + packed("0.5", 5, True, 5) \
        + binary(9, 4, False, "little") + asc("JPY")
    rc, js = validate_json(cpy, one + two, "--codepage", "ascii", "--mq-encoding", "546")
    assert len(js["records"]) == 2 and "fixed-length records" in str(js["notes"])
    assert field(js, "AMOUNT", 0)["value"] == "-1000.50"
    assert field(js, "RATE", 0)["value"] == "0.12345"
    assert field(js, "QTY", 0)["value"] == 7
    assert field(js, "CCY", 1)["status"] == "WARN" and rc == 0


def test_hex_rfh2_sign_separate_sync_float_cp1047():
    cpy = write("misc.cpy", """
       01  MSG.
           05  AMT     PIC S9(3)V9 SIGN LEADING SEPARATE.
           05  FLAG    PIC X.
           05  CNT     PIC S9(8) COMP SYNC.
           05  F1      COMP-1.
           05  F2      COMP-2.
           05  TXT     PIC X(4).
""")
    body = ebc("-") + zoned("123.4", 4, False, True, 1) + ebc("Y") + b"\x00\x00" + binary(-5, 4) \
        + bytes.fromhex("41100000") + bytes.fromhex("C140000000000000") + bytes([0xAD, 0xC1, 0xC2, 0xBD])
    rfh2 = b"RFH " + (2).to_bytes(4, "big") + (36).to_bytes(4, "big") + b"\x00" * 24
    rc, out = run(["validate", cpy, "--hex", (rfh2 + body).hex(), "--codepage", "1047", "--skip-rfh2", "--json"])
    js = json.loads(out)
    assert rc == 0, out
    assert field(js, "MSG.AMT")["value"] == "-123.4"
    assert field(js, "MSG.CNT")["start"] == 9 and field(js, "MSG.CNT")["value"] == -5   # SYNC: aligned to 4
    assert field(js, "MSG.F1")["value"] == 1.0 and field(js, "MSG.F2")["value"] == -4.0
    assert field(js, "MSG.TXT")["value"] == "[AB]"


def test_text_report_and_exit_codes():
    rc, out = run(["validate", CPY, write("x.bin", customer()), "--codepage", "cp037"])
    assert rc == 0 and "SUMMARY: 1 record(s), 1 valid" in out
    rc, out = run(["validate", CPY, write("y.bin", customer(id=ebc("ABC12345"))), "--codepage", "cp037",
                   "--only-errors"])
    assert rc == 1 and "CUST-ID" in out and "CUST-NAME" not in out
    rc, _ = run(["validate", write("empty.cpy", "* nothing\n"), "--hex", "00"])
    assert rc == 2


EDGE_CPY = """
       01  HEADER-REC.
           05  REC-TYPE        PIC X(2).
               88  IS-HEADER   VALUE 'HD'.
           05  RUN-DATE        PIC 9(8).
       01  DETAIL-REC.
           05  REC-TYPE        PIC X(2).
           05  GRADE           PIC 9(3).
               88  PASS-GRADE  VALUE 50 THRU 100.
               88  FAIL-GRADE  VALUE 0 THRU 49.
           05  TOTALS USAGE COMP-3.
               10  TOT-A       PIC S9(5).
               10  TOT-B       PIC S9(3)V9.
           05  PRINT-AMT       PIC ZZ,ZZ9.99-.
           05  N-ROWS          PIC 9.
           05  ROW OCCURS 1 TO 3 TIMES DEPENDING ON N-ROWS
                   ASCENDING KEY IS ROW-ID INDEXED BY R-IDX.
               10  ROW-ID      PIC X(2).
               10  CELL        PIC 9 OCCURS 2 TIMES.
           05  QTY             PIC S9(4) USAGE IS COMP-5.
           05  TAIL            PIC X.
"""


def test_edge_cases():
    cpy = write("edge.cpy", EDGE_CPY)
    root, warn = cv.parse_copybook(EDGE_CPY)
    assert not warn, warn
    det = cv.select_record(root, "DETAIL-REC")
    assert det.size == 2 + 3 + (3 + 3) + 10 + 1 + 3 * 4 + 2 + 1, det.size
    data = (ebc("DT") + zoned(75, 3, False) + packed(-12345, 5, True) + packed("12.3", 4, True, 1)
            + ebc("  1,234.50-") [:10] + zoned(2, 1, False)
            + ebc("R1") + zoned(1, 1, False) + zoned(2, 1, False)
            + ebc("R2") + zoned(3, 1, False) + zoned(4, 1, False)
            + binary(-300, 2) + ebc("Z"))
    rc, js = validate_json(cpy, data, "--codepage", "cp037", "--record", "DETAIL-REC")
    assert rc == 0, [f for f in js["records"][0]["fields"] if f["status"] in ("ERROR", "WARN")]
    assert "PASS-GRADE" in str(field(js, "DETAIL-REC.GRADE")["messages"])
    assert field(js, "DETAIL-REC.TOTALS.TOT-A")["value"] == -12345
    assert field(js, "DETAIL-REC.TOTALS.TOT-B")["value"] == "12.3"
    assert field(js, "DETAIL-REC.ROW(2).CELL(2)")["value"] == 4
    assert field(js, "DETAIL-REC.QTY")["value"] == -300
    assert field(js, "DETAIL-REC.TAIL")["start"] == len(data)
    rc, js = validate_json(cpy, ebc("HD") + zoned(20261221, 8, False), "--codepage", "cp037")
    assert js["record"] == "HEADER-REC" and rc == 0
    assert "IS-HEADER" in str(field(js, "HEADER-REC.REC-TYPE")["messages"])


def test_text_file_crlf_one_record_per_line():
    """A .txt message saved on Windows: CR/LF line ends, SIGN LEADING SEPARATE, digits-only fields."""
    cpy = write("clm.cpy", """
       01  CLM-REC.
           05  CLM-ID      PIC X(5).
           05  BILLED-AMT  PIC S9(10) SIGN LEADING SEPARATE.
           05  CLAIM-NO    PIC 9(8).
""")
    rec1, rec2, rec3 = b"J0001+0000641600" + b"00001234", b"J0002-0000013400" + b"00005678", b"J0003+00000089O0" + b"00009999"
    rc, js = validate_json(cpy, rec1 + b"\r\n" + rec2 + b"\r\n" + rec3 + b"\r\n", "--codepage", "ascii")
    assert [r["status"] for r in js["records"]] == ["VALID", "VALID", "INVALID"], js["records"]
    assert [r["file_offset"] for r in js["records"]] == [0, 26, 52]
    assert field(js, "CLM-REC.BILLED-AMT", 1)["value"] == -13400
    rc, js = validate_json(cpy, rec1 + b"\r\n", "--codepage", "ascii")     # single record + CRLF
    assert rc == 0 and len(js["records"]) == 1


if __name__ == "__main__":
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_")]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
