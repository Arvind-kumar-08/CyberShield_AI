"""Verify ingestion image offline, or explicitly test extraction without application APIs."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv-docling/bin/python"
IMPORT_CODE = """
import sys, torch, onnxruntime, cv2, rapidocr
from app.services.ingestion.docling_extractor import DoclingExtractor
from app.services.ingestion.document_chunker import DocumentChunker
assert sys.version_info[:2] == (3, 12)
assert torch.version.cuda is None, 'Expected CPU-only PyTorch'
assert 'CPUExecutionProvider' in onnxruntime.get_available_providers()
print('Docling, RapidOCR dependencies, native imports, CPU torch and chunker: PASS')
"""

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--extract", action="store_true", help="Allow public model/tokenizer downloads; no database or paid APIs")
    a = p.parse_args()
    if sys.platform != "linux" or (os.getuid(), os.getgid()) != (10001, 10001):
        raise RuntimeError("Expected non-root Linux worker")
    if not PY.is_file() or (ROOT/".env").exists() or (ROOT/".git").exists():
        raise RuntimeError("Worker interpreter missing or host files present")
    if not (ROOT/"scripts/run_ingestion_worker.py").is_file():
        raise RuntimeError("Worker entrypoint missing")
    # Same isolation policy as the existing document preparation adapter.
    env = {k: v for k, v in os.environ.items() if k in
           {"PATH", "HOME", "HF_HOME", "LANG", "LC_ALL", "TMPDIR", "XDG_CACHE_HOME"}}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    if not a.extract:
        env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                   HF_HOME="/tmp/cybershield-smoke-hf", XDG_CACHE_HOME="/tmp/cybershield-smoke-cache")
    subprocess.run([str(PY), "-m", "pip", "check"], cwd=ROOT, env=env, check=True)
    subprocess.run([str(PY), "-c", IMPORT_CODE], cwd=ROOT, env=env, check=True)
    print("INGESTION IMAGE OFFLINE SMOKE TEST PASSED", flush=True)
    if a.extract:
        import fitz
        with TemporaryDirectory() as d:
            temporary = Path(d)
            pdf = temporary/"sample.pdf"
            with fitz.open() as doc:
                page = doc.new_page()
                page.insert_text((72, 72), "Cyber safety handbook", fontsize=18)
                page.insert_textbox(fitz.Rect(72, 110, 520, 350),
                    "Protect your accounts with unique passwords. Enable two-factor authentication. "
                    "Do not share your verification codes. Verify suspicious messages with trusted contacts.",
                    fontsize=12)
                doc.save(pdf)
            out = temporary/"output"
            subprocess.run([str(PY), "-m", "scripts.prepare_ingestion_document_child",
                            "--pdf", str(pdf), "--output", str(out), "--threads", "2", "--mode", "mixed"],
                           cwd=ROOT, env=env, timeout=1800, check=True)
            manifests = list((out/"extraction").rglob("manifest.json"))
            if len(manifests) != 1:
                raise RuntimeError("Expected exactly one extraction manifest")
            manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
            report = json.loads((out/"chunking/chunking_report.json").read_text(encoding="utf-8"))
            if manifest["processed_pages"] != [1] or not report["quality_gate_passed"]:
                raise RuntimeError("Extraction or chunk structural gate failed")
            if not (out/"chunking/chunks.jsonl").stat().st_size:
                raise RuntimeError("No chunks")
            print("SYNTHETIC PDF EXTRACTION AND CHUNKING PASSED")

if __name__ == "__main__":
    main()
