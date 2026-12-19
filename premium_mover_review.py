"""Sanitize meaningful live premium-leader changes for advisory-only review."""
from datetime import datetime, timezone, timedelta
import hashlib, json
import math
import re

IST = timezone(timedelta(hours=5, minutes=30))
GROUPS = [(m, side) for m in ("nifty", "sensex") for side in ("CE", "PE")]

def _num(v, lo, hi):
    return type(v) in (float, int) and lo <= v <= hi and math.isfinite(v)

def _mapping(v):
    return v if isinstance(v, dict) else {}

def select(snapshot, at_ms):
    """No identifiers beyond exchange contract identity; no archived or replay data."""
    s = _mapping(snapshot)
    if not _num(at_ms, 1, 9_000_000_000_000):
        return {}
    local = datetime.fromtimestamp(at_ms / 1000, IST)
    if local.weekday() >= 5 or not 555 <= local.hour * 60 + local.minute < 930:
        return {}
    updated = s.get("updated_ms")
    if (s.get("state") != "receiving" or s.get("mode") == "REPLAY" or s.get("replay") or
        not _num(updated, at_ms-2500, at_ms)):
        return {}
    output = {}
    for m, side in GROUPS:
        market = _mapping(_mapping(s.get("markets")).get(m))
        if market.get("state") != "receiving":
            continue
        prem = _mapping(market.get("premium"))
        if prem.get("mode") == "REPLAY" or prem.get("replay"):
            continue
        r = _mapping(_mapping(prem.get("leaders")).get(side))
        w = _mapping(_mapping(r.get("windows")).get("5"))
        bid, ask, exchange, strike, expiry = [r.get(k) for k in ("bid","ask","exchange_ms","strike","expiry")]
        if (r.get("side") != side or r.get("stale") is not False or r.get("qualified") is not True or
            not isinstance(expiry, str) or not re.fullmatch(r"(?:[0-9]{2}[A-Z]{3}[0-9]{4}|[0-9]{4}-[0-9]{2}-[0-9]{2})", expiry) or
            not _num(exchange, at_ms-5000, at_ms) or not _num(strike, 1, 1_000_000) or
            not _num(bid, .01, 1_000_000) or not _num(ask, bid, 1_000_000) or
            not _num(w.get("change"), .001, 1_000_000) or not _num(w.get("percent"), .001, 10_000) or
            not _num(w.get("volume_change"), 1, 1_000_000_000)):
            continue
        output[f"{m}:{side}"] = {"strike":strike,"expiry":expiry,"exchange_ms":exchange,
            "bid":round(bid,2),"ask":round(ask,2),"spread":round(ask-bid,2),
            "midpoint_change_5m":round(w["change"],2),"midpoint_pct_5m":round(w["percent"],2),
            "volume_change_5m":w["volume_change"],"one_minute_positive":r.get("one_positive") is True}
        row = output[f"{m}:{side}"]
        for minutes in (1,3):
            optional=_mapping(_mapping(r.get("windows")).get(str(minutes)))
            value=optional.get("change")
            row[f"midpoint_change_{minutes}m"]=round(value,2) if _num(value,-1_000_000,1_000_000) else None
        token=r.get("token")
        row.update(local_decision="FOLLOW", horizon_seconds=300, side=side, market=m,
                   token=token if isinstance(token,str) and token.isdigit() else None, oi=None, iv=None)
        row["snapshot_id"]=hashlib.sha256(json.dumps([m,side,expiry,strike,exchange,bid,ask],separators=(",",":")).encode()).hexdigest()[:24]
        movement = _mapping(r.get("movement"))
        peak, peak_ms = movement.get("peak_mid"), movement.get("peak_ms")
        if _num(peak, (bid+ask)/2, 1_000_000) and _num(peak_ms, exchange-300000, exchange):
            output[f"{m}:{side}"].update(sampled_high=round(peak,2), sampled_high_at=peak_ms)
    return output

def meaningful(previous, current):
    """New qualified leader / changed identity / 10 percentage point move or direction flip."""
    changes = {}
    prev = _mapping(previous)
    for group, row in _mapping(current).items():
        earlier = _mapping(prev.get(group))
        replaced = any(earlier.get(k)!=row[k] for k in ("expiry","strike"))
        if (replaced or abs(earlier.get("midpoint_pct_5m",0)-row["midpoint_pct_5m"])>=10
            or earlier.get("one_minute_positive") != row["one_minute_positive"]):
            changes[group] = {**row,"event":"new leader" if replaced else "changed momentum"}
    return changes

ADVISORY = ("Explain observed leader changes using only the supplied timestamped paper snapshot. "
            "Do not invent causes, quote fills, order instructions or predictions. Distinguish observed "
            "midpoint changes from bid/ask and note missing groups. No action is authorized.")


PAPER_QUESTION = "From the current actionable price, follow this mover for five minutes or WAIT, and what evidence would invalidate that decision?"

def decode_paper_observation(answer, snapshot_id):
    if not isinstance(answer,str) or len(answer)>1500:return None
    try: row=json.loads(answer.strip().removeprefix("```json").removesuffix("```"))
    except ValueError: return None
    if (not isinstance(row,dict) or set(row) not in ({"snapshot_id","decision","invalidation"},{"snapshot_id","decision","invalidation","predicted_midpoint"}) or
        row["snapshot_id"]!=snapshot_id or row["decision"] not in ("FOLLOW","WAIT") or
        not isinstance(row["invalidation"],str) or not 1<=len(row["invalidation"].strip())<=320):
        return None
    if "predicted_midpoint" in row and row["predicted_midpoint"] is not None and not _num(row["predicted_midpoint"],.01,1_000_000):
        return None
    return row
