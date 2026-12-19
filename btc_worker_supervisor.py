"""Launchd-friendly supervisor for the read-only BTC feed and local learner."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parent
ML_PYTHON = ROOT / ".jarvis/btc-ml-env/bin/python"
POLL_SECONDS = 2
MAX_RESTART_DELAY = 300


def build_commands(root, database, supervisor_pid, system_python=sys.executable, ml_python=ML_PYTHON,
                   *, openai_enabled=False, app_python=None):
    root = Path(root).resolve()
    database = Path(database).resolve()
    commands = {
        "market_stream": [system_python, str(root / "btc_market_stream.py"), "--database", str(database)],
        "minute_candles": [system_python, str(root / "btc_minute.py"), "--follow", str(supervisor_pid)],
        "paper_learning": [str(ml_python), str(root / "btc_learning.py"), "--follow", str(supervisor_pid)],
    }
    if openai_enabled:
        app_python = os.path.abspath(app_python or root / ".jarvis/app-env/bin/python")
        commands["openai_research"] = [app_python, str(root / "btc_ai.py"),
            "--follow", str(supervisor_pid), "--external-learning-supervisor"]
    return commands


def next_restart_delay(previous):
    return min(MAX_RESTART_DELAY, max(2, int(previous) * 2))


def _monitoring_enabled(database):
    path = Path(database).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
        row = conn.execute("SELECT monitoring FROM btc_specialist WHERE id=1").fetchone()
    return bool(row and row[0])


def _health(database, state, children, restarts, error=None):
    child_state = {name: ("running" if proc and proc.poll() is None else "stopped")
                   for name, proc in children.items()}
    for attempt in range(3):
        try:
            with closing(sqlite3.connect(database, timeout=0.5)) as conn, conn:
                conn.execute("""CREATE TABLE IF NOT EXISTS btc_worker_supervisor_health(
                    id INTEGER PRIMARY KEY CHECK(id=1), pid INTEGER NOT NULL, state TEXT NOT NULL,
                    updated_at_utc REAL NOT NULL, children_json TEXT NOT NULL,
                    restart_counts_json TEXT NOT NULL, last_error TEXT)""")
                conn.execute("""INSERT INTO btc_worker_supervisor_health
                    (id,pid,state,updated_at_utc,children_json,restart_counts_json,last_error)
                    VALUES (1,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                    pid=excluded.pid,state=excluded.state,updated_at_utc=excluded.updated_at_utc,
                    children_json=excluded.children_json,restart_counts_json=excluded.restart_counts_json,
                    last_error=excluded.last_error""",
                    (os.getpid(), state, time.time(), json.dumps(child_state, sort_keys=True),
                     json.dumps(restarts, sort_keys=True), error))
            return True
        except sqlite3.OperationalError as exception:
            if "locked" not in str(exception).lower() or attempt == 2:
                return False
            time.sleep(0.1 * (attempt + 1))
    return False


def _stop_children(children):
    for process in children.values():
        if not process or process.poll() is not None:
            continue
        try:
            process.send_signal(signal.SIGINT)
            process.wait(timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            process.terminate()
            try:
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                process.kill()
                process.wait()


def run(database, *, root=ROOT, system_python=sys.executable, ml_python=ML_PYTHON,
        app_python=None, openai_enabled=None, stop=None, popen=subprocess.Popen,
        sleep_seconds=POLL_SECONDS):
    database = Path(database).expanduser().resolve()
    if not database.is_file():
        raise FileNotFoundError("BTC supervisor refuses to initialize a missing Jarvis database")
    stop = stop or threading.Event()
    lock_path = database.parent / "btc-worker-supervisor.lock"
    # Old LaunchAgents can still advertise JARVIS_BTC_OPENAI_ENABLED=1. Never
    # spawn the paid research child; keep market ingestion and learning running.
    commands = build_commands(root, database, os.getpid(), system_python, ml_python,
                              openai_enabled=False, app_python=app_python)
    children = {name: None for name in commands}
    next_attempt = {name: 0.0 for name in commands}
    delays = {name: 2 for name in commands}
    started_at = {}
    restarts = {name: 0 for name in commands}
    last_error = None
    monitoring_enabled = False
    last_health_write = 0.0
    last_health_signature = None
    last_health_warning = 0.0
    with lock_path.open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "already_running"
        try:
            while not stop.is_set():
                try:
                    monitoring_enabled = _monitoring_enabled(database)
                    if last_error and last_error.startswith("monitoring state read deferred"):
                        last_error = None
                except sqlite3.OperationalError as error:
                    last_error = "monitoring state read deferred: " + ("database locked" if "locked" in str(error).lower() else type(error).__name__)
                enabled = monitoring_enabled
                now = time.monotonic()
                if not enabled:
                    _stop_children(children)
                    children = {name: None for name in commands}
                    state = "paused"
                else:
                    for name, command in commands.items():
                        process = children[name]
                        if process is not None and process.poll() is None:
                            if now - started_at[name] >= 60:
                                delays[name] = 2
                            continue
                        if process is not None:
                            restarts[name] += 1
                            last_error = f"{name} exited with status {process.returncode}"
                            children[name] = None
                            next_attempt[name] = now + delays[name]
                            delays[name] = next_restart_delay(delays[name])
                        if now < next_attempt[name]:
                            continue
                        try:
                            children[name] = popen(command, cwd=str(root), stdin=subprocess.DEVNULL)
                            started_at[name] = now
                            if last_error and last_error.startswith((f"{name} exited with status",
                                                                     f"{name} spawn failed:")):
                                last_error = None
                        except OSError as error:
                            last_error = f"{name} spawn failed: {type(error).__name__}"
                            next_attempt[name] = now + delays[name]
                            delays[name] = next_restart_delay(delays[name])
                    state = "running" if all(children.values()) else "degraded"
                child_state = {name: ("running" if proc and proc.poll() is None else "stopped")
                               for name, proc in children.items()}
                signature = (state, tuple(sorted(child_state.items())), tuple(sorted(restarts.items())), last_error)
                if signature != last_health_signature or time.monotonic() - last_health_write >= 10:
                    if _health(database, state, children, restarts, last_error):
                        last_health_signature = signature
                        last_health_write = time.monotonic()
                    elif time.monotonic() - last_health_warning >= 30:
                        print("BTC supervisor health write deferred during database contention", file=sys.stderr, flush=True)
                        last_health_warning = time.monotonic()
                stop.wait(sleep_seconds)
        finally:
            _stop_children(children)
            _health(database, "stopped", children, restarts, last_error)
    return "stopped"


def main():
    parser = argparse.ArgumentParser(description="Supervise the BTC feed and local learner; paid research is disabled.")
    parser.add_argument("--database", default=str(ROOT / ".jarvis/specialists.db"))
    args = parser.parse_args()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    run(args.database, stop=stop)


if __name__ == "__main__":
    main()
