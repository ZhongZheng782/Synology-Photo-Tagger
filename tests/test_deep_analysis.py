import unittest
from deep_analysis import normalize_result

class DeepAnalysisTests(unittest.TestCase):
    def raw(self):
        return {"records":[{"member_id":"a","exam_date":"2026-09-18","measurements":[{"metric":"hba1c","value":"5.5","unit":"%"}]},
                           {"member_id":"b","exam_date":"2026-09-18","measurements":[{"metric":"ldl","value":"100","unit":"mg/dL"}]}]}
    def test_multiple_people(self):
        result=normalize_result(self.raw(),42,{"a","b"})
        self.assertEqual([r["member_id"] for r in result["records"]],["a","b"])
        self.assertTrue(all(r["status"]=="needs_review" for r in result["records"]))
        self.assertEqual(result["photo_id"],42)
    def test_missing_not_inferred(self):
        raw=self.raw(); raw["records"][0]["member_id"]=None; raw["records"][0]["exam_date"]=None
        result=normalize_result(raw,42,{"a","b"})
        self.assertIsNone(result["records"][0]["member_id"])
        self.assertIsNone(result["records"][0]["exam_date"])
    def test_bad_units_and_member(self):
        for field,value in [("unit","mmol/L"),("value","NaN"),("value",5.5),("metric","other")]:
            raw=self.raw(); raw["records"][0]["measurements"][0][field]=value
            with self.assertRaises(ValueError): normalize_result(raw,42,{"a","b"})
        with self.assertRaises(ValueError): normalize_result(self.raw(),42,{"a"})
    def test_duplicate_and_invalid_date(self):
        raw=self.raw(); raw["records"][0]["measurements"]*=2
        with self.assertRaises(ValueError): normalize_result(raw,42,{"a","b"})
        raw=self.raw();raw["records"][0]["exam_date"]="2026-02-30"
        with self.assertRaises(ValueError): normalize_result(raw,42,{"a","b"})
    def test_no_raw_ocr_or_image(self):
        raw=self.raw();raw["raw_ocr"]="private"
        with self.assertRaises(ValueError): normalize_result(raw,42,{"a","b"})
