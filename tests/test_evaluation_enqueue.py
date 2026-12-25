"""Source-level integration contract: both ingestion routes use the patched finalizer."""
import ast
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]

def tree(path):
    return ast.parse((ROOT/path).read_text(encoding="utf-8-sig"))

class EnqueueContractTests(unittest.TestCase):
    def setUp(self):
        self.finalize=next(n for n in tree("app/services/ingestion/preview_indexing.py").body
                           if isinstance(n,ast.FunctionDef) and n.name=="finalize")

    def test_enqueue_once_after_status_updates(self):
        body=self.finalize.body
        enqueues=[n for n in ast.walk(self.finalize) if isinstance(n,ast.Call)
                  and isinstance(n.func,ast.Name) and n.func.id=="enqueue"]
        self.assertEqual(len(enqueues),1)
        self.assertEqual(ast.unparse(enqueues[0]),"enqueue(conn, item.version_id)")
        self.assertIs(body[-2].value,enqueues[0])
        self.assertEqual(ast.unparse(body[-1]),"return verified")
        self.assertIn("job_transition_failed",ast.unparse(body[-4]))
        self.assertIn("version_transition_failed",ast.unparse(body[-5]))

    def test_no_internal_commit(self):
        calls=[n.func.attr for n in ast.walk(self.finalize)
               if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)]
        self.assertNotIn("commit",calls)
        self.assertNotIn("rollback",calls)

    def test_callers_use_shared_finalizer(self):
        for path in ("app/services/ingestion/background_worker.py","scripts/index_ingestion_preview.py"):
            with self.subTest(path=path):
                t=tree(path)
                self.assertTrue(any(isinstance(n,ast.ImportFrom) and
                    n.module=="app.services.ingestion.preview_indexing" and
                    any(a.name=="finalize" for a in n.names) for n in ast.walk(t)))
                self.assertTrue(any(isinstance(n,ast.Call) and isinstance(n.func,ast.Name)
                    and n.func.id=="finalize" for n in ast.walk(t)))
