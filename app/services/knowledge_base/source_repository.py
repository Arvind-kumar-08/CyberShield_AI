"""Source metadata operations; no provider calls or corpus changes."""
from uuid import uuid4

# Existing upload and staged importer use this same transaction-level lock.
INGESTION_LOCK=72415876319001
FIELDS=('name','website_url','description','is_active')
ERRORS={
    'source_not_found':(404,'Knowledge source not found.'),
    'source_name_conflict':(409,'A knowledge source with this name already exists.'),
    'source_state_change_protected':(409,'Source has associated documents. Change its activation state through the corpus-aware management flow.'),
    'source_management_unavailable':(503,'Knowledge source management is temporarily unavailable.'),
}

class SourceFailure(Exception):
    def __init__(self,code):
        if code not in ERRORS: raise ValueError('Unknown source error')
        self.code=code
        super().__init__(code)

def _text(sql):
    from sqlalchemy import text
    return text(sql)

def _lock(conn):
    conn.execute(_text("SET LOCAL lock_timeout = '5s'"))
    conn.execute(_text("SET LOCAL statement_timeout = '10s'"))
    conn.execute(_text('SELECT pg_advisory_xact_lock(:key)'),{'key':INGESTION_LOCK})

BASE="""SELECT s.id,s.name,s.website_url,s.description,s.is_active,s.created_at,s.updated_at,
    (SELECT count(*) FROM documents d WHERE d.source_id=s.id) AS document_count,
    (SELECT count(*) FROM documents d WHERE d.source_id=s.id AND d.is_active) AS active_document_count
    FROM knowledge_sources s"""

def list_sources(conn,*,search=None,is_active=None,limit=50,offset=0):
    if type(limit) is not int or not 1<=limit<=100 or type(offset) is not int or not 0<=offset<=100000:
        raise ValueError('Invalid paging')
    where=[]
    params={'limit':limit,'offset':offset}
    if search:
        where.append('strpos(lower(s.name),lower(:search)) > 0')
        params['search']=search
    if is_active is not None:
        where.append('s.is_active=:is_active')
        params['is_active']=is_active
    condition=' WHERE '+' AND '.join(where) if where else ''
    total=conn.execute(_text('SELECT count(*) FROM knowledge_sources s'+condition),params).scalar_one()
    rows=conn.execute(_text(BASE+condition+' ORDER BY lower(s.name),s.id LIMIT :limit OFFSET :offset'),params).mappings().all()
    return {'items':[dict(r) for r in rows],'total':total,'limit':limit,'offset':offset}

def get_source(conn,source_id,*,lock=False):
    row=conn.execute(_text(BASE+' WHERE s.id=:id'+(' FOR UPDATE OF s' if lock else '')),
                     {'id':source_id}).mappings().one_or_none()
    if row is None: raise SourceFailure('source_not_found')
    return dict(row)

def _unique_name(conn,name,source_id=None):
    sql='SELECT id FROM knowledge_sources WHERE lower(btrim(name))=lower(:name)'
    params={'name':name}
    if source_id is not None:
        sql+=' AND id<>:id';params['id']=source_id
    if conn.execute(_text(sql+' LIMIT 1'),params).first() is not None:
        raise SourceFailure('source_name_conflict')

def create_source(conn,payload):
    _lock(conn)
    values=payload.model_dump()
    _unique_name(conn,values['name'])
    source_id=uuid4()
    conn.execute(_text("""INSERT INTO knowledge_sources(id,name,website_url,description,is_active)
        VALUES (:id,:name,:website_url,:description,:is_active)"""),{**values,'id':source_id})
    return get_source(conn,source_id)

def patch_source(conn,source_id,payload):
    _lock(conn)
    before=get_source(conn,source_id,lock=True)
    proposed=payload.model_dump(exclude_unset=True)
    changed={k:v for k,v in proposed.items() if before[k]!=v}
    if not changed: return before
    # The fixed live evaluation snapshot requires all of its sources active.
    # Until corpus-aware publication/deletion exists, do not toggle ANY populated source.
    if 'is_active' in changed and before['document_count']!=0:
        raise SourceFailure('source_state_change_protected')
    if 'name' in changed: _unique_name(conn,changed['name'],source_id)
    # SQL identifiers restricted to server-owned allowlist.
    assignments=', '.join(f'{k}=:{k}' for k in FIELDS if k in changed)
    conn.execute(_text(f'UPDATE knowledge_sources SET {assignments},updated_at=clock_timestamp() WHERE id=:id'),
                 {**changed,'id':source_id})
    return get_source(conn,source_id)
