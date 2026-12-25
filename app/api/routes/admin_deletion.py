from pathlib import Path
from app.api.auth_dependencies import require_admin
from app.db.database import engine
from app.api.routes.admin_deletion_factory import deletion_router
from app.services.knowledge_base.deletion_service import DeletionService

router=deletion_router(require_admin,DeletionService(engine,Path(__file__).resolve().parents[3]))
