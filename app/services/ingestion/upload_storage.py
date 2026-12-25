"""Bounded copy, generated private path, hash and time-limited PDF probe."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from app.services.ingestion.upload_config import UploadConfig
from app.services.ingestion.upload_errors import UploadFailure

@dataclass(frozen=True)
class StoredPDF:
    path: Path
    storage_key: str
    content_hash: str
    file_size_bytes: int
    page_count: int


def probe_pdf(path: Path, cfg: UploadConfig) -> int:
    try:
        result = subprocess.run([sys.executable, str(Path(__file__).with_name('pdf_upload_probe.py')), str(path)],
                                capture_output=True, timeout=cfg.pdf_probe_timeout_seconds, check=False)
    except subprocess.TimeoutExpired:
        raise UploadFailure('pdf_validation_timeout') from None
    except OSError:
        raise UploadFailure('ingestion_upload_unavailable') from None
    if result.returncode != 0:
        raise UploadFailure('invalid_pdf')
    try:
        info = json.loads(result.stdout)
        if 'error' in info:
            if info['error'] not in ('invalid_pdf', 'encrypted_pdf', 'ingestion_upload_unavailable'):
                raise ValueError('Unexpected probe result')
            raise UploadFailure(info['error'])
        pages = info['pages']
        if type(pages) is not int or pages < 1:
            raise ValueError('Invalid pages')
    except (ValueError, KeyError, TypeError):
        raise UploadFailure('invalid_pdf') from None
    if pages > cfg.max_pdf_pages:
        raise UploadFailure('pdf_page_limit')
    return pages


def store_pdf(file, filename: str, content_type: str, cfg: UploadConfig) -> StoredPDF:
    if not filename or not filename.lower().endswith('.pdf') or content_type not in ('application/pdf', 'application/octet-stream'):
        raise UploadFailure('pdf_required')
    root = cfg.storage_root
    # Refuse symlinked upload directory or ancestor that points outside the intended root.
    if root.resolve() != root.absolute():
        raise UploadFailure('ingestion_upload_unavailable')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / (uuid4().hex + '.pdf')
    digest = sha256()
    size = 0
    created = False
    try:
        file.seek(0)
        first = file.read(65536)
        if not first.startswith(b'%PDF-'):
            raise UploadFailure('invalid_pdf')
        with path.open('xb') as out:
            created = True
            if os.name != 'nt':
                os.chmod(path, 0o600)
            data = first
            while data:
                size += len(data)
                if size > cfg.max_bytes:
                    raise UploadFailure('upload_too_large')
                digest.update(data)
                out.write(data)
                data = file.read(65536)
            out.flush()
            os.fsync(out.fileno())
        pages = probe_pdf(path, cfg)
        return StoredPDF(path, path.relative_to(cfg.project_root).as_posix(), digest.hexdigest(), size, pages)
    except BaseException:
        if created:
            path.unlink(missing_ok=True)
        raise
