import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo
from pywebpush import webpush, WebPushException

IST = ZoneInfo("Asia/Kolkata")


def get_vapid_config():
    public_key = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
    private_key = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    claims_email = os.environ.get("VAPID_CLAIMS_EMAIL", "mailto:support@example.com").strip()
    return public_key, private_key, claims_email


def send_push_to_subscription(subscription_dict: dict, title: str, body: str, url: str = "/dashboard"):
    public_key, private_key, claims_email = get_vapid_config()
    if not public_key or not private_key:
        return {"ok": False, "error": "Missing VAPID keys in environment"}

    payload = json.dumps({
        "title": title,
        "body": body,
        "url": url,
    })

    try:
        webpush(
            subscription_info=subscription_dict,
            data=payload,
            vapid_private_key=private_key,
            vapid_claims={"sub": claims_email},
            ttl=300,
        )
        return {"ok": True}
    except WebPushException as exc:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        return {"ok": False, "status_code": status_code, "error": str(exc)}


def current_ist_hhmm() -> str:
    return datetime.now(IST).strftime("%H:%M")
