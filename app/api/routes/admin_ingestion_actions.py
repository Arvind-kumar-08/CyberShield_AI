from pathlib import Path
from app.api.auth_dependencies import require_admin
from app.db.database import engine
from app.api.routes.admin_ingestion_actions_factory import actions_router
from app.services.ingestion.job_actions import JobActions

router = actions_router(require_admin,JobActions(engine,Path(__file__).resolve().parents[3]))
