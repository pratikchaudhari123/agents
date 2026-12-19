"""Current, bounded, sanitized Jarvis issue evidence for the dashboard."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.request import Request

from improvement_worker import OPENER, check_health, probe_http

CODES = {
 "Main Jarvis":"main", "Shared webhook":"webhook", "Sandbox frontend":"sandbox_frontend",
 "Sandbox backend":"sandbox_backend", "Sandbox owner gate":"sandbox_auth", "Personal Brain port":"brain",
}

def local_read(path, token):
    req = Request("http://127.0.0.1:8765"+path, headers={"X-Jarvis-Token":token})
    with OPENER.open(req, timeout=3) as response:
        return json.loads(response.read(2_000_000))

SCREENS = (
    ("lead_view","Lead Scout view","/src/views/LeadScoutView.tsx",200,"UI module served; owner login and signed-in results are not tested."),
    ("lead_gate","Lead Scout owner access","/api/lead-scout/",401,"Signed-out lead access was denied; contact records were not opened."),
    ("reports_view","Saved Reports view","/src/views/TradingReportsView.tsx",200,"Historical reports UI module served; private report contents were not read."),
    ("reports_gate","Saved Reports owner access","/api/trading-archive",401,"Signed-out report access was denied; no account data was read."),
)


def screen_checks(probe=probe_http):
    def check(item):
        code,name,path,expected,scope=item
        ok,detail,_=probe(24129,path,expected,None)
        return {"id":code,"title":name,"passed":ok,"scope":scope,
            "evidence":detail if re.fullmatch(r"HTTP [0-9]{3}; expected [0-9]{3}",detail) else "Local check was unavailable."}
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(check,SCREENS))


BROKER_EVIDENCE = {
    "configuration": "The local SmartAPI configuration is incomplete or invalid.",
    "provider_rejected": "Angel One rejected the latest market-data session validation.",
    "connector_unavailable": "The local SmartAPI connector did not validate the market-data session.",
    "sign_in": "Jarvis reports that market-data sign-in is required.",
}


def broker_failure(stream, now_ms):
    receipt=stream.get("broker_check")
    if isinstance(receipt,dict):
        checked=receipt.get("checked_ms")
        if  type(checked) is int and 0<=now_ms-checked<=900000 and receipt.get("state")=="failed":
            return BROKER_EVIDENCE.get(str(receipt.get("reason")))
    return None


def broker_session_verified(stream, now_ms):
    receipt=stream.get("broker_check") or {}
    checked=receipt.get("checked_ms")
    return (stream.get("protocol")=="dual-v1" and stream.get("state") in
            ("idle","preparing","connecting","waiting","receiving","paused") and receipt.get("state")=="verified"
            and type(checked) is int and 0<=now_ms-checked<=900000)


def angel_feed_finding(stream, now_ms):
    """Idle or stale metrics do not prove a previous broker failure recovered."""
    if broker_failure(stream,now_ms):return "failed"
    state=stream.get("state")
    if state=="unavailable" and stream.get("reason")=="Angel One sign-in required.":
        return "failed"
    updated=stream.get("updated_ms")
    markets=stream.get("markets")
    if (stream.get("protocol")=="dual-v1" and state=="receiving" and type(updated) is int
        and 0<=now_ms-updated<=2500 and isinstance(markets,dict)):
        for key in ("nifty","sensex"):
            market=markets.get(key)
            if not isinstance(market,dict) or market.get("state")!="receiving":
                continue
            fresh=market.get("fresh")
            if type(fresh) is int and fresh>0:
                return "verified"
    return "not verified"


def issues_snapshot(health_checks=None):
    def local():
        try:
            with OPENER.open("http://127.0.0.1:8765/",timeout=3) as r:
                token=re.search(r'name="jarvis-token" content="([^"]+)"',r.read(100_000).decode()).group(1)
            stream=local_read("/dashboard/angel-one/live-options/nifty",token)
            status=local_read("/status",token)
            return stream,status
        except (AttributeError, OSError, ValueError):
            return None
    with ThreadPoolExecutor(max_workers=3) as pool:
        screens=pool.submit(screen_checks)
        health=pool.submit(check_health if health_checks is None else lambda: health_checks)
        evidence=pool.submit(local)
        checks=health.result()
        operational=evidence.result()
        scoped=screens.result()
    at=datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows=[]
    def add(code,title,detail,action):
        rows.append(dict(id=code, title=title, evidence=detail, next=action, checked_at=at))
    for c in checks:
        code=CODES.get(c.get("name"))
        if code and c.get("state")=="fail":
            signature=str(c.get("signature",""))
            detail=signature if re.fullmatch(r"HTTP [0-9]{3}; expected [0-9]{3}(; required readiness fields did not match)?",signature) else "Required local health check failed."
            add(code,c["name"],detail,c["action"])
    observed={CODES[c["name"]] for c in checks if c.get("name") in CODES and c.get("state") in ("pass","fail")}
    coverage=[]
    healthy_sandbox=any(c.get("name")=="Sandbox frontend" and c.get("state")=="pass" for c in checks)
    for item in scoped:
        coverage.append(dict(feature=item["title"],state=("Verified read path" if item["passed"] else "Check failed") if healthy_sandbox else "Not verified",
          evidence=item["scope"] if item["passed"] and healthy_sandbox else item["evidence"]))
        if healthy_sandbox:
            observed.add(item["id"])
            if not item["passed"]:
                add(item["id"],item["title"],item["evidence"],
                    "Use the existing Sandbox path and expected owner permissions. Recheck locally; do not bypass sign-in.")
    if operational:
        stream,status=operational
        if isinstance(status.get("registry"),list) and isinstance(status.get("workers"),list):
            completed=[w for w in status["workers"] if isinstance(w,list) and len(w)>=4
                and isinstance(w[1],str) and re.search(r"research|audit",w[1],re.I) and w[2]=="completed" and w[3]]
            registered=[r for r in status["registry"] if isinstance(r,list) and len(r)>0 and r[0]=="research source"]
            observed.add("research_uncited")
            if completed and not registered:
                add("research_uncited","Research citation coverage",
                    "A saved completed research result exists but the source registry has no attached citations.",
                    "Inspect the saved result and add only verified source URLs and dates. Do not infer that a completed job is accurate.")
            coverage.append({"feature":"Research citations","state":"Needs evidence" if completed and not registered else "Read path checked",
                             "evidence":str(len(registered))+" registered sources; accuracy was not independently tested."})
        observed.add("dual_feed")
        now_ms=int(datetime.now(timezone.utc).timestamp()*1000)
        broker=angel_feed_finding(stream,now_ms)
        if broker!="not verified" or broker_session_verified(stream,now_ms):
            observed.add("angel_login")
        coverage.append({"feature":"Angel One read-only market-data feed",
                         "state":"Verified source" if broker=="verified" else "Sign-in required" if broker=="failed" else "Not verified",
                         "evidence":"At least one index reported fresh ticks; inspect per-index coverage." if broker=="verified" else "Authentication recently passed; live ticks are not verified." if broker_session_verified(stream,now_ms) else "An idle, paused, or stale feed does not prove recovery."})
        shared=status.get("market_readiness") or {}
        current=[shared.get(k) or {} for k in ("nifty","sensex")] if isinstance(shared,dict) else []
        shared_login=any(r.get("code")=="sign_in_required" for r in current)
        if broker=="failed" or shared_login:
            observed.add("angel_login")
            detail=next((r["detail"] for r in current if r.get("code")=="sign_in_required"),None)
            add("angel_login","Angel One live feed",detail or broker_failure(stream,now_ms) or BROKER_EVIDENCE["sign_in"],
                    "Open Connected Resources. Retry local sign-in once if prompted; if rejected again, check existing SmartAPI configuration. Never share the PIN or code.")
        for key in ("nifty","sensex"):
            leg=shared.get(key) if isinstance(shared,dict) else None
            if not isinstance(leg,dict) or not leg.get("regular_window"):
                continue
            state=leg.get("code")
            issue_id=key+"_feed_readiness"
            if state=="fresh_quotes":
                observed.add(issue_id)
            elif state in ("subscription_failed","stale_quotes","feed_unverified"):
                observed.add(issue_id)
                add(issue_id,leg["label"]+" feed readiness",leg["detail"],
                    "Check this index's own subscription and exchange timestamp in Live Work. Do not score stale quotes.")
        if stream.get("protocol")!="dual-v1":
            add("dual_feed","NIFTY and SENSEX combined feed","The running dashboard does not yet serve the combined feed protocol.","Activate at an idle restart without disrupting an authenticated broker session.")
        btc=status.get("btc") or {}
        if btc.get("monitoring") in (True,1) and btc.get("error"):
            observed.add("btc_monitor")
            add("btc_monitor","BTC monitoring","The latest BTC market check reports a failure and monitoring is still enabled.","Check the BTC research worker and source status read-only; wait for a successful check.")
        elif btc.get("monitoring") in (True,1) and btc.get("state")=="idle" and not btc.get("error"):
            runs=btc.get("runs") or []
            updated=btc.get("updated")
            if (isinstance(runs,list) and any(isinstance(run,dict) and run.get("state")=="completed" for run in runs[:3])
                and isinstance(updated,(int,float)) and 0<=datetime.now(timezone.utc).timestamp()-updated<=900):
                observed.add("btc_monitor")
    if operational and (status.get("btc") or {}).get("monitoring") in (True,1):
        try:
            from pathlib import Path
            import time
            desk=json.loads((Path(__file__).resolve().parent/"static/btc-desk-summary.json").read_text())
            evidence=desk["analysts"][-1]["evidence"]
            if desk.get("local_only") is True and 0<=time.time()-desk["at"]<=180 and evidence.get("Fresh minute bars") is True:
                observed.add("btc_quote_freshness")
                if evidence.get("Delta ticker verified") is False:
                    add("btc_quote_freshness","BTC quote freshness","Completed BTC candles are fresh, but a recent two-sided quote with an exchange timestamp could not be verified.","Compare local quote receipt time and venue timestamp; do not substitute old quotes.")
        except (OSError,ValueError,KeyError,TypeError,IndexError):
            pass
    market_summary=operational[1].get("market_readiness",{}) if operational else {}
    return {"checked_at":at,"market_readiness":market_summary,"issues":rows,"checks":len(checks),"operational_checked":bool(operational),"observed_ids":sorted(observed),"coverage":coverage}
