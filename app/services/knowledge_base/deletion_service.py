"""Database deletion first, then best-effort managed artifact cleanup."""
import logging
import re
import shutil
from pathlib import Path, PurePosixPath
from uuid import UUID
from app.services.knowledge_base import deletion_repository as repo

logger=logging.getLogger(__name__)

def cleanup_version(project,version_id,storage_key):
    """Only remove server-generated upload files and that version's directory."""
    project=Path(project).resolve()
    base=project/"data"/"knowledge_base"
    processing=base/"processing"/str(UUID(str(version_id)))
    issues=0
    paths=[]
    if storage_key is not None:
        key=PurePosixPath(storage_key)
        if (key.parts[:3]!=("data","knowledge_base","uploads") or len(key.parts)!=4
                or not re.fullmatch(r"[0-9a-f]{32}\.pdf",key.name) or "\\" in storage_key):
            issues+=1
        else:
            paths.append((project.joinpath(*key.parts),False))
    paths.append((processing,True))
    for path,is_dir in paths:
        try:
            if path.resolve()!=path.absolute() or path.is_symlink():
                issues+=1
                continue
            if is_dir:
                if path.exists():
                    shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        except (OSError,RuntimeError):
            issues+=1
    return issues

class DeletionService:
    def __init__(self,engine,project):
        self.engine=engine
        self.project=project

    def delete(self,kind,resource_id,actor_id,scope):
        from sqlalchemy.exc import SQLAlchemyError,IntegrityError
        protected=repo.snapshot_ids(scope)
        try:
            with self.engine.begin() as conn:
                conn.execute(repo.sql("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
                cleanup=repo.delete(conn,kind,resource_id,protected)
        except IntegrityError as exc:
            state=getattr(exc.orig,"sqlstate",None) or getattr(exc.orig,"pgcode",None)
            if state=="23503":
                raise repo.DeleteFailure("delete_dependency_conflict") from None
            logger.warning("delete_database_failed error_type=%s",type(exc).__name__)
            raise repo.DeleteFailure("delete_unavailable") from None
        except SQLAlchemyError as exc:
            logger.warning("delete_database_failed error_type=%s",type(exc).__name__)
            raise repo.DeleteFailure("delete_unavailable") from None
        # Do not touch files before the DB commit succeeds. Storage failures
        # cannot roll back a committed delete; report them separately.
        pending=0
        for version_id,key in cleanup:
            count=cleanup_version(self.project,version_id,key)
            if count:
                pending+=count
                logger.warning("delete_cleanup_incomplete version_id=%s",version_id)
        logger.info("admin_delete actor_id=%s resource_type=%s resource_id=%s cleanup_pending=%s",
                    actor_id,kind,resource_id,pending)
        return {"message":"Document deleted." if kind=="document" else "Knowledge source deleted.",
                "deleted":True,"cleanup_pending":pending}
