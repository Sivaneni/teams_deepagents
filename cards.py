"""Adaptive Card for deep-agent interrupts (human-in-the-loop approvals)."""

import json
from typing import Any

from microsoft_agents.hosting.core import CardFactory, MessageFactory

import mail_bridge


def approval_card(thread_id: str, action_requests: list[dict[str, Any]]):
    body: list[dict[str, Any]] = [
        {"type": "TextBlock", "text": "Approval needed", "weight": "Bolder", "size": "Medium"},
        {"type": "TextBlock", "text": "The agent wants to run:", "wrap": True},
    ]
    for req in action_requests:
        facts = [{"title": "Tool", "value": req["name"]},
                 {"title": "Args", "value": json.dumps(req.get("args", {}), ensure_ascii=False)[:400]}]
        if req["name"] == "send_datacopy_request":   # show exactly what will be mailed
            try:
                a = req.get("args", {})
                extra = mail_bridge.describe_request(a.get("claim_id", ""), a.get("details", ""))
                facts += [{"title": k, "value": v} for k, v in extra.items()]
            except mail_bridge.MailError as exc:
                facts.append({"title": "Problem", "value": str(exc)})
        body.append({"type": "FactSet", "facts": facts})
    body.append({
        "type": "Input.Text", "id": "reason", "isMultiline": True,
        "placeholder": "Reason (optional, sent to the agent if you reject)",
    })

    def submit(title: str, decision: str, style: str):
        return {
            "type": "Action.Submit", "title": title, "style": style,
            "data": {"action": "hitl", "decision": decision, "thread_id": thread_id},
        }

    card = {
        "type": "AdaptiveCard",
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "version": "1.4",
        "body": body,
        "actions": [submit("Approve", "approve", "positive"), submit("Reject", "reject", "destructive")],
    }
    return MessageFactory.attachment(CardFactory.adaptive_card(card))
