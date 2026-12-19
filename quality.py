"""Local evaluation history and controlled improvement records."""
import json
import re


class Quality:
    def __init__(self, database, now):
        self.database, self.now = database, now

    @staticmethod
    def initialize(conn):
        conn.execute("""CREATE TABLE IF NOT EXISTS quality_runs (
            id INTEGER PRIMARY KEY, created TEXT NOT NULL, trigger TEXT NOT NULL, checks TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS quality_findings (
            code TEXT PRIMARY KEY, reason TEXT NOT NULL, evidence TEXT NOT NULL, occurrences INTEGER NOT NULL,
            first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, state TEXT NOT NULL)""")

        conn.execute("""CREATE TABLE IF NOT EXISTS quality_ipc_receipts (
            run_id INTEGER PRIMARY KEY REFERENCES quality_runs(id), reviewed_at TEXT NOT NULL)""")

    def finding(self, code, reason, evidence):
        with self.database() as conn:
            self.initialize(conn)
            at = self.now()
            conn.execute("""INSERT INTO quality_findings VALUES (?,?,?,1,?,?,'open')
                ON CONFLICT(code) DO UPDATE SET occurrences=occurrences+1,
                evidence=excluded.evidence,last_seen=excluded.last_seen,state='open'""",
                (code, reason, evidence, at, at))

    def verified(self, code, evidence):
        with self.database() as conn:
            self.initialize(conn)
            conn.execute("""UPDATE quality_findings SET state='verified correction', evidence=?, last_seen=?
                WHERE code=? AND state='open'""", (evidence, self.now(), code))

    def record(self, trigger, checks):
        with self.database() as conn:
            self.initialize(conn)
            conn.execute("INSERT INTO quality_runs(created,trigger,checks) VALUES (?,?,?)",
                         (self.now(), trigger, json.dumps(checks)))
        return checks

    def record_sandbox_verification(self, job_id, checks):
        """Record one receipt per verified project job; no inference or deployment."""
        if not isinstance(job_id, str) or not re.fullmatch(r'[a-f0-9]{16}', job_id):
            raise ValueError('Invalid Sandbox job ID')
        if (not isinstance(checks, list) or not 1 <= len(checks) <= 8
                or any(not isinstance(check, dict) or check.get('state') != 'pass' for check in checks)):
            raise ValueError('Only passed Sandbox verification checks can be recorded')
        trigger = 'sandbox-plan:' + job_id
        with self.database() as conn:
            self.initialize(conn)
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT id FROM quality_runs WHERE trigger=?', (trigger,)).fetchone()
            if row:
                return row[0]
            return conn.execute('INSERT INTO quality_runs(created,trigger,checks) VALUES (?,?,?)',
                                (self.now(),trigger,json.dumps(checks))).lastrowid

    def snapshot(self):
        with self.database() as conn:
            self.initialize(conn)
            runs = conn.execute("SELECT id,created,trigger,checks FROM quality_runs ORDER BY id DESC LIMIT 12").fetchall()
            findings = conn.execute("""SELECT code,reason,evidence,occurrences,last_seen,state
                FROM quality_findings ORDER BY last_seen DESC LIMIT 20""").fetchall()
        return {
            "runs": [{"id": ident,"at": at,"trigger": trigger,"checks": json.loads(checks)}
                     for ident,at,trigger,checks in runs],
            "findings": [{"code": code,"reason": reason,"evidence": evidence,"count": count,
                           "at": at,"state": state}
                          for code,reason,evidence,count,at,state in findings],
        }

    def ipc_pending(self, limit=12):
        """Expose only quality event metadata to the local IPC supervisor."""
        triggers = ("Scheduled service health", "scheduled local check", "owner dashboard")
        with self.database() as conn:
            self.initialize(conn)
            rows = conn.execute("""
                SELECT r.id,r.created,r.trigger,r.checks
                FROM quality_runs r LEFT JOIN quality_ipc_receipts a ON a.run_id=r.id
                WHERE a.run_id IS NULL AND (r.trigger IN (?,?,?) OR r.trigger LIKE 'sandbox-plan:%')
                ORDER BY r.id DESC LIMIT ?
            """, (*triggers, max(1, min(20, int(limit))))).fetchall()
        events = []
        for ident, at, trigger, payload in rows:
            checks = json.loads(payload)
            events.append({"id":ident,"at":at,"kind":trigger,
                           "failed":sum(c.get("state") == "fail" for c in checks),
                           "passed":sum(c.get("state") == "pass" for c in checks)})
        return events

    def ipc_acknowledge(self, run_id):
        """Record one local IPC review of an existing quality event."""
        if type(run_id) is not int or run_id < 1 or run_id > 9223372036854775807:
            raise ValueError("Invalid quality event ID")
        with self.database() as conn:
            self.initialize(conn)
            row = conn.execute("""SELECT id FROM quality_runs WHERE id=? AND
                (trigger IN ('Scheduled service health','scheduled local check','owner dashboard') OR trigger LIKE 'sandbox-plan:%')""",(run_id,)).fetchone()
            if not row:
                return None
            inserted = conn.execute("INSERT OR IGNORE INTO quality_ipc_receipts VALUES (?,?)",
                                    (run_id,self.now())).rowcount == 1
            at = conn.execute("SELECT reviewed_at FROM quality_ipc_receipts WHERE run_id=?",(run_id,)).fetchone()[0]
        return {"id":run_id,"reviewed_at":at,"new_receipt":inserted}

    def local_health_intents(self):
        """One scoped intent per currently open fixed local probe failure."""
        recipes = {
            "Main Jarvis":"Check the existing dashboard LaunchAgent and loopback response.",
            "Shared webhook":"Check listener health and its local task queue; do not submit jobs.",
            "Sandbox frontend":"Confirm the existing frontend reaches its designated loopback port.",
            "Sandbox backend":"Inspect existing readiness and database links read-only.",
            "Sandbox owner gate":"Review owner authentication; do not bypass or retry to obtain access.",
            "Personal Brain port":"Verify local database availability without reading personal records.",
        }
        with self.database() as conn:
            self.initialize(conn)
            rows = conn.execute("""SELECT code,occurrences,last_seen FROM quality_findings
                    WHERE state='open' AND code LIKE 'scheduled-health:%'
                    ORDER BY last_seen DESC LIMIT 20""").fetchall()
        prefix="scheduled-health:"
        return [{"id":f"{code}:{count}","probe":code[len(prefix):],"last_seen":last_seen,
                 "next_check":recipes[code[len(prefix):]],"authority":"read-only diagnosis only"}
                for code,count,last_seen in rows if code[len(prefix):] in recipes]
