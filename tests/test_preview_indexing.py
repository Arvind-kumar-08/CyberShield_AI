import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from app.services.embeddings.gemini_embedder import DIMENSION, MODEL, FORMAT_VERSION
from app.services.ingestion.document_preparation import PreparationInput, validate_artifacts
from app.services.ingestion.preview_indexing import (
    load_preview, embed_preview, IndexingError, ApprovedPreview,
)


class FakeEmbedder:
    def __init__(self):
        self.calls=[]
    def embed_documents(self,rows):
        self.calls.append(len(rows))
        return [[1.0]+[0.0]*(DIMENSION-1) for _ in rows]


class IndexingTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project=Path(tmp.name).resolve()
        key='data/knowledge_base/uploads/'+'a'*32+'.pdf'
        source=self.project/key
        source.parent.mkdir(parents=True)
        pdf=b'%PDF-synthetic'
        source.write_bytes(pdf)
        self.item=PreparationInput(uuid4(),key,hashlib.sha256(pdf).hexdigest(),len(pdf),2)
        self.run_id=uuid4().hex
        self.run=self.project/'data/knowledge_base/processing'/str(self.item.version_id)/self.run_id
        ex=self.run/'extraction'/self.item.content_hash/'mixed'/'full'
        ex.mkdir(parents=True)
        doc=b'{}'
        (ex/'document.json').write_bytes(doc)
        (ex/'manifest.json').write_text(json.dumps({'source_sha256':self.item.content_hash,
            'source_page_count':2,'processed_pages':[1,2],'full_document':True,'status':'success',
            'mode':'mixed','pipeline_version':'docling-v1'}))
        chunkdir=self.run/'chunking'
        chunkdir.mkdir()
        self.chunkfile=chunkdir/'chunks.jsonl'
        rows=[{'chunk_index':i,'content':f'Example {i}','section_title':'Test','token_count':4,
            'pipeline_version':'hybrid-v1','page_start':1,'page_end':1,
            'metadata':{'source_sha256':self.item.content_hash,'page_numbers':[1]}} for i in range(3)]
        self.chunkfile.write_text(''.join(json.dumps(row)+'\n' for row in rows))
        (chunkdir/'rejected.jsonl').write_text('')
        (chunkdir/'chunking_report.json').write_text(json.dumps({
            'source_sha256':self.item.content_hash,'extraction_json_sha256':hashlib.sha256(doc).hexdigest(),
            'max_tokens':384,'pipeline_version':'hybrid-v1','accepted_chunks':3,'rejected_chunks':0,
            'pages_with_chunks':[1],'pages_without_chunks':[2],'max_observed_tokens':4,
            'quality_gate_passed':True,'missing_table_refs':[]}))
        summary=validate_artifacts(self.run,self.item,'mixed')
        self.digest=summary['chunks_sha256']
        summary.update(version_id=str(self.item.version_id),run_id=self.run_id)
        (self.run/'preparation_summary.json').write_text(json.dumps(summary))

    def load(self, **kw):
        args=dict(project=self.project,item=self.item,run_id=self.run_id,expected_sha256=self.digest,reviewed_pages=[2])
        args.update(kw)
        return load_preview(**args)

    def test_valid_preview_and_batches(self):
        p=self.load()
        provider=FakeEmbedder()
        out=embed_preview(p,provider,batch_size=2)
        self.assertEqual(provider.calls,[2,1])
        self.assertEqual(len(out),3)
        for row in out:
            self.assertEqual(row['embedding_model'],MODEL)
            self.assertEqual(row['metadata']['embedding']['input_format'],FORMAT_VERSION)
            self.assertEqual(row['metadata']['ingestion_preview']['omitted_pages_reviewed'],[2])
            self.assertEqual(row['metadata']['ingestion_preview']['review_scope'],'omitted_pages_only')

    def test_wrong_approved_hash(self):
        with self.assertRaisesRegex(IndexingError,'preview_hash_mismatch'):
            self.load(expected_sha256='0'*64)

    def test_wrong_review_pages(self):
        with self.assertRaisesRegex(IndexingError,'omitted_page_review_mismatch'):
            self.load(reviewed_pages=[])

    def test_path_escape(self):
        with self.assertRaisesRegex(IndexingError,'invalid_run_id'):
            self.load(run_id='../../secret')

    def test_tampered_chunks(self):
        self.chunkfile.write_bytes(self.chunkfile.read_bytes().replace(b'Example',b'Changed'))
        with self.assertRaises(IndexingError):
            self.load()

    def test_tampered_report(self):
        report=self.run/'preparation_summary.json'
        data=json.loads(report.read_text())
        data['accepted_chunks']=22
        report.write_text(json.dumps(data))
        with self.assertRaisesRegex(IndexingError,'preview_summary_mismatch'):
            self.load()

    def test_bad_vector(self):
        provider=FakeEmbedder()
        provider.embed_documents=lambda batch:[[0.0]*DIMENSION for _ in batch]
        with self.assertRaises(ValueError):
            embed_preview(self.load(),provider)

    def test_count_mismatch(self):
        provider=FakeEmbedder()
        provider.embed_documents=lambda batch:[]
        with self.assertRaisesRegex(IndexingError,'embedding_count_mismatch'):
            embed_preview(self.load(),provider)

    def test_lease_failure_stops_next_batch(self):
        provider=FakeEmbedder()
        def check():
            if provider.calls: raise IndexingError('heartbeat_failed')
        with self.assertRaisesRegex(IndexingError,'heartbeat_failed'):
            embed_preview(self.load(),provider,batch_size=1,check=check)
        self.assertEqual(provider.calls,[1])

    def test_bad_batch_size(self):
        with self.assertRaisesRegex(IndexingError,'invalid_batch_size'):
            embed_preview(self.load(),FakeEmbedder(),batch_size=0)


if __name__=='__main__': unittest.main()
