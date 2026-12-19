"""Local read dispatch for plain chat. Inputs never become paths, URLs, or commands."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

WRITE = re.compile(r"\b(?:send|post|publish|buy|sell|trade|delete|deploy|edit|modify|change|install|restart|apply|sell|place)\b|पाठव|बदल|ट्रेड|विकत", re.I)
READ = re.compile(r"\b(?:che?ck|cehck|inspect|status|read|review|audit|accuracy|evidence|feed|progress|see|show|agent|health|paper score)\b|तपास|बघ|अचूकता|स्टेटस|स्कोअर", re.I)
BTC = re.compile(r"\b(?:btc|bitcoin)\b|बिटकॉइन|बीटीसी", re.I)
NIFTY = re.compile(r"\bnifty(?:\s*(?:50|fifty))?\b|निफ्टी", re.I)
SOURCE = re.compile(r"\b(?:code(?:base)?|repository|runtime|running services|running process)\b|कोड", re.I)


def select_reads(text):
    if not isinstance(text,str) or not 1<=len(text.strip())<=2500 or WRITE.search(text):
        return ()
    if not READ.search(text):
        return ()
    keys=[]
    if BTC.search(text):
        keys.append("btc")
    if NIFTY.search(text):
        keys.append("nifty")
    if not keys and SOURCE.search(text):
        keys.append("audit")
    return tuple(keys)


def snapshot(root, name):
    paths={"btc_minute":"btc-minute-summary.json","btc_learning":"btc-learning-summary.json"}
    path=Path(root)/"static"/paths[name]
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size>2_000_000:
            return {}
        value=json.loads(path.read_text())
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):
        return {}


def recorded_time(value):
    try:
        if isinstance(value,(int,float)) and not isinstance(value,bool):
            return datetime.fromtimestamp(value,timezone.utc)
        if isinstance(value,str):
            parsed=datetime.fromisoformat(value.replace("Z","+00:00"))
            return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (ValueError,OverflowError,OSError):
        return None
    return None


def stamp(t):
    return t.isoformat() if t is not None else "timestamp unavailable"


def pct(value):
    if type(value) in (int,float) and 0<=value<=1:
        return f"{100*value:.1f}%"
    return "not measured"


def market_lines(reads, *, root, index_status, index_evaluation, now=None):
    now=now or datetime.now(timezone.utc)
    lines=["Market evidence · paper research only"]
    if "btc" in reads:
        minute=snapshot(root,"btc_minute")
        learner=snapshot(root,"btc_learning")
        quality=minute.get("data_quality") or {}
        t=recorded_time(quality.get("last_received_at_utc"))
        fresh=t is not None and 0<=(now-t).total_seconds()<=120 and minute.get("state")=="fresh"
        rows=learner.get("forward_audit") or []
        score=next((r for r in rows if isinstance(r,dict) and r.get("horizon")==1),{})
        lines+=["BTC · existing Delta India paper agent",
                "Feed: "+("fresh" if fresh else "saved/not fresh" if t else "unavailable")+" · "+stamp(t)]
        if type(score.get("scored")) is int and score["scored"]>0:
            lines.append(f'1-minute paper direction: {score["scored"]} matched outcomes · model '
                         +pct((score.get("model") or {}).get("accuracy"))
                         +" · frozen baseline "+pct((score.get("baseline") or {}).get("accuracy")))
        else:
            lines.append("No verified 1-minute forward comparison available.")
    if "nifty" in reads:
        monitor=next((x for x in index_status() if x.get("code")=="nifty"),{})
        q=monitor.get("evidence") or {}
        t=recorded_time(q.get("exchange_time"))
        live=t is not None and q.get("data_state")=="LIVE" and 0<=(now-t).total_seconds()<=120
        e=index_evaluation("nifty") or {}
        lines+=["NIFTY 50 · existing Angel One records",
                "Feed: "+("live" if live else "saved, not live" if t else "unavailable")+" · "+stamp(t)]
        n=e.get("scored")
        if type(n) is int and n>=0:
            lines.append(f"15-minute paper direction: {n} scored · "+(pct(e.get("momentum_accuracy")) if n>0 and e.get("directional",0)>0 else "no scored directional accuracy yet"))
        else:
            lines.append("Paper score unavailable.")
    lines.append("Recorded evidence only. No trade, strategy change, or model request.")
    return lines


def agent_context(kind, *, root, registered_agents=None, now=None):
    """Read only the configured name, registered agents, or saved Docker counts."""
    if kind == "owner":
        path = Path(root) / ".jarvis" / "owner-project-profile.json"
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 64_000:
            return "No verified owner name in the local Jarvis profile."
        row = json.loads(path.read_text())
        name = row.get("name") if isinstance(row, dict) else None
        if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 80
                or not all(c.isalpha() or c in " .-'’" for c in name)):
            return "No verified owner name in the local Jarvis profile."
        return f"Your name is {name.strip()}. Source: local Jarvis owner profile."
    if kind == "agents":
        rows = list(registered_agents or ())
        valid = [(n.strip(), s.strip()) for n, s in rows if isinstance(n,str) and isinstance(s,str)
                 and 0<len(n.strip())<=100 and len(s.strip())<=30 and all(c.isprintable() for c in n+s)]
        if not valid:
            return "No agent entries could be verified in the local Jarvis registry."
        body = "\n".join(f"• {n}: {s}" for n,s in valid[:40])
        return f"Jarvis registry: {len(valid)} registered agents. This is an inventory, not a live code or behavior audit.\n{body}"
    if kind == "docker":
        path = Path(root) / "static" / "docker-data-inventory.json"
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
            return "No verified Docker inventory snapshot is available."
        d = json.loads(path.read_text())
        if (not isinstance(d,dict) or d.get("schema")!="jarvis-docker-data-v1" or d.get("read_only") is not True
                or not isinstance(d.get("containers"),list) or not isinstance(d.get("volumes"),list)):
            return "No verified Docker inventory snapshot is available."
        cd = recorded_time(d.get("captured_ist"))
        now = now or datetime.now(timezone.utc)
        age = (now-cd).total_seconds() if cd else None
        fresh = "recent snapshot" if age is not None and 0 <= age <= 360 else "possibly stale snapshot"
        count = sum(isinstance(c,dict) and c.get("State")=="running" for c in d["containers"])
        return (f"Saved Docker inventory ({fresh}, {stamp(cd)}): "
                f"{count} running / {len(d['containers'])} listed containers, "
                f"{len(d['volumes'])} listed volumes. No database rows were read.")
    raise ValueError("Unsupported local evidence scope.")
