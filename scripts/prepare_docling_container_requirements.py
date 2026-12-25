"""Run using the existing Docling interpreter; no pip or package downloads."""
import argparse
import re
from importlib.metadata import distributions
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = ("docling", "docling-core", "rapidocr", "onnxruntime", "transformers", "torch")
OPTIONAL = ("docling-parse", "docling-ibm-models", "torchvision", "numpy", "pillow",
            "pydantic", "pypdfium2", "pymupdf", "huggingface-hub", "tokenizers")
TORCH = ("torch", "torchvision")

def normalize(name):
    return re.sub(r"[-_.]+", "-", name).lower()

def render(versions):
    missing = sorted(set(REQUIRED) - versions.keys())
    if missing:
        raise ValueError("Missing in local Docling environment: " + ", ".join(missing))
    pinned = {}
    for name in REQUIRED + OPTIONAL:
        if name not in versions:
            continue
        version = versions[name]
        if name in TORCH:
            version = version.split("+", 1)[0]
        if not re.fullmatch(r"[0-9][A-Za-z0-9.!+_-]*", version):
            raise ValueError("Unsupported installed version for " + name)
        pinned[name] = version
    header = "# Generated from installed Docling packages; selected portable pins, not a full lock.\n"
    return (header + "".join(f"{n}=={pinned[n]}\n" for n in sorted(pinned)),
            "# CPU-only PyTorch packages; use the PyTorch CPU index.\n" +
            "".join(f"{n}=={pinned[n]}\n" for n in TORCH if n in pinned))

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", type=Path, default=ROOT)
    a = p.parse_args()
    versions = {normalize(d.metadata["Name"]): d.version for d in distributions() if d.metadata.get("Name")}
    try:
        general, cpu = render(versions)
        files = [(a.project/"requirements-docling-container.txt", general),
                 (a.project/"requirements-docling-torch-cpu.txt", cpu)]
        for path, value in files:
            if path.exists() and path.read_text(encoding="utf-8") != value:
                raise ValueError("Refusing to overwrite changed " + path.name)
        for path, value in files:
            if not path.exists():
                with path.open("x", encoding="utf-8", newline="\n") as f:
                    f.write(value)
            print(path.name)
            print(value)
    except (OSError, ValueError) as exc:
        p.exit(1, "Preparation stopped: " + str(exc) + "\n")

if __name__ == "__main__":
    main()
