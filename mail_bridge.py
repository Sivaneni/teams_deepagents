"""Mail for the Missing BO SOP: send the data copy request, look for the reply.

POC backend = the Outlook desktop app on this Windows machine (pywin32 / COM). No app
registration or admin consent is needed, but Outlook must be open and logged in, in the same
Windows session as the bot, with the CHC shared mailbox added to it.

.env:
    MAIL_BACKEND=outlook                      # outlook | folder (folder = local test stand-in)
    MAIL_SHARED_MAILBOX=chc-shared@company.com     # mailbox whose Inbox receives the replies
    MAIL_SEND_ON_BEHALF=dl-team@company.com        # optional: send as/on behalf of this DL/mailbox
    MAIL_DATACOPY_TO=datacopy-team@company.com     # who receives the data copy request (";" for several)
    MAIL_REPLY_FROM=datacopy-team@company.com;a.person@company.com   # optional: accepted repliers
    MAIL_LOOKBACK_DAYS=14
    MAIL_FOLDER=./mailbox                     # folder backend only

Matching: every request has the subject token  [MISSING-BO][<claim id>]. A reply is any mail in
the shared Inbox whose subject contains that token (RE:/FW: are fine), optionally only from
MAIL_REPLY_FROM.
"""

from __future__ import annotations

import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

MAX_SCAN = 3000          # newest Inbox items to look at
OL_MAIL_ITEM = 43        # Outlook class id of a normal mail


class MailError(RuntimeError):
    pass


def cfg(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def token(claim_id: str) -> str:
    claim = re.sub(r"[^A-Za-z0-9_-]", "", claim_id)
    if not claim:
        raise MailError("claim_id is empty or invalid")
    return f"[MISSING-BO][{claim}]"


def request_subject(claim_id: str) -> str:
    return f"{token(claim_id)} Data copy request PROD -> PFIX"


def request_body(claim_id: str, details: str = "") -> str:
    lines = ["Hi team,", "", f"Please copy the data for claim {claim_id} from PROD to PFIX."]
    if details.strip():
        lines += ["", details.strip()]
    lines += ["", "Please reply to this mail (keep the subject) when the data copy is done.",
              "", "Thanks,", "BPM SOP Agent"]
    return "\n".join(lines)


def describe_request(claim_id: str, details: str = "") -> dict:
    """What the approval card shows before anything is sent."""
    return {"To": cfg("MAIL_DATACOPY_TO") or "(MAIL_DATACOPY_TO not set)",
            "From": cfg("MAIL_SEND_ON_BEHALF") or "(Outlook default account)",
            "Subject": request_subject(claim_id)}


def _allowed(sender: str) -> bool:
    allowed = {a.strip().lower() for a in cfg("MAIL_REPLY_FROM").split(";") if a.strip()}
    return not allowed or sender.lower() in allowed


# ============================================================================ folder backend
class FolderMail:
    """Local stand-in: sent mails go to <MAIL_FOLDER>/outbox, replies are JSON files you drop in
    <MAIL_FOLDER>/inbox:  {"from": "...", "subject": "RE: [MISSING-BO][CLM1] ...", "body": "done"}"""

    def __init__(self):
        self.root = Path(cfg("MAIL_FOLDER", "./mailbox"))
        (self.root / "outbox").mkdir(parents=True, exist_ok=True)
        (self.root / "inbox").mkdir(parents=True, exist_ok=True)

    def send(self, to: str, subject: str, body: str) -> str:
        now = datetime.now()
        f = self.root / "outbox" / f"{now:%Y%m%d-%H%M%S-%f}.json"
        f.write_text(json.dumps({"to": to, "from": cfg("MAIL_SEND_ON_BEHALF"), "subject": subject,
                                 "body": body, "sent": now.isoformat(timespec="seconds")}, indent=2))
        return f"saved to {f}"

    def find(self, tok: str, since: datetime) -> list[dict]:
        out = []
        for f in sorted((self.root / "inbox").glob("*.json")):
            m = json.loads(f.read_text())
            received = datetime.fromtimestamp(f.stat().st_mtime)
            if tok in m.get("subject", "") and received >= since:
                out.append({"from": m.get("from", ""), "subject": m["subject"],
                            "received": received.isoformat(timespec="seconds"),
                            "preview": m.get("body", "")[:500]})
        return out


# ============================================================================ Outlook backend
class OutlookMail:
    """Outlook desktop via COM. All COM calls run on ONE dedicated thread (Outlook is single-
    threaded / STA), so the async bot can call it safely."""

    _local = threading.local()

    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="outlook",
                                       initializer=self._init_thread)

    def _init_thread(self):
        import pythoncom  # pywin32, Windows only
        pythoncom.CoInitialize()

    def _ns(self):
        if getattr(self._local, "ns", None) is None:
            import win32com.client
            try:
                app = win32com.client.Dispatch("Outlook.Application")
            except Exception as exc:
                if "-2147221005" in str(exc) or "Invalid class string" in str(exc):
                    raise MailError(
                        "classic Outlook is not installed on this machine (Outlook.Application is not "
                        "registered). The 'new Outlook' (olk.exe) cannot be automated - use classic "
                        "Outlook (Microsoft 365 / Office), or MAIL_BACKEND=folder for testing") from exc
                if "-2146959355" in str(exc) or "Server execution failed" in str(exc):
                    raise MailError("Outlook and this program run with different rights (one 'as "
                                    "administrator'). Start both normally") from exc
                raise
            self._local.app, self._local.ns = app, app.GetNamespace("MAPI")
        return self._local.app, self._local.ns

    def _run(self, fn, *args):
        return self.pool.submit(fn, *args).result(timeout=120)

    # -- send
    def send(self, to: str, subject: str, body: str) -> str:
        return self._run(self._send, to, subject, body)

    def _send(self, to, subject, body):
        app, _ = self._ns()
        mail = app.CreateItem(0)          # olMailItem
        mail.To = to
        mail.Subject = subject
        mail.Body = body
        on_behalf = cfg("MAIL_SEND_ON_BEHALF")
        if on_behalf:
            mail.SentOnBehalfOfName = on_behalf   # needs Send As / Send on Behalf permission
        mail.Send()
        return "sent via Outlook" + (f" on behalf of {on_behalf}" if on_behalf else "")

    # -- find replies
    def find(self, tok: str, since: datetime) -> list[dict]:
        return self._run(self._find, tok, since)

    def _inbox(self, ns):
        box = cfg("MAIL_SHARED_MAILBOX")
        if not box:
            return ns.GetDefaultFolder(6)     # olFolderInbox of the logged-in user
        for name in (box, cfg("MAIL_SHARED_MAILBOX_NAME")):
            if not name:
                continue
            try:                              # mailbox added in Outlook (auto-mapped)
                return ns.Folders.Item(name).Folders.Item("Inbox")
            except Exception:
                pass
        rcpt = ns.CreateRecipient(box)        # not added, but you have Full Access
        rcpt.Resolve()
        if not rcpt.Resolved:
            raise MailError(f"Outlook can't resolve shared mailbox {box}")
        return ns.GetSharedDefaultFolder(rcpt, 6)

    @staticmethod
    def _smtp(item) -> str:
        try:
            if item.SenderEmailType == "EX":  # Exchange users show as /O=EXCHANGELABS/...
                user = item.Sender.GetExchangeUser()
                if user:
                    return user.PrimarySmtpAddress
                dl = item.Sender.GetExchangeDistributionList()
                if dl:
                    return dl.PrimarySmtpAddress
            return item.SenderEmailAddress
        except Exception:
            return getattr(item, "SenderEmailAddress", "") or ""

    def _find(self, tok, since):
        _, ns = self._ns()
        items = self._inbox(ns).Items
        items.Sort("[ReceivedTime]", True)    # newest first; stop at 'since' (no locale date filters)
        out, item, scanned = [], items.GetFirst(), 0
        while item is not None and scanned < MAX_SCAN:
            scanned += 1
            try:
                if item.Class == OL_MAIL_ITEM:
                    rt = item.ReceivedTime
                    received = datetime(rt.year, rt.month, rt.day, rt.hour, rt.minute, rt.second)
                    if received < since:
                        break
                    if tok in (item.Subject or ""):
                        out.append({"from": self._smtp(item), "subject": item.Subject,
                                    "received": received.isoformat(timespec="seconds"),
                                    "preview": (item.Body or "")[:500]})
            except Exception:
                pass                          # skip items Outlook can't read (e.g. encrypted)
            item = items.GetNext()
        return out


# ============================================================================ public API
_backend = None


def backend():
    global _backend
    if _backend is None:
        kind = cfg("MAIL_BACKEND", "outlook").lower()
        if kind == "folder":
            _backend = FolderMail()
        elif kind == "outlook":
            try:
                import win32com.client  # noqa: F401
            except ImportError as exc:
                raise MailError("MAIL_BACKEND=outlook needs Windows + pywin32 "
                                "(uv add pywin32), or set MAIL_BACKEND=folder for testing") from exc
            _backend = OutlookMail()
        else:
            raise MailError(f"unknown MAIL_BACKEND {kind!r} (use outlook or folder)")
    return _backend


def send_datacopy_request(claim_id: str, details: str = "") -> str:
    to = cfg("MAIL_DATACOPY_TO")
    if not to:
        raise MailError("MAIL_DATACOPY_TO is not set in .env")
    how = backend().send(to, request_subject(claim_id), request_body(claim_id, details))
    return f"Data copy request for {claim_id} sent to {to} ({how}). Subject: {request_subject(claim_id)}"


def find_datacopy_replies(claim_id: str) -> dict:
    since = datetime.now() - timedelta(days=int(cfg("MAIL_LOOKBACK_DAYS", "14")))
    found = backend().find(token(claim_id), since)
    replies = [m for m in found if not m["subject"].startswith(token(claim_id))]  # skip our own request
    accepted = [m for m in replies if _allowed(m["from"])]
    ignored = [m for m in replies if not _allowed(m["from"])]
    return {"token": token(claim_id), "replies": accepted, "ignored_senders": [m["from"] for m in ignored]}
