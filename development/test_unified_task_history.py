import sqlite3
import tempfile
import unittest
from pathlib import Path
from workers import task_history

class UnifiedTaskHistoryTest(unittest.TestCase):
    def test_orders_tasks_excludes_prompts_and_reports_missing_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            worker, codex, shared = (root / n for n in ("worker.db", "codex.db", "project.db"))
            with sqlite3.connect(worker) as c:
                c.executescript("CREATE TABLE jobs(id,status,created,mission); INSERT INTO jobs VALUES ('w1','failed',5,'private worker');")
            with sqlite3.connect(shared) as c:
                c.executescript("""CREATE TABLE jobs(id,state,created,request);
                    CREATE TABLE shared_jobs(id,project);
                    INSERT INTO jobs VALUES ('p1','completed',10,'private project'),('p0','completed',30,'wrong workspace');
                    INSERT INTO shared_jobs VALUES ('p1','sandbox'),('p0','unknown');""")
            model=task_history(worker,codex,shared,limit=2)
            self.assertEqual([(r['id'],r['source'],r['project']) for r in model['jobs']],
                             [('p1','project_ai','sandbox'),('w1','background','agents')])
            self.assertEqual(model['unavailable'],['codex'])
            self.assertNotIn('private',str(model))
            self.assertFalse(codex.exists())
