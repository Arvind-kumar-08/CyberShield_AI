from datetime import datetime,timezone
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from uuid import uuid4

from fastapi import FastAPI,Header,HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.schemas.knowledge_sources import SourceCreate,SourcePatch
from app.api.routes.admin_sources_factory import source_router
from app.services.knowledge_base import source_repository as repo

def sample(**kwargs):
    return dict(id=uuid4(),name='Fixture',website_url='https://example.com',description=None,
                is_active=True,created_at=datetime.now(timezone.utc),updated_at=datetime.now(timezone.utc),
                document_count=0,active_document_count=0)|kwargs

class SchemaTests(unittest.TestCase):
    def test_create_normalizes(self):
        a=SourceCreate(name='  Test  ',website_url='https://example.com',description=' ')
        self.assertEqual(a.name,'Test');self.assertIsNone(a.description)

    def test_bad_urls(self):
        for url in ('file:///foo','javascript:alert(1)','https://u:p@example.com','https://example.com/#x','https://','https://a:99999','https://x\\y'):
            with self.subTest(url=url), self.assertRaises(ValidationError): SourceCreate(name='Test',website_url=url)

    def test_patch_empty_null_and_strict_bool(self):
        for value in ({},{'name':None},{'website_url':None},{'is_active':None},{'is_active':'false'},{'extra':1}):
            with self.subTest(value=value), self.assertRaises(ValidationError): SourcePatch(**value)

    def test_clear_description(self):
        self.assertEqual(SourcePatch(description=None).model_dump(exclude_unset=True),{'description':None})

    def test_name_too_long(self):
        with self.assertRaises(ValidationError): SourceCreate(name='a'*151,website_url='https://example.com')


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.conn=Mock()
        self.original=sample()
    def test_populated_source_protected(self):
        with patch.object(repo,'_lock'),patch.object(repo,'get_source',return_value=self.original|{'document_count':3}):
            with self.assertRaisesRegex(repo.SourceFailure,'source_state_change_protected'):
                repo.patch_source(self.conn,self.original['id'],SourcePatch(is_active=False))
            self.conn.execute.assert_not_called()
    def test_noop(self):
        with patch.object(repo,'_lock'),patch.object(repo,'get_source',return_value=self.original):
            self.assertEqual(repo.patch_source(self.conn,self.original['id'],SourcePatch(is_active=True)),self.original)
            self.conn.execute.assert_not_called()
    def test_patch_empty_source_uses_bound_parameters(self):
        modified=self.original|{'is_active':False}
        with patch.object(repo,'_lock'),patch.object(repo,'get_source',side_effect=[self.original,modified]),patch.object(repo,'_text',side_effect=lambda q:q):
            self.assertEqual(repo.patch_source(self.conn,self.original['id'],SourcePatch(is_active=False)),modified)
            sql,params=self.conn.execute.call_args.args
            self.assertIn('is_active=:is_active',sql);self.assertFalse(params['is_active'])
    def test_metadata_edit_allowed_populated(self):
        before=self.original|{'document_count':3}
        after=before|{'description':'New'}
        with patch.object(repo,'_lock'),patch.object(repo,'get_source',side_effect=[before,after]),patch.object(repo,'_text',side_effect=lambda q:q):
            self.assertEqual(repo.patch_source(self.conn,before['id'],SourcePatch(description='New')),after)
    def test_duplicate_name(self):
        self.conn.execute.return_value.first.return_value=(uuid4(),)
        with patch.object(repo,'_text',side_effect=lambda q:q):
            with self.assertRaisesRegex(repo.SourceFailure,'source_name_conflict'):
                repo._unique_name(self.conn,'Test')
    def test_search_bound(self):
        self.conn.execute.return_value.scalar_one.return_value=0
        self.conn.execute.return_value.mappings.return_value.all.return_value=[]
        with patch.object(repo,'_text',side_effect=lambda q:q):
            out=repo.list_sources(self.conn,search="x' OR 1=1 --",is_active=False,limit=10,offset=2)
            self.assertEqual(out['total'],0)
            for call in self.conn.execute.call_args_list:
                sql,params=call.args
                self.assertNotIn(params['search'],sql)
                self.assertFalse(params['is_active'])


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.service=Mock()
        self.row=sample()
        def fake_admin(authorization:str|None=Header(None)):
            if authorization is None: raise HTTPException(401)
            if authorization!='Bearer admin': raise HTTPException(403)
            return SimpleNamespace(id=uuid4())
        app=FastAPI()
        app.include_router(source_router(fake_admin,self.service),prefix='/api/v1')
        self.client=TestClient(app)
        self.addCleanup(self.client.close)
        self.url='/api/v1/admin/sources'
        self.headers={'Authorization':'Bearer admin'}

    def test_admin_required_all_routes(self):
        for method,path,payload in [('get','',None),('get','/'+str(self.row['id']),None),
                ('post','',{'name':'X','website_url':'https://example.com'}),
                ('patch','/'+str(self.row['id']),{'description':'x'})]:
            for auth,expected in (({},401),({'Authorization':'Bearer user'},403)):
                r=self.client.request(method,self.url+path,headers=auth,json=payload)
                self.assertEqual(r.status_code,expected)
        self.assertEqual(self.service.mock_calls,[])
    def test_create(self):
        self.service.create.return_value=self.row
        r=self.client.post(self.url,headers=self.headers,json={'name':'Fixture','website_url':'https://example.com'})
        self.assertEqual(r.status_code,201)
        self.assertEqual(r.json()['id'],str(self.row['id']))
        self.assertEqual(r.headers['cache-control'],'no-store')
    def test_list_filters(self):
        self.service.list.return_value={'items':[self.row],'limit':5,'offset':1,'total':2}
        r=self.client.get(self.url+'?search=Fix&is_active=true&limit=5&offset=1',headers=self.headers)
        self.assertEqual(r.status_code,200)
        self.service.list.assert_called_once_with(search='Fix',is_active=True,limit=5,offset=1)
    def test_invalid_pagination(self):
        r=self.client.get(self.url+'?limit=101',headers=self.headers)
        self.assertEqual(r.status_code,422);self.service.list.assert_not_called()
    def test_detail(self):
        self.service.get.return_value=self.row
        self.assertEqual(self.client.get(self.url+'/'+str(self.row['id']),headers=self.headers).status_code,200)
    def test_patch(self):
        self.service.patch.return_value=self.row|{'description':'new'}
        r=self.client.patch(self.url+'/'+str(self.row['id']),headers=self.headers,json={'description':'new'})
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json()['description'],'new')
    def test_known_conflict_contract(self):
        self.service.create.side_effect=repo.SourceFailure('source_name_conflict')
        r=self.client.post(self.url,headers=self.headers,json={'name':'Fixture','website_url':'https://example.com'})
        self.assertEqual(r.status_code,409)
        self.assertEqual(r.json()['error_code'],'source_name_conflict')
        self.assertEqual(r.json()['request_id'],r.headers['x-request-id'])
    def test_not_found(self):
        self.service.get.side_effect=repo.SourceFailure('source_not_found')
        r=self.client.get(self.url+'/'+str(uuid4()),headers=self.headers)
        self.assertEqual(r.status_code,404)


if __name__=='__main__':unittest.main()
