from types import SimpleNamespace
from uuid import uuid4
from unittest import TestCase
from unittest.mock import Mock,patch
from fastapi import FastAPI,Header,HTTPException
from fastapi.testclient import TestClient
from app.api.routes.admin_deletion_factory import deletion_router
from app.services.knowledge_base import deletion_repository as repo

ID=uuid4()
VERSION=uuid4()
PROTECTED={uuid4()}
ACTOR=uuid4()

def version(**changes):
    return dict(version_id=VERSION,version_status="ready",is_current=False,job_id=uuid4(),
                job_status="succeeded",lease_token=None,lease_expires_at=None)|changes

class PolicyTests(TestCase):
    def test_terminal_ready(self):
        repo.ensure_deletable([version()],PROTECTED)
    def test_terminal_failure(self):
        repo.ensure_deletable([version(version_status="failed",job_status="failed")],PROTECTED)
    def test_no_versions(self):
        repo.ensure_deletable([],PROTECTED)
    def test_snapshot_protected(self):
        with self.assertRaisesRegex(repo.DeleteFailure,"delete_snapshot_protected"):
            repo.ensure_deletable([version()],{VERSION})
    def test_published(self):
        for changes in (dict(is_current=True),dict(version_status="published")):
            with self.subTest(changes=changes),self.assertRaisesRegex(repo.DeleteFailure,"delete_published_protected"):
                repo.ensure_deletable([version(**changes)],PROTECTED)
    def test_legacy(self):
        with self.assertRaisesRegex(repo.DeleteFailure,"delete_legacy_protected"):
            repo.ensure_deletable([version(job_id=None)],PROTECTED)
    def test_active_jobs(self):
        for changes in (dict(job_status="queued"),dict(job_status="running"),
                        dict(job_status="awaiting_review"),dict(lease_token=uuid4()),
                        dict(lease_expires_at="not empty")):
            with self.subTest(changes=changes),self.assertRaisesRegex(repo.DeleteFailure,"delete_ingestion_in_progress"):
                repo.ensure_deletable([version(**changes)],PROTECTED)
    def test_inconsistent_jobs(self):
        with self.assertRaisesRegex(repo.DeleteFailure,"delete_inconsistent_state"):
            repo.ensure_deletable([version(job_status="failed")],PROTECTED)
    def test_all_versions_checked(self):
        with self.assertRaisesRegex(repo.DeleteFailure,"delete_legacy_protected"):
            repo.ensure_deletable([version(),version(job_id=None)],PROTECTED)
    def test_fail_closed_scope(self):
        for scope in (None,{},{"bad":None},[],[VERSION]):
            with self.subTest(scope=scope),self.assertRaisesRegex(repo.DeleteFailure,"delete_scope_unavailable"):
                repo.snapshot_ids(scope)
    def test_scope_uuid(self):
        self.assertEqual(repo.snapshot_ids({str(VERSION):("hash",1)}),{VERSION})


class RepositoryTests(TestCase):
    def setUp(self):
        self.conn=Mock()
        self.sql=patch.object(repo,"sql",side_effect=lambda q:q);self.sql.start();self.addCleanup(self.sql.stop)
        self.lock=patch.object(repo,"begin_delete");self.lock.start();self.addCleanup(self.lock.stop)
        self.rows=patch.object(repo,"versions_for_target",return_value=[version(storage_key="data/knowledge_base/uploads/"+"a"*32+".pdf")]);self.rows.start();self.addCleanup(self.rows.stop)
        self.conn.execute.return_value.scalar_one_or_none.return_value=ID
        self.conn.execute.return_value.scalar_one.return_value=False
    def test_missing_document(self):
        self.conn.execute.return_value.scalar_one_or_none.return_value=None
        with self.assertRaisesRegex(repo.DeleteFailure,"document_not_found"):
            repo.delete(self.conn,"document",ID,PROTECTED)
    def test_document_deletion_order(self):
        cleanup=repo.delete(self.conn,"document",ID,PROTECTED)
        self.assertEqual(cleanup[0][0],VERSION)
        statements=[c.args[0].split()[2] for c in self.conn.execute.call_args_list if c.args[0].startswith("DELETE")]
        self.assertEqual(statements,["chunk_categories","document_chunks","ingestion_jobs","document_versions","documents"])
    def test_shared_file_not_removed(self):
        self.conn.execute.return_value.scalar_one.side_effect=[ID,True]
        self.assertEqual(repo.delete(self.conn,"document",ID,PROTECTED),[(VERSION,None)])
    def test_source_has_docs(self):
        self.conn.execute.return_value.scalar_one.return_value=True
        with self.assertRaisesRegex(repo.DeleteFailure,"source_has_documents"):
            repo.delete(self.conn,"source",ID,PROTECTED)
        self.assertFalse(any("DELETE" in c.args[0] for c in self.conn.execute.call_args_list))
    def test_source_empty(self):
        self.assertEqual(repo.delete(self.conn,"source",ID,PROTECTED),[])
        self.assertTrue(any("DELETE FROM knowledge_sources" in c.args[0] for c in self.conn.execute.call_args_list))
    def test_protected_no_mutation(self):
        with self.assertRaisesRegex(repo.DeleteFailure,"delete_snapshot_protected"):
            repo.delete(self.conn,"document",ID,{VERSION})
        self.assertFalse(any("DELETE" in c.args[0] for c in self.conn.execute.call_args_list))

class RouteTests(TestCase):
    def setUp(self):
        def admin(authorization:str|None=Header(None)):
            if not authorization: raise HTTPException(401)
            if authorization!="admin": raise HTTPException(403)
            return SimpleNamespace(id=ACTOR)
        app=FastAPI()
        self.scope={VERSION:("hash",1)}
        app.state.rag_scope=self.scope
        self.service=Mock()
        self.service.delete.return_value=dict(message="Document deleted.",deleted=True,cleanup_pending=0)
        app.include_router(deletion_router(admin,self.service),prefix="/api/v1")
        self.client=TestClient(app)
        self.doc=f"/api/v1/admin/documents/{ID}"
        self.source=f"/api/v1/admin/sources/{ID}"
        self.auth={"Authorization":"admin"}
    def test_auth(self):
        for h,status in (({},401),({"Authorization":"user"},403)):
            for url in (self.doc,self.source):
                self.assertEqual(self.client.delete(url,headers=h).status_code,status)
        self.service.delete.assert_not_called()
    def test_doc_success(self):
        r=self.client.delete(self.doc,headers=self.auth)
        self.assertEqual(r.status_code,200)
        self.assertTrue(r.json()["deleted"])
        self.assertEqual(r.headers["Cache-Control"],"no-store")
        self.service.delete.assert_called_once_with("document",ID,ACTOR,self.scope)
    def test_source_success(self):
        r=self.client.delete(self.source,headers=self.auth)
        self.assertEqual(r.status_code,200)
        self.service.delete.assert_called_once_with("source",ID,ACTOR,self.scope)
    def test_conflict_contract(self):
        self.service.delete.side_effect=repo.DeleteFailure("delete_snapshot_protected")
        r=self.client.delete(self.doc,headers=self.auth)
        self.assertEqual(r.status_code,409)
        self.assertEqual(r.json()["error_code"],"delete_snapshot_protected")
        self.assertIn("request_id",r.json())
    def test_bad_id(self):
        self.assertEqual(self.client.delete("/api/v1/admin/documents/not-uuid",headers=self.auth).status_code,422)
        self.service.delete.assert_not_called()

class CleanupTests(TestCase):
    def test_cleanup_managed_files(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app.services.knowledge_base.deletion_service import cleanup_version
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            key="data/knowledge_base/uploads/"+"a"*32+".pdf"
            f=root/key
            f.parent.mkdir(parents=True)
            f.write_bytes(b"fake")
            run=root/"data/knowledge_base/processing"/str(VERSION)/"run"
            run.mkdir(parents=True);(run/"chunks.jsonl").write_text("test")
            self.assertEqual(cleanup_version(root,VERSION,key),0)
            self.assertFalse(f.exists())
            self.assertFalse(run.parent.exists())
    def test_no_arbitrary_file_deletion(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app.services.knowledge_base.deletion_service import cleanup_version
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            f=root/"keep.pdf";f.write_bytes(b"keep")
            self.assertEqual(cleanup_version(root,VERSION,"keep.pdf"),1)
            self.assertTrue(f.exists())
    def test_shared_storage_skip(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app.services.knowledge_base.deletion_service import cleanup_version
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            f=root/"data/knowledge_base/uploads"/("a"*32+".pdf")
            f.parent.mkdir(parents=True);f.write_bytes(b"keep")
            self.assertEqual(cleanup_version(root,VERSION,None),0)
            self.assertTrue(f.exists())
