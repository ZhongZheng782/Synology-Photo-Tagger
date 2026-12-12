import json
import unittest
from unittest.mock import Mock,patch
from flask import Flask,jsonify
from deep_api import register
from deep_analysis import from_ocr_table

TABLE = """| 受檢者 | 檢查日期 | 檢驗項目 | 數值 | 單位 |
|---|---|---|---|---|
| A | 2026-01-01 | HbA1c | 5.5 | % |
| B | 2026-01-01 | LDL | 100 | mg/dL |
"""
class DeepApiTests(unittest.TestCase):
    def setUp(self):
        self.app=Flask(__name__); self.app.secret_key="test"
        self.owner=Mock(return_value=("owner","user"))
        self.context=Mock(return_value=("owner","session",None))
        self.live=Mock(return_value=dict(photo_id=42,filename="synthetic.png",time=1,filesize=10,tags=[[1,"健檢"]]))
        self.analyze=Mock(side_effect=lambda *a,**k:jsonify(ok=True,ocr_task="a"*32))
        self.poll=Mock(side_effect=lambda *a,**k:jsonify(ok=True,status="complete",ocr=dict(engine="baidu",text=TABLE)))
        self.identity=dict(photo_id=42,filename="synthetic.png",taken_time=1,filesize=10)
        self.policy=dict(owner="owner",photos={"42":dict(identity=self.identity,members={"A":"a","B":"b"})})
        self.env={"PHOTO_TAGGER_DEEP_ENABLED":"true","PHOTO_TAGGER_DEEP_LOCAL_BAIDU_VERIFIED":"true","PHOTO_TAGGER_DEEP_LOCAL_GLM_VERIFIED":"true","PHOTO_TAGGER_AI_PRIVATE_MLX_VERIFIED":"true","PHOTO_TAGGER_DEEP_SCOPES":"deep:analyze,deep:results","PHOTO_TAGGER_DEEP_POLICY":json.dumps(self.policy)}
        self.patch=patch.dict("os.environ",self.env);self.patch.start();self.addCleanup(self.patch.stop)
        register(self.app,owner_context=self.owner,session_context=self.context,credential_reader=lambda role:"d"*48 if role=="deep" else "x"*48,live_photo=self.live,analyze=self.analyze,poll=self.poll,legacy_token="l"*48)
        self.client=self.app.test_client()
        self.headers={"Authorization":"Bearer "+"d"*48,"Idempotency-Key":"test-key-1"}
    def create(self,photo=42,engine=None):
        body={"photo_id":photo,"schema":"health-check.v1"}
        if engine is not None: body["ocr_engine"]=engine
        return self.client.post("/api/v1/deep/jobs",json=body,headers=self.headers,base_url="https://test.example")
    def get(self,job):
        return self.client.get("/api/v1/deep/jobs/"+job,headers=self.headers,base_url="https://test.example")
    def test_existing_api_reuse_and_private_result(self):
        response=self.create();self.assertEqual(response.status_code,202)
        job=response.get_json()["job_id"]
        self.assertNotIn("ocr_task",response.get_json())
        self.assertEqual(self.create().get_json()["job_id"],job)
        self.analyze.assert_called_once_with(42,external_ai=True,deep_identity=self.identity,deep_engine="baidu")
        r=self.get(job);self.assertEqual(r.status_code,200)
        data=r.get_json();self.assertEqual(data["status"],"complete")
        self.assertEqual([x["member_id"] for x in data["result"]["records"]],["a","b"])
        self.assertNotIn("text",str(data));self.assertNotIn("ocr_task",data)
        self.assertEqual(self.get(job).status_code,200)
        self.analyze.assert_called_once()
    def test_gates_scope_and_owner(self):
        with patch.dict("os.environ",{"PHOTO_TAGGER_DEEP_LOCAL_BAIDU_VERIFIED":"false"}):self.assertEqual(self.create().status_code,503)
        self.assertEqual(self.create(43).status_code,403)
        with patch.dict("os.environ",{"PHOTO_TAGGER_DEEP_SCOPES":"deep:results"}):self.assertEqual(self.create().status_code,403)
        job=self.create().get_json()["job_id"]
        self.owner.return_value=("other","user")
        self.assertEqual(self.get(job).status_code,404)
        self.owner.return_value=("owner","user")
        with patch.dict("os.environ",{"PHOTO_TAGGER_DEEP_POLICY":"{}"}):self.assertEqual(self.get(job).status_code,403)
    def test_no_fallback_and_ambiguous_layout(self):
        job=self.create().get_json()["job_id"]
        self.poll.side_effect=lambda *a,**k:jsonify(ok=True,status="complete",ocr=dict(engine="glm",text=TABLE))
        self.assertEqual(self.get(job).status_code,502)
        self.poll.side_effect=lambda *a,**k:jsonify(ok=True,status="complete",ocr=dict(engine="baidu",text="| unknown | table |"))
        self.assertEqual(self.get(job).get_json()["status"],"needs_review")
    def test_stale_identity_denied(self):
        self.live.return_value["filesize"]=11
        self.assertEqual(self.create().status_code,502)
        self.analyze.assert_not_called()
    def test_parser_exact_mapping_and_invalid(self):
        result=from_ocr_table(TABLE,42,{"A":"a","B":"b"})
        self.assertEqual(result["records"][1]["measurements"][0]["value"],"100")
        for text in (TABLE.replace("B |","C |"),TABLE.replace("mg/dL","mmol/L"),TABLE.replace("受檢者","姓名"),TABLE+TABLE):
            with self.assertRaises(ValueError):from_ocr_table(text,42,{"A":"a","B":"b"})

    def test_wide_table_and_blank_cells(self):
        wide="""| 受檢者 | 檢查日期 | HbA1c (%) | LDL (mg/dL) |
|---|---|---|---|
| A | 2026-01-01 | 5.5 | |
| B | 2026-01-01 | | 100 |
"""
        result=from_ocr_table(wide,42,{"A":"a","B":"b"})
        self.assertEqual([r["measurements"][0]["metric"] for r in result["records"]],["hba1c","ldl"])
        with self.assertRaises(ValueError): from_ocr_table(wide.replace("LDL (mg/dL)","LDL (mmol/L)"),42,{"A":"a","B":"b"})
        with self.assertRaises(ValueError): from_ocr_table(wide.replace("| B |","|   |"),42,{"A":"a","B":"b"})
    def test_source_revoked_after_submit(self):
        job=self.create().get_json()["job_id"]
        self.live.return_value["tags"]=[]
        self.assertEqual(self.get(job).status_code,502)
        self.poll.assert_not_called()
    def test_result_retry_does_not_resubmit(self):
        job=self.create().get_json()["job_id"]
        self.poll.side_effect=RuntimeError("synthetic timeout")
        self.assertEqual(self.get(job).status_code,502)
        self.poll.side_effect=lambda *a,**k:jsonify(ok=True,status="complete",ocr=dict(engine="baidu",text=TABLE))
        self.assertEqual(self.get(job).get_json()["status"],"complete")
        self.analyze.assert_called_once()


    def test_explicit_glm_independent_of_baidu(self):
        with patch.dict("os.environ",{"PHOTO_TAGGER_DEEP_LOCAL_BAIDU_VERIFIED":"false"}):
            r=self.create(engine="glm")
            self.assertEqual(r.status_code,202)
            job=r.get_json()["job_id"]
            self.analyze.assert_called_once_with(42,external_ai=True,deep_identity=self.identity,deep_engine="glm")
            self.poll.side_effect=lambda *a,**k:jsonify(ok=True,status="complete",ocr=dict(engine="glm",text=TABLE))
            self.assertEqual(self.get(job).get_json()["ocr_engine"],"glm")
            with patch.dict("os.environ",{"PHOTO_TAGGER_DEEP_LOCAL_GLM_VERIFIED":"false"}):
                self.assertEqual(self.get(job).status_code,503)

    def test_default_baidu_independent_of_glm(self):
        with patch.dict("os.environ",{"PHOTO_TAGGER_DEEP_LOCAL_GLM_VERIFIED":"false"}):
            r=self.create()
            self.assertEqual(r.status_code,202)
            self.assertEqual(r.get_json()["ocr_engine"],"baidu")
            self.assertEqual(self.get(r.get_json()["job_id"]).get_json()["ocr_engine"],"baidu")

    def test_engine_idempotency_and_invalid(self):
        self.assertEqual(self.create(engine="other").status_code,400)
        self.assertEqual(self.create(engine=[]).status_code,400)
        self.assertEqual(self.create().status_code,202)
        self.assertEqual(self.create(engine="glm").status_code,409)
        self.analyze.assert_called_once()
