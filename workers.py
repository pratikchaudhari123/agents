import sqlite3, threading, time, uuid
from contextlib import closing

class Workers:
    def __init__(self, path, invoke):
        self.path, self.invoke = path, invoke
        self.stop = threading.Event()
        with closing(self.db()) as c, c:
            c.execute("CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, role TEXT, mission TEXT, status TEXT, result TEXT, created REAL)")
            if "kind" not in {row[1] for row in c.execute("pragma table_info(jobs)")}:
                c.execute("alter table jobs add column kind text not null default 'analysis'")
            c.execute("CREATE TABLE IF NOT EXISTS job_retries(parent TEXT PRIMARY KEY, child TEXT UNIQUE NOT NULL)")
    def db(self):
        return sqlite3.connect(self.path, timeout=15)
    def submit(self, role, mission, kind="analysis"):
        if not role.strip() or not mission.strip() or len(mission)>8000:
            raise ValueError("Invalid worker mission")
        ident=uuid.uuid4().hex
        with closing(self.db()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            if c.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]>=20:
                raise RuntimeError("Worker queue full")
            c.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?)",(ident,role[:100],mission,"queued","",time.time(),kind))
        return ident
    def list(self):
        with closing(self.db()) as c:
            return c.execute("SELECT id,role,status,result FROM jobs ORDER BY created DESC LIMIT 30").fetchall()
    def retryable(self):
        with closing(self.db()) as c:
            return [row[0] for row in c.execute("""
                SELECT id FROM jobs WHERE status IN ('failed','interrupted')
                AND kind IN ('analysis','web','research')
                AND id NOT IN (SELECT parent FROM job_retries)
                AND id NOT IN (SELECT child FROM job_retries)
                ORDER BY created DESC LIMIT 30
            """)]

    def retry(self, parent):
        ident = uuid.uuid4().hex
        with closing(self.db()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("""
                SELECT role, mission, kind FROM jobs WHERE id=?
                AND status IN ('failed','interrupted') AND kind IN ('analysis','web','research')
                AND id NOT IN (SELECT parent FROM job_retries)
                AND id NOT IN (SELECT child FROM job_retries)
            """, (parent,)).fetchone()
            if not row:
                raise ValueError("This mission is no longer eligible for a retry.")
            if c.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0] >= 20:
                raise ValueError("The worker queue is full.")
            role, mission, kind = row
            c.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?)",
                      (ident, role, mission, "queued", "", time.time(), kind))
            c.execute("INSERT INTO job_retries VALUES (?,?)", (parent, ident))
        return ident

    def step(self):
        with closing(self.db()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            row=c.execute("SELECT id,role,mission,kind FROM jobs WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
            if not row: return False
            c.execute("UPDATE jobs SET status='running' WHERE id=?",(row[0],))
        try:
            result=self.invoke(row[1],row[2],row[3])
            status="completed"
        except Exception as e:
            result=type(e).__name__
            status="failed"
        with closing(self.db()) as c, c:
            c.execute("UPDATE jobs SET status=?,result=? WHERE id=?",(status,str(result)[:16000],row[0]))
        return True
    def start(self):
        with closing(self.db()) as c, c:
            c.execute("UPDATE jobs SET status='interrupted' WHERE status='running'")
        def loop():
            while not self.stop.is_set():
                try:
                    if not self.step(): self.stop.wait(2)
                except sqlite3.Error:
                    self.stop.wait(5)
        threading.Thread(target=loop,daemon=True,name="jarvis-worker").start()


def task_history(workers_path, codex_path, shared_path, limit=30):
    """Read recent status across existing queues without copying task content."""
    import math
    from pathlib import Path
    limit = max(1, min(int(limit), 50))
    sources = (
        ("background", workers_path, "SELECT id,status,created,'' FROM jobs ORDER BY created DESC LIMIT ?"),
        ("codex", codex_path, "SELECT id,status,created,'' FROM missions ORDER BY created DESC LIMIT ?"),
        ("project_ai", shared_path, """SELECT j.id,j.state,j.created,s.project FROM jobs j
             JOIN shared_jobs s USING(id) WHERE s.project IN ('agents','sandbox')
             ORDER BY j.created DESC LIMIT ?"""),
    )
    result, unavailable = [], []
    for source, filename, sql in sources:
        try:
            db = Path(filename).resolve(strict=True)
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=.2)) as c:
                c.execute("PRAGMA query_only=ON")
                rows = c.execute(sql, (limit,)).fetchall()
        except (OSError, sqlite3.Error):
            unavailable.append(source)
            continue
        for ident, state, created, project in rows:
            if isinstance(created, (int, float)) and math.isfinite(created):
                result.append(dict(id=ident, state=state, created=created, source=source, project=project or "agents"))
    result.sort(key=lambda row:(row["created"],row["source"],row["id"]), reverse=True)
    return {"jobs":result[:limit],"unavailable":unavailable}
