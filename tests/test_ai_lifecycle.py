import os
import tempfile
import unittest
from unittest.mock import patch
os.environ.setdefault('TAGGER_DB_PATH',os.path.join(tempfile.gettempdir(),f'photo-tagger-tests-{os.getpid()}.sqlite3'))
import app as a
import ai_lifecycle as l
import ai_snapshot as s

class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.client=a.app.test_client(); self.job='a'*32; self.owner='test-ai-owner'
        self.env=patch.dict(os.environ,{'PHOTO_TAGGER_AI_ANALYZE_ENABLED':'true','PHOTO_TAGGER_AI_ANALYZE_TOKEN':'z'*48,'PHOTO_TAGGER_AI_ANALYZE_SCOPES':'ai:analyze','PHOTO_TAGGER_AI_PRIVATE_MLX_VERIFIED':'true'}); self.env.start(); self.addCleanup(self.env.stop)
        p=patch.object(a,'metadata_api_owner_context',return_value=(self.owner,'user'));p.start();self.addCleanup(p.stop)
        self.headers={'Authorization':'Bearer '+'z'*48}
        with a.tag_job_db() as db:
            db.execute('DELETE FROM ai_run_items WHERE job_id=?',(self.job,)); db.execute('DELETE FROM ai_runs WHERE id=?',(self.job,));db.execute('DELETE FROM ai_candidate_snapshots WHERE id=?',(self.job,));db.execute('DELETE FROM ai_rate WHERE owner_key=?',(self.owner,))
            snapshot=dict(job_id=self.job,status='ready',candidate_count=2,items=[{'photo_id':1},{'photo_id':2}],snapshot_digest='test')
            db.execute('INSERT INTO ai_candidate_snapshots VALUES(?,?,?,?,?,?)',(self.job,self.owner,'key','hash',s.canonical(snapshot),1));l.attach(db,self.owner,snapshot)
    def call(self,action='',method='GET',**kw):
        return self.client.open('/api/v1/ai/jobs/'+self.job+action,method=method,base_url='https://test.example',headers=self.headers,**kw)
    def test_auth_and_report(self):
        self.assertEqual(self.call().status_code,200)
        self.assertEqual(len(self.call('/report?limit=1').get_json()['job']['items']),1)
        with patch.dict(os.environ,{'PHOTO_TAGGER_AI_ANALYZE_ENABLED':'false'}): self.assertEqual(self.call().status_code,503)
        with patch.dict(os.environ,{'PHOTO_TAGGER_AI_ANALYZE_SCOPES':'travel:analyze'}): self.assertEqual(self.call().status_code,403)
        with patch.object(a,'metadata_api_owner_context',return_value=('other','u')): self.assertEqual(self.call().status_code,404)
        self.assertEqual(self.call('/write','POST').status_code,503)
    def test_pause_resume_recovery(self):
        with a.tag_job_db() as db: self.assertEqual(l.transition(db,self.owner,self.job,'start'),('analyzing',True))
        with a.tag_job_db() as db: self.assertEqual(l.claim(db,self.owner,self.job),1)
        self.assertEqual(self.call('/pause','POST').status_code,202)
        with a.tag_job_db() as db: l.finish(db,self.job,1,{'has_description':True,'proposed_tag_count':1})
        with a.tag_job_db() as db: self.assertIsNone(l.claim(db,self.owner,self.job))
        with a.tag_job_db() as db: self.assertEqual(l.transition(db,self.owner,self.job,'resume'),('analyzing',True))
        with a.tag_job_db() as db: self.assertEqual(l.claim(db,self.owner,self.job),2)
        with a.tag_job_db() as db: l.initialize(db)
        self.assertEqual(self.call().get_json()['job']['status'],'paused')
        with a.tag_job_db() as db: self.assertEqual(l.transition(db,self.owner,self.job,'resume'),('analyzing',True))
        with a.tag_job_db() as db: self.assertEqual(l.claim(db,self.owner,self.job),2)
        with a.tag_job_db() as db: l.finish(db,self.job,2,{'has_description':True})
        with a.tag_job_db() as db: self.assertIsNone(l.claim(db,self.owner,self.job))
        self.assertEqual(self.call().get_json()['job']['status'],'analyzed')
    def test_start_requires_verified_private_mlx(self):
        with patch.dict(os.environ,{'PHOTO_TAGGER_AI_PRIVATE_MLX_VERIFIED':'false'}): self.assertEqual(self.call('/start','POST').status_code,503)
        with patch.object(a,'MLX_SERVER_API_KEY','test'),patch.object(a,'metadata_api_session_context',return_value=(self.owner,'session',None)),patch.object(a._photo_analysis_executor,'submit') as submit:
            self.assertEqual(self.call('/start','POST').status_code,202);self.assertEqual(self.call('/start','POST').status_code,202);submit.assert_called_once()

    def test_combined_analysis_worker_filters_proposals(self):
        with a.tag_job_db() as db:
            snap=__import__('json').loads(db.execute('SELECT payload FROM ai_candidate_snapshots WHERE id=?',(self.job,)).fetchone()[0])
            snap['criteria']={'mode':'both','tags':['food']}
            db.execute('UPDATE ai_candidate_snapshots SET payload=? WHERE id=?',(s.canonical(snap),self.job))
        with a.tag_job_db() as db:
            l.transition(db,self.owner,self.job,'start')
        def infer(photo_id,external_ai=False):
            self.assertTrue(external_ai)
            self.assertEqual(a.request.args['task'],'safe_description_both')
            return a.jsonify(ok=True,analysis={'description':'餐點照片','tags':['餐點','private name']})
        with patch.object(a,'_perform_photo_analysis',side_effect=infer):
            a.run_external_ai_analysis(self.owner,self.job,'session')
        with a.tag_job_db() as db:
            result=l.read(db,self.owner,self.job,0,2)
            self.assertEqual(result['status'],'analyzed')
            self.assertEqual(result['items'][0]['result']['proposed_tag_count'],1)
            self.assertNotIn('_proposal',result['items'][0]['result'])
            raw=__import__('json').loads(db.execute('SELECT result FROM ai_run_items WHERE job_id=? AND photo_id=1',(self.job,)).fetchone()[0])
            self.assertEqual(raw['_proposal']['tags'],['餐點'])
