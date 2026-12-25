"""Reuse the existing administrator authorization dependency."""
from app.api.auth_dependencies import require_admin
from app.db.database import engine
from app.api.routes.admin_evaluation_factory import evaluation_router
from app.services.evaluation.admin_service import EvaluationAdminService

router=evaluation_router(require_admin,EvaluationAdminService(engine))
