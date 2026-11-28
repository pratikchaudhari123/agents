"""Local evaluation history and controlled improvement records."""
import json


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
