"""24-hour deduplicated exception alerting via Webhook or Resend API."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any


def filter_due_alerts(
    items: list[dict[str, Any]],
    *,
    last_alert_ts: dict[str, float],
    now_ts: float,
    cooldown_sec: int = 86400,
    key_field: str = "key",
) -> list[dict[str, Any]]:
    due: list[dict[str, Any]] = []
    for item in items:
        fp = str(item.get(key_field) or "")
        if not fp:
            continue
        prev = float(last_alert_ts.get(fp, 0))
        if now_ts - prev >= cooldown_sec:
            due.append(item)
    return due


def send_exception_alert(subject: str, body: str, *, dry_run: bool = False) -> bool:
    if dry_run:
        return False

    webhook_url = os.environ.get("AUTOPILOT_WEBHOOK_URL", "").strip()
    if webhook_url:
        payload = json.dumps({"subject": subject, "text": body}).encode("utf-8")
        req = urllib.request.Request(
            webhook_url,
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "mac-autopilot/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return 200 <= resp.status < 300
        except (OSError, urllib.error.URLError):
            return False

    api_key = os.environ.get("RESEND_API_KEY", "").strip()
    from_email = os.environ.get("RESEND_FROM_EMAIL", "").strip()
    to_email = os.environ.get("AUTOPILOT_ALERT_EMAIL", "").strip()
    if not (api_key and from_email and to_email):
        return False

    payload = json.dumps(
        {"from": from_email, "to": [to_email], "subject": subject, "text": body}
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "mac-autopilot/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except (OSError, urllib.error.URLError):
        return False
