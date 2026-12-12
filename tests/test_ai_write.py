import os,tempfile,unittest,json,copy
from unittest.mock import patch
os.environ.setdefault('TAGGER_DB_PATH',os.path.join(tempfile.gettempdir(),f'photo-tagger-tests-{os.getpid()}.sqlite3'))
import app as a
import ai_snapshot as s
import ai_lifecycle as l
import ai_write as w

class WriteTests(unittest.TestCase):
    def setUp(self):
        self.client=a.app.test_client();self.job='b'*32;self.owner='write-test-owner'
        self.live=dict(photo_id=1,filename='x.jpg',time=1,filesize=10,description='keep',tags=[[4,'old']],gps=None,address=None,thumbnail=None)
        env={}
        for role,letter in [('WRITE','w'),('APPROVE','p'),('ANALYZE','a')]:
            env.update({f'PHOTO_TAGGER_AI_{role}_ENABLED':'true',f'PHOTO_TAGGER_AI_{role}_TOKEN':letter*48,f'PHOTO_TAGGER_AI_{role}_SCOPES':'ai:'+role.lower()})
        for p in [patch.dict(os.environ,env),patch.object(a,'metadata_api_owner_context',return_value=(self.owner,'user')),patch.object(a,'metadata_api_session_context',return_value=(self.owner,'session',None)),patch.object(a,'ai_live_photo',side_effect=lambda *args:copy.deepcopy(self.live))]:
            p.start();self.addCleanup(p.stop)
        with a.tag_job_db() as db:
            db.execute('DELETE FROM ai_undo_previews WHERE job_id=?',(self.job,));db.execute('DELETE FROM ai_write_items WHERE plan_id IN (SELECT id FROM ai_write_plans WHERE job_id=?)',(self.job,));db.execute('DELETE FROM ai_write_plans WHERE job_id=?',(self.job,));db.execute('DELETE FROM ai_run_items WHERE job_id=?',(self.job,));db.execute('DELETE FROM ai_runs WHERE id=?',(self.job,));db.execute('DELETE FROM ai_candidate_snapshots WHERE id=?',(self.job,))
            snap=dict(job_id=self.job,status='analyzed',candidate_count=1,snapshot_digest='snap',items=[dict(photo_id=1,filename='x.jpg',taken_time=1,filesize=10)])
            db.execute('INSERT INTO ai_candidate_snapshots VALUES(?,?,?,?,?,?)',(self.job,self.owner,'k','h',s.canonical(snap),1));l.attach(db,self.owner,snap)
            db.execute("UPDATE ai_run_items SET status='analyzed',result=? WHERE job_id=?",(s.canonical({'has_description':True,'_proposal':{'description':'secret','tags':['old','new']}}),self.job))
    def call(self,action,body,role='w'):
        return self.client.post('/api/v1/ai/jobs/'+self.job+'/'+action,json=body,base_url='https://test.example',headers={'Authorization':'Bearer '+role*48})
    def plan(self):
        r=self.call('write-preview',{'photo_ids':[1]});self.assertEqual(r.status_code,200);return r.get_json()['plan']
    def approve(self,p):
        return self.call('approve',dict(plan_id=p['plan_id'],digest=p['digest'],confirmed=True),'p')
    def apply(self,p):
        return self.call('write',dict(plan_id=p['plan_id'],digest=p['digest']))
    def test_separation_and_replay(self):
        p=self.plan();self.assertEqual(p['rows'][0]['tags'],['new']);self.assertEqual(self.apply(p).status_code,409)
        self.assertEqual(self.call('approve',dict(plan_id=p['plan_id'],digest=p['digest'],confirmed=True)).status_code,401)
        self.assertEqual(self.approve(p).status_code,200)
        def write(i):
            self.live['tags'].append([5,'new']);return a.jsonify(ok=True,tags_verified=True,tags_added_ids=[5])
        with patch.object(a,'write_photo_analysis',side_effect=write) as write_mock:
            self.assertEqual(self.apply(p).status_code,200);self.assertEqual(self.apply(p).status_code,409);write_mock.assert_called_once()
        self.assertEqual(self.live['description'],'keep')
        u=self.call('undo-preview',{'plan_id':p['plan_id']});self.assertEqual(u.status_code,200);u=u.get_json()
        from types import SimpleNamespace
        def remove(*args,**kw): self.live['tags']=[[4,'old']]
        body=dict(plan_id=p['plan_id'],digest=u['digest'],expires=u['expires'],confirmed=True)
        with patch.object(a,'metadata_api_session_context',return_value=(self.owner,'session',SimpleNamespace(client=None,sid='x'))),patch.object(a,'api_endpoint',return_value=('url',1)),patch.object(a,'post_synology',side_effect=remove) as m:
            self.assertEqual(self.call('undo',body,'p').status_code,200);self.assertEqual(self.call('undo',body,'p').status_code,409);m.assert_called_once()
        self.assertEqual(self.live['tags'],[[4,'old']])
    def test_stale_and_restart(self):
        p=self.plan();self.assertEqual(self.approve(p).status_code,200);self.live['description']='changed'
        with patch.object(a,'write_photo_analysis') as m: self.assertEqual(self.apply(p).status_code,409);m.assert_not_called()
        with a.tag_job_db() as db:
            db.execute("UPDATE ai_write_plans SET status='writing' WHERE id=?",(p['plan_id'],));db.execute("UPDATE ai_write_items SET status='writing' WHERE plan_id=?",(p['plan_id'],));w.initialize(db)
            self.assertEqual(db.execute('SELECT status FROM ai_write_items WHERE plan_id=?',(p['plan_id'],)).fetchone()[0],'uncertain')
    def test_disabled_and_foreign(self):
        with patch.dict(os.environ,{'PHOTO_TAGGER_AI_WRITE_ENABLED':'false'}): self.assertEqual(self.call('write-preview',{'photo_ids':[1]}).status_code,503)
        with patch.object(a,'metadata_api_owner_context',return_value=('other','u')),patch.object(a,'metadata_api_session_context',return_value=('other','s',None)): self.assertEqual(self.call('write-preview',{'photo_ids':[1]}).status_code,404)

    def test_undo_expiry_server_side(self):
        p=self.plan(); self.assertEqual(self.approve(p).status_code,200)
        def write(i):
            self.live['tags'].append([5,'new']);return a.jsonify(ok=True,tags_verified=True,tags_added_ids=[5])
        with patch.object(a,'write_photo_analysis',side_effect=write): self.assertEqual(self.apply(p).status_code,200)
        u=self.call('undo-preview',{'plan_id':p['plan_id']}).get_json()
        body=dict(plan_id=p['plan_id'],digest=u['digest'],expires=u['expires']+1,confirmed=True)
        self.assertIn(self.call('undo',body,'p').status_code,(400,409))
        with a.tag_job_db() as db:
            db.execute('UPDATE ai_undo_previews SET expires=0 WHERE plan_id=?',(p['plan_id'],))
        body['expires']=u['expires']
        self.assertEqual(self.call('undo',body,'p').status_code,409)
    def test_expired_approval_allows_new_preview(self):
        p=self.plan();self.assertEqual(self.approve(p).status_code,200)
        with a.tag_job_db() as db: db.execute('UPDATE ai_write_plans SET expires=0 WHERE id=?',(p['plan_id'],))
        self.assertNotEqual(self.plan()['plan_id'],p['plan_id'])

    def description_job(self,description='健康檢查報告'):
        self.live['description']=''
        with a.tag_job_db() as db:
            row=db.execute('SELECT payload FROM ai_candidate_snapshots WHERE id=?',(self.job,)).fetchone()
            snap=json.loads(row[0]); snap['criteria']={'mode':'description_only'}
            db.execute('UPDATE ai_candidate_snapshots SET payload=? WHERE id=?',(s.canonical(snap),self.job))
            db.execute('UPDATE ai_run_items SET result=? WHERE job_id=?',(s.canonical({'_proposal':{'description':description,'tags':['new']}}),self.job))

    def test_description_only_gate_and_write(self):
        self.description_job()
        self.assertEqual(self.call('write-preview',{'photo_ids':[1]}).status_code,409)
        with patch.dict(os.environ,{'PHOTO_TAGGER_AI_DESCRIPTION_WRITE_ENABLED':'true'}):
            p=self.plan(); self.assertEqual(p['rows'][0]['tags'],[])
            self.assertIn('description_digest',p['rows'][0])
            self.assertNotIn('健康檢查報告',json.dumps(p,ensure_ascii=False))
            self.assertEqual(self.approve(p).status_code,200)
            def write(i):
                body=a.request.get_json()
                self.assertEqual(body['tags'],[])
                self.assertTrue(body['strict_empty_description'])
                self.live['description']=body['description']
                return a.jsonify(ok=True,tags_verified=True,tags_added_ids=[],description_verified=True)
            with patch.object(a,'write_photo_analysis',side_effect=write) as m:
                self.assertEqual(self.apply(p).status_code,200)
                self.assertEqual(self.apply(p).status_code,409)
                m.assert_called_once()
            self.assertEqual(self.live['description'],'健康檢查報告')
            self.assertEqual(self.live['tags'],[[4,'old']])
            self.assertEqual(self.call('undo-preview',{'plan_id':p['plan_id']}).status_code,409)

    def test_description_nonblank_and_unsafe_proposal(self):
        with patch.dict(os.environ,{'PHOTO_TAGGER_AI_DESCRIPTION_WRITE_ENABLED':'true'}):
            self.description_job('private free text')
            self.assertEqual(self.call('write-preview',{'photo_ids':[1]}).status_code,409)
            self.description_job()
            self.live['description']='existing'
            self.assertEqual(self.call('write-preview',{'photo_ids':[1]}).status_code,409)

    def test_description_changed_after_approval(self):
        self.description_job()
        with patch.dict(os.environ,{'PHOTO_TAGGER_AI_DESCRIPTION_WRITE_ENABLED':'true'}):
            p=self.plan();self.assertEqual(self.approve(p).status_code,200)
            self.live['description']='new user text'
            with patch.object(a,'write_photo_analysis') as m:
                self.assertEqual(self.apply(p).status_code,409);m.assert_not_called()

    def test_both_mode_and_status(self):
        self.description_job('餐點照片')
        with a.tag_job_db() as db:
            snap=json.loads(db.execute('SELECT payload FROM ai_candidate_snapshots WHERE id=?',(self.job,)).fetchone()[0])
            snap['criteria']['mode']='both'
            db.execute('UPDATE ai_candidate_snapshots SET payload=? WHERE id=?',(s.canonical(snap),self.job))
            db.execute('UPDATE ai_run_items SET result=? WHERE job_id=?',(s.canonical({'_proposal':{'description':'餐點照片','tags':['餐點','private name']}}),self.job))
        with patch.dict(os.environ,{'PHOTO_TAGGER_AI_DESCRIPTION_WRITE_ENABLED':'true'}):
            p=self.plan(); self.assertEqual(p['rows'][0]['tags'],['餐點']); self.assertEqual(self.approve(p).status_code,200)
            def write(i):
                body=a.request.get_json(); self.live['description']=body['description']; self.live['tags'].append([9,'餐點'])
                return a.jsonify(ok=True,tags_verified=True,tags_added_ids=[9],description_verified=True)
            with patch.object(a,'write_photo_analysis',side_effect=write):
                self.assertEqual(self.apply(p).status_code,200)
            r=self.client.get('/api/v1/ai/jobs/'+self.job+'/write-status/'+p['plan_id'],base_url='https://test.example',headers={'Authorization':'Bearer '+'w'*48})
            self.assertEqual(r.get_json()['results'],[{'photo_id':1,'status':'verified'}])

    def test_changed_can_repreview_but_uncertain_cannot(self):
        p=self.plan();self.assertEqual(self.approve(p).status_code,200);self.live['description']='changed'
        with patch.object(a,'write_photo_analysis') as m:
            self.assertEqual(self.apply(p).status_code,409);m.assert_not_called()
        p=self.plan();self.assertEqual(self.approve(p).status_code,200)
        with patch.object(a,'write_photo_analysis',side_effect=RuntimeError('synthetic timeout')):
            self.assertEqual(self.apply(p).status_code,409)
        self.assertEqual(self.call('write-preview',{'photo_ids':[1]}).status_code,409)
