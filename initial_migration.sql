BEGIN;

CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL, 
    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);

-- Running upgrade  -> acb42c6acc37

CREATE TABLE fraud_categories (
    id UUID NOT NULL, 
    name VARCHAR(100) NOT NULL, 
    slug VARCHAR(100) NOT NULL, 
    description TEXT, 
    parent_id UUID, 
    is_active BOOLEAN DEFAULT true NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT ck_category_slug_format CHECK (slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'), 
    CONSTRAINT ck_category_name_not_empty CHECK (length(trim(name)) > 0), 
    CONSTRAINT ck_category_not_own_parent CHECK (parent_id IS NULL OR parent_id <> id), 
    FOREIGN KEY(parent_id) REFERENCES fraud_categories (id) ON DELETE RESTRICT, 
    UNIQUE (slug)
);

CREATE INDEX ix_fraud_categories_parent_id ON fraud_categories (parent_id);

CREATE TABLE knowledge_base_state (
    id INTEGER NOT NULL, 
    revision BIGINT DEFAULT 1 NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT ck_kb_state_singleton CHECK (id = 1), 
    CONSTRAINT ck_kb_state_revision_positive CHECK (revision >= 1)
);

CREATE TABLE knowledge_sources (
    id UUID NOT NULL, 
    name VARCHAR(150) NOT NULL, 
    website_url TEXT NOT NULL, 
    description TEXT, 
    is_active BOOLEAN DEFAULT true NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    UNIQUE (name)
);

CREATE TABLE documents (
    id UUID NOT NULL, 
    source_id UUID NOT NULL, 
    title VARCHAR(500) NOT NULL, 
    source_url TEXT NOT NULL, 
    document_type VARCHAR(30) NOT NULL, 
    language VARCHAR(10) NOT NULL, 
    jurisdiction VARCHAR(50) NOT NULL, 
    is_active BOOLEAN DEFAULT true NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT ck_documents_document_type CHECK (document_type IN ('pdf', 'html', 'json')), 
    CONSTRAINT ck_documents_title_not_empty CHECK (length(trim(title)) > 0), 
    FOREIGN KEY(source_id) REFERENCES knowledge_sources (id) ON DELETE RESTRICT
);

CREATE INDEX ix_documents_source_id ON documents (source_id);

CREATE TABLE document_versions (
    id UUID NOT NULL, 
    document_id UUID NOT NULL, 
    version_number INTEGER NOT NULL, 
    content_hash CHAR(64) NOT NULL, 
    storage_key TEXT NOT NULL, 
    source_url TEXT NOT NULL, 
    file_size_bytes BIGINT NOT NULL, 
    publication_date DATE, 
    fetched_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    verified_at TIMESTAMP WITH TIME ZONE, 
    page_count INTEGER, 
    status VARCHAR(30) DEFAULT 'pending' NOT NULL, 
    is_current BOOLEAN DEFAULT false NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT ck_version_current_published CHECK (NOT is_current OR status = 'published'), 
    CONSTRAINT ck_version_content_hash CHECK (content_hash ~ '^[0-9a-f]{64}$'), 
    CONSTRAINT ck_version_status CHECK (status IN ('pending', 'processing', 'ready', 'published', 'failed')), 
    CONSTRAINT ck_version_file_size CHECK (file_size_bytes > 0), 
    CONSTRAINT ck_version_page_count CHECK (page_count IS NULL OR page_count > 0), 
    CONSTRAINT ck_version_number_positive CHECK (version_number > 0), 
    FOREIGN KEY(document_id) REFERENCES documents (id) ON DELETE RESTRICT, 
    CONSTRAINT uq_document_content_hash UNIQUE (document_id, content_hash), 
    CONSTRAINT uq_document_version_number UNIQUE (document_id, version_number)
);

CREATE UNIQUE INDEX uq_document_current_version ON document_versions (document_id) WHERE is_current = true;

CREATE TABLE document_chunks (
    id UUID NOT NULL, 
    version_id UUID NOT NULL, 
    chunk_index INTEGER NOT NULL, 
    content TEXT NOT NULL, 
    section_title TEXT, 
    page_start INTEGER, 
    page_end INTEGER, 
    token_count INTEGER NOT NULL, 
    embedding VECTOR(768), 
    embedding_model VARCHAR(100), 
    pipeline_version VARCHAR(50) NOT NULL, 
    search_vector TSVECTOR GENERATED ALWAYS AS (
                setweight(
                    to_tsvector(
                        'simple',
                        coalesce(section_title, '')
                    ),
                    'A'
                )
                ||
                setweight(
                    to_tsvector(
                        'simple',
                        content
                    ),
                    'B'
                )
                ) STORED NOT NULL, 
    metadata JSONB DEFAULT '{}'::jsonb NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT ck_chunk_embedding_model CHECK (
            (embedding IS NULL AND embedding_model IS NULL)
            OR
            (embedding IS NOT NULL AND embedding_model IS NOT NULL)
            ), 
    CONSTRAINT ck_chunk_page_range CHECK (
            (page_start IS NULL AND page_end IS NULL)
            OR
            (
                page_start IS NOT NULL
                AND page_end IS NOT NULL
                AND page_start >= 1
                AND page_end >= page_start
            )
            ), 
    CONSTRAINT ck_chunk_index_non_negative CHECK (chunk_index >= 0), 
    CONSTRAINT ck_chunk_content_not_empty CHECK (length(trim(content)) > 0), 
    CONSTRAINT ck_chunk_token_count_positive CHECK (token_count > 0), 
    FOREIGN KEY(version_id) REFERENCES document_versions (id) ON DELETE RESTRICT, 
    CONSTRAINT uq_version_chunk_index UNIQUE (version_id, chunk_index)
);

CREATE INDEX ix_document_chunks_search_vector ON document_chunks USING gin (search_vector);

CREATE TABLE chunk_categories (
    chunk_id UUID NOT NULL, 
    category_id UUID NOT NULL, 
    PRIMARY KEY (chunk_id, category_id), 
    FOREIGN KEY(category_id) REFERENCES fraud_categories (id) ON DELETE CASCADE, 
    FOREIGN KEY(chunk_id) REFERENCES document_chunks (id) ON DELETE CASCADE
);

CREATE INDEX ix_chunk_categories_category_id ON chunk_categories (category_id);

INSERT INTO knowledge_base_state (id, revision) VALUES (1, 1);

INSERT INTO alembic_version (version_num) VALUES ('acb42c6acc37') RETURNING alembic_version.version_num;

COMMIT;

