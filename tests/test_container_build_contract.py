import unittest
from pathlib import Path
from scripts.check_container_requirements import audit

ROOT=Path(__file__).resolve().parents[1]

class RequirementTests(unittest.TestCase):
    def test_plain_pins(self):
        n,e,w=audit("fastapi==0.115.0\nredis==5.0.1\n# comment")
        self.assertEqual((n,e,w),(2,[],[]))

    def test_windows_dependency_blocked(self):
        self.assertTrue(audit("pywin32==308")[1])

    def test_windows_marker_respected(self):
        self.assertFalse(audit('pywin32==308; sys_platform == "win32"\nfastapi==0.115.0')[1])

    def test_unpinned_warns(self):
        self.assertTrue(audit("fastapi>=0.115")[2])

    def test_urls_do_not_leak(self):
        for line in ("--extra-index-url https://user:secret@example.com/simple",
                     "private @ https://user:secret@example.com/pkg.whl",
                     "-r other.txt","C:\\Users\\secret\\package.whl"):
            with self.subTest(line_type=line.split()[0]):
                errors=audit(line)[1]
                self.assertTrue(errors)
                self.assertNotIn("secret",str(errors))

    def test_invalid_and_empty(self):
        for value in ("", "# only comment", "invalid requirement !"):
            self.assertTrue(audit(value)[1])

class BuildContractTests(unittest.TestCase):
    def test_multi_stage_and_runtime_identity(self):
        text=(ROOT/"Dockerfile").read_text()
        self.assertIn("AS builder",text)
        self.assertIn("AS runtime",text)
        self.assertIn("COPY --from=builder /opt/venv /opt/venv",text)
        self.assertIn("USER 10001:10001",text)
        self.assertNotIn("COPY . .",text)

    def test_context_default_deny(self):
        rules=(ROOT/".dockerignore").read_text().splitlines()
        self.assertIn("**",rules)
        self.assertIn("!app/**",rules)
        self.assertIn("**/.env*",rules)
        self.assertNotIn("!data/**",rules)
        self.assertNotIn("!.env",rules)

    def test_no_auto_migrations(self):
        text=(ROOT/"Dockerfile").read_text()
        self.assertNotIn("alembic upgrade",text)
        self.assertIn('"--workers", "1"',text)
        self.assertIn("/health/live",text)
