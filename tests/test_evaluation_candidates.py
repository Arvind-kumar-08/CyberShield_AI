import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

from app.services.evaluation.dataset_candidates import (
    CandidateError, CandidateSource, Passage, build_dataset, sample_positions, sha256,
)
from app.services.evaluation.candidate_generator import generate_candidates

A = "Always verify unexpected payment requests using a trusted contact channel."
B = "Enable multi-factor authentication to protect access to important accounts."
C = "Report suspicious messages to the appropriate security team for investigation."
VERSION = UUID(int=50)
SOURCE = CandidateSource(VERSION, "a"*64, 3, "gemini-embedding-2", "qa-v1",
    tuple(Passage(UUID(int=i), i-1, i, i+1, content) for i, content in enumerate((A,B,C),1)))

def items():
    return [
        {"question":"How should unexpected payment requests be verified?", "chunk_id":str(UUID(int=1)), "evidence_quote":A},
        {"question":"How can access to important accounts be protected?", "chunk_id":str(UUID(int=2)), "evidence_quote":B},
        {"question":"Where should suspicious messages be reported?", "chunk_id":str(UUID(int=3)), "evidence_quote":C},
    ]

def build(q=None):
    return build_dataset(SOURCE, json.dumps({"questions":items() if q is None else q}), count=3, model="test-model")

class CandidateTests(unittest.TestCase):
    def test_deterministic_sampling(self):
        self.assertEqual(sample_positions(3), (1,2,3))
        result=sample_positions(200)
        self.assertEqual((len(result),result[0],result[-1]), (12,1,200))
        self.assertEqual(len(set(result)),12)

    def test_candidate_contract(self):
        d=build()
        self.assertEqual(d["review_status"],"provisional")
        self.assertFalse(d["semantic_labels_verified"])
        self.assertEqual(d["source"]["chunk_count"],3)
        self.assertEqual(d["questions"][1]["evidence"][0]["page_end"],3)
        self.assertEqual(d["questions"][0]["reference_facts"],[A])
        self.assertEqual(sha256(d),sha256(build()))

    def test_fabricated_quote(self):
        q=items(); q[0]["evidence_quote"]="This fabricated evidence does not exist in the document."
        with self.assertRaisesRegex(CandidateError,"evidence_not_in_chunk"): build(q)

    def test_unknown_chunk(self):
        q=items(); q[0]["chunk_id"]=str(UUID(int=999))
        with self.assertRaisesRegex(CandidateError,"unknown_evidence_chunk"): build(q)

    def test_duplicate_question(self):
        q=items(); q[1]["question"]=q[0]["question"].upper()
        with self.assertRaisesRegex(CandidateError,"duplicate_question"): build(q)

    def test_model_cannot_override_evidence_metadata(self):
        q=items(); q[0]["page_start"]=100
        with self.assertRaisesRegex(CandidateError,"invalid_candidate_schema"): build(q)

    def test_less_than_requested(self):
        with self.assertRaisesRegex(CandidateError,"insufficient_or_excess"): build(items()[:2])

    def test_invalid_json(self):
        with self.assertRaisesRegex(CandidateError,"invalid_model_json"):
            build_dataset(SOURCE,"not json",count=3,model="x")

    def test_duplicate_json_key(self):
        with self.assertRaisesRegex(CandidateError,"duplicate_json_key"):
            build_dataset(SOURCE,'{"questions":[],"questions":[]}',count=3,model="x")

    def test_normalized_whitespace(self):
        q=items(); q[0]["evidence_quote"]=A.replace("verify ","verify\n  ")
        self.assertEqual(build(q)["questions"][0]["reference_facts"],[A])

    def test_source_fingerprint_changes(self):
        modified=replace(SOURCE, passages=(replace(SOURCE.passages[0],content=A+" Additional material."),*SOURCE.passages[1:]))
        self.assertNotEqual(SOURCE.fingerprint(),modified.fingerprint())

    def test_diversity(self):
        p=SOURCE.passages[0]
        source=replace(SOURCE, passages=(replace(p,content=A+" "+B+" "+C),*SOURCE.passages[1:]))
        q=items()
        for item in q: item["chunk_id"]=str(p.chunk_id)
        with self.assertRaisesRegex(CandidateError,"insufficient_chunk_diversity"):
            build_dataset(source,json.dumps({"questions":q}),count=3,model="x")

    def test_one_provider_call_and_usage(self):
        calls=[]
        class Client:
            def __enter__(self): return self
            def __exit__(self,*args): calls.append("closed")
            @property
            def models(self): return self
            def generate_content(self,**kwargs):
                calls.append(kwargs)
                return SimpleNamespace(text=json.dumps({"questions":items()}),
                    usage_metadata=SimpleNamespace(prompt_token_count=100,candidates_token_count=40,total_token_count=150))
        d,diag=generate_candidates(SOURCE,client_factory=Client)
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[1],"closed")
        self.assertEqual(diag["dataset_sha256"],sha256(d))
        self.assertEqual(diag["usage"]["total_tokens"],150)
        self.assertEqual(calls[0]["config"]["response_mime_type"],"application/json")

    def test_provider_diagnostic_does_not_leak_payload(self):
        class ProviderError(Exception): code=429
        class Client:
            def __enter__(self): raise ProviderError("private source data")
            def __exit__(self,*args): pass
        with self.assertRaisesRegex(CandidateError,"^candidate_provider_http_429$"):
            generate_candidates(SOURCE,client_factory=Client)

if __name__=="__main__": unittest.main()
