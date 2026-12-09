import os
import unittest
from unittest.mock import patch
from test_ai_lifecycle import LifecycleTests
import app as a
import ai_snapshot as s

class ResultsTests(unittest.TestCase):
    def setUp(self):
        self.fixture=LifecycleTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.job=self.fixture.job;self.owner=self.fixture.owner
        env=patch.dict(os.environ,{'PHOTO_TAGGER_AI_RESULTS_ENABLED':'true','PHOTO_TAGGER_AI_RESULTS_TOKEN':'r'*48,'PHOTO_TAGGER_AI_RESULTS_SCOPES':'ai:read-results'});env.start();self.addCleanup(env.stop)
        with a.tag_job_db() as db:
            import json
            p=json.loads(db.execute('SELECT payload FROM ai_candidate_snapshots WHERE id=?',(self.job,)).fetchone()[0]);p['items'][0].update(city='高雄市',landmark='夢時代',taken_time=123,latitude=22.1,longitude=120.1,filename='private.jpg',tags=['private-name'])
            db.execute('UPDATE ai_candidate_snapshots SET payload=? WHERE id=?',(s.canonical(p),self.job));db.execute("UPDATE ai_run_items SET status='analyzed',result=? WHERE job_id=? AND photo_id=1",(s.canonical({'_proposal':{'description':'private description','tags':['夢時代','private-name']}}),self.job))
    def call(self,query='',token='r'*48,base='https://test.example'):
        return self.fixture.client.get('/api/v1/ai/jobs/'+self.job+'/results'+query,base_url=base,headers={'Authorization':'Bearer '+token})
    def test_minimized_results(self):
        r=self.call('?limit=1');self.assertEqual(r.status_code,200);self.assertEqual(r.headers['Cache-Control'],'no-store');j=r.get_json()['job'];self.assertEqual(j['next_offset'],1);self.assertEqual(j['items'][0]['ai_location_matches'],['夢時代']);self.assertNotIn('private',r.get_data(as_text=True));self.assertNotIn('latitude',r.get_data(as_text=True));self.assertEqual(self.call('?offset=1&limit=1').get_json()['job']['next_offset'],None)
    def test_auth(self):
        self.assertEqual(self.call(token='z'*48).status_code,401);self.assertEqual(self.call(base='http://test.example').status_code,403);self.assertEqual(self.call('?limit=101').status_code,400)
        with patch.dict(os.environ,{'PHOTO_TAGGER_AI_RESULTS_ENABLED':'false'}):self.assertEqual(self.call().status_code,503)
        with patch.dict(os.environ,{'PHOTO_TAGGER_AI_RESULTS_SCOPES':'ai:analyze'}):self.assertEqual(self.call().status_code,403)
        with patch.dict(os.environ,{'PHOTO_TAGGER_AI_RESULTS_TOKEN':'z'*48}):self.assertEqual(self.call(token='z'*48).status_code,503)
        with patch.object(a,'metadata_api_owner_context',return_value=('other','user')):self.assertEqual(self.call().status_code,404)
