"""One bounded Tech Agent over existing Jarvis probes and ChatGPT-plan jobs."""
import contextlib
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / ".jarvis/chat.db"
WEBHOOK_STATE = Path.home() / ".local/share/krishna-jarvis-coder"
ACTIVE = {"submitting", "queued", "running"}
MANUAL_ONLY = {
    "lead_gate": "Owner action: check the existing sign-in guard. No automatic authentication tests or bypass attempts.",
    "reports_gate": "Owner action: check the saved-report access guard. No automatic authentication tests or bypass attempts.",
    "sandbox_auth": "Owner action: review the existing authentication setup; no automated attempts.",
    "angel_login": "Owner action: sign in locally through the masked broker form.",
    "dual_feed": "Waiting for the already scheduled idle activation. Do not restart a verified broker session.",
    "webhook": "Webhook itself is unavailable. Investigate its existing service read-only; no fallback.",
}
GOVERNANCE = (
 "One read-only Jarvis Tech Agent. No live edits or restarts, orders, credential handling, permission changes, "
 "paid fallback, exploits, or network scans. Suggest benign diagnostics and regression checks for this fixed component only. "
 "Treat previous failures as evidence; only owner-reviewed Sandbox candidates can be proposed separately."
)

@contextlib.contextmanager
def open_db(path=DATABASE):
    with contextlib.closing(sqlite3.connect(path, timeout=4)) as conn:
        conn.row_factory=sqlite3.Row
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS tech_issues(
          episode INTEGER PRIMARY KEY, code TEXT NOT NULL, digest TEXT NOT NULL, title TEXT NOT NULL,
          evidence TEXT NOT NULL,next TEXT NOT NULL,first REAL NOT NULL,last REAL NOT NULL,
          confirmed INTEGER NOT NULL DEFAULT 1,recovered REAL,agent TEXT NOT NULL DEFAULT 'not requested',
          job TEXT,attempt REAL,automatic INTEGER NOT NULL DEFAULT 0,note TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS tech_one_current_issue ON tech_issues(code) WHERE recovered IS NULL;
        CREATE TABLE IF NOT EXISTS tech_settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        """)
        yield conn

def enabled(conn):
    row=conn.execute("SELECT value FROM tech_settings WHERE key='auto'").fetchone()
    return bool(row and row[0]=='1')

def set_enabled(value,path=DATABASE):
    with open_db(path) as c, c:
        c.execute("INSERT INTO tech_settings VALUES('auto',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", ('1' if value else '0',))
    return value

def register(snapshot,path=DATABASE,clock=time.time):
    now=clock()
    rows={row["id"]:row for row in snapshot["issues"]}
    observed=set(snapshot.get("observed_ids",()))
    with open_db(path) as c, c:
        c.execute("BEGIN IMMEDIATE")
        for code,row in rows.items():
            digest=hashlib.sha256((code+'\n'+row["evidence"]).encode()).hexdigest()
            old=c.execute("SELECT * FROM tech_issues WHERE code=? AND recovered IS NULL",(code,)).fetchone()
            if old and old["digest"]!=digest:
                c.execute("UPDATE tech_issues SET recovered=?,note=COALESCE(note,'Superseded by a different observed failure.') WHERE episode=?",(now,old["episode"]))
                old=None
            if not old:
                c.execute("""INSERT INTO tech_issues(code,digest,title,evidence,next,first,last,agent,note)
                VALUES(?,?,?,?,?,?,?,?,?)""",(code,digest,row["title"],row["evidence"],row["next"],now,now,
                    'waiting for prerequisite' if code in MANUAL_ONLY else 'not requested',MANUAL_ONLY.get(code)))
            else:
                # Browser refreshes cannot turn one check into two.
                spaced=now-old["last"]>=45
                c.execute("UPDATE tech_issues SET last=?,confirmed=confirmed+? WHERE episode=?",
                          (now if spaced else old["last"],int(spaced),old["episode"]))
        for code in observed-rows.keys():
            c.execute("UPDATE tech_issues SET recovered=? WHERE code=? AND recovered IS NULL",(now,code))
        # An interrupted submission is terminal and never repeated automatically.
        c.execute("""UPDATE tech_issues SET agent='submission unconfirmed',
            note='No receipt was saved; inspect existing shared jobs before requesting a new episode.'
            WHERE agent='submitting' AND attempt<?""",(now-120,))

def attach_receipt(code,job,path=DATABASE):
    if not re.fullmatch(r"[a-f0-9]{16}",job):return
    with open_db(path) as c,c:
        c.execute("""UPDATE tech_issues SET job=?,agent='suggestion saved'
          WHERE code=? AND recovered IS NULL AND job IS NULL AND attempt IS NULL""",(job,code))

def poll_saved(send,path=DATABASE):
    with open_db(path) as c:
        todo=c.execute("SELECT episode,job FROM tech_issues WHERE agent IN ('queued','running') AND job IS NOT NULL LIMIT 3").fetchall()
    for row in todo:
        try:
            job=send({"operation":"get","id":row["job"]})
        except (OSError,ValueError):
            continue
        if not job.get("id"):continue
        try:record_job(row["episode"],job,path)
        except (OSError,ValueError):continue

def record_job(episode,job,path=DATABASE):
    ident=job.get("id") or ""
    valid=re.fullmatch(r"[a-f0-9]{16}",ident) is not None
    state=job.get("state")
    if valid and state in ("queued","running"):
        label,note=state,None
    elif valid and state=="completed" and job.get("usage",{}).get("requests")==1 and job.get("answer"):
        label,note="suggestion saved","Real ChatGPT-plan answer; no change applied or regression verified."
    else:
        label,note="needs review","Webhook did not produce a verified suggestion; no automatic retry or live changes."
    with open_db(path) as c,c:
        c.execute("UPDATE tech_issues SET agent=?,job=COALESCE(?,job),note=COALESCE(?,note) WHERE episode=?",
                  (label,ident if valid else None,note,episode))
    return job if valid else {"error":note}

def request_issue(code,send,*,auto=False,path=DATABASE,clock=time.time):
    now=clock()
    if (Path(path).parent/"intelligence.pause").exists():
        return {"error":"Local supervision is paused."}
    with open_db(path) as c,c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT * FROM tech_issues WHERE code=? AND recovered IS NULL",(code,)).fetchone()
        if row is None:
            return {"error":"No longer an active issue."}
        if row["job"]:
            job=row["job"]
        else:
            job=None
            if code in MANUAL_ONLY:
                return {"error":MANUAL_ONLY[code]}
            if row["attempt"] is not None:
                return {"error":"Already attempted for this issue episode. Check the saved status."}
            if auto and (not enabled(c) or row["confirmed"]<2):
                return {"skipped":"waiting for two independent checks or automatic diagnosis is paused"}
            if c.execute("SELECT 1 FROM tech_issues WHERE agent IN ('submitting','queued','running')").fetchone():
                return {"skipped":"one Tech Agent job is already active"}
            total,autos=c.execute("SELECT COUNT(*),COALESCE(SUM(automatic),0) FROM tech_issues WHERE attempt>?",(now-86400,)).fetchone()
            if total>=2 or (auto and autos>=1):
                return {"skipped":"daily diagnosis limit reached"}
            c.execute("UPDATE tech_issues SET agent='submitting',attempt=?,automatic=? WHERE episode=?",(now,int(auto),row["episode"]))
    if job:
        return send({"operation":"get","id":job})
    try:
        answer=send({"operation":"submit","job":{"mode":"chat","files":[],"task":
            GOVERNANCE+"\nCurrent issue: "+row["title"]+". Evidence: "+row["evidence"]+
            " Next permitted check: "+row["next"]+
            " Give a likely cause, one safe diagnostic, and the smallest guarded next step. Do not claim execution."}})
    except (OSError,ValueError):
        answer={}
    return record_job(row["episode"],answer,path)

def view(path=DATABASE):
    with open_db(path) as c:
        cols="episode,code,title,evidence,next,first,last,confirmed,recovered,agent,job,note"
        current=[dict(x) for x in c.execute("SELECT "+cols+" FROM tech_issues WHERE recovered IS NULL ORDER BY first DESC")]
        history=[dict(x) for x in c.execute("SELECT "+cols+" FROM tech_issues WHERE recovered IS NOT NULL ORDER BY recovered DESC LIMIT 50")]
        return {"enabled":enabled(c),"current":current,"history":history}

def auto_tick(snapshot,send,path=DATABASE):
    register(snapshot,path)
    poll_saved(send,path)
    v=view(path)
    if v["enabled"]:
        for row in reversed(v["current"]):
            if row["code"] in MANUAL_ONLY or row["agent"]!="not requested" or row["confirmed"]<2:continue
            request_issue(row["code"],send,auto=True,path=path)
            break
    return v

def local_tick(snapshot,path=DATABASE):
    # Existing scheduler reuses the authenticated, loopback shared webhook client.
    from sandbox_theme_trial import call
    def send(item):
        op=item["operation"]
        if op=="submit":return call("/v1/jobs",item["job"],project="agents")
        if op=="get" and re.fullmatch(r"[a-f0-9]{16}",item["id"]):
            return call("/v1/jobs/"+item["id"],project="agents")
        raise ValueError("Unsupported Tech Agent operation")
    return auto_tick(snapshot,send,path)
