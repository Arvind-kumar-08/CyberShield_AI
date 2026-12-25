"""Offline provider wiring and historical telemetry checks."""
import os
import unittest
from unittest.mock import patch

import yaml
from app.services.guardrails import input_guard, output_guard
from app.services.observability.guardrail_metrics import project_guardrails

MODEL = "gemini-3.5-flash-lite"

class GeminiGuardrailTests(unittest.TestCase):
    def test_input_config(self):
        self.verify_config(input_guard, "input")

    def test_output_config(self):
        self.verify_config(output_guard, "output")

    def verify_config(self, module, stage):
        cfg = yaml.safe_load((module.CONFIG / "config.yml").read_text(encoding="utf-8"))
        self.assertEqual(module.MODEL, MODEL)
        self.assertEqual(len(cfg["models"]), 1)
        m = cfg["models"][0]
        self.assertEqual(m["model"], MODEL)
        self.assertEqual(m["engine"], "openai")
        self.assertEqual(m["api_key_env_var"], "GEMINI_API_KEY")
        self.assertEqual(m["parameters"]["base_url"], "https://generativelanguage.googleapis.com/v1beta/openai/")
        self.assertEqual(cfg["rails"][stage]["flows"], [f"self check {stage}"])
        self.assertNotIn("api_key", m["parameters"])

    def test_decision_reports_gemini(self):
        for cls in (input_guard.InputDecision, output_guard.OutputDecision):
            self.assertEqual(cls("allowed", "test", 1.0, True).model, MODEL)

    def test_groq_key_alone_insufficient(self):
        for module, factory in [(input_guard, input_guard.build_input_guard), (output_guard, output_guard.build_output_guard)]:
            with self.subTest(module=module.__name__), patch.object(module, "version", return_value="0.25.0"), patch.dict(os.environ, {"GEMINI_API_KEY": "", "GROQ_API_KEY": "not-a-real-key"}):
                with self.assertRaisesRegex(RuntimeError, "GEMINI_API_KEY"):
                    factory()

    def test_projection_accepts_new_and_historical_model(self):
        for model in (MODEL, "openai/gpt-oss-20b"):
            with self.subTest(model=model):
                metric = project_guardrails({
                    "input": {"status": "allowed", "attempted": True, "model": model},
                    "output": {"status": "allowed", "attempted": True, "model": model},
                })
                self.assertEqual(metric.input.model, model)
                self.assertEqual(type(metric).model_validate_json(metric.model_dump_json()).output.model, model)

    def test_projection_rejects_arbitrary_model(self):
        metric = project_guardrails({"input": {"status": "allowed", "model": "untrusted text"}, "output": {"status": "not_run"}})
        self.assertIsNone(metric.input.model)
        self.assertIsNone(metric.output.model)
