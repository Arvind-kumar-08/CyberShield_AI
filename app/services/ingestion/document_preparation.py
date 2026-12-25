"""Isolated preparation preview. No DB or embedding imports or writes."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import time
from uuid import UUID, uuid4

class PreparationError(RuntimeError):
    pass

@dataclass(frozen=True)
class PreparationInput:
    version_id: UUID
    storage_key: str
    content_hash: str
    file_size_bytes: int
    page_count: int


def sha256_file(path):
    with path.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()


def source_path(project: Path, item: PreparationInput) -> Path:
    key=PurePosixPath(item.storage_key)
    # Only managed uploads, not historical snapshot PDF paths or arbitrary files.
    if (key.parts[:3]!=('data','knowledge_base','uploads') or len(key.parts)!=4
        or not re.fullmatch(r'[0-9a-f]{32}\.pdf',key.name) or '\\' in item.storage_key):
        raise PreparationError('invalid_storage_key')
    path=project.joinpath(*key.parts)
    if path.resolve()!=path.absolute() or not path.is_file():
        raise PreparationError('source_pdf_unavailable')
    if (type(item.file_size_bytes) is not int or item.file_size_bytes<=0 or
        path.stat().st_size!=item.file_size_bytes or not re.fullmatch(r'[a-f0-9]{64}',item.content_hash) or
        sha256_file(path)!=item.content_hash):
        raise PreparationError('source_integrity_mismatch')
    if type(item.page_count) is not int or item.page_count<1:
        raise PreparationError('invalid_page_count')
    return path


def _json(path):
    with path.open(encoding='utf-8') as f: return json.load(f)


def _rows(path):
    with path.open(encoding='utf-8') as f:
        for line in f:
            if line.strip(): yield json.loads(line)


def validate_artifacts(run: Path, item: PreparationInput, mode: str) -> dict:
    directory=run/'extraction'/item.content_hash/mode/'full'
    chunk_dir=run/'chunking'
    manifest=_json(directory/'manifest.json'); report=_json(chunk_dir/'chunking_report.json')
    pages=list(range(1,item.page_count+1))
    doc_json=directory/'document.json'
    if (manifest.get('source_sha256')!=item.content_hash or manifest.get('source_page_count')!=item.page_count
        or manifest.get('processed_pages')!=pages or manifest.get('full_document') is not True
        or manifest.get('status')!='success' or manifest.get('mode')!=mode
        or manifest.get('pipeline_version')!='docling-v1'):
        raise PreparationError('invalid_extraction_manifest')
    if (report.get('source_sha256')!=item.content_hash or report.get('extraction_json_sha256')!=sha256_file(doc_json)
        or report.get('max_tokens')!=384 or report.get('pipeline_version')!='hybrid-v1'):
        raise PreparationError('invalid_chunking_report')
    chunks=chunk_dir/'chunks.jsonl'; rejected=chunk_dir/'rejected.jsonl'
    seen=set(); covered=set(); accepted=0; maximum=0
    for row in _rows(chunks):
        index=row.get('chunk_index'); tok=row.get('token_count'); meta=row.get('metadata')
        if (type(index) is not int or index<0 or index in seen or type(tok) is not int or not 1<=tok<=384
            or not isinstance(row.get('content'),str) or not row['content'].strip()
            or row.get('pipeline_version')!='hybrid-v1' or not isinstance(meta,dict)
            or meta.get('source_sha256')!=item.content_hash):
            raise PreparationError('invalid_chunk_record')
        p=meta.get('page_numbers')
        if (not isinstance(p,list) or not p or any(type(n) is not int or not 1<=n<=item.page_count for n in p)
            or p!=sorted(set(p)) or row.get('page_start')!=p[0] or row.get('page_end')!=p[-1]):
            raise PreparationError('invalid_chunk_provenance')
        seen.add(index); covered.update(p); accepted+=1; maximum=max(maximum,tok)
    rejected_count=sum(1 for _ in _rows(rejected))
    missing=report.get('missing_table_refs')
    gate=report.get('quality_gate_passed')
    if (accepted!=report.get('accepted_chunks') or rejected_count!=report.get('rejected_chunks')
        or report.get('pages_with_chunks')!=sorted(covered)
        or report.get('pages_without_chunks')!=sorted(set(pages)-covered)
        or report.get('max_observed_tokens')!=maximum or type(gate) is not bool or not isinstance(missing,list)
        or gate != bool(accepted and not rejected_count and not missing)):
        raise PreparationError('inconsistent_chunking_report')
    return {'status':'structural_gate_passed' if gate else 'review_required',
            'source_sha256':item.content_hash,'source_page_count':item.page_count,
            'processed_page_count':len(pages),'mode':mode,'accepted_chunks':accepted,'rejected_chunks':rejected_count,
            'pages_without_chunks':report['pages_without_chunks'],'missing_table_refs':missing,
            'max_observed_tokens':maximum,'max_tokens':384,'quality_gate_passed':gate,
            'extraction_elapsed_seconds':manifest.get('elapsed_seconds'),'chunking_elapsed_seconds':report.get('elapsed_seconds'),
            'chunks_sha256':sha256_file(chunks),'extraction_manifest':str((directory/'manifest.json').relative_to(run)),
            'chunking_report':str((chunk_dir/'chunking_report.json').relative_to(run)),
            'chunks_file':str(chunks.relative_to(run)),'review_status':'not_reviewed'}


def child_env():
    # Allow only the host paths and caches needed by Python/Docling. Never pass
    # API keys, DATABASE_URL, JWT secrets, or the main venv's PYTHONPATH.
    allowed={'PATH','SYSTEMROOT','WINDIR','COMSPEC','TEMP','TMP','TMPDIR','USERPROFILE','HOMEDRIVE','HOMEPATH',
             'HOME','APPDATA','LOCALAPPDATA','PROGRAMDATA','PROGRAMFILES','PROGRAMFILES(X86)','NUMBER_OF_PROCESSORS',
             'LANG','LC_ALL','HF_HOME','HF_HUB_CACHE','HUGGINGFACE_HUB_CACHE','TRANSFORMERS_CACHE','XDG_CACHE_HOME'}
    result={k:v for k,v in os.environ.items() if k.upper() in allowed}
    result.update(PYTHONIOENCODING='utf-8',PYTHONNOUSERSITE='1')
    return result


def prepare_document(project: Path,item: PreparationInput,*,timeout_seconds=1800,threads=4,mode='mixed',docling_python=None):
    if type(timeout_seconds) is not int or not 30<=timeout_seconds<=7200 or type(threads) is not int or not 1<=threads<=16 or mode not in ('mixed','scanned'):
        raise PreparationError('invalid_preparation_settings')
    project=project.resolve(); pdf=source_path(project,item)
    interpreter=docling_python or project/'.venv-docling'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    if not interpreter.is_file(): raise PreparationError('docling_environment_missing')
    root=project/'data'/'knowledge_base'/'processing'/str(item.version_id)
    if root.resolve()!=root.absolute(): raise PreparationError('invalid_output_root')
    run=root/uuid4().hex; run.mkdir(parents=True,exist_ok=False,mode=0o700)
    started=time.monotonic()
    try:
        with (run/'processing.log').open('wb') as log:
            result=subprocess.run([str(interpreter),'-m','scripts.prepare_ingestion_document_child',
                '--pdf',str(pdf),'--output',str(run),'--threads',str(threads),'--mode',mode],cwd=project,
                env=child_env(),stdout=log,stderr=subprocess.STDOUT,timeout=timeout_seconds,check=False)
        if result.returncode!=0: raise PreparationError('docling_subprocess_failed')
        source_path(project,item)  # refuse outputs if the source changed during extraction
        summary=validate_artifacts(run,item,mode)
        summary.update(version_id=str(item.version_id),run_id=run.name,total_elapsed_seconds=round(time.monotonic()-started,2))
        target=run/'preparation_summary.json'; temp=target.with_suffix('.tmp')
        temp.write_text(json.dumps(summary,indent=2,ensure_ascii=False),encoding='utf-8'); temp.replace(target)
        return run,summary
    except subprocess.TimeoutExpired:
        raise PreparationError(f'docling_timeout; log={run / "processing.log"}') from None
    except (PreparationError,OSError,ValueError,KeyError,TypeError) as exc:
        code=str(exc) if isinstance(exc,PreparationError) else 'invalid_or_missing_artifact'
        raise PreparationError(f'{code}; log={run / "processing.log"}') from None
