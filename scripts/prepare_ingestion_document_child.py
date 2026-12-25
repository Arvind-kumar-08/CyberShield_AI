"""Run only in the Docling virtual environment; no database/provider imports."""
import argparse
from pathlib import Path


def main():
    parser=argparse.ArgumentParser(description='Extract and chunk one already validated PDF')
    parser.add_argument('--pdf',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--threads',type=int,default=4)
    parser.add_argument('--mode',choices=['mixed','scanned'],default='mixed')
    args=parser.parse_args()
    from app.services.ingestion.docling_extractor import DoclingExtractor
    from app.services.ingestion.document_chunker import DocumentChunker
    print('Starting Docling extraction',flush=True)
    extracted=DoclingExtractor(mode=args.mode,threads=args.threads).extract(args.pdf,args.output/'extraction')
    print('Extraction complete; starting chunking',flush=True)
    report=DocumentChunker(max_tokens=384).process(extracted,args.output/'chunking')
    print('Chunking complete; quality gate:',report['quality_gate_passed'],flush=True)
    # A failed structural gate is review-required, not a subprocess crash.
    # Parent verifies all outputs and reports gate state separately.

if __name__=='__main__': main()
