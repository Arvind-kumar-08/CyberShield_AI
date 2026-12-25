"""Read-only evaluation job monitoring with explicit safe report projection."""
from uuid import UUID
import re
from app.schemas.admin_evaluation import ReportView
from app.services.evaluation.dataset_candidates import canonical_bytes, sha256
from app.services.evaluation.job_contract import summary_metrics

STATUSES=("queued","running","needs_review","completed","failed","canceled")
ERRORS={
    "evaluation_job_not_found":(404,"Evaluation job not found."),
    "evaluation_report_not_ready":(409,"Evaluation report is not ready."),
    "evaluation_report_not_found":(404,"No stored evaluation report for this job."),
    "evaluation_report_integrity_error":(503,"Evaluation report integrity verification failed."),
    "evaluation_monitoring_unavailable":(503,"Evaluation monitoring is temporarily unavailable."),
}
class EvaluationReadError(RuntimeError):
    def __init__(self,code):
        if code not in ERRORS: raise ValueError("Unknown evaluation error")
        self.code=code
        super().__init__(code)

def _text(sql):
    from sqlalchemy import text
    return text(sql)

FROM=""" FROM evaluation_jobs j
 JOIN document_versions v ON v.id=j.version_id
 JOIN documents d ON d.id=v.document_id
 JOIN knowledge_sources s ON s.id=d.source_id """
FIELDS="""j.id,j.ingestion_job_id,d.id AS document_id,d.title AS document_title,
 s.id AS source_id,s.name AS source_name,v.id AS version_id,v.version_number,
 v.status AS version_status,v.is_current,j.status,j.profile,j.run_key,j.attempt_count,j.max_attempts,
 j.error_code,j.created_at,j.updated_at,j.available_at,j.started_at,j.finished_at,j.lease_expires_at,
 j.scope_sha256,j.dataset_sha256,j.report_sha256,j.summary,
 (j.report IS NOT NULL) AS has_report,transaction_timestamp() AS observed_at"""

def _where(*,status=None,document_id=None,version_id=None,source_id=None,profile=None,lease_expired=None):
    clauses=[]; params={}
    for key, col, value in (("status","j.status",status),("document_id","d.id",document_id),
                           ("version_id","v.id",version_id),("source_id","s.id",source_id),
                           ("profile","j.profile",profile)):
        if value is not None:
            clauses.append(f"{col}=:{key}");params[key]=value
    if lease_expired is not None:
        clauses.append("(j.status='running' AND coalesce(j.lease_expires_at<=transaction_timestamp(),false))=:lease_expired")
        params["lease_expired"]=lease_expired
    return (" WHERE "+" AND ".join(clauses) if clauses else ""),params

def _view(row):
    row=dict(row)
    if row["error_code"] is not None and not re.fullmatch(r"[a-z][a-z0-9_]{0,99}",row["error_code"]):
        row["error_code"]="unclassified_failure"
    try:
        if row["summary"] is not None: row["summary"]=summary_metrics(row["summary"])
    except (TypeError,ValueError):
        raise EvaluationReadError("evaluation_monitoring_unavailable") from None
    row["lease_expired"]=bool(row["status"]=="running" and row["lease_expires_at"] is not None
                              and row["lease_expires_at"]<=row["observed_at"])
    row["review_required"]=row["status"]=="needs_review"
    end=row["observed_at"] if row["status"]=="running" else row["finished_at"] if row["status"] in ("needs_review","completed","failed","canceled") else None
    row["latest_attempt_elapsed_seconds"]=max(0.,(end-row["started_at"]).total_seconds()) if end is not None and row["started_at"] is not None else None
    return row

def list_jobs(conn,*,limit=50,offset=0,**filters):
    if type(limit) is not int or not 1<=limit<=100 or type(offset) is not int or not 0<=offset<=100000:
        raise ValueError("Invalid pagination")
    where,params=_where(**filters)
    counts=conn.execute(_text("SELECT count(*) AS total,transaction_timestamp() AS observed_at"+FROM+where),params).mappings().one()
    rows=conn.execute(_text("SELECT "+FIELDS+FROM+where+" ORDER BY j.created_at DESC,j.id DESC LIMIT :limit OFFSET :offset"),
                      {**params,"limit":limit,"offset":offset}).mappings().all()
    return dict(items=[_view(r) for r in rows],total=counts["total"],limit=limit,offset=offset,observed_at=counts["observed_at"])

def get_job(conn,job_id):
    row=conn.execute(_text("SELECT "+FIELDS+FROM+" WHERE j.id=:id"),{"id":job_id}).mappings().one_or_none()
    if row is None: raise EvaluationReadError("evaluation_job_not_found")
    return _view(row)

def summarize_jobs(conn,**filters):
    where,params=_where(**filters)
    counts=", ".join(f"count(*) FILTER (WHERE j.status='{s}') AS {s}" for s in STATUSES)
    row=conn.execute(_text("SELECT count(*) AS total,"+counts+
        ",count(*) FILTER (WHERE j.status='running' AND j.lease_expires_at<=transaction_timestamp()) AS expired_running"
        ",count(*) FILTER (WHERE j.report IS NOT NULL) AS reports_available,transaction_timestamp() AS observed_at"+FROM+where),params).mappings().one()
    return dict(total=row["total"],counts={s:row[s] for s in STATUSES},expired_running=row["expired_running"],
                reports_available=row["reports_available"],observed_at=row["observed_at"])

def project_report(row):
    if row is None: raise EvaluationReadError("evaluation_job_not_found")
    if row["status"] not in ("needs_review","completed"):
        raise EvaluationReadError("evaluation_report_not_ready")
    raw=row["report"]
    if raw is None: raise EvaluationReadError("evaluation_report_not_found")
    try:
        # Hash original canonical report before projection. Bound work and fail closed.
        if type(raw) is not dict or len(canonical_bytes(raw))>65536 or sha256(raw)!=row["report_sha256"]:
            raise ValueError("digest mismatch")
        if (raw["job_id"]!=str(row["id"]) or raw["version_id"]!=str(row["version_id"]) or
            raw["attempt"]!=row["attempt_count"] or raw["scope_sha256"]!=row["scope_sha256"] or
            raw["frozen_dataset_sha256"]!=row["dataset_sha256"] or
            raw["target"]["scope"]["version_id"]!=str(row["version_id"]) or
            raw["regression"]["dataset_sha256"]!=row["dataset_sha256"]):
            raise ValueError("identity mismatch")
        # Never expose raw inputs, questions, answer text, or arbitrary unknown JSON keys.
        scopes={}
        for arm in ("baseline","candidate"):
            scope=raw["regression"]["scopes"][arm]
            versions=scope["versions"]
            if type(versions) is not dict or not versions or sha256(versions)!=scope["sha256"]:
                raise ValueError("invalid scope")
            scopes[arm]={"sha256":scope["sha256"],"versions":[
                {"version_id":str(UUID(k)),"source_sha256":v[0],"chunk_count":v[1]}
                for k,v in sorted(versions.items())]}
        projected={**raw,"stored_report_sha256":row["report_sha256"],"integrity_verified":True,
                   "regression":{**raw["regression"],"scopes":scopes}}
        return ReportView.model_validate(projected)
    except (KeyError,TypeError,ValueError,IndexError,AttributeError,OverflowError,RecursionError):
        raise EvaluationReadError("evaluation_report_integrity_error") from None

def get_report(conn,job_id):
    row=conn.execute(_text("""SELECT id,version_id,status,attempt_count,scope_sha256,dataset_sha256,report_sha256,report
        FROM evaluation_jobs WHERE id=:id"""),{"id":job_id}).mappings().one_or_none()
    return project_report(row)
