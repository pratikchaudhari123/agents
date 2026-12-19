"""Recheck the already-generated theme proposal; never submit inference or deploy."""
from pathlib import Path
import json,urllib.request as u,tempfile,subprocess,hashlib,sys
from datetime import datetime,timezone
import re
source_root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(source_root))
if len(sys.argv) != 2 or not re.fullmatch(r'[a-f0-9]{16}',sys.argv[1]):
    raise SystemExit('Pass the existing Sandbox proposal job ID.')
job_id=sys.argv[1]
home=Path.home()
key=(home/'.local/share/krishna-jarvis-coder/shared-webhook.key').read_text().strip()
def job():
  r=u.Request('http://127.0.0.1:8877/v1/jobs/'+job_id,headers={'Authorization':'Bearer '+key,'X-Jarvis-Project':'sandbox'})
  with u.urlopen(r,timeout=8) as x:return json.load(x)
j=job()
assert j['checked'] and j['state']=='review' and j['usage']['requests']==1
sandbox=home/'krishna-jarvis-sandbox'
rel=Path('src/components/ThemeToggle.tsx')
original=(sandbox/rel).read_bytes()
assert original.count(b"    const saved = (localStorage.getItem(storageKey) as 'light' | 'dark') ?? null;\n    if (saved) {")==1
expected=original.replace(b"    const saved = (localStorage.getItem(storageKey) as 'light' | 'dark') ?? null;\n    if (saved) {", b"    const saved = localStorage.getItem(storageKey);\n    if (saved === 'light' || saved === 'dark') {")
with tempfile.TemporaryDirectory(prefix='jarvis-sandbox-proof-') as d:
  t=Path(d)
  (t/rel.parent).mkdir(parents=True)
  (t/rel).write_bytes(original)
  subprocess.run(['git','-C',d,'init','--quiet'],check=True,timeout=10)
  subprocess.run(['git','-C',d,'apply','-'],input=j['patch'].encode(),check=True,timeout=10)
  assert (t/rel).read_bytes()==expected, 'candidate changed outside the inspected edit'
  result=subprocess.check_output(['node',str(Path(__file__).resolve().with_suffix('.cjs')),d],text=True,timeout=80)
  assert result.strip()=='BASELINE_REPRODUCED=1 CANDIDATE_PASSED=6 NETWORK=off',result
  assert (sandbox/rel).read_bytes()==original
  print(result.strip(),flush=True)
from brain import Brain
brain=Brain(source_root/'.jarvis/memory.env')
identifier='Verified Sandbox receipt '+job_id
outcome=dict(job=job_id, received=datetime.now(timezone.utc).isoformat(), 
    provider='Sign in with ChatGPT (one completed OAuth plan request)',scope=str(rel),
    observed='Legacy invalid theme assigned directly to HTML and local storage.',
    verified='Real Chrome: reproduced on original; all six candidate cases passed offline.',
    patch_sha256=hashlib.sha256(j['patch'].encode()).hexdigest(),
    production_applied=False, sandbox_original_changed=False)
with brain.connect() as conn:
    conn.execute("INSERT INTO jarvis_knowledge(category,key,content) VALUES ('project_knowledge',%s,%s) ON CONFLICT DO NOTHING",(identifier,json.dumps(outcome)))
    row=conn.execute("SELECT content FROM jarvis_knowledge WHERE category='project_knowledge' AND key=%s",(identifier,)).fetchone()
    assert json.loads(row['content'])['patch_sha256']==outcome['patch_sha256']
print('Personal Brain verified receipt saved and re-read; original untouched.',flush=True)

# Hand off the verified job ID through the existing local IPC quality inbox.
import sqlite3
from contextlib import contextmanager
from quality import Quality

@contextmanager
def quality_db():
    uri = (source_root / '.jarvis' / 'chat.db').as_uri() + '?mode=rw'
    conn = sqlite3.connect(uri, uri=True, timeout=6)
    try:
        with conn:
            yield conn
    finally:
        conn.close()

quality = Quality(quality_db, lambda: datetime.now(timezone.utc).isoformat())
event = quality.record_sandbox_verification(job_id, [
    {"name":"Source and provider proof", "state":"pass", "evidence":"Verified OAuth request and scope-limited diff."},
    {"name":"Independent original and candidate", "state":"pass", "evidence":"Reproduced original; six offline Chrome checks passed."},
    {"name":"Personal Brain receipt", "state":"pass", "evidence":"Saved and re-read the matching patch digest without deploying."},
])
print('Existing local IPC quality event:',event)
