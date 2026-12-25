import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import pymupdf
from app.services.ingestion.upload_config import UploadConfig
from app.services.ingestion.upload_errors import UploadFailure
from app.services.ingestion.upload_storage import store_pdf
from app.schemas.document_upload import UploadMetadata
from pydantic import ValidationError
from uuid import uuid4


def pdf_bytes(n=1, encrypted=False):
    with pymupdf.open() as doc:
        for _ in range(n): doc.new_page().insert_text((72,72),'Synthetic test')
        kwargs = {'encryption':pymupdf.PDF_ENCRYPT_AES_256,'owner_pw':'owner','user_pw':'secret'} if encrypted else {}
        return doc.tobytes(**kwargs)

class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name).resolve()
        class Config(UploadConfig):
            @property
            def project_root(self): return root
        self.cfg=Config(max_upload_mib=1,max_pdf_pages=2)
    def save(self,data,name='test.pdf',mime='application/pdf'):
        return store_pdf(io.BytesIO(data),name,mime,self.cfg)
    def reject(self,code,data,**kw):
        with self.assertRaises(UploadFailure) as e: self.save(data,**kw)
        self.assertEqual(e.exception.code,code)
        self.assertEqual(list(self.cfg.storage_root.glob('*.pdf')),[])
    def test_valid(self):
        data=pdf_bytes(); result=self.save(data,name='../../escape.pdf')
        self.assertEqual(result.path.parent,self.cfg.storage_root)
        self.assertEqual(result.content_hash,hashlib.sha256(data).hexdigest())
        self.assertEqual(result.page_count,1); self.assertEqual(result.path.read_bytes(),data)
        self.assertTrue(result.storage_key.startswith('data/knowledge_base/uploads/'))
    def test_mime(self): self.reject('pdf_required',pdf_bytes(),mime='image/png')
    def test_extension(self): self.reject('pdf_required',pdf_bytes(),name='x.exe')
    def test_magic(self): self.reject('invalid_pdf',b'not pdf')
    def test_corruption(self): self.reject('invalid_pdf',b'%PDF-1.4\ninvalid')
    def test_size(self): self.reject('upload_too_large',b'%PDF-'+b'x'*1048576)
    def test_encrypted(self): self.reject('encrypted_pdf',pdf_bytes(encrypted=True))
    def test_pages(self): self.reject('pdf_page_limit',pdf_bytes(3))
    def test_probe_failure(self):
        with patch('app.services.ingestion.upload_storage.probe_pdf',side_effect=UploadFailure('pdf_validation_timeout')):
            self.reject('pdf_validation_timeout',pdf_bytes())

    def test_metadata(self):

        invalid_urls = [
            "javascript:alert(1)",
            "https://user:secret@example.com",
        ]

        for url in invalid_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValidationError):
                    UploadMetadata(
                        source_id=uuid4(),
                        title="Test",
                        source_url=url,
                    )

        valid_urls = {
            "www.google.com": "https://www.google.com",
            "example.com": "https://example.com",
            "https://example.com/file.pdf":
                "https://example.com/file.pdf",
            "https://example.com/file.pdf#page=5":
                "https://example.com/file.pdf#page=5",
        }

        for url, expected in valid_urls.items():
            with self.subTest(url=url):

                metadata = UploadMetadata(
                    source_id=uuid4(),
                    title=" Test ",
                    source_url=url,
                )

                self.assertEqual(metadata.source_url, expected)
                self.assertEqual(metadata.title, "Test")
