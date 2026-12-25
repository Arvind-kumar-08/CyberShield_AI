import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4
from app.services.ingestion.document_preparation import (PreparationInput,PreparationError,source_path,validate_artifacts,child_env,prepare_document)

class PreparationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name).resolve()
        key='data/knowledge_base/uploads/'+'a'*32+'.pdf';path=self.root/key;path.parent.mkdir(parents=True)
        data=b'%PDF-mock';path.write_bytes(data)
        self.item=PreparationInput(uuid4(),key,hashlib.sha256(data).hexdigest(),len(data),2)
        self.run=self.root/'run';self.run.mkdir()
    def artifact_fixture(self,run=None,gate=True):
        run=run or self.run;ex=run/'extraction'/self.item.content_hash/'mixed'/'full';ex.mkdir(parents=True)
        chunks=run/'chunking';chunks.mkdir(); doc=b'{}';(ex/'document.json').write_bytes(doc)
        (ex/'manifest.json').write_text(json.dumps({'source_sha256':self.item.content_hash,'source_page_count':2,
            'processed_pages':[1,2],'full_document':True,'status':'success','mode':'mixed','pipeline_version':'docling-v1'}))
        row={'chunk_index':0,'content':'Synthetic example','token_count':4,'pipeline_version':'hybrid-v1','page_start':1,'page_end':1,
            'metadata':{'source_sha256':self.item.content_hash,'page_numbers':[1]}}
        (chunks/'chunks.jsonl').write_text(json.dumps(row)+'\n'); (chunks/'rejected.jsonl').write_text('' if gate else '{"reasons":["token_limit_exceeded"]}\n')
        report={'source_sha256':self.item.content_hash,'extraction_json_sha256':hashlib.sha256(doc).hexdigest(),'max_tokens':384,
          'pipeline_version':'hybrid-v1','accepted_chunks':1,'rejected_chunks':0 if gate else 1,'pages_with_chunks':[1],
          'pages_without_chunks':[2],'max_observed_tokens':4,'quality_gate_passed':gate,'missing_table_refs':[]}
        (chunks/'chunking_report.json').write_text(json.dumps(report));return chunks,row,report
    def test_source(self): self.assertTrue(source_path(self.root,self.item).is_file())
    def test_path_escape(self):
        with self.assertRaises(PreparationError):source_path(self.root,replace(self.item,storage_key='../secret.pdf'))
    def test_bad_hash(self):
        with self.assertRaises(PreparationError):source_path(self.root,replace(self.item,content_hash='b'*64))
    def test_valid_artifact(self):
        self.artifact_fixture();summary=validate_artifacts(self.run,self.item,'mixed');self.assertTrue(summary['quality_gate_passed']);self.assertEqual(summary['review_status'],'not_reviewed')
    def test_review_required(self):
        self.artifact_fixture(gate=False); self.assertEqual(validate_artifacts(self.run,self.item,'mixed')['status'],'review_required')
    def test_inconsistent_gate(self):
        c,r,report=self.artifact_fixture(gate=False);report['quality_gate_passed']=True;(c/'chunking_report.json').write_text(json.dumps(report))
        with self.assertRaises(PreparationError):validate_artifacts(self.run,self.item,'mixed')
    def test_wrong_page(self):
        c,r,_=self.artifact_fixture();r['page_end']=3;(c/'chunks.jsonl').write_text(json.dumps(r)+'\n')
        with self.assertRaises(PreparationError):validate_artifacts(self.run,self.item,'mixed')
    def test_duplicate_index(self):
        c,r,_=self.artifact_fixture();(c/'chunks.jsonl').write_text((json.dumps(r)+'\n')*2)
        with self.assertRaises(PreparationError):validate_artifacts(self.run,self.item,'mixed')
    def test_env(self):
        with patch.dict(os.environ,{'GEMINI_API_KEY':'no','DATABASE_URL':'no','JWT_SECRET':'no','PYTHONPATH':'no'}):
            result=child_env();self.assertNotIn('GEMINI_API_KEY',result);self.assertNotIn('DATABASE_URL',result);self.assertNotIn('JWT_SECRET',result);self.assertNotIn('PYTHONPATH',result)
    def test_runner(self):
        interpreter=self.root/'worker.exe';interpreter.touch()
        def fake_run(command,**kwargs):
            self.artifact_fixture(Path(command[command.index('--output')+1]));return type('Result',(),{'returncode':0})()
        with patch('app.services.ingestion.document_preparation.subprocess.run',side_effect=fake_run):
            run,summary=prepare_document(self.root,self.item,docling_python=interpreter)
        self.assertTrue((run/'preparation_summary.json').exists());self.assertTrue(summary['quality_gate_passed'])
