"""Offline image smoke test: no app startup, credentials, database or models."""
import importlib.util
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]

def main():
    if sys.platform != "linux" or sys.version_info[:2] != (3,12):
        raise RuntimeError("Expected Linux Python 3.12 image")
    if os.getuid()!=10001 or os.getgid()!=10001:
        raise RuntimeError("Unexpected runtime identity")
    for path in (".env",".venv",".venv-docling",".git","data/evaluation/ingestion/ingestion_report.json"):
        if (ROOT/path).exists():
            raise RuntimeError("Unexpected host file in offline image: "+path)
    for path in ("app/main.py","alembic.ini","alembic","scripts/run_evaluation_worker.py",
                 "app/services/guardrails/input_config/config.yml",
                 "app/services/guardrails/output_config/config.yml"):
        if not (ROOT/path).exists():
            raise RuntimeError("Missing runtime file: "+path)
    for name in ("fastapi","uvicorn","sqlalchemy","sqlmodel","redis","pgvector",
                 "psycopg","groq","google.genai","nemoguardrails","pydantic_settings"):
        if importlib.util.find_spec(name) is None:
            raise RuntimeError("Missing runtime module: "+name)
    for path in ("data","infrastructure/observability/runtime/logs"):
        if not (ROOT/path).is_dir():
            raise RuntimeError("Missing runtime directory: "+path)
        if (ROOT/path).stat().st_uid!=10001:
            raise RuntimeError("Unexpected runtime directory ownership: "+path)
    print(f"Python {sys.version.split()[0]} | Linux | UID={os.getuid()} | GID={os.getgid()}")
    print("Runtime files, dependency discovery, UID and host-file exclusion: PASS")
    print("BACKEND IMAGE SMOKE TEST PASSED")
    print("Application startup and external connectivity are deferred to Compose integration.")

if __name__=="__main__":
    main()
