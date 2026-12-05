# CyberShield AI — Fraud Categories Model

Phase 2 · Database models · Step 5

## 1. Purpose

The `fraud_categories` table organizes fraud knowledge into a hierarchy. It will support category-aware retrieval, query routing, knowledge coverage analysis and administrative reporting. These downstream services are planned, not yet implemented.

## 2. Concept index and reading roadmap

| Concept name (search term) | Meaning and application | Status |
|---|---|---|
| Taxonomy design | Organize domain knowledge into named categories and subcategories. | Designed |
| Hierarchical data modelling | Represent parent-child structures in a relational database. | Model |
| Adjacency List Model | Store each node's immediate parent ID in the same table. | Model |
| Self-referencing foreign key | Reference another row in the same table. | Model |
| Referential integrity | Ensure a non-null parent ID refers to an existing row. | Model |
| Recursive ORM relationships | Navigate parent and child objects using SQLAlchemy. | Model |
| SQLAlchemy remote_side | Identify the remote parent side of a self-referential relationship. | Model |
| Bidirectional relationships / back_populates | Synchronize complementary parent and children attributes. | Model |
| Root, leaf, ancestor, descendant, subtree, depth | Vocabulary for hierarchical data. | Study |
| UUID v4 primary keys | Stable internal identifiers independent of names. | Model |
| URL slugs | Human-readable stable identifiers for API paths and filters. | Model |
| Unique constraints | Prevent duplicate slugs; PostgreSQL creates a supporting unique index. | Model |
| PostgreSQL regular expressions | Validate lowercase ASCII slug format using the `~` operator. | Model |
| CHECK constraints | Enforce nonempty names, valid slugs and no direct self-parent. | Model |
| Nullable foreign keys | NULL parent denotes a root category. | Model |
| ON DELETE RESTRICT | Prevent deleting a parent with dependent children. | Model |
| SQLAlchemy passive_deletes | Let the database enforce deletion policy rather than nulling child keys. | Model |
| B-tree foreign-key indexing | Index parent_id for child lookups and hierarchy traversal. | Model |
| Soft deactivation | Preserve records while excluding inactive categories from selected queries. | Model field; service pending |
| Server defaults / TIMESTAMPTZ | Database-generated creation time and default active state. | Model |
| Cycle detection / directed graphs | Prevent ancestor loops in category hierarchies. | Direct self-cycle only; full validation planned |
| Recursive CTE (WITH RECURSIVE) | Traverse descendants using an anchor and recursive query. | Example SQL |
| UNION ALL / termination condition | Combine recursive iterations until no further rows are produced. | Example SQL |
| PostgreSQL arrays / ANY | Track visited IDs to prevent revisiting a node during traversal. | Example SQL |
| Materialized Path | Alternative hierarchy model storing an ancestor path. | Study |
| Nested Set Model | Alternative hierarchy model using left/right boundaries. | Study |
| Closure Table | Alternative model storing ancestor-descendant pairs. | Study |
| Transaction isolation / concurrency control | Serialize hierarchy changes to prevent concurrent cycle creation. | Planned |
| Category-aware retrieval / metadata filtering | Use category labels to narrow retrieval candidates. | Planned |
| Category boosting / soft filtering | Improve ranking without automatically excluding other categories. | Planned |
| Query classification / query routing | Infer relevant fraud categories from a user query. | Planned |
| Many-to-many relationships / junction tables | Associate one chunk with multiple categories and vice versa. | Next step |
| ORM mapper configuration / DDL compilation | Check relationship configuration and generated PostgreSQL SQL. | Verification script |

“Model” means included in the proposed Python model, not independently verified in the local database.

## 3. Hierarchy example

```text
Financial Fraud
├── UPI Fraud
│   └── QR Code Fraud
└── Banking Fraud
Social Engineering
├── Phishing
├── Smishing
└── Digital Arrest Scam
Identity Fraud
└── Identity Theft
```

This is an illustrative project taxonomy, not an official fraud classification. Categories can overlap in meaning. Each category has one parent at most; chunks will be able to carry multiple category labels through `chunk_categories`.

## 4. Schema

| Column | PostgreSQL type | Rules |
|---|---|---|
| id | UUID | Primary key; application UUID v4 default |
| name | VARCHAR(100) | NOT NULL; nonempty after trimming spaces |
| slug | VARCHAR(100) | NOT NULL; unique; regex format |
| description | TEXT | Nullable |
| parent_id | UUID | Nullable FK to fraud_categories.id; RESTRICT; indexed |
| is_active | BOOLEAN | NOT NULL; default true |
| created_at | TIMESTAMPTZ | NOT NULL; server default now() |

## 5. Model reference

File: `app/models/fraud_category.py`

```python
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import CheckConstraint, Column, DateTime, Text, func, true
from sqlmodel import Field, Relationship, SQLModel


class FraudCategory(SQLModel, table=True):
    __tablename__ = "fraud_categories"
    __table_args__ = (
        CheckConstraint("length(trim(name)) > 0", name="ck_category_name_not_empty"),
        CheckConstraint("slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name="ck_category_slug_format"),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_category_not_own_parent"),
    )
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field(max_length=100, nullable=False)
    slug: str = Field(max_length=100, nullable=False, unique=True)
    description: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    parent_id: UUID | None = Field(default=None, foreign_key="fraud_categories.id",
                                  nullable=True, index=True, ondelete="RESTRICT")
    is_active: bool = Field(default=True, nullable=False,
                            sa_column_kwargs={"server_default": true()})
    created_at: datetime | None = Field(default=None, sa_column=Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()))
    parent: "FraudCategory" = Relationship(back_populates="children",
        sa_relationship_kwargs={"remote_side": "FraudCategory.id"})
    children: list["FraudCategory"] = Relationship(back_populates="parent",
                                                    passive_deletes="all")
```

Register `FraudCategory` in `app/models/__init__.py` alongside the existing four models. The parent relationship may return None for root nodes despite the quoted annotation.

## 6. Recursive CTE example

```sql
WITH RECURSIVE category_tree AS (
    SELECT id, name, slug, parent_id, 0 AS depth, ARRAY[id] AS path
    FROM fraud_categories
    WHERE slug = 'financial-fraud' AND is_active = true
    UNION ALL
    SELECT fc.id, fc.name, fc.slug, fc.parent_id,
           ct.depth + 1, ct.path || fc.id
    FROM fraud_categories fc
    JOIN category_tree ct ON fc.parent_id = ct.id
    WHERE fc.is_active = true AND NOT (fc.id = ANY(ct.path))
)
SELECT id, name, slug, parent_id, depth
FROM category_tree ORDER BY depth, name;
```

The anchor selects the root. Each recursive iteration finds children of the preceding iteration. The path guard avoids loops during reads; it does not prevent cycles from being written. Inactive branches are excluded by this query. Define consistent active-ancestor semantics before using categories in retrieval.

## 7. Compare hierarchy patterns

| Pattern | Advantage | Cost |
|---|---|---|
| Adjacency list | Simple inserts and moves | Recursive subtree reads |
| Materialized path | Efficient path/prefix lookups with suitable indexing | Descendant paths change on moves |
| Nested sets | Efficient subtree range reads | Boundary maintenance on writes |
| Closure table | Direct ancestor and descendant queries | Extra rows and maintenance |

Adjacency list is the initial choice because the taxonomy is expected to be small and manageable.

## 8. Verification and production considerations

Run `uv run --no-project python -m scripts.test_fraud_category_model` from the project root after creating the script from the implementation lesson. Verify `configure_mappers()`, root/child/grandchild navigation, and compiled DDL using `CreateTable` and `CreateIndex` with the PostgreSQL dialect. These checks do not execute database constraints.

After Alembic migrations, test duplicate slugs, invalid slug format, nonexistent parent, direct self-parent, restricted deletion and recursive traversal. Multi-level cycle prevention requires a write service with concurrency control (for example, a transaction-scoped advisory lock shared by all hierarchy writers, followed by ancestor validation). Category deactivation or reassignment that affects retrieval must update the knowledge base revision atomically. Do not expose unauthenticated administrative mutation endpoints. Avoid recursive serialization of both parent and children; use explicit response schemas and bounded traversal. Category classification can be wrong, so evaluate soft boosts before hard filters.

## 9. Further reading — official documentation entry points

These are suggested study resources, not sources independently browsed for this note.

- PostgreSQL recursive queries: https://www.postgresql.org/docs/16/queries-with.html
- PostgreSQL constraints: https://www.postgresql.org/docs/16/ddl-constraints.html
- PostgreSQL indexes: https://www.postgresql.org/docs/16/indexes.html
- PostgreSQL pattern matching: https://www.postgresql.org/docs/16/functions-matching.html
- SQLAlchemy self-referential relationships: https://docs.sqlalchemy.org/en/20/orm/self_referential.html
- SQLAlchemy relationship API: https://docs.sqlalchemy.org/en/20/orm/relationship_api.html
- SQLModel relationships: https://sqlmodel.tiangolo.com/tutorial/relationship-attributes/

Suggested learning order: relational constraints → adjacency lists → ORM self-references → recursive CTEs → cycle detection and concurrent writes → alternative hierarchy patterns → category-aware RAG retrieval.

## 10. Next step

Implement `chunk_categories`: junction tables, composite primary keys, association models, SQLModel link_model, reverse indexes, many-to-many joins and category-based retrieval. No database migration has been applied by this document.
