import tempfile
import unittest
from pathlib import Path
import tech_issue_agent as agent

def snap(*codes, observed=None):
    return {"issues":[{"id":c,"title":c,"evidence":"a verified defect","next":"safe local check"} for c in codes],
            "observed_ids":list(codes if observed is None else observed)}

class BoundedAgent(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'chat.db'
        self.clock=[200000]
        self.submits=[]
        self.job={"id":"a"*16,"state":"completed","usage":{"requests":1},"answer":"Check the authorized service state."}
    def send(self,data):
        if data["operation"]=="submit":self.submits.append(data["job"])
        return self.job
    def record(self,s,advance=0):
        self.clock[0]+=advance
        agent.register(s,self.path,lambda:self.clock[0])
    def request(self,code,auto=False):
        return agent.request_issue(code,self.send,auto=auto,path=self.path,clock=lambda:self.clock[0])
    def test_stale_or_fast_refreshes_never_resubmit(self):
        agent.set_enabled(True,self.path)
        self.record(snap("main"))
        self.record(snap("main"),10)
        self.assertIn("skipped",self.request("main",True))
        self.record(snap("main"),50)
        self.assertEqual(self.request("main",True)["id"],self.job["id"])
        self.assertEqual(self.request("main",True)["id"],self.job["id"])
        self.assertEqual(len(self.submits),1)
        self.assertEqual(agent.view(self.path)["current"][0]["agent"],"suggestion saved")
        self.assertEqual(self.submits[0]["files"],[])
    def test_owner_prerequisite_and_known_receipt(self):
        self.record(snap("dual_feed","angel_login","sandbox_auth"))
        self.assertIn("Waiting",self.request("dual_feed")["error"])
        self.assertEqual(len(self.submits),0)
        agent.attach_receipt("dual_feed",self.job["id"],self.path)
        self.assertEqual(self.request("dual_feed")["id"],self.job["id"])
        self.assertEqual(len(self.submits),0)
    def test_history_requires_a_new_valid_check(self):
        self.record(snap("main"))
        self.record(snap(observed=[]),70)
        self.assertEqual(len(agent.view(self.path)["current"]),1)
        self.record(snap(observed=["main"]),70)
        before=agent.view(self.path)
        self.assertEqual(len(before["history"]),1)
        self.assertFalse(before["current"])
        self.record(snap("main"),70)
        self.assertNotEqual(before["history"][0]["episode"],agent.view(self.path)["current"][0]["episode"])
    def test_failed_receipt_not_retried_and_pause(self):
        self.record(snap("brain"))
        self.job={"error":"upstream unavailable"}
        self.assertIn("error",self.request("brain"))
        self.assertIn("Already attempted",self.request("brain")["error"])
        self.assertEqual(len(self.submits),1)
        (self.path.parent/"intelligence.pause").touch()
        self.assertIn("paused",self.request("brain")["error"])

if __name__=="__main__":unittest.main()
