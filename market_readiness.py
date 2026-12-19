"""Bounded, read-only market readiness derived from the existing live feed."""
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
MARKETS = {"nifty": "NIFTY 50", "sensex": "SENSEX"}

def readiness(snapshot, now_ms):
    now = datetime.fromtimestamp(now_ms/1000, IST)
    clock_open = now.weekday() < 5 and 555 <= now.hour*60+now.minute < 930
    markets = snapshot.get("markets") or {}
    if not isinstance(markets,dict):
        markets = {}
    receipt = snapshot.get("broker_check") or {}
    if not isinstance(receipt,dict):
        receipt = {}
    reason = str(snapshot.get("reason") or "").lower()
    checked = receipt.get("checked_ms")
    timestamp_ok = lambda value, max_age: type(value) is int and 0 <= now_ms-value <= max_age
    auth_failed = ("sign-in required" in reason or "reconnect angel one" in reason or
                   (receipt.get("state")=="failed" and receipt.get("reason") in ("sign_in","provider_rejected","configuration")
                    and timestamp_ok(checked,900_000)))
    auth = "sign_in_required" if auth_failed else "verified" if receipt.get("state")=="verified" and timestamp_ok(checked,900_000) else "unverified"
    out = {}
    for key, title in MARKETS.items():
        leg = markets.get(key) or {}
        if not isinstance(leg,dict):
            leg = {}
        ts = leg.get("newest_ms")
        if type(ts) is not int or not 0<ts<=now_ms:
            ts = None
        fresh = leg.get("fresh")
        leg_reason = str(leg.get("reason") or "").lower()
        if auth_failed:
            code, detail, target = "sign_in_required", "Angel One sign-in required. Open Connected Resources to reconnect locally.", "resources"
        elif not clock_open:
            code, detail, target = "outside_regular_hours", "Outside the regular market window. No live quotes expected.", key
        elif snapshot.get("protocol")!="dual-v1":
            code, detail, target = "protocol_unverified", "The running backend did not verify the dual feed.", key
        elif "subscri" in leg_reason and any(w in leg_reason for w in ("fail","reject","error")):
            code, detail, target = "subscription_failed", "This index did not confirm its subscription.", key
        elif (snapshot.get("state")=="receiving" and leg.get("state")=="receiving" and
              timestamp_ok(snapshot.get("updated_ms"),5000) and timestamp_ok(ts,5000) and type(fresh) is int and fresh>0):
            code, detail, target = "fresh_quotes", "Fresh quotes verified for this index; check coverage and the paper decision separately.", key
        elif ts is not None:
            code, detail, target = "stale_quotes", "The latest exchange quote is not fresh; analysis is not verified.", key
        else:
            code, detail, target = "feed_unverified", "No current exchange quote verified for this index.", key
        out[key] = {"label":title,"code":code,"detail":detail,"target":target,"auth":auth,
                    "checked_ms": now_ms, "last_exchange_ms":ts,
                    "auth_checked_ms":checked if type(checked) is int and 0<checked<=now_ms else None,
                    "regular_window":clock_open,
                    "fresh":fresh if code=="fresh_quotes" else None}
    return out
