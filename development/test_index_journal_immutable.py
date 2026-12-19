import sqlite3
import unittest

from index_options import IndexOptions


class IssuedIndexRowsTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('PRAGMA recursive_triggers=OFF')
        IndexOptions.schema(self.db)
        self.db.executemany("""INSERT INTO index_paper_forecasts
            (code,expiry,session_date,issued_at,target_at,initial_spot,momentum_p,reversal_p)
            VALUES (?, 'test', '2026-12-01', 1000, 1900, 100, .55, .45)""",
            [('nifty',), ('sensex',)])
        self.db.execute("INSERT INTO index_paper_premium_samples VALUES ('nifty','test',1000,100,7,8)")
        IndexOptions.schema(self.db)

    def test_issue_fields_and_delete_are_guarded_and_replace_cannot_rewrite(self):
        for clause in ("issued_at=1001", "target_at=1901", "initial_spot=2",
                       "momentum_p=.9", "session_date='x'", "expiry='other'"):
            with self.subTest(clause=clause), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("UPDATE index_paper_forecasts SET " + clause + " WHERE code='nifty'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM index_paper_forecasts WHERE code='nifty'")
        self.db.execute("""INSERT OR REPLACE INTO index_paper_forecasts
            (code,expiry,session_date,issued_at,target_at,initial_spot,momentum_p,reversal_p)
            VALUES ('nifty','test','2026-12-01',1000,1900,300,.9,.1)""")
        self.assertEqual(self.db.execute("SELECT initial_spot FROM index_paper_forecasts WHERE code='nifty'").fetchone(), (100,))

    def test_exact_premium_baseline_cannot_be_rewritten(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE index_paper_premium_samples SET ce=99")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("DELETE FROM index_paper_premium_samples")
        self.db.execute("INSERT OR REPLACE INTO index_paper_premium_samples VALUES ('nifty','test',1000,200,90,91)")
        self.assertEqual(self.db.execute("SELECT strike,ce,pe FROM index_paper_premium_samples").fetchone(), (100, 7, 8))

    def test_result_once_and_missing_outcomes_remain_terminal(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE index_paper_forecasts SET outcome=1 WHERE code='nifty'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("""UPDATE index_paper_forecasts SET state='scored', outcome=1,
                outcome_at=1800,outcome_spot=102 WHERE code='nifty'""")
        self.db.execute("""UPDATE index_paper_forecasts SET state='scored', outcome=1,
            outcome_at=1900,outcome_spot=102 WHERE code='nifty'""")
        self.db.execute("UPDATE index_paper_forecasts SET state='missing' WHERE code='sensex'")
        for clause in ("outcome_spot=103", "state='pending'"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("UPDATE index_paper_forecasts SET " + clause)
        self.assertEqual(self.db.execute("SELECT state,outcome_spot FROM index_paper_forecasts ORDER BY code").fetchall(),
                         [('scored', 102), ('missing', None)])

    def test_flat_observations_are_not_directional_hits_or_binary_errors(self):
        repo=IndexOptions(lambda: self.db)
        self.db.execute("""UPDATE index_paper_forecasts SET state='scored',outcome=0,
               outcome_at=1900,outcome_spot=100 WHERE code='nifty'""")
        grade=repo.evaluation('nifty')
        self.assertEqual((grade['scored'],grade['flat'],grade['directional']),(1,1,0))
        self.assertIsNone(grade['momentum_accuracy'])
        self.assertIsNone(grade['baseline_brier'])
        self.db.execute("""UPDATE index_paper_forecasts SET state='scored',outcome=1,
               outcome_at=1900,outcome_spot=102 WHERE code='sensex'""")
        other=repo.evaluation('sensex')
        self.assertEqual((other['flat'],other['directional'],other['momentum_accuracy']),(0,1,1))


if __name__ == '__main__':
    unittest.main()
