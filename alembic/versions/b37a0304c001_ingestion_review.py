"""Persist preparation identity and an explicit omitted-page review gate."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'b37a0304c001'
down_revision = 'b37a0301c001'
branch_labels = None
depends_on = None

STATUS = "status IN ('queued','running','awaiting_review','succeeded','failed')"
PREVIEW = """(preview_run_id IS NULL AND preview_chunks_sha256 IS NULL
AND preview_omitted_pages IS NULL AND preview_gate_passed IS NULL AND preview_approved_at IS NULL)
OR (preview_run_id IS NOT NULL AND preview_chunks_sha256 IS NOT NULL
AND preview_omitted_pages IS NOT NULL AND preview_gate_passed IS NOT NULL
AND jsonb_typeof(preview_omitted_pages) = 'array'
AND (preview_approved_at IS NULL OR preview_gate_passed))"""
REVIEW = """status <> 'awaiting_review' OR
(preview_run_id IS NOT NULL AND preview_gate_passed IS TRUE
AND preview_omitted_pages <> '[]'::jsonb AND preview_approved_at IS NULL)"""

def upgrade():
    op.add_column('ingestion_jobs',sa.Column('preview_run_id',sa.String(32),nullable=True))
    op.add_column('ingestion_jobs',sa.Column('preview_chunks_sha256',sa.String(64),nullable=True))
    op.add_column('ingestion_jobs',sa.Column('preview_omitted_pages',postgresql.JSONB(none_as_null=True),nullable=True))
    op.add_column('ingestion_jobs',sa.Column('preview_gate_passed',sa.Boolean(),nullable=True))
    op.add_column('ingestion_jobs',sa.Column('preview_approved_at',sa.DateTime(timezone=True),nullable=True))
    op.drop_constraint('ck_ingestion_job_status','ingestion_jobs',type_='check')
    op.create_check_constraint('ck_ingestion_job_status','ingestion_jobs',STATUS)
    op.create_check_constraint('ck_ingestion_job_preview','ingestion_jobs',PREVIEW)
    op.create_check_constraint('ck_ingestion_job_review','ingestion_jobs',REVIEW)

def downgrade():
    # Refuse to silently discard a persisted approval or preview provenance.
    bind=op.get_bind()
    if bind.execute(sa.text("SELECT count(*) FROM ingestion_jobs WHERE preview_run_id IS NOT NULL OR status='awaiting_review'")).scalar_one():
        raise RuntimeError('Cannot downgrade while worker preview records exist')
    op.drop_constraint('ck_ingestion_job_review','ingestion_jobs',type_='check')
    op.drop_constraint('ck_ingestion_job_preview','ingestion_jobs',type_='check')
    op.drop_constraint('ck_ingestion_job_status','ingestion_jobs',type_='check')
    op.create_check_constraint('ck_ingestion_job_status','ingestion_jobs',"status IN ('queued','running','succeeded','failed')")
    for name in ('preview_approved_at','preview_gate_passed','preview_omitted_pages','preview_chunks_sha256','preview_run_id'):
        op.drop_column('ingestion_jobs',name)
