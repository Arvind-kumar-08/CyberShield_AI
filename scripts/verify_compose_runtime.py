"""Read-only database/schema connectivity, Redis, Loki and local mount check."""
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import build_opener, ProxyHandler
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.runtime.migration import MigrationContext
from sqlalchemy import text
from app.db.database import engine
from app.db.redis import redis_client
from app.services.retrieval.snapshot_corpus import load_scope, verify_snapshot

def main():
    stage = "database"
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            if not conn.execute(text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname='vector')")).scalar_one():
                raise RuntimeError("Vector extension missing")
            stage = "migration_heads"
            current = set(MigrationContext.configure(conn).get_current_heads())
            expected = set(ScriptDirectory.from_config(Config("alembic.ini")).get_heads())
            if current != expected:
                raise RuntimeError("Migration mismatch")
        print("PostgreSQL, pgvector and Alembic heads: PASS")
        stage = "corpus"
        scope = load_scope()
        verify_snapshot(engine, scope)
        print("Snapshot integrity: PASS; chunks =", sum(count for _, count in scope.values()))
        stage = "redis"
        if not redis_client.ping():
            raise RuntimeError("Ping failed")
        print("Redis PING: PASS")
        stage = "loki"
        with build_opener(ProxyHandler({})).open("http://loki:3100/ready", timeout=5) as response:
            if response.status != 200:
                raise RuntimeError("Loki not ready")
        print("Loki HTTP readiness: PASS")
        stage = "mounts"
        for directory in ("data", "infrastructure/observability/runtime/logs"):
            with NamedTemporaryFile(dir=directory, prefix=".compose-check-") as f:
                f.write(b"mount check")
                f.flush()
        if not Path("data/evaluation/rag/datasets/rag_ground_truth_v2.json").is_file():
            raise RuntimeError("Frozen evaluation dataset missing")
        print("Shared mounts and evaluation dataset: PASS")
        print("COMPOSE RUNTIME VERIFIED")
    except Exception as exc:
        print("COMPOSE CHECK FAILED:", stage, type(exc).__name__, file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
