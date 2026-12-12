"""T4 controlled-write ledger. Approval is separate from agent credentials."""
import json
import secrets
import time
import ai_snapshot


def initialize(db):
    db.execute('CREATE TABLE IF NOT EXISTS ai_write_plans (id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES ai_runs(id), owner_key TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL, expires REAL NOT NULL, status TEXT NOT NULL, updated_at REAL NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS ai_write_items (plan_id TEXT NOT NULL REFERENCES ai_write_plans(id), photo_id INTEGER NOT NULL, status TEXT NOT NULL, result TEXT, PRIMARY KEY(plan_id,photo_id))')
    db.execute("CREATE TABLE IF NOT EXISTS ai_undo_previews (plan_id TEXT PRIMARY KEY REFERENCES ai_write_plans(id), owner_key TEXT NOT NULL, job_id TEXT NOT NULL, digest TEXT NOT NULL, expires INTEGER NOT NULL, consumed INTEGER NOT NULL DEFAULT 0)")
    db.execute("UPDATE ai_write_items SET status='uncertain' WHERE status IN ('writing','undoing')")
    db.execute("UPDATE ai_write_plans SET status='needs_review' WHERE status IN ('writing','undoing')")


def preview(db, owner, job, rows, snapshot_digest):
    db.execute('BEGIN IMMEDIATE')
    run=db.execute('SELECT status FROM ai_runs WHERE id=? AND owner_key=?',(job,owner)).fetchone()
    if not run: raise LookupError('job not found')
    if run[0]!='analyzed': raise RuntimeError('analysis not complete')
    db.execute("UPDATE ai_write_plans SET status='expired' WHERE job_id=? AND status IN ('preview','approved') AND expires<?",(job,time.time()))
    if db.execute("SELECT 1 FROM ai_write_plans WHERE job_id=? AND owner_key=? AND status IN ('approved','writing','undoing')",(job,owner)).fetchone(): raise RuntimeError('existing write operation')
    if db.execute("SELECT 1 FROM ai_write_items i JOIN ai_write_plans p ON p.id=i.plan_id WHERE p.job_id=? AND p.owner_key=? AND i.status IN ('pending','writing','uncertain','undoing')",(job,owner)).fetchone(): raise RuntimeError('unresolved write operation')
    ids={r['photo_id'] for r in rows}
    terminal={r[0] for r in db.execute("SELECT i.photo_id FROM ai_write_items i JOIN ai_write_plans p ON p.id=i.plan_id WHERE p.job_id=? AND p.owner_key=? AND i.status IN ('verified','undone')",(job,owner))}
    if ids & terminal: raise RuntimeError('photo already processed in this job')
    db.execute("UPDATE ai_write_plans SET status='superseded' WHERE job_id=? AND status='preview'",(job,))
    plan=dict(job_id=job,snapshot_digest=snapshot_digest,rows=rows)
    ident=secrets.token_hex(16); digest=ai_snapshot.digest(plan); now=time.time()
    db.execute('INSERT INTO ai_write_plans VALUES(?,?,?,?,?,?,?,?)',(ident,job,owner,digest,ai_snapshot.canonical(plan),now+900,'preview',now))
    return dict(plan_id=ident,digest=digest,expires=now+900,**plan)


def approve(db,owner,job,ident,digest):
    db.execute('BEGIN IMMEDIATE')
    row=db.execute('SELECT digest,expires,status FROM ai_write_plans WHERE id=? AND job_id=? AND owner_key=?',(ident,job,owner)).fetchone()
    if not row: raise LookupError('plan not found')
    if row[0]!=digest or row[1]<time.time() or row[2]!='preview': raise RuntimeError('invalid or expired preview')
    db.execute("UPDATE ai_write_plans SET status='approved',updated_at=? WHERE id=?",(time.time(),ident))


def consume(db,owner,job,ident,digest):
    db.execute('BEGIN IMMEDIATE')
    row=db.execute('SELECT digest,expires,status,payload FROM ai_write_plans WHERE id=? AND job_id=? AND owner_key=?',(ident,job,owner)).fetchone()
    if not row: raise LookupError('plan not found')
    if row[0]!=digest or row[1]<time.time() or row[2]!='approved': raise RuntimeError('approval missing, expired or consumed')
    payload=json.loads(row[3]); db.execute("UPDATE ai_write_plans SET status='writing',updated_at=? WHERE id=?",(time.time(),ident))
    db.executemany("INSERT INTO ai_write_items VALUES(?,?,'pending',NULL)",[(ident,r['photo_id']) for r in payload['rows']])
    return payload


def outcome(db,ident,photo,status,result=None):
    db.execute('UPDATE ai_write_items SET status=?,result=? WHERE plan_id=? AND photo_id=?',(status,ai_snapshot.canonical(result) if result is not None else None,ident,photo))


def save_undo_preview(db,owner,job,ident,payload,expires):
    db.execute('BEGIN IMMEDIATE')
    row=db.execute('SELECT status FROM ai_write_plans WHERE id=? AND job_id=? AND owner_key=?',(ident,job,owner)).fetchone()
    if not row or row[0]!='completed': raise RuntimeError('invalid undo state')
    digest=ai_snapshot.digest(payload)
    db.execute('INSERT INTO ai_undo_previews VALUES(?,?,?,?,?,0) ON CONFLICT(plan_id) DO UPDATE SET digest=excluded.digest,expires=excluded.expires,consumed=0',(ident,owner,job,digest,expires))
    return digest


def consume_undo_preview(db,owner,job,ident,digest,expires):
    return db.execute('UPDATE ai_undo_previews SET consumed=1 WHERE plan_id=? AND owner_key=? AND job_id=? AND digest=? AND expires=? AND expires>=? AND consumed=0',(ident,owner,job,digest,expires,time.time())).rowcount==1
