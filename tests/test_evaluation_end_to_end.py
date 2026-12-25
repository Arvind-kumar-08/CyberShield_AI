"""Offline worker-to-report compatibility, including real summary builders."""
import unittest
from datetime import datetime, timezone
from uuid import uuid4
from app.services.evaluation.job_contract import EvaluationLease
from app.services.evaluation.worker_contract import WorkerOptions, execute_evaluation, EvaluationIncomplete
from app.services.evaluation.admin_repository import project_report, EvaluationReadError
from app.services.evaluation.dataset_candidates import sha256
from scripts.evaluation_integration_fixture import SyntheticEvaluation

def build():
    lease=EvaluationLease(uuid4(),uuid4(),uuid4(),1,3,datetime.now(timezone.utc))
    live=SyntheticEvaluation(lease.version_id,uuid4())
    options=WorkerOptions(target_count=3,regression_count=3,delay=0)
    pins=[]
    report,summary=execute_evaluation(lease,options,prepare=live.prepare,pin_inputs=pins.append,
        generate=live.generate,run_target=live.target,run_regression=live.regression,check=lambda:None)
    row=dict(id=lease.job_id,version_id=lease.version_id,attempt_count=1,status="needs_review",
             scope_sha256=sha256(pins[0]),dataset_sha256=pins[0]["frozen_dataset_sha256"],
             report_sha256=sha256(report),report=report)
    return row,summary

class EvaluationIntegrationTests(unittest.TestCase):
    def test_actual_worker_report_matches_public_schema(self):
        row,summary=build()
        view=project_report(row)
        self.assertEqual(view.target.summary.semantically_evaluated,3)
        self.assertEqual(view.regression.summary.semantic_deltas.faithfulness.delta,.25)
        self.assertEqual(view.regression.summary.semantic_deltas.faithfulness.paired_questions,2)
        self.assertEqual(view.target.summary.metrics.faithfulness.mean,summary["faithfulness"])
        self.assertTrue(view.integrity_verified)
        self.assertFalse(view.target.semantic_labels_verified)
        self.assertFalse(view.regression.candidate_answerability_verified)
        self.assertNotIn("inputs",view.model_dump())

    def test_usage_scope_and_counts(self):
        row,summary=build()
        usage=project_report(row).evaluation_model_usage
        self.assertEqual(usage.reported_calls,8) # generator + 3 target + 4 regression judges
        self.assertEqual(usage.known.input_tokens,450)
        self.assertEqual(usage.known.output_tokens,90)
        self.assertEqual(summary["known_input_tokens"],450)
        self.assertEqual(summary["known_output_tokens"],90)

    def test_corrupted_report_fails_closed(self):
        row,_=build()
        row["report"]["target"]["results"][0]["metrics"]["faithfulness"]=.1
        with self.assertRaisesRegex(EvaluationReadError,"evaluation_report_integrity_error"):
            project_report(row)

    def test_requeued_job_cannot_expose_report(self):
        row,_=build();row["status"]="queued"
        with self.assertRaisesRegex(EvaluationReadError,"evaluation_report_not_ready"):
            project_report(row)
