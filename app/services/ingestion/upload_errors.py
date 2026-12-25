"""Public, server-owned upload errors; never include PDF or DB exception text."""
ERRORS = {
    'upload_too_large': (413, 'The PDF or multipart request exceeds the upload limit.'),
    'invalid_upload_form': (422, 'Submit one PDF and valid document metadata.'),
    'pdf_required': (415, 'Only PDF files are accepted.'),
    'invalid_pdf': (422, 'The uploaded PDF is unreadable or malformed.'),
    'encrypted_pdf': (422, 'Encrypted PDFs are not accepted.'),
    'pdf_page_limit': (422, 'The PDF exceeds the configured page limit.'),
    'pdf_validation_timeout': (422, 'PDF validation exceeded its time limit.'),
    'knowledge_source_not_found': (404, 'The selected active knowledge source was not found.'),
    'duplicate_document_content': (409, 'A document with this exact PDF content already exists.'),
    'document_metadata_conflict': (409, 'Document metadata conflicts with an existing document.'),
    'ingestion_upload_busy': (503, 'Document upload is busy. Please retry shortly.'),
    'ingestion_upload_unavailable': (503, 'Document upload is temporarily unavailable.'),
}

class UploadFailure(Exception):
    def __init__(self, code: str):
        if code not in ERRORS:
            raise ValueError('Unknown upload error')
        self.code = code
        super().__init__(code)
