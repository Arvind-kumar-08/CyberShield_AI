from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app.api.routes.admin_document_catalog_factory import catalog_router
from app.schemas.admin_document_catalog import DocumentSummary, VersionDetail
from app.services.knowledge_base import document_catalog_repository as repo

NOW = datetime.now(timezone.utc)


def version(**changes):
    return dict(id=uuid4(), version_number=2, status="ready", is_current=False,
                page_count=3, file_size_bytes=8192, created_at=NOW, chunk_count=8,
                embedded_chunk_count=8, job_id=uuid4(), job_status="succeeded") | changes


def document(**changes):
    return dict(id=uuid4(), source_id=uuid4(), source_name="CERT-In", source_is_active=True,
                title="Fixture", source_url="https://example.com/guide.pdf", document_type="pdf",
                language="en", jurisdiction="IN", is_active=True, created_at=NOW, updated_at=NOW,
                version_count=2, current_version_id=uuid4(), latest_version=version()) | changes


def full_version(doc, **changes):
    return doc["latest_version"] | dict(document_id=doc["id"], content_hash="a"*64,
                                        source_url=doc["source_url"], publication_date=None,
                                        fetched_at=NOW, verified_at=None) | changes


def db_document(doc):
    latest = doc["latest_version"] or {k: None for k in version()}
    return {k: v for k, v in doc.items() if k != "latest_version"} | {
        "latest_"+k: v for k, v in latest.items()
    }


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.conn = Mock()
        self.result = self.conn.execute.return_value
        self.doc = document()
        self.text = patch.object(repo, "_text", side_effect=lambda x: x)
        self.text.start()
        self.addCleanup(self.text.stop)

    def test_map_latest_not_current(self):
        row = repo._document(db_document(self.doc))
        self.assertEqual(row, self.doc)
        self.assertFalse(row["latest_version"]["is_current"])
        self.assertNotEqual(row["current_version_id"], row["latest_version"]["id"])
        DocumentSummary.model_validate(row)

    def test_map_versionless_document(self):
        doc = document(latest_version=None, current_version_id=None, version_count=0)
        self.assertEqual(repo._document(db_document(doc)), doc)

    def test_bound_list_filters_and_page(self):
        self.result.scalar_one.return_value = 3
        self.result.mappings.return_value.all.return_value = [db_document(self.doc)]
        source = uuid4()
        query = "test' OR 1=1 --"
        out = repo.list_documents(self.conn, search=query, source_id=source,
                                  is_active=False, status="ready", offset=1, limit=1)
        self.assertEqual(out, {"items": [self.doc], "total": 3, "limit": 1, "offset": 1})
        for call in self.conn.execute.call_args_list:
            sql, params = call.args
            self.assertNotIn(query, sql)
            self.assertEqual(params["source_id"], source)
            self.assertFalse(params["is_active"])
            self.assertIn("v.status = :status", sql)
        sql = self.conn.execute.call_args.args[0]
        self.assertIn("ORDER BY p.created_at DESC, p.id DESC", sql)
        self.assertNotIn("storage_key", sql)

    def test_empty_page_retains_count(self):
        self.result.scalar_one.return_value = 4
        self.result.mappings.return_value.all.return_value = []
        self.assertEqual(repo.list_documents(self.conn, offset=100)["total"], 4)

    def test_invalid_pagination(self):
        for limit, offset in [(0,0), (101,0), (1,-1), (1,100001), (True,0)]:
            with self.subTest(limit=limit, offset=offset), self.assertRaises(ValueError):
                repo.list_documents(self.conn, limit=limit, offset=offset)
        self.conn.execute.assert_not_called()

    def test_document_detail_and_missing(self):
        self.result.mappings.return_value.one_or_none.return_value = db_document(self.doc)
        self.assertEqual(repo.get_document(self.conn, self.doc["id"]), self.doc)
        self.result.mappings.return_value.one_or_none.return_value = None
        with self.assertRaisesRegex(repo.CatalogFailure, "document_not_found"):
            repo.get_document(self.conn, uuid4())

    def test_versions_page(self):
        self.result.scalar_one_or_none.return_value = self.doc["id"]
        self.result.scalar_one.return_value = 2
        self.result.mappings.return_value.all.return_value = [full_version(self.doc)]
        res = repo.list_versions(self.conn, self.doc["id"], limit=1)
        self.assertEqual(res["total"], 2)
        self.assertEqual(res["items"][0]["document_id"], self.doc["id"])
        self.assertIn("ORDER BY v.version_number DESC", self.conn.execute.call_args.args[0])

    def test_missing_parent(self):
        self.result.scalar_one_or_none.return_value = None
        with self.assertRaisesRegex(repo.CatalogFailure, "document_not_found"):
            repo.list_versions(self.conn, uuid4())
        self.assertEqual(self.conn.execute.call_count, 1)

    def test_version_scoped_to_parent(self):
        self.result.scalar_one_or_none.return_value = self.doc["id"]
        self.result.mappings.return_value.one_or_none.return_value = None
        vid = uuid4()
        with self.assertRaisesRegex(repo.CatalogFailure, "document_version_not_found"):
            repo.get_version(self.conn, self.doc["id"], vid)
        sql, params = self.conn.execute.call_args.args
        self.assertIn("v.document_id=:document_id AND v.id=:version_id", sql)
        self.assertEqual(params, {"document_id": self.doc["id"], "version_id": vid})

    def test_version_detail_for_legacy_without_job(self):
        self.result.scalar_one_or_none.return_value = self.doc["id"]
        row = full_version(self.doc, job_id=None, job_status=None)
        self.result.mappings.return_value.one_or_none.return_value = row
        self.assertEqual(repo.get_version(self.conn, self.doc["id"], row["id"]), row)
        VersionDetail.model_validate(row)


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.service = Mock()
        self.doc = document()
        self.ver = full_version(self.doc)
        self.headers = {"Authorization": "Bearer admin"}
        self.base = "/api/v1/admin/documents"
        self.detail = self.base + "/" + str(self.doc["id"])
        self.versions = self.detail + "/versions"
        self.version = self.versions + "/" + str(self.ver["id"])

        def require_admin(authorization: str | None = Header(None)):
            if authorization is None:
                raise HTTPException(401)
            if authorization != "Bearer admin":
                raise HTTPException(403)
            return SimpleNamespace(id=uuid4())

        app = FastAPI()
        @app.post(self.base + "/upload")
        def existing_upload():
            return {"existing": True}

        @app.middleware("http")
        async def correlation(request, call_next):
            request.state.http_request_id = "test-correlation"
            return await call_next(request)

        app.include_router(catalog_router(require_admin, self.service), prefix="/api/v1")
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_auth_all_catalog_routes(self):
        for url in (self.base,self.detail,self.versions,self.version):
            for headers, expected in [({},401),({"Authorization":"Bearer user"},403)]:
                self.assertEqual(self.client.get(url, headers=headers).status_code, expected)
        self.assertEqual(self.service.mock_calls, [])

    def test_list_success_and_no_store(self):
        self.service.list.return_value = {"items":[self.doc],"total":1,"limit":10,"offset":0}
        r = self.client.get(self.base, params={"source_id":str(self.doc["source_id"]),
                            "search":"  Guide ", "status":"ready","is_active":"true","limit":10},
                            headers=self.headers)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["cache-control"],"no-store")
        self.assertEqual(r.json()["items"][0]["id"],str(self.doc["id"]))
        self.service.list.assert_called_once_with(search="Guide",source_id=self.doc["source_id"],
                                                   is_active=True,status="ready",limit=10,offset=0)

    def test_invalid_query(self):
        for q in ("limit=101", "offset=-1", "status=queued", "source_id=invalid", "is_active=maybe"):
            self.assertEqual(self.client.get(self.base+"?"+q,headers=self.headers).status_code,422)
        self.service.list.assert_not_called()

    def test_detail(self):
        self.service.get.return_value = self.doc
        r = self.client.get(self.detail, headers=self.headers)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json()["latest_version"]["chunk_count"],8)

    def test_versions(self):
        self.service.versions.return_value = dict(document_id=self.doc["id"],items=[self.ver],
                                                   total=2,limit=1,offset=0)
        r = self.client.get(self.versions+"?limit=1",headers=self.headers)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json()["total"],2)
        self.service.versions.assert_called_once_with(self.doc["id"],limit=1,offset=0)

    def test_version_redacts_unlisted_internal_fields(self):
        self.service.version.return_value = self.ver | dict(storage_key="private/path",
                                                             embedding=[1,2],content="private text",
                                                             lease_token="secret")
        r = self.client.get(self.version,headers=self.headers)
        self.assertEqual(r.status_code,200)
        for key in ("storage_key","embedding","content","lease_token"):
            self.assertNotIn(key,r.json())

    def test_known_404(self):
        self.service.get.side_effect=repo.CatalogFailure("document_not_found")
        r=self.client.get(self.detail,headers=self.headers)
        self.assertEqual(r.status_code,404)
        self.assertEqual(r.json()["error_code"],"document_not_found")
        self.assertEqual(r.json()["request_id"],"test-correlation")
        self.assertEqual(r.headers["x-request-id"],"test-correlation")

    def test_known_503(self):
        self.service.list.side_effect=repo.CatalogFailure("document_catalog_unavailable")
        r=self.client.get(self.base,headers=self.headers)
        self.assertEqual(r.status_code,503)
        self.assertEqual(r.json()["error_code"],"document_catalog_unavailable")

    def test_existing_upload_still_routes(self):
        self.assertEqual(self.client.post(self.base+"/upload").json(),{"existing":True})

    def test_invalid_id(self):
        r=self.client.get(self.base+"/not-a-uuid",headers=self.headers)
        self.assertEqual(r.status_code,422)
        self.service.get.assert_not_called()

    def test_no_mutations(self):
        self.assertEqual(self.client.delete(self.detail,headers=self.headers).status_code,405)
        self.assertEqual(self.client.patch(self.detail,headers=self.headers,json={}).status_code,405)


if __name__ == "__main__":
    unittest.main()
