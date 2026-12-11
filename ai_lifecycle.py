"""Persistent dry-run lifecycle, separate from legacy mutating jobs."""
import json
import time
import ai_snapshot


def initialize(db):
    db.execute('CREATE TABLE IF NOT EXISTS ai_runs (id TEXT PRIMARY KEY REFERENCES ai_candidate_snapshots(id), owner_key TEXT NOT NULL, status TEXT NOT NULL, updated_at REAL NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS ai_run_items (job_id TEXT NOT NULL REFERENCES ai_runs(id), photo_id INTEGER NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, result TEXT, PRIMARY KEY(job_id,photo_id))')
    db.execute('CREATE TABLE IF NOT EXISTS ai_rate (owner_key TEXT PRIMARY KEY, window INTEGER NOT NULL, count INTEGER NOT NULL)')
    db.execute("UPDATE ai_run_items SET status=CASE WHEN attempts>=3 THEN 'failed' ELSE 'pending' END WHERE status='running'")
    db.execute("UPDATE ai_runs SET status='paused' WHERE status IN ('analyzing','pausing')")


def attach(db, owner, snapshot):
    job=snapshot['job_id']
    db.execute('INSERT OR IGNORE INTO ai_runs VALUES(?,?,?,?)',(job,owner,snapshot['status'],time.time()))
    db.executemany("INSERT OR IGNORE INTO ai_run_items(job_id,photo_id,status) VALUES(?,?,'pending')",[(job,p['photo_id']) for p in snapshot['items']])


def read(db, owner, job, offset=0, limit=0):
    row=db.execute('SELECT r.status,s.payload FROM ai_runs r JOIN ai_candidate_snapshots s ON r.id=s.id WHERE r.id=? AND r.owner_key=? AND s.owner_key=?',(job,owner,owner)).fetchone()
    if not row: return None
    p=json.loads(row[1]); p.pop('items'); p['status']=row[0]
    p['counts']={r[0]:r[1] for r in db.execute('SELECT status,count(*) FROM ai_run_items WHERE job_id=? GROUP BY status',(job,))}
    if limit:
        p['items']=[dict(photo_id=r[0],status=r[1],attempts=r[2],result={k:v for k,v in json.loads(r[3]).items() if k!='_proposal'} if r[3] else None) for r in db.execute('SELECT photo_id,status,attempts,result FROM ai_run_items WHERE job_id=? ORDER BY photo_id LIMIT ? OFFSET ?',(job,limit,offset))]
        p['next_offset']=offset+len(p['items']) if offset+len(p['items'])<p['candidate_count'] else None
    return p


def transition(db,owner,job,action):
    db.execute('BEGIN IMMEDIATE')
    row=db.execute('SELECT status FROM ai_runs WHERE id=? AND owner_key=?',(job,owner)).fetchone()
    if not row: return None,False
    state=row[0]
    if action=='pause':
        if state=='analyzing': state='pausing'
        elif state not in ('pausing','paused'): raise RuntimeError('invalid state')
        db.execute('UPDATE ai_runs SET status=?,updated_at=? WHERE id=?',(state,time.time(),job)); return state,False
    if state=='analyzing': return state,False
    if (action,state) not in {('start','ready'),('resume','paused'),('resume','needs_review')}:
        raise RuntimeError('invalid state')
    if db.execute("SELECT count(*) FROM ai_runs WHERE status IN ('analyzing','pausing')").fetchone()[0]>=4: raise RuntimeError('busy')
    if action=='resume': db.execute("UPDATE ai_run_items SET status='pending' WHERE job_id=? AND status='failed' AND attempts<3",(job,))
    if not db.execute("SELECT 1 FROM ai_run_items WHERE job_id=? AND status='pending'",(job,)).fetchone(): raise RuntimeError('no eligible items')
    db.execute("UPDATE ai_runs SET status='analyzing',updated_at=? WHERE id=?",(time.time(),job)); return 'analyzing',True


def claim(db,owner,job):
    db.execute('BEGIN IMMEDIATE')
    row=db.execute('SELECT status FROM ai_runs WHERE id=? AND owner_key=?',(job,owner)).fetchone()
    if not row: return None
    if row[0]=='pausing': db.execute("UPDATE ai_runs SET status='paused',updated_at=? WHERE id=?",(time.time(),job)); return None
    if row[0]!='analyzing': return None
    item=db.execute("SELECT photo_id FROM ai_run_items WHERE job_id=? AND status='pending' ORDER BY photo_id LIMIT 1",(job,)).fetchone()
    if not item:
        state='needs_review' if db.execute("SELECT 1 FROM ai_run_items WHERE job_id=? AND status='failed'",(job,)).fetchone() else 'analyzed'
        db.execute('UPDATE ai_runs SET status=?,updated_at=? WHERE id=?',(state,time.time(),job)); return None
    db.execute("UPDATE ai_run_items SET status='running',attempts=attempts+1 WHERE job_id=? AND photo_id=?",(job,item[0])); return item[0]


def finish(db,job,photo,result):
    # Raw OCR, model output, credentials, descriptions and personal names never leave via report.
    db.execute("UPDATE ai_run_items SET status=?,result=? WHERE job_id=? AND photo_id=? AND status='running'",('analyzed' if result else 'failed',ai_snapshot.canonical(result) if result else None,job,photo))


def location_results(db, owner, job, offset=0, limit=50):
    """Return bounded snapshot location evidence, never arbitrary AI prose/tags.

    Model output can contain personal names or OCR-like text. Only exact matches
    against geographic metadata already present in this same snapshot item are
    returned as AI corroboration, not independent evidence of a visit.
    """
    row=db.execute('SELECT r.status,s.payload FROM ai_runs r JOIN ai_candidate_snapshots s ON r.id=s.id WHERE r.id=? AND r.owner_key=? AND s.owner_key=?',(job,owner,owner)).fetchone()
    if not row: return None
    p=json.loads(row[1]); snapshots={item['photo_id']:item for item in p['items']}
    fields=('country','state','county','city','district','town','village','landmark')
    items=[]
    for photo,status,raw in db.execute('SELECT photo_id,status,result FROM ai_run_items WHERE job_id=? ORDER BY photo_id LIMIT ? OFFSET ?',(job,limit,offset)):
        snap=snapshots.get(photo,{})
        locations={k:snap[k] for k in fields if isinstance(snap.get(k),str) and snap[k].strip() and len(snap[k])<=120}
        proposal=json.loads(raw).get('_proposal',{}) if raw and status=='analyzed' else {}
        tags=proposal.get('tags',[]) if isinstance(proposal,dict) else []
        corroborated=sorted({t for t in tags if isinstance(t,str) and t in locations.values()}) if isinstance(tags,list) else []
        # Exact GPS and street/filename are deliberately withheld from this view.
        items.append(dict(photo_id=photo,status=status,taken_time=snap.get('taken_time'),location=locations,gps_present=snap.get('latitude') is not None and snap.get('longitude') is not None,ai_location_matches=corroborated))
    return dict(job_id=job,status=row[0],snapshot_digest=p.get('snapshot_digest'),catalog_last_success_at=p.get('catalog_last_success_at'),candidate_count=len(snapshots),items=items,next_offset=offset+len(items) if offset+len(items)<len(snapshots) else None,source='fixed_catalog_snapshot',ai_match_method='exact_existing_location_tag_only')
