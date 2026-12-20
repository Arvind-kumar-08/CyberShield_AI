"""Wire admin monitoring to the existing database-backed authorization dependency."""
import os

from app.api.auth_dependencies import require_admin
from app.api.monitoring_router import create_monitoring_router
from app.core.config import settings


def payload_access_enabled():
    env = str(getattr(settings.APP_ENV, "value", settings.APP_ENV)).strip().lower()
    return (env in {"local", "dev", "development"}
            and os.environ.get("OBSERVABILITY_ADMIN_PAYLOAD_ACCESS", "").strip().lower() in {"true", "1", "yes", "on"})


router = create_monitoring_router(require_admin, payload_access_enabled)
