"""Read only indexed staged document chunks; no external calls in transactions."""
from uuid import UUID
from sqlalchemy import bindparam, text
from app.services.embeddings.gemini_embedder import MODEL, FORMAT_VERSION, DIMENSION
from app.services.evaluation.dataset_candidates import CandidateSource, Passage, CandidateError, sample_positions, MAX_CHARS

COMPATIBLE = """dc.embedding IS NOT NULL AND dc.embedding_model=:model
 AND vector_dims(dc.embedding)=:dimension
 AND dc.metadata #>> '{embedding,input_format}'=:format"""
# The sample is bounded by SQL before fetching text. Avoid pages without anchors.
ELIGIBLE = """dc.page_start >= 1 AND dc.page_end >= dc.page_start
 AND length(regexp_replace(trim(left(dc.content,:max_chars)), '[[:space:]]+', ' ', 'g')) >= 40"""

def load_candidate_source(engine, version_id: UUID):
    params = {"version": version_id, "model": MODEL, "dimension": DIMENSION,
              "format": FORMAT_VERSION, "max_chars": MAX_CHARS}
    with engine.begin() as conn:
        conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '10000ms'"))
        row = conn.execute(text(f"""
            SELECT dv.content_hash, count(dc.id) AS total,
                   count(dc.id) FILTER (WHERE {COMPATIBLE}) AS compatible,
                   count(dc.id) FILTER (WHERE {COMPATIBLE} AND {ELIGIBLE}) AS eligible
            FROM document_versions dv
            JOIN documents d ON d.id=dv.document_id
            JOIN knowledge_sources ks ON ks.id=d.source_id
            LEFT JOIN document_chunks dc ON dc.version_id=dv.id
            WHERE dv.id=:version AND dv.status='ready' AND NOT dv.is_current
                AND d.is_active AND ks.is_active
            GROUP BY dv.id,dv.content_hash
        """), params).mappings().one_or_none()
        if row is None:
            raise CandidateError("staged_version_unavailable")
        if not row["total"] or row["total"] != row["compatible"]:
            raise CandidateError("incompatible_or_empty_index")
        if not row["eligible"]:
            raise CandidateError("no_sampleable_passages")
        positions = sample_positions(row["eligible"])
        stmt = text(f"""
            WITH ranked AS (
                SELECT dc.id,dc.chunk_index,dc.page_start,dc.page_end,
                    left(dc.content,:max_chars) AS content,
                    row_number() OVER (ORDER BY dc.chunk_index,dc.id) AS position
                FROM document_chunks dc
                WHERE dc.version_id=:version AND {COMPATIBLE} AND {ELIGIBLE}
            )
            SELECT id,chunk_index,page_start,page_end,content FROM ranked
            WHERE position IN :positions ORDER BY position
        """).bindparams(bindparam("positions", expanding=True))
        selected = conn.execute(stmt, {**params, "positions": positions}).mappings().all()
        if len(selected) != len(positions):
            raise CandidateError("sample_count_mismatch")
        return CandidateSource(version_id, row["content_hash"], row["total"], MODEL, FORMAT_VERSION,
                               tuple(Passage(UUID(str(p["id"])), p["chunk_index"], p["page_start"],
                                             p["page_end"], p["content"]) for p in selected))
