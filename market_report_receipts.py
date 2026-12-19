"""Canonical receipt metadata; no report text, credentials or outbound requests."""
from datetime import datetime,timezone
import sqlite3
from contextlib import closing
TASKS={"6b0dd9f5b36c8191bebf9735055f62f9","6b0dda67b59481919a268d69c2c81e05"}
SCHEMA="""
CREATE TABLE IF NOT EXISTS market_report_intake(
 report_id TEXT PRIMARY KEY, imported_ms INTEGER NOT NULL, origin TEXT NOT NULL,
 historical_read_ms INTEGER,
 CHECK(origin IN ('native','verified historical receipt')));
CREATE TRIGGER IF NOT EXISTS radar_intake_no_update BEFORE UPDATE ON market_report_intake
 BEGIN SELECT RAISE(ABORT,'canonical receipt immutable'); END;
CREATE TRIGGER IF NOT EXISTS radar_intake_no_delete BEFORE DELETE ON market_report_intake
 BEGIN SELECT RAISE(ABORT,'canonical receipt immutable'); END;
"""
def schema(db):
 for statement in (
 "CREATE TABLE IF NOT EXISTS market_report_intake(report_id TEXT PRIMARY KEY, imported_ms INTEGER NOT NULL, origin TEXT NOT NULL CHECK(origin IN ('native','verified historical receipt')), historical_read_ms INTEGER)",
 "CREATE TRIGGER IF NOT EXISTS radar_intake_no_update BEFORE UPDATE ON market_report_intake BEGIN SELECT RAISE(ABORT,'canonical receipt immutable'); END",
 "CREATE TRIGGER IF NOT EXISTS radar_intake_no_delete BEFORE DELETE ON market_report_intake BEGIN SELECT RAISE(ABORT,'canonical receipt immutable'); END"):
  db.execute(statement)
def accept(db,report_id,task,published_ms,imported_ms):
 if task not in TASKS or imported_ms<published_ms:return 0
 return db.execute("INSERT OR IGNORE INTO market_report_intake VALUES(?,?,'native',NULL)",(report_id,imported_ms)).rowcount
def pending(path):
 with closing(sqlite3.connect(path,timeout=4)) as db:
  db.row_factory=sqlite3.Row
  schema(db)
  db.execute("CREATE TABLE IF NOT EXISTS market_report_reviews(report_id TEXT NOT NULL, market TEXT NOT NULL, payload TEXT NOT NULL, imported_ms INTEGER NOT NULL, PRIMARY KEY(report_id,market))")
  return db.execute("""SELECT a.id,a.task,a.asof,a.text,r.imported_ms FROM market_report_intake r
   JOIN market_analysis_archive a ON a.id=r.report_id WHERE r.origin='native' AND a.partial=0 AND a.failure=0
   AND EXISTS (SELECT 1 FROM json_each(a.markets) m WHERE m.value IN ('nifty','sensex')
   AND NOT EXISTS (SELECT 1 FROM market_report_reviews w WHERE w.report_id=a.id AND w.market=m.value))
   ORDER BY r.imported_ms LIMIT 12""").fetchall()
def receipts(db):
 if not db.execute("SELECT 1 FROM sqlite_master WHERE name='market_report_intake'").fetchone():return []
 return [dict(report_id=i,published_ms=int(datetime.fromisoformat(a).timestamp()*1000),
              imported_ms=t,read_ms=read,origin=origin)
         for i,a,t,read,origin in db.execute("""SELECT a.id,a.asof,r.imported_ms,r.historical_read_ms,r.origin
              FROM market_report_intake r JOIN market_analysis_archive a ON a.id=r.report_id
              ORDER BY r.imported_ms DESC LIMIT 30""").fetchall()]
