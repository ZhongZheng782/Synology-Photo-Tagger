import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
import ai_snapshot as a
import photo_catalog as c

class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=str(Path(self.tmp.name)/'catalog.db'); c.initialize_catalog(self.path)
        self.db=sqlite3.connect(':memory:'); self.addCleanup(self.db.close)
        a.initialize(self.db)
        self.db.execute('CREATE TABLE photo_tagger_processed_versions(owner_key,space,photo_id,profile_version)')
        self.db.execute("INSERT INTO photo_tagger_processed_versions VALUES('owner','personal',2,1)")
        self.db.commit()
        with c.connect_catalog(self.path) as cat:
            cat.execute("INSERT INTO photo_catalog_sync(owner_key,space,status,run_id,last_success_at,updated_at) VALUES('owner','personal','complete','r1',1,1)")
            for owner,ident,city in [('owner',1,'高雄'),('owner',2,'高雄'),('owner',3,'高雄'),('owner',4,'台北'),('other',5,'高雄')]:
                cat.execute('INSERT INTO photo_catalog(owner_key,space,photo_id,filename,taken_time,city,metadata_synced_at,last_seen_run_id,description) VALUES(?,?,?,?,?,?,?,?,?)',(owner,'personal',ident,'x.jpg',c._date_epoch_bounds('2026-02-19',None)[0],city,1,'r1','private'))
                cat.execute('INSERT INTO photo_catalog_tags(owner_key,space,photo_id,tag_name) VALUES(?,?,?,?)',(owner,'personal',ident,'Food'))
        self.body=dict(date_from='2026-02-19',date_to='2026-02-21',location='高雄',tags=['food'],max_candidates=1)
    def make(self,body=None,key='example-key',owner='owner'):
        with self.db, c.connect_catalog(self.path,readonly=True) as cat:
            return a.create(self.db,cat,owner,key,self.body if body is None else body,1)
    def test_selection_replay_and_conflict(self):
        p,replay=self.make(); self.assertFalse(replay); self.assertEqual(p['matched_count'],3); self.assertEqual(p['skipped_processed_count'],1); self.assertTrue(p['truncated']); self.assertEqual(p['items'][0]['photo_id'],3); self.assertNotIn('description',p['items'][0]); self.assertEqual(a.digest({k:v for k,v in p.items() if k!='snapshot_digest'}),p['snapshot_digest'])
        with c.connect_catalog(self.path) as cat: cat.execute("UPDATE photo_catalog SET city='台北' WHERE photo_id=3")
        self.assertEqual(self.make(),(p,True))
        with self.assertRaisesRegex(RuntimeError,'conflict'): self.make({**self.body,'max_candidates':2})
    def test_incomplete_and_invalid(self):
        with self.assertRaisesRegex(RuntimeError,'incomplete'): self.make(owner='other')
        for b in [{}, {**self.body,'dry_run':False},{**self.body,'space':'shared'},{**self.body,'max_candidates':True},{**self.body,'date_to':'2026-04-01'},{**self.body,'owner':'other'}]:
            with self.assertRaises(ValueError): self.make(b)
    def test_empty_and_profile(self):
        p,_=self.make({**self.body,'location':'none'}); self.assertEqual(p['status'],'empty'); self.assertFalse(p['truncated'])

    def test_partial_without_full_sync_and_wall_clock_boundary(self):
        from datetime import datetime, timezone
        stamp=datetime(2026,12,11,23,59,tzinfo=timezone.utc).timestamp()
        record=c._catalog_record({'id':8,'time':stamp,'filename':'today.jpg'},{},'new','personal','partial')
        c.save_sync_batch('new','personal','partial',[record],1,1,self.path,partial=True,date_range=('2026-12-11','2026-12-11'))
        result,_=self.make(dict(date_from='2026-12-11',date_to='2026-12-11'),owner='new')
        self.assertEqual(result['candidate_count'],1)
        self.assertEqual(result['catalog_run_id'],'partial')
        self.assertEqual(c.sync_status('new','personal',self.path)['status'],'empty')
    def test_empty_partial_refresh(self):
        c.save_sync_batch('new','personal','empty',[],0,0,self.path,partial=True,date_range=('2026-12-11','2026-12-11'))
        result,_=self.make(dict(date_from='2026-12-11',date_to='2026-12-11'),owner='new')
        self.assertEqual(result['status'],'empty')

    def test_tag_only_no_dates_blank_counts(self):
        with c.connect_catalog(self.path) as cat:
            cat.execute("UPDATE photo_catalog SET description='' WHERE owner_key='owner' AND photo_id=2")
            cat.execute("UPDATE photo_catalog SET description=NULL WHERE owner_key='owner' AND photo_id=3")
        p,_=self.make(dict(tags=['food'],mode='description_only',missing_description_only=True))
        self.assertEqual(p['matched_count'],4)
        self.assertEqual((p['existing_description_count'],p['missing_description_count'],p['unknown_description_count']),(2,1,1))
        self.assertEqual([i['photo_id'] for i in p['items']],[2])
        self.assertEqual(p['catalog_scope'],'full_catalog_snapshot')
        self.assertFalse(p['truncated'])

    def test_no_date_requires_tag_and_full_catalog(self):
        for b in ({'mode':'description_only'},{'tags':['food'],'date_from':'2026-01-01'},{'tags':['food'],'mode':'invalid'}):
            with self.assertRaises(ValueError): self.make(b)
        with self.assertRaises(RuntimeError): self.make({'tags':['food']},owner='other')
