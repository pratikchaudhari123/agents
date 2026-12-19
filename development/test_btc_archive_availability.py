import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from contextlib import ExitStack, closing
from unittest.mock import patch

import btc_learning as learner


class HistoricalArchiveAvailabilityTests(unittest.TestCase):
    def test_dataless_database_and_sidecars_never_opened(self):
        path = Path("/fixture/history.sqlite")
        for suffix in ("", "-wal", "-shm"):
            with self.subTest(suffix=suffix), patch.object(Path, "stat", autospec=True) as metadata:
                metadata.side_effect = lambda name: SimpleNamespace(st_flags=0x40000000 if str(name) == str(path) + suffix else 0)
                self.assertIn("not downloaded", learner.archive_locality(path, platform="darwin"))
        with patch.object(learner, "archive_locality", return_value="archive offline"):
            with self.assertRaises(learner.HistoricalArchiveUnavailable) as caught:
                learner.read_archive(path, connect=lambda *_a, **_k: self.fail("opened offline archive"))
        self.assertEqual(caught.exception.report["attempts"], 0)

    def test_operational_io_reconnects_but_persistent_error_is_bounded(self):
        path = Path("/fixture/history.sqlite")
        error = sqlite3.OperationalError("never logged")
        error.sqlite_errorcode, error.sqlite_errorname = getattr(sqlite3, "SQLITE_IOERR_READ", 266), "SQLITE_IOERR_READ"
        expected = [(60, 1, 2, 1, 2, 5)]
        conn = SimpleNamespace(execute=lambda _sql: SimpleNamespace(fetchall=lambda: expected), close=lambda: None)
        with patch.object(learner, "archive_locality", return_value=None):
            for effects, ok in [([error, conn], True), ([error, error, error], False)]:
                delays = []
                with patch.object(sqlite3, "connect", side_effect=effects) as connect:
                    if ok:
                        self.assertEqual(learner.read_archive(path, sleep=delays.append), expected)
                        self.assertEqual(delays, [.25])
                    else:
                        with self.assertRaises(learner.HistoricalArchiveUnavailable) as caught:
                            learner.read_archive(path, sleep=delays.append)
                        self.assertEqual(caught.exception.report["sqlite_name"], "SQLITE_IOERR_READ")
                        self.assertEqual(delays, [.25, .5])
                    self.assertEqual(connect.call_count, len(effects))

    def test_local_snapshot_is_preferred_and_must_match_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "market.sqlite3"
            with closing(sqlite3.connect(p)) as c, c:
                c.execute("CREATE TABLE candles(time INTEGER,open REAL,high REAL,low REAL,close REAL,volume REAL,symbol TEXT,resolution TEXT)")
                c.execute("INSERT INTO candles VALUES (60,1,2,1,2,5,'BTCUSD','1m')")
            rows = [(60,1.,2.,1.,2.,5.)]
            m = dict(schema=1, instrument="BTCUSD", resolution="1m", rows=1, first_epoch_utc=60,
                     last_epoch_utc=60, sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
                     contents_sha256=hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest())
            path = p.with_name("manifest.json")
            path.write_text(json.dumps(m))
            with patch.object(learner, "LOCAL_HISTORY", p):
                self.assertEqual(learner.archive_source(), p)
                self.assertEqual(learner.read_archive(p), rows)
                m["rows"] = 2
                path.write_text(json.dumps(m))
                with self.assertRaisesRegex(learner.HistoricalArchiveUnavailable, "contents did not verify"):
                    learner.read_archive(p)
                m["sha256"] = "0" * 64
                path.write_text(json.dumps(m))
                with self.assertRaisesRegex(learner.HistoricalArchiveUnavailable, "snapshot did not verify"):
                    learner.read_archive(p)

    def test_offline_archive_keeps_live_scoring_without_new_training(self):
        with closing(sqlite3.connect(":memory:")) as conn, ExitStack() as stack:
            learner.journal(conn)
            conn.execute("INSERT INTO btc_learning_runs VALUES ('existing',1,0,0,'shadow testing','{}','{}')")
            conn.commit()
            bars = [(60, 1, 2, 1, 2, 5)]
            stack.enter_context(patch.object(learner, "bars",
                 side_effect=[bars, learner.HistoricalArchiveUnavailable("fixture cloud placeholder")]))
            stubs = {n: stack.enter_context(patch.object(learner, n)) for n in (
                "score", "forward", "review_feedback", "autonomous_step", "strategy_step", "publish")}
            for module, names in ((learner.lead, ("execute_next","forward_followup","abstention_step")),
                                  (learner.paper_ledger, ("consolidate","publish"))):
                for name in names:
                    stack.enter_context(patch.object(module, name, return_value=0))
            report = learner.cycle(conn, force=True)
            stubs["score"].assert_called_once_with(conn, bars)
            stubs["forward"].assert_called_once()
            self.assertEqual(conn.execute("SELECT id FROM btc_learning_runs").fetchall(), [("existing",)])
            self.assertEqual(report["reason"], "fixture cloud placeholder")
            self.assertEqual(stubs["publish"].call_args.kwargs["storage"], report)


if __name__ == "__main__":
    unittest.main()
