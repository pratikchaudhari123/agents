"""Merge account-visible Scheduled Tasks metadata into Jarvis's private market archive."""
import json
import os
from pathlib import Path
import re
import stat
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone

FILE = Path(__file__).resolve().parent / ".jarvis" / "market-reminders.json"
ID = re.compile(r"[a-zA-Z0-9_-]{10,96}")
MARKETS = ("nifty", "sensex", "btc")
MAX = 512_000


def classify(title):
    out = []
    if re.search(r"\b(?:nifty\s*(?:50|fifty)|nifty)\b|निफ्टी", title, re.I):
        if not re.search(r"\b(?:bank\s*nifty|nifty\s*(?:bank|next|midcap|smallcap|100|200|500))\b", title, re.I) or re.search(r"\bnifty\s*(?:50|fifty)\b", title, re.I):
            out.append("nifty")
    if re.search(r"\bsensex\b|सेंसेक्स|सेन्सेक्स", title, re.I):
        out.append("sensex")
    if re.search(r"\b(?:btc(?:usd)?|bitcoin)\b|बिटकॉइन", title, re.I):
        out.append("btc")
    return out


def stamp(value):
    if not isinstance(value, str) or len(value) > 60:
        return None
    try:
        ts = datetime.fromisoformat(value.replace("Z","+00:00"))
        return ts.astimezone(timezone.utc) if ts.tzinfo else None
    except ValueError:
        return None


def merge(previous, entries, now):
    if not isinstance(previous,dict) or not isinstance(previous.get("tasks"),list):
        raise ValueError("Invalid existing reminder archive.")
    if not isinstance(entries,list) or len(entries)>250:
        raise ValueError("Unexpected Scheduled Tasks payload.")
    archive = {r["id"]:r.copy() for r in previous["tasks"]}
    added=changed=0
    for row in entries:
        if not isinstance(row,dict) or not isinstance(row.get("id"),str) or not ID.fullmatch(row["id"]):
            continue
        ident, title = row["id"], row.get("title")
        if not isinstance(title,str) or not 1<=len(title.strip())<=240:
            continue
        old = archive.get(ident,{})
        markets = classify(title)
        if not markets and old.get("title")==title:
            markets=[m for m in old.get("markets",[]) if m in MARKETS]
        if not markets and not old:
            continue
        state = row.get("schedule_status")
        if state not in ("active","paused","finished"):
            state = old.get("state","unknown")
        future = row.get("next_run_time")
        result = old.get("result")
        incoming = row.get("result")
        if isinstance(incoming,dict):
            at=stamp(incoming.get("at"))
            old_at=stamp(result.get("at")) if isinstance(result,dict) else None
            value=incoming.get("text")
            if at and at<=now and (not old_at or at>old_at) and isinstance(value,str) and value.strip():
                result={"text":value[:8000], "at":at.isoformat(),
                        "truncated":incoming.get("truncated") is True or len(value)>8000,
                        "failure":incoming.get("failure") is True}
        safe={"id":ident,"title":title.strip() if markets else old["title"],
              "markets":markets,"state":state,
              "next":future if state=="active" and stamp(future) else None,"result":result}
        if safe!=old:
            added+=not bool(old)
            changed+=bool(old)
            archive[ident]=safe
    return {"checked_at":now.isoformat(timespec="seconds"),"tasks":list(archive.values())}, {"added":added,"updated":changed}


def load(path):
    try:
        fd=os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {"tasks":[]}
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
            raise ValueError("Expected an owner-only regular reminder archive.")
        data=f.read(MAX+1)
    if len(data)>MAX:
        raise ValueError("Archive is too large.")
    return json.loads(data)


def save(path,snapshot):
    data=json.dumps(snapshot,ensure_ascii=False,allow_nan=False).encode()
    if len(data)>MAX:
        raise ValueError("Refusing to truncate the existing archive.")
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".market-reminders-")
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        Path(tmp).unlink(missing_ok=True)


if __name__=="__main__":
    try:
        raw=sys.stdin.buffer.read(MAX+1)
        if not raw or len(raw)>MAX:
            raise ValueError("Input is empty or too large.")
        rows=json.loads(raw)
        from market_analysis_archive import persist
        now=datetime.now(timezone.utc)
        old=load(FILE)
        snapshot,stats=merge(old,rows,now)
        versions=persist(old,snapshot,rows,now,native_receipts=True)
        save(FILE,snapshot)
        reviewed=0
        try:
            from market_report_review import drain_intake
            reviewed=drain_intake()
        except (OSError,ValueError,AttributeError,KeyError,TypeError,sqlite3.Error) as error:
            print("Reminder decision receipt pending: "+type(error).__name__,file=sys.stderr)
        print(json.dumps({**stats,"paper_reviews":reviewed,"archived_versions":versions,"visible":{m:sum(m in row["markets"] for row in snapshot["tasks"]) for m in MARKETS}}))
    except (ValueError,KeyError,OSError,TypeError):
        raise SystemExit("Market reminder archive was not changed: invalid input, archive, or access.")
