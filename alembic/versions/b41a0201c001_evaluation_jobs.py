"""Create durable evaluation job queue (Phase 41.2)."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "b41a0201c001"
down_revision = "b37a0304c001"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table("evaluation_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("version_id", sa.Uuid(), sa.ForeignKey("document_versions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ingestion_job_id", sa.Uuid(), sa.ForeignKey("ingestion_jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("profile", sa.String(64), nullable=False),
        sa.Column("run_key", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        *[sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
          for name in ("available_at","created_at","updated_at")],
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(100)),
        *[sa.Column(name, sa.String(64)) for name in ("scope_sha256","dataset_sha256","report_sha256")],
        sa.Column("summary", postgresql.JSONB(none_as_null=True)),
        sa.UniqueConstraint("version_id","profile","run_key",name="uq_eval_job_identity"),
        sa.CheckConstraint("status IN ('queued','running','needs_review','completed','failed','canceled')", name='ck_eval_status'),
        sa.CheckConstraint('attempt_count >= 0 AND max_attempts BETWEEN 1 AND 10 AND attempt_count <= max_attempts', name='ck_eval_attempts'),
        sa.CheckConstraint("(status='running' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR (status<>'running' AND lease_token IS NULL AND lease_expires_at IS NULL)", name='ck_eval_lease'),
        sa.CheckConstraint("(status IN ('needs_review','completed','failed','canceled')) = (finished_at IS NOT NULL)", name='ck_eval_finished'),
        sa.CheckConstraint("profile ~ '^[a-z0-9][a-z0-9_-]{0,63}$' AND run_key ~ '^[a-z0-9][a-z0-9_-]{0,63}$'", name='ck_eval_keys'),
        sa.CheckConstraint("(scope_sha256 IS NULL AND dataset_sha256 IS NULL) OR (scope_sha256 IS NOT NULL AND dataset_sha256 IS NOT NULL AND scope_sha256 ~ '^[0-9a-f]{64}$' AND dataset_sha256 ~ '^[0-9a-f]{64}$')", name='ck_eval_input_digests'),
        sa.CheckConstraint("report_sha256 IS NULL OR report_sha256 ~ '^[0-9a-f]{64}$'", name='ck_eval_report_digest'),
        sa.CheckConstraint("summary IS NULL OR jsonb_typeof(summary)='object'", name='ck_eval_summary'),
        sa.CheckConstraint("(status IN ('completed','needs_review') AND scope_sha256 IS NOT NULL AND dataset_sha256 IS NOT NULL AND report_sha256 IS NOT NULL AND summary IS NOT NULL AND error_code IS NULL) OR (status NOT IN ('completed','needs_review') AND report_sha256 IS NULL AND summary IS NULL)", name='ck_eval_result'),
        sa.CheckConstraint("error_code IS NULL OR error_code ~ '^[a-z][a-z0-9_]{0,99}$'", name='ck_eval_error'),
    )
    op.create_index("ix_eval_job_ready","evaluation_jobs",["status","available_at","created_at"])
    op.create_index("ix_eval_job_lease","evaluation_jobs",["status","lease_expires_at"])
    op.create_index("ix_eval_job_ingestion","evaluation_jobs",["ingestion_job_id"])

def downgrade():
    if op.get_bind().execute(sa.text("SELECT EXISTS (SELECT 1 FROM evaluation_jobs)")).scalar_one():
        raise RuntimeError("Refusing to discard evaluation job history")
    op.drop_table("evaluation_jobs")
