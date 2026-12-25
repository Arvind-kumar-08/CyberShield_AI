"""Small subprocess: inspect PDF structure, do not render or run document actions."""
import json
import sys

def inspect_pdf(path):
    import pymupdf
    with pymupdf.open(path, filetype='pdf') as doc:
        if not doc.is_pdf or doc.is_repaired:
            return {'error': 'invalid_pdf'}
        if doc.needs_pass or doc.is_encrypted or doc.xref_get_key(-1, 'Encrypt')[0] != 'null':
            return {'error': 'encrypted_pdf'}
        if doc.page_count <= 0:
            return {'error': 'invalid_pdf'}
        return {'pages': doc.page_count}

if __name__ == '__main__':
    try:
        result = inspect_pdf(sys.argv[1])
    except ImportError:
        result = {'error': 'ingestion_upload_unavailable'}
    except Exception:
        result = {'error': 'invalid_pdf'}
    print(json.dumps(result))
