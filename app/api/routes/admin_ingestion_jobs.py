from app.api.auth_dependencies import require_admin
from app.db.database import engine
from app.api.routes.admin_ingestion_jobs_factory import job_monitoring_router
from app.services.ingestion.job_monitoring_service import JobMonitoringService

router = job_monitoring_router(require_admin, JobMonitoringService(engine))
