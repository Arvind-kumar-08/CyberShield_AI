import unittest
from app.services.evaluation.job_contract import key,digest,integer,error_code,summary_metrics

class ContractTests(unittest.TestCase):
    def test_keys(self):
        self.assertEqual(key("continuous-v1"),"continuous-v1")
        for v in ("", "X", "a/b", "a"*65, 1):
            with self.assertRaises(ValueError): key(v)

    def test_digest(self):
        self.assertEqual(digest("a"*64),"a"*64)
        for v in ("A"*64,"a"*63,None,"z"*64):
            with self.assertRaises(ValueError): digest(v)

    def test_integer(self):
        self.assertEqual(integer(3,1,10),3)
        for v in (True,0,11,3.0):
            with self.assertRaises(ValueError): integer(v,1,10)

    def test_error_codes(self):
        self.assertEqual(error_code("provider_unavailable"),"provider_unavailable")
        for v in ("HTTP 429","", "password=secret",None):
            with self.assertRaises(ValueError): error_code(v)

    def test_metric_summary(self):
        self.assertEqual(summary_metrics({"faithfulness":.9,"attempted":3,"mrr":None}),
                         {"faithfulness":.9,"attempted":3,"mrr":None})
    def test_no_payload_or_invalid_metrics(self):
        for values in ({"query":"private"},{"faithfulness":1.1},{"mrr":float("nan")},
                       {"planned":True},{"attempted":-1},{"mean_judge_ms":float("inf")},
                       {"faithfulness":[]},{"planned":3.0},[]):
            with self.assertRaises(ValueError): summary_metrics(values)

if __name__=="__main__": unittest.main()
