import unittest
from pathlib import Path
from scripts.prepare_docling_container_requirements import render, normalize, REQUIRED

ROOT = Path(__file__).resolve().parents[1]

class WorkerBuildTests(unittest.TestCase):
    def setUp(self):
        self.versions = {name: "1.2.3" for name in REQUIRED}
        self.versions["torch"] = "2.9.1+cpu"
        self.versions["torchvision"] = "0.24.1+cu128"
        self.docker = (ROOT/"Dockerfile.ingestion").read_text()

    def test_normalize(self):
        self.assertEqual(normalize("Docling_Core"), "docling-core")

    def test_required_pins(self):
        general, _ = render(self.versions)
        self.assertIn("rapidocr==1.2.3", general)
        self.assertIn("onnxruntime==1.2.3", general)

    def test_cpu_pins(self):
        general, cpu = render(self.versions)
        self.assertIn("torch==2.9.1\n", cpu)
        self.assertIn("torchvision==0.24.1\n", general)
        self.assertNotIn("+cu128", general)

    def test_windows_only_not_copied(self):
        general, _ = render({**self.versions, "pywin32": "302"})
        self.assertNotIn("pywin32", general)

    def test_missing_package(self):
        self.versions.pop("onnxruntime")
        with self.assertRaisesRegex(ValueError, "onnxruntime"):
            render(self.versions)

    def test_bad_version(self):
        self.versions["docling"] = "1.0; evil"
        with self.assertRaises(ValueError):
            render(self.versions)

    def test_non_root_and_no_http_probe(self):
        self.assertIn("USER 10001:10001", self.docker)
        self.assertIn("HEALTHCHECK NONE", self.docker)

    def test_venv_and_entrypoint(self):
        self.assertIn("/srv/cybershield/.venv-docling/bin/python", self.docker)
        self.assertIn('CMD ["python","-m","scripts.run_ingestion_worker"', self.docker)
        self.assertIn("FROM ${API_IMAGE} AS worker", self.docker)

    def test_build_context_allowlist(self):
        ignore = (ROOT/"Dockerfile.ingestion.dockerignore").read_text().splitlines()
        self.assertEqual(ignore[0], "**")
        self.assertNotIn("!scripts/**", ignore)
        self.assertNotIn("!data/**", ignore)
        self.assertNotIn("!.env", ignore)

if __name__ == "__main__":
    unittest.main()
