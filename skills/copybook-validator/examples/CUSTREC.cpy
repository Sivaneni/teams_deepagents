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
