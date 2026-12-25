# Phase 42.3 — Worker containerization

The API image from 42.2 contains the Python backend. Evaluation uses that same image
with an explicit command override; do not use its HTTP health check for a worker.
Ingestion extends that image, adds native CPU libraries and a separate Linux
virtual environment at /srv/cybershield/.venv-docling. The existing ingestion
subprocess selects this interpreter automatically. Both execute as UID/GID 10001.

## Dependency strategy

Run the generator using the existing Windows Docling interpreter (not the backend
venv). It uses installed package metadata, no pip needed in the Windows venv.
It selects exact portable direct/important dependency versions; it is not a
complete transitive lock. The original requirements-docling.txt remains unchanged.
Torch and torchvision public versions are selected on the CPU wheel index.
The Linux build verifies actual wheel resolution and native dependency compatibility.
CPU PyTorch is checked by the offline smoke test. No Windows venv is copied.
The image can be large; first extraction may download Docling and tokenizer weights.
Network and disk requirements, and Linux compatibility, must be verified locally.

## Build and test (PowerShell, project root)

    .\.venv-docling\Scripts\python.exe -m scripts.prepare_docling_container_requirements
    .\.venv\Scripts\python.exe -m scripts.check_container_requirements requirements-docling-container.txt
    .\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_worker_container_build.py" -v
    docker build -f Dockerfile.ingestion -t cybershield-ingestion:phase42.3 .
    docker run --rm --network none --read-only --tmpfs /tmp --entrypoint python cybershield-ingestion:phase42.3 -m scripts.verify_worker_container
    docker run --rm --network none --no-healthcheck --entrypoint python cybershield-api:phase42.2 -m scripts.run_evaluation_worker --help

Optional functional extraction test (downloads public model artifacts as needed;
no real document, database, Redis or paid model API; no keys provided):

    docker run --rm --no-healthcheck --entrypoint python cybershield-ingestion:phase42.3 -m scripts.verify_worker_container --extract

## Runtime boundary

Actual persistent document storage, shared corpus, model cache volume, network,
migrations and environment values are configured during Compose integration.
No jobs are claimed in this phase. Do not start the worker loop against the live
database until then. Existing workers use SIGTERM to drain jobs; Compose must
allow a suitable stop grace period, and use init to reap child processes.
Multiple workers require the existing PostgreSQL lease/fencing protocol; they
are not HTTP services. No worker replica or throughput claim yet.
