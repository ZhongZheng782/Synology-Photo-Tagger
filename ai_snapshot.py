"""UC-06 T2: fixed, owner-scoped dry-run candidate snapshots; no execution or writes."""
import hashlib
import json
import time
import uuid
from datetime import date, datetime, time as datetime_time, timedelta, timezone


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def normalize(body):
    allowed = {'space','date_from','date_to','country','location','tags','max_candidates','skip_processed','dry_run','missing_description_only','mode'}
    if not isinstance(body, dict) or set(body) - allowed:
        raise ValueError('invalid fields')
    if body.get('space','personal') != 'personal' or body.get('dry_run',True) is not True or body.get('skip_processed',True) is not True:
        raise ValueError('personal dry run with skip_processed required')
    dated = 'date_from' in body or 'date_to' in body
    if dated:
        try:
            start, end = (date.fromisoformat(body[k]) for k in ('date_from','date_to'))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError('invalid date window') from exc
        if not 0 <= (end-start).days <= 30:
            raise ValueError('date window must be 1–31 days')
    mode = body.get('mode','tag_only')
    missing = body.get('missing_description_only',False)
    if mode not in ('tag_only','description_only','both') or type(missing) is not bool:
        raise ValueError('invalid processing mode')
    limit = body.get('max_candidates',100)
    if type(limit) is not int or not 1 <= limit <= 5000:
        raise ValueError('invalid candidate limit')
    result = dict(space='personal',max_candidates=limit,skip_processed=True,dry_run=True)
    if dated:
        result.update(date_from=start.isoformat(),date_to=end.isoformat())
    if 'mode' in body:
        result['mode']=mode
    if 'missing_description_only' in body:
        result['missing_description_only']=missing
    for key in ('country','location'):
        value = body.get(key,'')
        if not isinstance(value,str) or len(value)>80 or any(ord(c)<32 for c in value):
            raise ValueError('invalid location filter')
        result[key]=value.strip()
    tags=body.get('tags',[])
    if not isinstance(tags,list) or len(tags)>30 or any(not isinstance(t,str) or not t.strip() or len(t)>64 or any(ord(c)<32 for c in t) for t in tags):
        raise ValueError('invalid tags')
    result['tags']=sorted(set(t.strip().casefold() for t in tags))
    if not dated and not result['tags']:
        raise ValueError('tag required without dates')
    return result


def initialize(db):
    db.execute('CREATE TABLE IF NOT EXISTS ai_candidate_snapshots (id TEXT PRIMARY KEY, owner_key TEXT NOT NULL, idem_hash TEXT NOT NULL, request_hash TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL, UNIQUE(owner_key, idem_hash))')


def create(db, catalog, owner, key, body, profile):
    """Caller supplies separate connections; job DB transaction serializes creation.
    Catalog read transaction pins sync state and all candidate rows to one revision.
    """
    criteria=normalize(body)
    if not isinstance(key,str) or not 8<=len(key)<=128 or any(not 33<=ord(c)<=126 for c in key):
        raise ValueError('invalid idempotency key')
    ih,rh=digest(key),digest(criteria)
    db.execute('BEGIN IMMEDIATE')
    old=db.execute('SELECT request_hash,payload FROM ai_candidate_snapshots WHERE owner_key=? AND idem_hash=?',(owner,ih)).fetchone()
    if old:
        if old[0]!=rh: raise RuntimeError('idempotency conflict')
        return json.loads(old[1]),True
    catalog.execute('BEGIN')
    state=catalog.execute('SELECT status,last_success_at,run_id FROM photo_catalog_sync WHERE owner_key=? AND space=?',(owner,'personal')).fetchone()
    partial=catalog.execute('SELECT run_id,completed_at FROM photo_catalog_partial_sync WHERE owner_key=? AND space=? AND date_from<=? AND date_to>=? ORDER BY completed_at DESC LIMIT 1',(owner,'personal',criteria['date_from'],criteria['date_to'])).fetchone() if 'date_from' in criteria else None
    if partial:
        state=('complete',partial[1],partial[0])
    elif not state or state[0]!='complete' or state[1] is None:
        raise RuntimeError('catalog incomplete')
    from photo_catalog import _date_epoch_bounds
    if partial:
        start=datetime.combine(date.fromisoformat(criteria['date_from']),datetime_time.min,tzinfo=timezone.utc).timestamp()
        end=datetime.combine(date.fromisoformat(criteria['date_to'])+timedelta(days=1),datetime_time.min,tzinfo=timezone.utc).timestamp()-1
    elif 'date_from' in criteria:
        start,end=_date_epoch_bounds(criteria['date_from'],criteria['date_to'])
    sql='SELECT photo_id,filename,taken_time,country,city,state,county,district,town,village,route,landmark,latitude,longitude,metadata_synced_at,thumbnail_cache_key,thumbnail_unit_id,thumbnail_ready,thumbnail_size,description,indexed_time,filesize FROM photo_catalog WHERE owner_key=? AND space=? AND is_deleted=0'
    args=[owner,'personal']
    if 'date_from' in criteria:
        sql+=' AND taken_time>=? AND taken_time<?'
        args.extend((start,end+1))
    rows=catalog.execute(sql+' ORDER BY taken_time DESC,photo_id DESC',args)
    processed={r[0] for r in db.execute('SELECT photo_id FROM photo_tagger_processed_versions WHERE owner_key=? AND space=? AND profile_version=?',(owner,'personal',profile))}
    selected=[]; matches=skipped=existing=missing=unknown=excluded=0
    for row in rows:
        p=dict(row)
        if criteria['country'].casefold() not in (p['country'] or '').casefold(): continue
        if criteria['location'] and not any(criteria['location'].casefold() in (p[k] or '').casefold() for k in ('city','state','county','district','town','village','route','landmark')): continue
        tags=[r[0] for r in catalog.execute('SELECT tag_name FROM photo_catalog_tags WHERE owner_key=? AND space=? AND photo_id=? ORDER BY tag_name',(owner,'personal',p['photo_id']))]
        if not set(criteria['tags']).issubset({t.casefold() for t in tags}): continue
        matches+=1
        desc=p['description']
        if not isinstance(desc,str): unknown+=1
        elif desc.strip(): existing+=1
        else: missing+=1
        only_missing=criteria.get('missing_description_only',False) or criteria.get('mode')=='description_only'
        if only_missing and (not isinstance(desc,str) or desc.strip()):
            excluded+=1; continue
        if p['photo_id'] in processed and not only_missing:
            skipped+=1; continue
        if len(selected)<criteria['max_candidates']:
            p['tags']=tags
            p['metadata_digest']=digest(p)
            # Avoid storing potentially sensitive description text in the snapshot.
            p.pop('description')
            selected.append(p)
    payload=dict(job_id=uuid.uuid4().hex,status='ready' if selected else 'empty',criteria=criteria,profile_version=profile,catalog_run_id=state[2],catalog_last_success_at=state[1],matched_count=matches,skipped_processed_count=skipped,candidate_count=len(selected),truncated=matches-skipped-excluded>len(selected),items=selected,existing_description_count=existing,missing_description_count=missing,unknown_description_count=unknown,excluded_description_count=excluded,catalog_scope='date_window' if 'date_from' in criteria else 'full_catalog_snapshot')
    payload['snapshot_digest']=digest(payload)
    db.execute('INSERT INTO ai_candidate_snapshots VALUES(?,?,?,?,?,?)',(payload['job_id'],owner,ih,rh,canonical(payload),time.time()))
    return payload,False
