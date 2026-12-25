"""Add durable ingestion jobs without changing existing document tables."""
from alembic import op
import sqlalchemy as sa
revision = 'b37a0201c001'
down_revision = 'b35a0201c001'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('ingestion_jobs',
        sa.Column('id', sa.Uuid(), primary_key=True, nullable=False),
        sa.Column('version_id', sa.Uuid(), nullable=False),
        sa.Column('requested_by', sa.Uuid(), nullable=False),
        sa.Column('status', sa.String(20), nullable=False, server_default='queued'),
        sa.Column('attempt_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('error_code', sa.String(100), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(['version_id'], ['document_versions.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['requested_by'], ['users.id'], ondelete='RESTRICT'),
        sa.UniqueConstraint('version_id', name='uq_ingestion_job_version'),
        sa.CheckConstraint("status IN ('queued','running','succeeded','failed')", name='ck_ingestion_job_status'),
        sa.CheckConstraint('attempt_count >= 0', name='ck_ingestion_job_attempts'))
    op.create_index('ix_ingestion_jobs_status_created_at', 'ingestion_jobs', ['status','created_at'])

def downgrade():
    op.drop_index('ix_ingestion_jobs_status_created_at', table_name='ingestion_jobs')
    op.drop_table('ingestion_jobs')
