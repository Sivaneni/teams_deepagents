"""Check the Outlook (COM) mail setup before using it from the bot. Run on the Windows machine
where Outlook is open:

  uv run mail_check.py                       # can we open the shared Inbox? show the newest mails
  uv run mail_check.py --find CLM123456      # look for replies with [MISSING-BO][CLM123456]
  uv run mail_check.py --send-test CLM123456 # send the real request mail to MAIL_DATACOPY_TO
"""

import sys

from dotenv import load_dotenv

load_dotenv(override=True)

import mail_bridge as mb  # noqa: E402


def main() -> int:
    args = sys.argv[1:]
    print(f"backend: {mb.cfg('MAIL_BACKEND', 'outlook')}   shared mailbox: "
          f"{mb.cfg('MAIL_SHARED_MAILBOX') or '(your own Inbox)'}")
    try:
        b = mb.backend()
        if isinstance(b, mb.OutlookMail):
            def peek():
                _, ns = b._ns()
                inbox = b._inbox(ns)
                items = inbox.Items
                items.Sort("[ReceivedTime]", True)
                print(f"OK - opened '{inbox.FolderPath}' ({items.Count} items). Newest 5:")
                it = items.GetFirst()
                for _ in range(5):
                    if it is None:
                        break
                    print(f"  {it.ReceivedTime}  {b._smtp(it)[:40]:<40}  {(it.Subject or '')[:60]}")
                    it = items.GetNext()
            b._run(peek)
        if args[:1] == ["--find"] and len(args) > 1:
            print(mb.find_datacopy_replies(args[1]))
        elif args[:1] == ["--send-test"] and len(args) > 1:
            print(mb.describe_request(args[1]))
            if input("Send this mail now? [y/N] ").strip().lower() == "y":
                print(mb.send_datacopy_request(args[1], "TEST mail from mail_check.py - please ignore."))
    except Exception as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}")
        print("Checks: Outlook open and signed in? Same Windows user as this terminal? "
              "Shared mailbox added in Outlook / Full Access? pywin32 installed (uv add pywin32)?")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
