import hashlib
import json
import time

from importlib.metadata import version
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from docling.chunking import HybridChunker

from docling_core.transforms.chunker.hierarchical_chunker import (
    ChunkingDocSerializer,
    ChunkingSerializerProvider,
)

from docling_core.transforms.chunker.tokenizer.huggingface import (
    HuggingFaceTokenizer,
)

from docling_core.transforms.serializer.markdown import (
    MarkdownParams,
    MarkdownTableSerializer,
)

from docling_core.types.doc import DoclingDocument

from transformers import AutoTokenizer


TOKENIZER_ID = "BAAI/bge-base-en-v1.5"
PIPELINE_VERSION = "hybrid-v1"


class TableSerializerProvider(ChunkingSerializerProvider):

    def get_serializer(self, doc):

        return ChunkingDocSerializer(
            doc=doc,
            table_serializer=MarkdownTableSerializer(),
            params=MarkdownParams(
                compact_tables=True,
                image_placeholder="",
            ),
        )


class DocumentChunker:

    def __init__(self, max_tokens: int = 384):

        if not 32 <= max_tokens <= 512:
            raise ValueError(
                "max_tokens must be between 32 and 512"
            )

        self.max_tokens = max_tokens

        # Load embedding model's tokenizer only
        self.hf_tokenizer = AutoTokenizer.from_pretrained(
            TOKENIZER_ID,
            trust_remote_code=False,
        )

        # Reserve space for special tokens
        special_tokens = (
            self.hf_tokenizer.num_special_tokens_to_add(
                pair=False
            )
        )

        tokenizer = HuggingFaceTokenizer(
            tokenizer=self.hf_tokenizer,
            max_tokens=max_tokens - special_tokens,
        )

        # Initialize HybridChunker
        self.chunker = HybridChunker(
            tokenizer=tokenizer,
            merge_peers=True,
            repeat_table_header=True,
            serializer_provider=TableSerializerProvider(),
        )

    def process(
        self,
        document_dir: Path,
        output_dir: Path,
    ) -> dict:

        started = time.perf_counter()

        # Load extraction manifest
        manifest = json.loads(
            (document_dir / "manifest.json").read_text(
                encoding="utf-8"
            )
        )

        # Allow only successful full extractions
        if (
            manifest["status"] != "success"
            or not manifest["full_document"]
        ):
            raise ValueError(
                "Expected a successful full-document extraction"
            )

        # Deserialize structured Docling document
        document_bytes = (
            document_dir / "document.json"
        ).read_bytes()

        document = DoclingDocument.model_validate_json(
            document_bytes
        )

        expected_pages = set(
            range(
                1,
                manifest["source_page_count"] + 1,
            )
        )

        if (
            set(document.pages) != expected_pages
            or set(manifest["processed_pages"]) != expected_pages
        ):
            raise ValueError(
                "Document page coverage does not match manifest"
            )

        if output_dir.exists():
            raise FileExistsError(
                f"Output already exists: {output_dir}"
            )

        records = []
        rejected = []
        skipped_empty = 0

        covered_pages = set()

        source_table_refs = {
            table.self_ref
            for table in document.tables
        }

        covered_table_refs = set()

        # Generate chunks
        for index, chunk in enumerate(
            self.chunker.chunk(dl_doc=document)
        ):

            raw_text = chunk.text.strip()

            captions = list(
                chunk.meta.captions or []
            )

            # Skip empty chunks without real captions
            if not raw_text and not any(
                c.strip() for c in captions
            ):
                skipped_empty += 1
                continue

            # Include document context
            content = self.chunker.contextualize(
                chunk
            ).strip()

            headings = list(
                chunk.meta.headings or []
            )

            items = chunk.meta.doc_items

            # Extract physical page numbers
            pages = sorted({
                prov.page_no
                for item in items
                for prov in item.prov
            })

            # Preserve document item references
            refs = sorted({
                item.self_ref
                for item in items
            })

            labels = sorted({
                item.label.value
                for item in items
            })

            # Count actual input tokens
            token_count = len(
                self.hf_tokenizer.encode(
                    content,
                    add_special_tokens=True,
                    truncation=False,
                )
            )

            # Build chunk record
            record = {
                "chunk_index": index,
                "content": content,
                "raw_text": raw_text,

                "section_title": (
                    " > ".join(headings) or None
                ),

                "page_start": (
                    pages[0] if pages else None
                ),

                "page_end": (
                    pages[-1] if pages else None
                ),

                "token_count": token_count,
                "pipeline_version": PIPELINE_VERSION,

                "metadata": {
                    "source_file": manifest["source_file"],
                    "source_sha256": manifest["source_sha256"],
                    "extraction_mode": manifest["mode"],
                    "extraction_pipeline": manifest["pipeline_version"],
                    "headings": headings,
                    "captions": captions,
                    "page_numbers": pages,
                    "doc_item_refs": refs,
                    "item_labels": labels,
                    "tokenizer": TOKENIZER_ID,
                    "max_tokens": self.max_tokens,
                },
            }

            # Chunk validation
            reasons = []

            if not content:
                reasons.append(
                    "empty_contextualized_text"
                )

            if (
                not pages
                or not set(pages).issubset(expected_pages)
            ):
                reasons.append(
                    "invalid_page_provenance"
                )

            if token_count > self.max_tokens:
                reasons.append(
                    "token_limit_exceeded"
                )

            if reasons:
                rejected.append({
                    **record,
                    "reasons": reasons,
                })
                continue

            records.append(record)

            covered_pages.update(pages)

            covered_table_refs.update(
                set(refs) & source_table_refs
            )

        # Calculate chunking statistics
        counts = [
            record["token_count"]
            for record in records
        ]

        missing_table_refs = sorted(
            source_table_refs - covered_table_refs
        )

        report = {
            "source_file": manifest["source_file"],
            "source_sha256": manifest["source_sha256"],

            "extraction_json_sha256": hashlib.sha256(
                document_bytes
            ).hexdigest(),

            "pipeline_version": PIPELINE_VERSION,
            "docling_core_version": version("docling-core"),
            "transformers_version": version("transformers"),

            "tokenizer": TOKENIZER_ID,
            "max_tokens": self.max_tokens,

            "accepted_chunks": len(records),
            "rejected_chunks": len(rejected),
            "skipped_empty_chunks": skipped_empty,

            "min_tokens": min(counts, default=0),
            "max_observed_tokens": max(counts, default=0),

            "avg_tokens": (
                round(mean(counts), 2)
                if counts
                else 0
            ),

            "pages_with_chunks": sorted(
                covered_pages
            ),

            "pages_without_chunks": sorted(
                expected_pages - covered_pages
            ),

            "source_tables": len(source_table_refs),

            "represented_tables": len(
                covered_table_refs
            ),

            "missing_table_refs": missing_table_refs,

            "quality_gate_passed": (
                bool(records)
                and not rejected
                and not missing_table_refs
            ),

            "elapsed_seconds": round(
                time.perf_counter() - started,
                2,
            ),
        }

        # Save outputs only after processing completes
        output_dir.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        with TemporaryDirectory(
            dir=output_dir.parent
        ) as temporary:

            staging = Path(temporary) / "output"
            staging.mkdir()

            for filename, rows in (
                ("chunks.jsonl", records),
                ("rejected.jsonl", rejected),
            ):

                with (staging / filename).open(
                    "w",
                    encoding="utf-8",
                ) as file:

                    for row in rows:

                        file.write(
                            json.dumps(
                                row,
                                ensure_ascii=False,
                            ) + "\n"
                        )

            (staging / "chunking_report.json").write_text(
                json.dumps(report, indent=2),
                encoding="utf-8",
            )

            staging.rename(output_dir)

        return report