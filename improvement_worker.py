"""Bounded local probes and daily evaluation for the existing Jarvis quality ledger."""
import argparse
import contextlib
from datetime import datetime, timedelta, timezone
import fcntl
import json
from pathlib import Path
import signal
import socket
import sqlite3
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from quality import Quality

HEALTH = "Scheduled service health"
DAILY = "Scheduled daily improvement evaluation"
ROOT = Path(__file__).resolve().parent


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = build_opener(ProxyHandler({}), NoRedirect())

# Only fixed local destinations. These probes never call shared inference endpoints.
HTTP_PROBES = (
    ("Main Jarvis", 8765, "/", 200, None, "Inspect the dashboard supervisor and its local startup log."),
    ("Shared webhook", 8877, "/health", 200, {"status": "ok", "paper_only": True},
     "Inspect the webhook worker and its SQLite job queue."),
    ("Sandbox frontend", 24129, "/", 200, None, "Inspect the existing frontend LaunchAgent."),
    ("Sandbox backend", 4000, "/health/ready", 200, {"ready": True},
     "Inspect backend readiness and the PostgreSQL connections."),
    ("Sandbox owner gate", 24129, "/api/shared-projects/health", 401, None,
     "Review the sandbox proxy and owner authentication before trusting shared access."),
)


def probe_http(port, path, expected, required):
    started = time.monotonic()
    try:
        try:
            response = OPENER.open(f"http://127.0.0.1:{port}{path}", timeout=2)
        except HTTPError as error:
            response = error
        with response:
            detail = f"HTTP {response.status}; expected {expected}"
            passed = response.status == expected
            if passed and required:
                data = json.loads(response.read(8192))
                passed = isinstance(data, dict) and all(data.get(key) == value for key, value in required.items())
                if not passed:
                    detail += "; required readiness fields did not match"
    except (OSError, URLError, ValueError) as error:
        passed, detail = False, type(error).__name__
    return passed, detail, round((time.monotonic() - started) * 1000)


def check_health():
    checks = []
    for name, port, path, expected, required, action in HTTP_PROBES:
        passed, detail, elapsed = probe_http(port, path, expected, required)
        checks.append({"name": name, "state": "pass" if passed else "fail", "elapsed_ms": elapsed,
                       "signature": detail, "evidence": f"{detail} · {elapsed} ms",
                       "action": action})
    try:
        with socket.create_connection(("127.0.0.1", 55439), timeout=2):
            pass
        state, detail = "pass", "Local Brain database port accepted a connection; authentication and retrieval are separate checks."
    except OSError as error:
        state, detail = "fail", f"Local Brain database port unavailable ({type(error).__name__})."
    checks.append({"name": "Personal Brain port", "state": state, "signature": detail, "evidence": detail,
                   "action": "Inspect the existing Personal Brain PostgreSQL container and port mapping."})
    return checks


def evaluate_window(conn, lower):
    rows = conn.execute("SELECT checks FROM quality_runs WHERE trigger=? AND created>=? ORDER BY id DESC LIMIT 300",
                        (HEALTH, lower)).fetchall()
    checks = [check for (raw,) in rows for check in json.loads(raw) if check["state"] in ("pass", "fail")]
    failures = sum(check["state"] == "fail" for check in checks)
    samples = len(checks)
    checkpoint_times = [datetime.fromisoformat(created) for created, in conn.execute(
        "SELECT created FROM quality_runs WHERE trigger=? AND created>=?",
        (HEALTH, lower))]
    checkpoint_times.sort()
    gaps = [(b - a).total_seconds() for a, b in zip(checkpoint_times, checkpoint_times[1:])]
    missed = sum(gap > 900 for gap in gaps)
    longest = max(gaps, default=0)
    coverage_state = "unmeasured" if len(checkpoint_times) < 2 else "gap" if missed else "observed"
    coverage_evidence = (
        "Fewer than two recorded checkpoints; monitoring coverage is unknown."
        if len(checkpoint_times) < 2 else
        f"{missed} gaps longer than 15 minutes; longest gap {longest / 60:.0f} minutes. Missing evidence does not prove downtime."
    )
    return [
        {"name": "Monitoring coverage", "state": "observed",
         "evidence": f"{coverage_state}: {coverage_evidence}"},
        {"name": "Observed local service availability", "state": "observed",
         "evidence": f"{samples - failures}/{samples} checks passed across {len(rows)} scheduler runs. This is service availability."},
        {"name": "Factual and memory accuracy", "state": "unmeasured",
         "evidence": "Requires an independently scored task set with expected answers."},
        {"name": "Model and deployment usage", "state": "observed",
         "evidence": "Health checks use no model. Any separately armed Sandbox trial has its own ledger. No automatic production deployment."},
    ]


def checked_health(pause_path, *, probe=None, repeat=None, attempts=2):
    """Recheck at most two failed fixed ports; never retry the owner auth gate."""
    probe = check_health if probe is None else probe
    repeat = probe_http if repeat is None else repeat
    checks = [dict(check) for check in probe()]
    if Path(pause_path).exists():
        return checks
    safe = {item[0]: item for item in HTTP_PROBES if item[0] != "Sandbox owner gate"}
    pending = [check for check in checks if check["state"]=="fail" and check["name"] in safe]
    for check in pending[:max(0,min(2,int(attempts)))]:
        _,port,path,expected,required,_ = safe[check["name"]]
        passed,detail,elapsed = repeat(port,path,expected,required)
        check["second_probe"] = "pass" if passed else "fail"
        if passed:
            check.update(state="pass",signature=detail,elapsed_ms=elapsed,
                         evidence=f"Transient failure; confirmed healthy on second local probe · {elapsed} ms")
    return checks


def run(database, interval=300, probe=None, clock=lambda: datetime.now(timezone.utc)):
    database = Path(database)
    if not database.is_file():
        raise FileNotFoundError(database)
    lock = database.with_name("scheduled-improvement.lock")
    with lock.open("a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "already running"
        with contextlib.closing(sqlite3.connect(database, timeout=3)) as conn:
            Quality.initialize(conn)
            previous = conn.execute("SELECT created,checks FROM quality_runs WHERE trigger=? ORDER BY id DESC LIMIT 1",
                                    (HEALTH,)).fetchone()
            now = clock()
            if previous and 0 <= (now - datetime.fromisoformat(previous[0])).total_seconds() < interval - 5:
                return "recent checkpoint"
            checks = checked_health(database.with_name("intelligence.pause")) if probe is None else probe()
            previous_checks = {item["name"]: item for item in json.loads(previous[1])} if previous else {}
            quality = Quality(lambda: contextlib.nullcontext(conn), lambda: now.isoformat())
            with conn:
                for check in checks:
                    name, state = check["name"], check["state"]
                    code = "scheduled-health:" + name
                    prior = previous_checks.get(name, {})
                    if state == "fail" and (prior.get("state"), prior.get("signature")) != (state, check["signature"]):
                        quality.finding(code, name + " failed a scheduled check",
                                        check["evidence"] + ". Investigation: " + check["action"])
                    elif state == "pass" and prior.get("state") == "fail":
                        conn.execute("""UPDATE quality_findings SET state='recovered',evidence=?,last_seen=?
                                        WHERE code=? AND state='open'""",
                                     ("Service passed again. " + check["evidence"], now.isoformat(), code))
                last_daily = conn.execute("SELECT created,checks FROM quality_runs WHERE trigger=? ORDER BY id DESC LIMIT 1",
                                          (DAILY,)).fetchone()
                if last_daily and 0 <= (now - datetime.fromisoformat(last_daily[0])).total_seconds() < 86400:
                    checks.append({"name": "Last daily evaluation", "state": "observed",
                                   "evidence": last_daily[0] + " · " + json.loads(last_daily[1])[0]["evidence"]})
                quality.record(HEALTH, checks)
                if not last_daily or not 0 <= (now - datetime.fromisoformat(last_daily[0])).total_seconds() < 86400:
                    quality.record(DAILY, evaluate_window(conn, (now - timedelta(days=1)).isoformat()))
            # Reuse the existing scheduled ledger and Codex intake. The first
            # observation only records evidence; a matching later tick is needed
            # before an investigation can be queued. No patch is applied here.
            if probe is None and not database.with_name("intelligence.pause").exists():
                import os
                from improvement_intake import SCHEDULED, collect, enqueue_confirmed, prior_scheduled_checks
                from codex_missions import CodexMissions
                prior = prior_scheduled_checks(conn, now)
                observed = []
                def record_probe(name, passed, evidence):
                    observed.append({"name": name,
                                     "state": "observed" if passed is None else "pass" if passed else "fail",
                                     "evidence": evidence})
                failures = collect(record_probe)
                quality.record(SCHEDULED, observed)
                conn.commit()
                if os.getenv("JARVIS_LOCAL_ONLY") != "1":
                    codex = CodexMissions(database.parent, ROOT, lambda _query: [])
                    enqueue_confirmed(failures, prior, codex, enabled=True,
                                      paused=lambda: database.with_name("intelligence.pause").exists())
            # Isolated one-shot pilot, never active for test probes or when no owner approval is stored.
            if probe is None:
                from mission_layer import agenda_tick
                agenda_tick(conn, database, now)
                try:
                    from issue_found import issues_snapshot
                    from tech_issue_agent import local_tick
                    local_tick(issues_snapshot(checks), database)
                except (OSError, ValueError, sqlite3.Error):
                    quality.record("Tech Agent", [{"name":"Issue recheck", "state":"fail",
                                                   "evidence":"Local Tech Agent check unavailable; no repair was applied."}])
                    conn.commit()
                from sandbox_theme_trial import ACTIVE, advance, read_state
                trial = read_state(conn)
                if trial and trial.get("status") in ACTIVE and not database.with_name("intelligence.pause").exists():
                    updated = advance(conn, database, now)
                    if updated:
                        quality.record("Scheduled Sandbox improvement", [
                            {"name": "Sandbox theme storage", "state": "observed",
                             "evidence": updated.get("status", "") + ": " + updated.get("result", "")}
                        ])
                        conn.commit()
    return "recorded"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=ROOT / ".jarvis/chat.db")
    args = parser.parse_args()

    def deadline(_number, _frame):
        raise SystemExit("Scheduled improvement worker exceeded its 30-second deadline.")

    signal.signal(signal.SIGALRM, deadline)
    signal.alarm(30)
    try:
        print(run(args.database), flush=True)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Scheduled improvement worker stopped: {type(error).__name__}\n")
    finally:
        signal.alarm(0)
