"""Rollback-only check of the actual existing PostgreSQL source schema."""
from uuid import uuid4
from pathlib import Path
from app.schemas.knowledge_sources import SourceCreate,SourcePatch
from app.services.knowledge_base import source_repository as repo

def check(value,message):
    if not value: raise RuntimeError(message)
    print('[PASS]',message)

def main():
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1]/'.env',override=False)
    from app.db.database import engine
    from sqlalchemy import text
    name='CyberShield rollback probe '+uuid4().hex
    try:
        with engine.connect() as conn:
            tx=conn.begin()
            try:
                row=repo.create_source(conn,SourceCreate(name=name,website_url='https://example.com',description='Rollback only'))
                sid=row['id']
                check(row['is_active'] and row['document_count']==0,'Create source with actual schema')
                try: repo.create_source(conn,SourceCreate(name=name.upper(),website_url='https://example.com'))
                except repo.SourceFailure as e: check(e.code=='source_name_conflict','Case-insensitive name collision')
                else: raise RuntimeError('Duplicate accepted')
                check(repo.get_source(conn,sid)['name']==name,'Read source')
                check(repo.list_sources(conn,search=name)['total']==1,'Search and pagination')
                check(repo.patch_source(conn,sid,SourcePatch(description=None))['description'] is None,'Clear description')
                check(not repo.patch_source(conn,sid,SourcePatch(is_active=False))['is_active'],'Deactivate empty source')
                check(repo.patch_source(conn,sid,SourcePatch(is_active=True))['is_active'],'Reactivate empty source')
                existing=conn.execute(text("""SELECT s.id,s.is_active FROM knowledge_sources s
                    WHERE EXISTS(SELECT 1 FROM documents d WHERE d.source_id=s.id) ORDER BY s.id LIMIT 1""")).mappings().first()
                if existing:
                    try:repo.patch_source(conn,existing['id'],SourcePatch(is_active=not existing['is_active']))
                    except repo.SourceFailure as e:check(e.code=='source_state_change_protected','Populated source activation protected')
                    else: raise RuntimeError('Populated source state changed')
                else: print('[SKIP] No populated source')
            finally:tx.rollback()
        with engine.connect() as conn:
            check(conn.execute(text('SELECT count(*) FROM knowledge_sources WHERE id=:id'),{'id':sid}).scalar_one()==0,'Rollback removed test source')
        print('SOURCE DB CHECK PASSED — no committed changes.')
    finally:engine.dispose()

if __name__=='__main__': main()
