"""Register admin-only knowledge-source routes."""
from app.api.auth_dependencies import require_admin
from app.db.database import engine
from app.api.routes.admin_sources_factory import source_router
from app.services.knowledge_base.source_service import SourceService

router=source_router(require_admin,SourceService(engine))
