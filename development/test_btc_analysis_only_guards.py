import ast
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import Mock
import btc_learning as learner
import btc_paper_positions as ledger

class AnalysisOnly(unittest.TestCase):
 def test_new_setup_blocked_before_db_access(self):
  c=Mock()
  with self.assertRaisesRegex(ledger.PositionError,'analysis-only'):
   ledger.create_setup(c,decision_id='fixture',side='LONG',signal_at_utc=1,planned_entry=100,
    take_profit=101,stop_loss=99,size_btc=1,modeled_costs_bps=0,cost_source='fixture',
    strategy_version='fixture',model_version='fixture',decision={},market_event_id='fixture')
  c.execute.assert_not_called()
 def test_training_worker_cannot_auto_promote_or_start_paper_stages(self):
  tree=ast.parse(Path(learner.__file__).read_text())
  cycle=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='cycle')
  called={ast.unparse(n.func) for n in ast.walk(cycle) if isinstance(n,ast.Call)}
  self.assertFalse(called & {'promote_qualified_models','strategy_step','autonomous_step','paper_ledger.consolidate','lead.execute_next','lead.forward_followup'})
  self.assertTrue({'forward','score'} <= called)
 def test_pending_entry_gate_exists_without_blocking_legacy_closes(self):
  with sqlite3.connect(':memory:') as c:
   ledger.initialize(c)
   c.execute('PRAGMA foreign_keys=OFF')
   # The gate is intentionally after idempotent receipt handling and precedes any new transitions.
   tree=ast.parse(Path(ledger.__file__).read_text())
   wanted=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='transition')
   gates=[n for n in wanted.body if isinstance(n,ast.If) and 'analysis-only' in ast.unparse(n)]
   self.assertEqual(len(gates),1)
   self.assertIn('POSITION_OPEN',ast.unparse(gates[0].test))
   self.assertNotIn('POSITION_CLOSED',ast.unparse(gates[0].test))
