from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import sys
from threading import Event
import unittest
from unittest.mock import patch,Mock
from uuid import uuid4

from app.services.ingestion import background_worker as w
from app.services.ingestion.worker_repository import PreviewRef,WorkerStateError,ref_from_summary

RUN='a'*32
HASH='b'*64
class Engine:
    @contextmanager
    def begin(self): yield object()

class Keeper:
    def __init__(self,*args): pass
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def check(self): pass

class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.lease=SimpleNamespace(job_id=uuid4(),version_id=uuid4(),attempt_count=1)
        self.item=SimpleNamespace(version_id=self.lease.version_id,content_hash='c'*64,page_count=4)
        self.engine=Engine()
        self.provider=Mock()
        self.repo=SimpleNamespace(heartbeat=Mock(),recover_expired=Mock(return_value={'requeued':0,'failed':0}),
                                  claim_next=Mock(return_value=self.lease))
        patches=[patch.dict(sys.modules,{'app.services.ingestion.job_repository':self.repo}),
                 patch.object(w,'LeaseHeartbeat',Keeper),patch.object(w,'emit')]
        for p in patches: p.start(); self.addCleanup(p.stop)

    def test_ref_policies(self):
        self.assertTrue(PreviewRef(RUN,HASH,(),True).can_embed)
        self.assertFalse(PreviewRef(RUN,HASH,(2,),True).can_embed)
        self.assertTrue(PreviewRef(RUN,HASH,(2,),True,True).can_embed)
        self.assertFalse(PreviewRef(RUN,HASH,(),False).can_embed)

    def test_invalid_preview(self):
        for args in [('bad',HASH,(),True),(RUN,HASH,(2,1),True),(RUN,HASH,(True,),True),(RUN,HASH,(),False,True)]:
            with self.subTest(args=args),self.assertRaises(WorkerStateError): PreviewRef(*args)

    def summary(self,pages,gate=True):
        return {'version_id':str(self.item.version_id),'run_id':RUN,'source_sha256':self.item.content_hash,
                'chunks_sha256':HASH,'pages_without_chunks':pages,'quality_gate_passed':gate,'accepted_chunks':3}

    def test_summary_identity(self):
        s=self.summary([2]);s['version_id']='wrong'
        with self.assertRaises(WorkerStateError):ref_from_summary(self.item,Path(RUN),s)

    def test_page_out_of_range(self):
        with self.assertRaises(WorkerStateError):ref_from_summary(self.item,Path(RUN),self.summary([5]))

    def process(self):
        return w.process_claim(self.engine,self.lease,Path('.'),self.provider)

    def test_pause_without_provider(self):
        with patch.object(w,'claimed_item',return_value=(self.item,None)),patch.object(w,'prepare_document',return_value=(Path(RUN),self.summary([2]))),patch.object(w,'record_preview',return_value='awaiting_review'),patch.object(w,'embed_preview') as embed:
            self.assertEqual(self.process(),'awaiting_review')
            embed.assert_not_called()

    def test_failed_gate_never_embeds(self):
        with patch.object(w,'claimed_item',return_value=(self.item,None)),patch.object(w,'prepare_document',return_value=(Path(RUN),self.summary([],False))),patch.object(w,'record_preview',return_value='failed'),patch.object(w,'embed_preview') as embed:
            self.assertEqual(self.process(),'failed')
            embed.assert_not_called()

    def assert_success(self,ref):
        with patch.object(w,'claimed_item',return_value=(self.item,ref)),patch.object(w,'prepare_document',return_value=(Path(RUN),self.summary([]))) as prep,patch.object(w,'record_preview',return_value='running') as record,patch.object(w,'load_preview',return_value='preview') as load,patch.object(w,'embed_preview',return_value=['row']),patch.object(w,'source_path'),patch.object(w,'finalize',return_value=1):
            self.assertEqual(self.process(),'succeeded')
            if ref: prep.assert_not_called();record.assert_not_called()
            else: prep.assert_called_once();record.assert_called_once()
            load.assert_called_once_with(Path('.'),self.item,RUN,HASH,ref.omitted_pages if ref else ())

    def test_auto_no_omissions(self): self.assert_success(None)
    def test_resume_approved(self): self.assert_success(PreviewRef(RUN,HASH,(2,),True,True))

    def test_unapproved_never_embeds(self):
        with patch.object(w,'claimed_item',return_value=(self.item,PreviewRef(RUN,HASH,(2,),True))),patch.object(w,'embed_preview') as embed,patch.object(w,'retry_or_fail',return_value='failed') as fail:
            self.assertEqual(self.process(),'failed')
            embed.assert_not_called()
            self.assertTrue(fail.call_args.kwargs['permanent'])

    def test_provider_failure_requeues(self):
        with patch.object(w,'claimed_item',return_value=(self.item,PreviewRef(RUN,HASH,(),True))),patch.object(w,'load_preview'),patch.object(w,'embed_preview',side_effect=RuntimeError('secret')),patch.object(w,'retry_or_fail',return_value='queued') as fail,patch.object(w,'finalize') as finalize:
            self.assertEqual(self.process(),'queued')
            self.assertFalse(fail.call_args.kwargs['permanent'])
            finalize.assert_not_called()

    def test_finalize_uncertain_no_requeue(self):
        with patch.object(w,'claimed_item',return_value=(self.item,PreviewRef(RUN,HASH,(),True))),patch.object(w,'load_preview'),patch.object(w,'embed_preview',return_value=['row']),patch.object(w,'source_path'),patch.object(w,'finalize',side_effect=RuntimeError),patch.object(w,'retry_or_fail') as fail:
            self.assertEqual(self.process(),'uncertain')
            fail.assert_not_called()

    def test_poll_idle(self):
        self.repo.claim_next.return_value=None
        self.assertEqual(w.run_one(self.engine,Path('.'),self.provider),'idle')
        self.repo.recover_expired.assert_called_once()
    def test_once(self):
        with patch.object(w,'run_one',return_value='awaiting_review') as r:
            self.assertEqual(w.run_loop(self.engine,Path('.'),self.provider,Event(),once=True),0)
            r.assert_called_once()
    def test_stop_before_claim(self):
        stop=Event();stop.set()
        with patch.object(w,'run_one') as r:
            self.assertEqual(w.run_loop(self.engine,Path('.'),self.provider,stop),0)
            r.assert_not_called()

if __name__=='__main__': unittest.main()
