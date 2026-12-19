import threading
import unittest
from unittest.mock import Mock
from mission_layer import parse_plan, execute


class MissionPlanTest(unittest.TestCase):
    def test_parallel_distinct_approved_adapters(self):
        reached=threading.Barrier(2)
        def runner(name):
            reached.wait(timeout=2)
            return 'verified',name
        p={'steps':[{'id':'a','tool':'local_health','after':[]},
                    {'id':'b','tool':'public_macro_feeds','after':[]}], 'needs_owner':False}
        r=execute(p,runner)
        self.assertEqual(r['status'],'verified')
        self.assertEqual(len(r['steps']),2)
        self.assertTrue(r['parallel_overlap'])

    def test_never_dispatch_unregistered_or_argument_injection(self):
        run=Mock()
        for step in ({'id':'a','tool':'admin_command','after':[]},
                     {'id':'a','tool':'local_health','after':[],'args':{'target':'other'}},
                     {'id':'a','tool':'local_health','after':['a']}):
            with self.subTest(step=step), self.assertRaises(ValueError):
                execute({'steps':[step],'needs_owner':False},run)
        run.assert_not_called()

    def test_dependencies_pause_on_unverified_evidence(self):
        run=Mock(return_value=('unavailable','not reachable'))
        r=execute({'steps':[{'id':'a','tool':'local_health','after':[]},
                            {'id':'b','tool':'mission_history','after':['a']}], 'needs_owner':False},run)
        self.assertEqual(r['status'],'partial')
        run.assert_called_once_with('local_health')

    def test_needs_owner_is_terminal_and_has_no_tools(self):
        run=Mock()
        r=execute({'steps':[],'needs_owner':True},run)
        self.assertEqual(r['status'],'blocked')
        run.assert_not_called()
        with self.assertRaises(ValueError):
            parse_plan('{"steps":[],"needs_owner":false}')
