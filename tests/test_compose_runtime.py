import unittest
from pathlib import Path
from scripts.container_entrypoint import translate, prepare

ROOT = Path(__file__).resolve().parents[1]

class ComposeRuntimeTests(unittest.TestCase):
    def test_pg_preserves_auth_database_and_query(self):
        self.assertEqual(translate("postgresql+psycopg://user:p%40ss@127.0.0.1:55433/db?sslmode=disable","DATABASE_URL"),
                         "postgresql+psycopg://user:p%40ss@postgres:5432/db?sslmode=disable")
    def test_redis_db_index(self):
        self.assertEqual(translate("redis://localhost:6380/2","REDIS_URL"),"redis://redis:6379/2")
    def test_idempotent(self):
        self.assertEqual(translate("redis://redis:6379/0","REDIS_URL"),"redis://redis:6379/0")
    def test_ipv6(self):
        self.assertEqual(translate("redis://[::1]:6380/0","REDIS_URL"),"redis://redis:6379/0")
    def test_remote_rejected(self):
        with self.assertRaises(ValueError):
            translate("redis://remote.example:6380/1","REDIS_URL")
    def test_wrong_host_port_rejected(self):
        with self.assertRaisesRegex(ValueError,"DATABASE_URL"):
            translate("postgresql://user:secret@localhost:5432/db","DATABASE_URL")
    def test_host_override_rejected(self):
        with self.assertRaises(ValueError):
            translate("postgresql://user:secret@localhost:55433/db?host=elsewhere","DATABASE_URL")
    def test_production_rejected(self):
        with self.assertRaises(ValueError): prepare({"APP_ENV":"prod"})
    def test_preserve_env(self):
        env={"APP_ENV":"local","REDIS_URL":"redis://localhost:6380/0",
             "DATABASE_URL":"postgresql://u:p@localhost:55433/db","GEMINI_API_KEY":"fake"}
        new=prepare(env)
        self.assertEqual(new["GEMINI_API_KEY"],"fake")
        self.assertEqual(env["REDIS_URL"],"redis://localhost:6380/0")
    def test_no_secret_in_error(self):
        try: translate("postgresql://u:SENSITIVE@db.example:55433/db","DATABASE_URL")
        except ValueError as exc: self.assertNotIn("SENSITIVE",str(exc))
        else: self.fail("Expected failure")
    def test_compose_contract(self):
        s=(ROOT/"docker-compose.yaml").read_text(encoding="utf-8-sig")
        self.assertIn("name: cybershield",s)
        self.assertIn("postgres_data:/var/lib/postgresql/data",s)
        self.assertIn("redis_data:/data",s)
        self.assertEqual(s.count("profiles: [workers]"),2)
        self.assertEqual(s.count("./data:/srv/cybershield/data"),3)
        self.assertIn("docling_model_cache:/home/cybershield/.cache",s)
        self.assertIn('CYBERSHIELD_LOKI_URL: http://loki:3100',s)
        self.assertIn('127.0.0.1:${CYBERSHIELD_API_PORT:-8001}:8000',s)
        self.assertEqual(s.count("disable: true"),2)

if __name__=="__main__":
    unittest.main()
