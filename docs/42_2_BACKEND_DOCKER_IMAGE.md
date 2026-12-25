# Phase 42.2 — FastAPI container image
## Scope
Build a reusable Linux image for the API and (later) the evaluation worker. Existing Docker Compose services, PostgreSQL data, Redis, Loki, Windows venv and all application files remain unchanged. This is a build/smoke phase only: no live FastAPI container is started, no volumes are mounted, no models called, no migrations executed. Existing production-environment restrictions and the fixed evaluation snapshot are intentionally unchanged.

## Image design
- Official python:3.12-slim-bookworm maintains the same Python minor as the existing 3.12.9 environment, while allowing newer patch versions. This is a moving tag, not a digest-pinned reproducible release. Record the resulting image ID; later deployment can pin the digest.
- Multi-stage build: compiler, pkg-config and libpq development headers are installed in a builder. Python dependencies are installed into /opt/venv; runtime copies the environment, not the build toolchain. Runtime installs PostgreSQL and OpenMP shared libraries and CA certificates.
- Dependencies use the existing requirements.txt, not a Windows venv copy and not requirements-docling.txt. Existing pins are preserved. The preflight accepts plain PEP 508 package specifications only, blocks direct URLs/index directives/local paths and likely Windows-only requirements applying on Linux, and warns on non-exact pins. It deliberately refuses other requirement formats until reviewed; it does not resolve wheels or prove all native dependencies. Actual Linux build/pip check determines compatibility. NeMo or other transitive dependencies may still be large.
- Default-deny .dockerignore includes app, scripts, Alembic files and backend requirements only; excludes typical credential files, PDFs, logs, caches and local venvs. This does not replace source review: credentials embedded within allowed source files would still be copied.
- Application runs as UID/GID 10001, source is copied with normal root ownership, writable data and telemetry directories owned by the runtime user. No .env, corpus or database credentials are baked in.
- One Uvicorn worker per replica; bind on container port 8000. Health check calls /health/live, not provider endpoints. Readiness, service network addresses, per-replica logs, data mounts and a one-off migration task are for subsequent phases.
- Future ingestion image recreates Docling separately in Linux; never mount the Windows .venv-docling.

## Install and verify from project root in PowerShell
1. Run installer from the extracted bundle with --project pointing to project root. It refuses conflicts and only adds files; repeat installation is safe.
2. Run:
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_container_build_contract.py" -v
.\.venv\Scripts\python.exe -m scripts.check_container_requirements
```
If blocked, inspect the named line of requirements.txt locally. Do not paste credential URLs or arbitrarily remove dependencies. Add a platform marker only after confirming the dependency is genuinely platform-specific.
3. Build (downloads base layers and packages, first build can be slow):
```powershell
docker build --pull -t cybershield-api:phase42.2 .
```
4. Run offline smoke and dependency consistency checks:
```powershell
docker run --rm --network none --read-only --tmpfs /tmp --entrypoint python cybershield-api:phase42.2 -m scripts.verify_container_image
docker run --rm --network none --entrypoint python cybershield-api:phase42.2 -m pip check
docker image ls cybershield-api
```
Smoke checks the Linux interpreter, non-root UID, required files and installed module discovery without importing the RAG service or contacting DB/Redis/models. It is not full application startup. Some deprecated or optional imports may require adjustments after real build. No existing app container or service is restarted. The image is intentionally not launched with its server command until Compose wiring provides correct environment and persistent mounts.

## Interview concepts
Image versus container, build context, multi-stage build, dependency isolation, immutable image vs runtime configuration, least privilege, build layer caching, non-root execution, image size tradeoffs, service readiness vs liveness. Next: ingestion and evaluation worker containerization, unified Compose and internal DNS; after that Nginx and horizontal scaling.
