"""Persist one bounded, payload-free report per evaluation job."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "b41a0701c001"
down_revision = "b41a0201c001"
branch_labels = None
depends_on = None

REPORT_CHECK = """report IS NULL OR (status IN ('completed','needs_review')
    AND jsonb_typeof(report)='object' AND octet_length(report::text)<=131072)"""

def upgrade():
    op.add_column("evaluation_jobs",sa.Column("report", JSONB(none_as_null=True), nullable=True))
    op.create_check_constraint("ck_eval_report_payload","evaluation_jobs",REPORT_CHECK)

def downgrade():
    if op.get_bind().execute(sa.text("SELECT EXISTS (SELECT 1 FROM evaluation_jobs WHERE report IS NOT NULL)")).scalar_one():
        raise RuntimeError("Refusing to discard persisted evaluation reports")
    op.drop_constraint("ck_eval_report_payload","evaluation_jobs",type_="check")
    op.drop_column("evaluation_jobs","report")
