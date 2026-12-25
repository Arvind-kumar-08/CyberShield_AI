import unittest
from unittest.mock import MagicMock
from uuid import uuid4
from datetime import datetime,timezone
from app.services.ingestion.job_repository import (_limits,claim_next,heartbeat,require_live_lease,
    recover_expired,fail_job,JobLease,LostLease,QueueInvariantError)

class RepositoryTests(unittest.TestCase):
    def lease(self):
        return JobLease(uuid4(),uuid4(),uuid4(),1,datetime.now(timezone.utc),'safe.pdf','a'*64,1)
    def test_invalid_limits(self):
        for seconds in (0,14,3601,True):
            with self.subTest(seconds=seconds),self.assertRaises(ValueError): _limits(seconds)
        for attempts in (0,11,False):
            with self.subTest(attempts=attempts),self.assertRaises(ValueError): _limits(max_attempts=attempts)
    def test_empty_queue(self):
        conn=MagicMock();conn.execute.return_value.mappings.return_value.first.return_value=None
        self.assertIsNone(claim_next(conn)); self.assertEqual(conn.execute.call_count,1)
        self.assertIn('SKIP LOCKED',str(conn.execute.call_args.args[0]))
    def test_invalid_batch(self):
        conn=MagicMock()
        with self.assertRaises(ValueError): recover_expired(conn,batch_size=0)
        conn.execute.assert_not_called()
    def test_stale_lease(self):
        conn=MagicMock();conn.execute.return_value.scalar_one_or_none.return_value=None
        with self.assertRaises(LostLease): heartbeat(conn,self.lease())
        self.assertEqual(conn.execute.call_count,1)
    def test_invalid_error_code(self):
        conn=MagicMock()
        with self.assertRaises(ValueError): fail_job(conn,self.lease(),error_code='unsafe error body')
        conn.execute.assert_not_called()
    def test_version_transition_guard(self):
        conn=MagicMock(); conn.execute.return_value.mappings.return_value.first.return_value={'job_id':uuid4(),'version_id':uuid4()}; conn.execute.return_value.rowcount=0
        with self.assertRaises(QueueInvariantError): claim_next(conn)
        self.assertEqual(conn.execute.call_count,2)
    def test_empty_recovery(self):
        conn=MagicMock();conn.execute.return_value.mappings.return_value.all.return_value=[]
        self.assertEqual(recover_expired(conn),{'requeued':0,'failed':0})
