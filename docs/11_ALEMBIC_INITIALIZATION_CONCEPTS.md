# CyberShield AI — Alembic and Database Migrations

Phase 3 · Step 1: Initialization and technical study guide

## 1. Objective and current status

Set up version-controlled PostgreSQL schema migrations for the seven SQLModel knowledge-base tables: knowledge_sources, documents, document_versions, document_chunks, fraud_categories, chunk_categories and knowledge_base_state. The project uses synchronous SQLModel/SQLAlchemy, psycopg, PostgreSQL with pgvector, and uv with requirements.txt.

This stage covers initialization only. Environment configuration, migration generation, review, execution, seeding and integration tests are subsequent steps. Local execution has not been independently verified.

## 2. Technical concept index

Use the exact names below as search terms for independent study.

| Technical concept | Definition and project application | Status |
|---|---|---|
| Database Schema | Blueprint of tables, columns, types, constraints and indexes. Our seven models describe the intended schema. | Previously designed |
| Schema Evolution | Changing a schema over the application's lifetime while managing existing data. | Studied |
| Database Migration | A controlled change to schema or data, recorded as a migration script. | Studied |
| Schema Version Control | Tracking database changes as ordered revisions in source control. | Initialization |
| Data Definition Language (DDL) | SQL operations such as CREATE, ALTER and DROP that change schema. | Studied |
| Data Manipulation Language (DML) | Operations such as INSERT, UPDATE and DELETE that change records. | Studied; seeding later |
| Object-Relational Mapping (ORM) | Mapping Python objects to relational tables through SQLModel and SQLAlchemy. | Existing foundation |
| SQLAlchemy MetaData | Collection of table definitions that Alembic can compare with the database. | Configuration next |
| Model Registration | Importing all model modules so their table definitions populate metadata. | Configuration next |
| Database Introspection | Reading existing database definitions through SQLAlchemy inspection/reflection. | Planned |
| Schema Diffing | Comparing desired metadata with reflected database schema. | Planned |
| Migration Autogeneration | Generating candidate migration operations from schema differences. | Planned |
| Migration Environment | env.py configures connections, metadata and migration execution. | Scaffold |
| Migration Context | Alembic configuration controlling migration operations, dialect and comparison behaviour. | Configuration next |
| Migration Script Template | Mako template used to render new revision files. | Scaffold |
| Revision ID | Unique identifier for a migration script. | Studied |
| Down Revision | Parent revision identifier or identifiers. | Studied |
| Migration Base | Starting point before migrations are applied. | Studied |
| Migration Head | Tip of a migration branch. | Studied |
| Current Revision | Revision or heads currently recorded in the target database. | Studied |
| Directed Acyclic Graph (DAG) | Dependency graph of migration revisions without cycles. | Studied |
| Multiple Heads | Independent migration branch tips, often arising from parallel development. | Studied |
| Merge Revision | Revision joining multiple migration branches. | Studied |
| Upgrade | Applying forward migration operations. | Planned |
| Downgrade | Executing explicitly defined reverse migration operations; may lose data. | Planned |
| Transaction Rollback | Aborting uncommitted database changes, distinct from downgrading a committed migration. | Studied |
| Migration Version Table | alembic_version records applied revision heads, not a full audit log. | Planned |
| Schema Drift | Divergence between expected schema and actual database structure. | Studied |
| Environment-Based Configuration | Loading connection configuration from existing settings and environment variables. | Configuration next |
| Secret Management | Keeping database passwords out of committed migration configuration and logs. | Required |
| Migration Lifecycle | Author, review, test, deploy and verify schema changes. | Studied |
| Backward-Compatible Migrations | Changes compatible with application versions during deployment. | Further study |
| Expand and Contract Pattern | Add compatible schema, migrate consumers/data, then remove obsolete schema. | Further study |
| Data Backfilling | Populating existing records with values required by a new schema. | Further study |
| Zero-Downtime Migrations | Coordinating compatible changes and minimizing blocking during live deployment. | Further study |
| Transactional DDL | Executing supported schema changes within a transaction. PostgreSQL supports much, but not all, DDL in transaction blocks. | Further study |
| Migration Locking | Coordinating migration runners and understanding database locks acquired by DDL. | Further study |
| Database Seeding | Inserting required initial records, such as knowledge_base_state ID 1. | Planned |
| Offline Migration Mode | Rendering SQL without applying it to a live database. | Further study |
| Online Migration Mode | Executing migration operations through a database connection. | Configuration next |

## 3. Why Alembic instead of create_all()?

SQLModel.metadata.create_all() creates missing tables but does not evolve existing tables to match changed model definitions. Alembic records explicit schema changes as revision scripts and supports forward and reverse operations. It is not a backup system and cannot guarantee that a downgrade restores deleted data.

Example schema evolution (illustrative only; do not execute against our existing models):

```sql
ALTER TABLE fraud_categories ADD COLUMN description TEXT;
ALTER TABLE fraud_categories ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT TRUE;
```

These changes preserve existing rows but may acquire locks. More complex migrations can require backfills and compatibility planning.

## 4. Initialization procedure (Windows CMD)

Run from the CyberShield_AI project root:

```cmd
.venv\Scripts\activate
uv run --no-project alembic --version
uv pip check
uv run --no-project alembic init alembic
dir alembic
dir alembic.ini
```

If dependencies are missing, run `uv pip install -r requirements.txt`. Initialize only once; inspect an existing Alembic directory rather than overwriting it. The initialization command generates files, not database tables.

```text
CyberShield_AI/
├── alembic.ini
├── alembic/
│   ├── env.py
│   ├── script.py.mako
│   ├── README
│   └── versions/
├── app/
├── docs/
├── scripts/
├── tests/
├── .env
├── .env.example
└── requirements.txt
```

| File | Responsibility |
|---|---|
| alembic.ini | Migration location, configuration and logging. Do not hardcode credentials. |
| env.py | Load metadata, configure migration context and database connection. |
| script.py.mako | Template for new revision scripts. |
| versions/ | Version-controlled migration scripts. |
| README | Generated migration environment notes. |

Next step will connect env.py to settings.DATABASE_URL and register all models:

```python
from sqlmodel import SQLModel
import app.models

target_metadata = SQLModel.metadata
```

This snippet alone is not a complete env.py configuration.

## 5. Revision graph and migration scripts

```text
base → a1 (initial schema) → b2 (new tables) → c3 (indexes/head)
```

A database at a1 must apply b2 and c3 to reach head. Parallel development can create multiple heads; a merge revision can join them. The alembic_version table records the currently applied heads.

Illustrative migration (not a file to add to CyberShield AI):

```python
from alembic import op
import sqlalchemy as sa

revision = "b2"
down_revision = "a1"


def upgrade():
    op.add_column("fraud_categories", sa.Column("description", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("fraud_categories", "description")
```

The downgrade drops stored descriptions. Transaction rollback instead cancels uncommitted changes. Backups and tested recovery procedures remain necessary.

## 6. Command reference

Prefix these commands with `uv run --no-project` in our project. Only initialization is required at this stage.

| Alembic command | Purpose |
|---|---|
| alembic init alembic | Generate migration scaffold once |
| alembic revision -m "message" | Create an empty revision |
| alembic revision --autogenerate -m "message" | Generate candidate schema differences |
| alembic upgrade head | Apply pending migrations to a single head |
| alembic upgrade +1 | Apply one forward revision in a linear history |
| alembic downgrade -1 | Reverse one revision; potentially destructive |
| alembic current | Inspect database revision |
| alembic heads | Inspect available revision heads |
| alembic history | Inspect revision history |
| alembic show head | Inspect head revision details |
| alembic check | Detect pending changes supported by autogeneration |
| alembic stamp REVISION | Record revision without applying its schema operations |
| alembic upgrade head --sql | Render migration SQL for review |

Never use stamp to conceal schema drift. Do not execute upgrade, downgrade or autogeneration until the environment is configured and the target database is confirmed.

## 7. Production considerations for upcoming steps

- Review every generated migration. Autogeneration is not perfect: renames, some check constraints, server defaults, extensions and custom PostgreSQL types may require manual handling.
- Verify pgvector extension availability and ensure the migration uses a fixed embedding dimension rather than mutable runtime configuration.
- Review generated TSVECTOR columns, JSONB defaults, partial unique indexes, foreign-key deletion rules and composite keys.
- Seed the singleton knowledge-base state in a reviewed migration. Do not assume table creation inserts its initial row.
- Keep migration scripts in Git; avoid editing revisions already deployed to shared environments.
- Use a dedicated migration runner in production, not concurrent automatic migrations in every API worker. Separate migration and runtime database privileges when deploying.
- Test upgrades and destructive downgrades in disposable databases. Back up valuable data before risky changes.

## 8. Recommended study order and official references

1. Database schema, DDL and DML — [PostgreSQL SQL commands](https://www.postgresql.org/docs/current/sql-commands.html).
2. Metadata and model registration — [SQLAlchemy MetaData](https://docs.sqlalchemy.org/en/20/core/metadata.html).
3. Migration environment, revisions, upgrades and downgrades — [Alembic tutorial](https://alembic.sqlalchemy.org/en/latest/tutorial.html).
4. Schema diffing and limitations — [Alembic autogeneration](https://alembic.sqlalchemy.org/en/latest/autogenerate.html).
5. DAG, multiple heads and merge revisions — [Alembic branches](https://alembic.sqlalchemy.org/en/latest/branches.html).
6. Schema evolution and locks — [PostgreSQL ALTER TABLE](https://www.postgresql.org/docs/current/sql-altertable.html) and [explicit locking](https://www.postgresql.org/docs/current/explicit-locking.html).
7. Backfills and expand/contract — study after basic migration execution; these are additional production patterns, not implemented in this stage.

Reference URLs are provided for independent reading and have not been live-verified in this turn.

## 9. Checkpoint and next step

- [ ] Verify Alembic installation.
- [ ] Initialize scaffold once.
- [ ] Verify alembic.ini, env.py, script.py.mako and versions/.
- [ ] Next: configure env.py with existing settings and all seven models.
- [ ] Generate and review initial migration.
- [ ] Apply migration, seed initial state, verify constraints and test concurrency.

Design decision: generic synchronous Alembic environment, matching the existing synchronous SQLModel stack. No database migration, seeding, local file edit or live database test was performed while preparing this guide.
