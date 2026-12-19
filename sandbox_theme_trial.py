"""One-shot, owner-armed Sandbox UI maintenance through the existing Jarvis queues."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from difflib import unified_diff
import json
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.request import Request

ROOT = Path(__file__).resolve().parent
HOME = Path.home()
REL = Path('src/components/ThemeToggle.tsx')
KEY = 'sandbox_trial:theme-storage-v1'
ACTIVE = frozenset(('armed','submitted'))
READ_OLD = "    const saved = (localStorage.getItem(storageKey) as 'light' | 'dark') ?? null;\n    if (saved) {"
READ_NEW = ("    let saved: string | null = null;\n"
            "    try { saved = localStorage.getItem(storageKey); } catch {}\n"
            "    if (saved === 'light' || saved === 'dark') {")
WRITE_OLD = "    localStorage.setItem(storageKey, theme);"
WRITE_NEW = "    try { localStorage.setItem(storageKey, theme); } catch {}"
TASK = ("Theme storage reliability: an offline Chrome probe independently reproduced a browser SecurityError on localStorage access. "
        "Propose only a minimal two-span defensive UI patch in this component. Use these exact replacement lines "
        "so the local verifier can allowlist the candidate before running it. Read span: "
        + json.dumps(READ_NEW) + " and write span: " + json.dumps(WRITE_NEW)
        + ". Leave every other byte unchanged. No services, settings, credentials, or deployment.")


def read_state(db):
    row=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='preferences'").fetchone()
    if row is None:
        return None
    row=db.execute("SELECT value FROM preferences WHERE key=?",(KEY,)).fetchone()
    if not row:
        return None
    state=json.loads(row[0])
    if not isinstance(state,dict) or type(state.get("expires")) not in (int,float):
        raise ValueError('Invalid trial state')
    return state


def save_state(db,state):
    with db:
        db.execute("INSERT INTO preferences(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (KEY,json.dumps(state)))


def expected_patch(original):
    text=original.decode('utf-8')
    for old,new in ((READ_OLD,READ_NEW),(WRITE_OLD,WRITE_NEW)):
        if text.count(old)!=1:
            raise ValueError('Original source shape changed; stop safely.')
        text=text.replace(old,new)
    return text.encode('utf-8')


def safe_source():
    root=HOME/'krishna-jarvis-sandbox'
    target=root/REL
    if target.resolve(strict=True)!=target or target.stat().st_size>16000 or target.stat().st_nlink!=1:
        raise ValueError('Unexpected Sandbox source')
    return target.read_bytes()


def browser_check(tmp,mode):
    return subprocess.check_output(['/opt/homebrew/bin/node',str(ROOT/'development/verify_sandbox_theme.cjs'),str(tmp),mode],
                                   text=True,timeout=18).strip()


def call(path,data=None, *, project="sandbox"):
    if project not in ("agents", "sandbox"):
        raise ValueError("Invalid local project scope")
    from improvement_worker import OPENER
    keyfile=HOME/'.local/share/krishna-jarvis-coder/shared-webhook.key'
    mode=keyfile.lstat().st_mode
    if not stat.S_ISREG(mode) or mode&0o077:
        raise ValueError('Unsafe local webhook credential')
    key=keyfile.read_text().strip()
    payload=None if data is None else json.dumps(data).encode()
    h={'Authorization':'Bearer '+key,'Content-Type':'application/json','X-Jarvis-Project':project}
    with OPENER.open(Request('http://127.0.0.1:8877'+path,data=payload,headers=h), timeout=6) as r:
        response=r.read(50000)
    return json.loads(response)


def stage_verify(job_id,original,expected):
    job=call('/v1/jobs/'+job_id+'/check',{})
    if (not job.get('checked') or job.get('state')!='review'
            or job.get('usage',{}).get('provider')!='ChatGPT plan'
            or job.get('usage',{}).get('requests')!=1
            or not isinstance(job.get('patch'),str)):
        raise ValueError('Missing signed plan and candidate proof')
    patch=job['patch']
    digestable = ''.join(unified_diff(original.decode().splitlines(keepends=True),
                                     expected.decode().splitlines(keepends=True),
                                     fromfile='a/'+REL.as_posix(), tofile='b/'+REL.as_posix()))
    if patch != digestable:
        raise ValueError('Candidate is outside the pre-reviewed edit')
    with tempfile.TemporaryDirectory(prefix='jarvis-theme-isolated-') as tmp:
        dest=Path(tmp)/REL
        dest.parent.mkdir(parents=True)
        # Only materialize the byte-for-byte local allowlist match. Never apply model-supplied paths.
        dest.write_bytes(expected)
        if browser_check(tmp,'candidate-storage')!='STORAGE_CANDIDATE_PASSED=5 NETWORK=off':
            raise ValueError('Sandbox regression did not pass')
    return hashlib.sha256(patch.encode()).hexdigest()


def memory_write(state):
    subprocess.run([str(ROOT/'.jarvis/app-env/bin/python'),'-B',str(Path(__file__)),'--remember'],
                   input=json.dumps(state),text=True,check=True,timeout=7,stdout=subprocess.DEVNULL)


def advance(db,database,now):
    """At most one submission attempt; resume against the saved ID, never auto-apply."""
    state=read_state(db)
    if not state or state.get('status') not in ACTIVE or database.with_name('intelligence.pause').exists():
        return None
    status=state['status']
    if now.timestamp()>state['expires']:
        state.update(status='expired',result='Trial expired without further requests.')
        save_state(db,state)
        return state
    try:
        original=safe_source()
        digest=hashlib.sha256(original).hexdigest()
        if status=='armed':
            with tempfile.TemporaryDirectory(prefix='jarvis-theme-probe-') as tmp:
                probe=browser_check(tmp,'probe-storage')
            if probe=='STORAGE_HEALTHY':
                state.update(status='not_reproduced',result='Offline Chrome did not reproduce the defect; no request sent.')
                save_state(db,state)
                return state
            if probe!='STORAGE_DEFECT_REPRODUCED':
                raise ValueError('Unrecognized browser result')
            expected_patch(original)
            # Save intent before sending. On interruption, this terminal state cannot submit again.
            state.update(status='submission_attempted', source_sha=digest,
                         detected_at=now.isoformat(), result='Offline Chrome reproduced a storage SecurityError.')
            save_state(db,state)
            if database.with_name('intelligence.pause').exists():
                return state
            job=call('/v1/jobs',{'mode':'propose','task':TASK,'model':'gpt-6.2-sol','files':[str(REL)]})
            job_id=job.get('id')
            if not isinstance(job_id,str) or not re.fullmatch('[a-f0-9]{16}',job_id):
                raise ValueError('Unexpected shared job response')
            state.update(status='submitted',job_id=job_id,submitted_at=now.isoformat())
        else:
            if state.get('source_sha')!=digest:
                raise ValueError('Sandbox original changed')
            job_id=state.get('job_id')
            if not isinstance(job_id,str) or not re.fullmatch('[a-f0-9]{16}',job_id):
                raise ValueError('Invalid stored job ID')
            job=call('/v1/jobs/'+job_id)
            if job.get('state') in ('queued','running'):
                return state
            if job.get('state')!='review':
                state.update(status='blocked',result='Shared job did not produce a reviewable candidate ('+
                             str(job.get('state','unknown'))[:25]+'). No retry was attempted.')
            else:
                patch_sha=stage_verify(job_id,original,expected_patch(original))
                if safe_source()!=original:
                    raise ValueError('Sandbox original changed during the test')
                state.update(status='verified',patch_sha=patch_sha,verified_at=now.isoformat(),
                             result='Five offline Chrome checks passed; original unchanged. Candidate remains in review.')
                memory_write(state)
                from quality import Quality
                @contextmanager
                def database_context():
                    with db:
                        yield db
                state['ipc_event']=Quality(database_context,lambda:now.isoformat()).record_sandbox_verification(job_id,[
                    {'name':'Jarvis-initiated Sandbox trial','state':'pass','evidence':'Scheduler independently reproduced a storage SecurityError and submitted one scoped ChatGPT-plan job.'},
                    {'name':'Sandbox candidate test','state':'pass','evidence':'Five offline Chrome checks passed; original unchanged.'},
                    {'name':'Personal Brain','state':'pass','evidence':'Verification evidence was saved and read back; candidate not applied.'},
                ])
    except (OSError, HTTPError, URLError, ValueError, subprocess.SubprocessError) as err:
        state.update(status='blocked',result='Trial stopped safely ('+type(err).__name__+'). No retry or deployment.')
    save_state(db,state)
    return state


if __name__=='__main__':
    if sys.argv[1:]!=['--remember']:
        raise SystemExit('Only the scheduled worker invokes this verifier.')
    from brain import Brain
    state=json.load(sys.stdin)
    key='Jarvis self-started Sandbox receipt '+state['job_id']
    brain=Brain(ROOT/'.jarvis/memory.env')
    with brain.connect() as conn:
        conn.execute("INSERT INTO jarvis_knowledge(category,key,content) VALUES ('project_knowledge',%s,%s) ON CONFLICT DO NOTHING",
                     (key,json.dumps(state)))
        row=conn.execute("SELECT content FROM jarvis_knowledge WHERE category='project_knowledge' AND key=%s",(key,)).fetchone()
        if json.loads(row['content'])['patch_sha']!=state['patch_sha']:
            raise SystemExit('Existing evidence hash did not match.')
