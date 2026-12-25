"""Add fenced ingestion job leases; existing queued jobs are preserved."""
from alembic import op
import sqlalchemy as sa
revision = 'b37a0301c001'
down_revision = 'b37a0201c001'
branch_labels = None
depends_on = None


def upgrade():
    # No running jobs should exist before the first worker implementation.
    op.add_column('ingestion_jobs',sa.Column('lease_token',sa.Uuid(),nullable=True))
    for name in ('lease_expires_at','started_at','finished_at'):
        op.add_column('ingestion_jobs',sa.Column(name,sa.DateTime(timezone=True),nullable=True))
    op.create_check_constraint('ck_ingestion_job_lease','ingestion_jobs',
        "(status = 'running' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR (status <> 'running' AND lease_token IS NULL AND lease_expires_at IS NULL)")
    op.create_index('ix_ingestion_jobs_status_lease','ingestion_jobs',['status','lease_expires_at'])


def downgrade():
    op.drop_index('ix_ingestion_jobs_status_lease',table_name='ingestion_jobs')
    op.drop_constraint('ck_ingestion_job_lease','ingestion_jobs',type_='check')
    for name in ('finished_at','started_at','lease_expires_at','lease_token'):
        op.drop_column('ingestion_jobs',name)
