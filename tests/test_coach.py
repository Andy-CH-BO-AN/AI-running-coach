import json
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

dotenv_available = "dotenv" in sys.modules
if not dotenv_available:
    try:
        dotenv_available = importlib.util.find_spec("dotenv") is not None
    except ValueError:
        dotenv_available = True

if not dotenv_available:
    dotenv_stub = types.ModuleType("dotenv")
    dotenv_stub.load_dotenv = lambda *args, **kwargs: None
    sys.modules.setdefault("dotenv", dotenv_stub)

google_stub = types.ModuleType("google")
genai_stub = types.ModuleType("google.genai")
pandas_stub = types.ModuleType("pandas")


class _FakeModels:
    def generate_content(self, **kwargs):
        return types.SimpleNamespace(text="stub report")


class _FakeClient:
    def __init__(self, *args, **kwargs):
        self.models = _FakeModels()


class _FakeDataFrame:
    def __init__(self, rows):
        self.rows = rows

    def to_dict(self, orient="records"):
        return self.rows


def _fake_read_csv(path):
    Path(path).read_text(encoding="utf-8")
    return _FakeDataFrame([{"activity_id": 1, "distance_km": 10.0}])


genai_stub.Client = _FakeClient
google_stub.genai = genai_stub
pandas_stub.read_csv = _fake_read_csv
sys.modules.setdefault("google", google_stub)
sys.modules.setdefault("google.genai", genai_stub)
sys.modules.setdefault("pandas", pandas_stub)

from src.agents import coach


class CoachTests(unittest.TestCase):
    def test_coach_normalizes_json_wrapped_in_markdown_fences(self):
        generate_content = Mock(
            return_value=types.SimpleNamespace(text='```json\n{"headline": "wrapped report"}\n```')
        )
        fake_client = types.SimpleNamespace(models=types.SimpleNamespace(generate_content=generate_content))

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("model-a",)
        ):
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(report, {"headline": "wrapped report"})

    def test_coach_builds_outbound_prompt_from_goal_user_and_activity_data(self):
        generate_content = Mock(return_value=types.SimpleNamespace(text='{"headline": "report"}'))
        fake_client = types.SimpleNamespace(models=types.SimpleNamespace(generate_content=generate_content))

        with tempfile.TemporaryDirectory() as temp_dir:
            goal_path = Path(temp_dir) / "goal.md"
            goal_path.write_text("sub-20 5k", encoding="utf-8")

            with patch.object(coach, "client", fake_client), patch.object(
                coach, "MODEL_FALLBACKS", ("primary-model",)
            ):
                coach.coach(
                    data=[
                        {
                            "activity_id": 1,
                            "type": "running",
                            "distance_km": 5.0,
                        }
                    ],
                    user_data={"max_heart_rate": 190},
                    goal_path=str(goal_path),
                    deterministic_context={
                        "meta": {"today": "2026-05-10"},
                        "weekly_analysis": [
                            {
                                "session_counts": {
                                    "total": 1,
                                    "by_type": {"interval": 1},
                                    "by_source_activity_type": {"running": 1},
                                },
                                "sessions": [
                                    {
                                        "activity_id": 1,
                                        "type": "interval",
                                        "source_activity_type": "running",
                                    }
                                ],
                            }
                        ],
                    },
                )

        prompt = generate_content.call_args.kwargs["contents"]
        self.assertIn("sub-20 5k", prompt)
        self.assertIn('"max_heart_rate": 190', prompt)
        self.assertIn("Deterministic Coach Context", prompt)
        self.assertIn('"today": "2026-05-10"', prompt)
        self.assertIn('"activity_id": 1', prompt)
        self.assertIn('"source_activity_type": "running"', prompt)
        self.assertNotIn('"type": "interval"', prompt)
        self.assertNotIn('"type": "running"', prompt)
        self.assertNotIn('"by_type"', prompt)

    def test_run_local_analysis_reads_user_json_and_writes_report(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            csv_path = base / "processed.csv"
            csv_path.write_text(
                "activity_id,distance_km\n1,10.0\n",
                encoding="utf-8",
            )
            json_path = base / "garmin_user_20260510.json"
            json_path.write_text(json.dumps({"max_heart_rate": 190}), encoding="utf-8")
            output_dir = base / "output"

            with patch.object(coach, "OUTPUT_DIR", output_dir), patch.object(
                coach.pd, "read_csv", side_effect=_fake_read_csv, create=True
            ), patch.object(
                coach, "coach", return_value={"headline": "report"}
            ) as coach_mock:
                coach.run_local_analysis(
                    str(csv_path),
                    str(json_path),
                    goal_path=str(base / "missing_goal.md"),
                )

            report_path = output_dir / "ai_report_20260510.json"
            reports = list(output_dir.glob("ai_report_*.json"))
            self.assertEqual(len(reports), 1)
            report_body = reports[0].read_text(encoding="utf-8")
            self.assertEqual(json.loads(report_body), {"headline": "report"})
            coach_args, coach_kwargs = coach_mock.call_args
            self.assertEqual(coach_args[0][0]["activity_id"], 1)
            self.assertEqual(coach_args[1], {"max_heart_rate": 190})
            self.assertEqual(coach_kwargs["goal_path"], str(base / "missing_goal.md"))

    def test_coach_honors_configured_retry_budget_then_succeeds(self):
        retryable_error = Exception(
            "503 UNAVAILABLE. This model is currently experiencing high demand. Please try again later."
        )
        generate_content = Mock(
            side_effect=[
                retryable_error,
                types.SimpleNamespace(text='{"headline": "recovered report"}'),
            ]
        )
        fake_client = types.SimpleNamespace(models=types.SimpleNamespace(generate_content=generate_content))

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("primary-model",)
        ), patch.object(
            coach, "MAX_RETRIES_PER_MODEL", 2
        ), patch.object(
            coach, "RETRY_BACKOFF_SECONDS", 0.25
        ), patch.object(coach.time, "sleep") as sleep_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(report, {"headline": "recovered report"})
        self.assertEqual(generate_content.call_count, 2)
        self.assertEqual(sleep_mock.call_args_list, [call(0.25)])

    def test_coach_logs_retryable_error_details_before_retrying(self):
        retryable_error = Exception(
            "503 UNAVAILABLE. This model is currently experiencing high demand. Please try again later."
        )
        generate_content = Mock(
            side_effect=[
                retryable_error,
                types.SimpleNamespace(text='{"headline": "recovered report"}'),
            ]
        )
        fake_client = types.SimpleNamespace(models=types.SimpleNamespace(generate_content=generate_content))

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("primary-model",)
        ), patch.object(
            coach, "MAX_RETRIES_PER_MODEL", 2
        ), patch.object(coach.time, "sleep"), patch("builtins.print") as print_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        printed = " ".join(str(call.args[0]) for call in print_mock.call_args_list)
        self.assertEqual(report, {"headline": "recovered report"})
        self.assertIn("Exception", printed)
        self.assertIn("503 UNAVAILABLE", printed)
        self.assertIn("high demand", printed)

    def test_coach_uses_gemini_retry_delay_when_available(self):
        retryable_error = Exception(
            "429 RESOURCE_EXHAUSTED. {'error': {'details': ["
            "{'@type': 'type.googleapis.com/google.rpc.RetryInfo', "
            "'retryDelay': '5s'}]}}"
        )
        generate_content = Mock(
            side_effect=[
                retryable_error,
                types.SimpleNamespace(text='{"headline": "recovered report"}'),
            ]
        )
        fake_client = types.SimpleNamespace(models=types.SimpleNamespace(generate_content=generate_content))

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("primary-model",)
        ), patch.object(
            coach, "MAX_RETRIES_PER_MODEL", 2
        ), patch.object(coach.time, "sleep") as sleep_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(report, {"headline": "recovered report"})
        sleep_mock.assert_called_once_with(5.0)

    def test_coach_falls_back_after_retryable_error_exhausts_retries(self):
        call_counts = {"model-a": 0, "model-b": 0}

        def fake_generate_content(*, model, contents, **kwargs):
            call_counts[model] += 1
            if model == "model-a":
                raise Exception(
                    "503 UNAVAILABLE. This model is currently experiencing high demand. Please try again later."
                )
            return types.SimpleNamespace(text='{"headline": "fallback report"}')

        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=fake_generate_content)
        )

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("model-a", "model-b")
        ), patch.object(
            coach, "MAX_RETRIES_PER_MODEL", 2
        ), patch.object(coach.time, "sleep"):
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(report, {"headline": "fallback report"})
        self.assertEqual(call_counts["model-a"], 2)
        self.assertEqual(call_counts["model-b"], 1)

    def test_coach_does_not_retry_non_retryable_error(self):
        call_counts = {"model-a": 0, "model-b": 0}

        def fake_generate_content(*, model, contents, **kwargs):
            call_counts[model] += 1
            if model == "model-a":
                raise ValueError("400 INVALID_ARGUMENT")
            return types.SimpleNamespace(text='{"headline": "fallback report"}')

        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=fake_generate_content)
        )

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("model-a", "model-b")
        ), patch.object(coach.time, "sleep") as sleep_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(report, {"headline": "fallback report"})
        self.assertEqual(call_counts["model-a"], 1)
        self.assertEqual(call_counts["model-b"], 1)
        sleep_mock.assert_not_called()

    def test_coach_falls_back_immediately_after_request_timeout(self):
        call_counts = {"model-a": 0, "model-b": 0}

        def fake_generate_content(*, model, contents, **kwargs):
            call_counts[model] += 1
            if model == "model-a":
                raise TimeoutError("request timed out")
            return types.SimpleNamespace(text='{"headline": "fallback report"}')

        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=fake_generate_content)
        )

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("model-a", "model-b")
        ), patch.object(coach.time, "sleep") as sleep_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(report, {"headline": "fallback report"})
        self.assertEqual(call_counts["model-a"], 1)
        self.assertEqual(call_counts["model-b"], 1)
        sleep_mock.assert_not_called()

    def test_current_models_bound_output_and_use_medium_thinking(self):
        # Includes a model name the code has never seen, as the model watch may add one.
        for model_name in (*coach.MODEL_FALLBACKS, "gemini-9-unreleased"):
            with self.subTest(model=model_name):
                generated = Mock(return_value=types.SimpleNamespace(text='{"headline": "report"}'))
                fake_client = types.SimpleNamespace(
                    models=types.SimpleNamespace(generate_content=generated)
                )

                with patch.object(coach, "client", fake_client):
                    report = coach._generate_content_with_retries(model_name, "prompt")

                self.assertEqual(report, {"headline": "report"})
                self.assertEqual(
                    generated.call_args.kwargs["config"],
                    {
                        "response_mime_type": "application/json",
                        "max_output_tokens": 65_536,
                        "thinking_config": {"thinking_level": "medium"},
                    },
                )

    def test_vertex_global_models_use_global_resource_and_host(self):
        for model_name in coach.VERTEX_GLOBAL_MODELS:
            with self.subTest(model=model_name):
                self._assert_vertex_global_request(model_name)

    def _assert_vertex_global_request(self, model_name):
        generated = Mock(return_value=types.SimpleNamespace(text='{"headline": "report"}'))
        fake_client = types.SimpleNamespace(
            vertexai=True,
            models=types.SimpleNamespace(generate_content=generated),
        )
        with patch.object(coach, "client", fake_client), patch.dict(
            os.environ,
            {"GOOGLE_CLOUD_PROJECT": "demo-project", "GOOGLE_CLOUD_LOCATION": "asia-southeast1"},
        ):
            report = coach._generate_content_with_retries(model_name, "prompt")
            self.assertEqual(os.environ["GOOGLE_CLOUD_LOCATION"], "asia-southeast1")

        self.assertEqual(report, {"headline": "report"})
        self.assertEqual(
            generated.call_args.kwargs["model"],
            f"projects/demo-project/locations/global/publishers/google/models/{model_name}",
        )
        self.assertEqual(
            generated.call_args.kwargs["config"]["http_options"]["base_url"],
            "https://aiplatform.googleapis.com/",
        )

    def test_default_policy_falls_back_to_flash_models_in_order(self):
        generated = Mock(side_effect=[
            RuntimeError("404 NOT_FOUND"),
            RuntimeError("404 NOT_FOUND"),
            types.SimpleNamespace(text='{"headline": "fallback report"}'),
        ])
        fake_client = types.SimpleNamespace(
            vertexai=False,
            models=types.SimpleNamespace(generate_content=generated),
        )
        with patch.object(coach, "client", fake_client):
            report = coach.coach(data=[])

        self.assertEqual(report, {"headline": "fallback report"})
        self.assertEqual(
            [request.kwargs["model"] for request in generated.call_args_list],
            list(coach.MODEL_FALLBACKS),
        )

    def test_fallback_chain_policy(self):
        # Kept at three models at most; the primary routes via Vertex AI global.
        self.assertLessEqual(len(coach.MODEL_FALLBACKS), 3)
        self.assertEqual(len(set(coach.MODEL_FALLBACKS)), len(coach.MODEL_FALLBACKS))
        self.assertIn(coach.MODEL_FALLBACKS[0], coach.VERTEX_GLOBAL_MODELS)

    def test_vertex_global_models_without_project_fall_back_without_invalid_request(self):
        generated = Mock(return_value=types.SimpleNamespace(text='{"headline": "fallback report"}'))
        fake_client = types.SimpleNamespace(
            vertexai=True,
            models=types.SimpleNamespace(generate_content=generated),
        )
        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("global-model", "regional-model"),
        ), patch.object(
            coach, "VERTEX_GLOBAL_MODELS", ("global-model",),
        ), patch.dict(
            os.environ, {"GOOGLE_CLOUD_PROJECT": ""},
        ):
            report = coach.coach(data=[])

        self.assertEqual(report, {"headline": "fallback report"})
        generated.assert_called_once()
        self.assertEqual(generated.call_args.kwargs["model"], "regional-model")
        self.assertNotIn("http_options", generated.call_args.kwargs["config"])

    def test_gemini_2_5_generation_omits_gemini_3_thinking_level(self):
        generated = Mock(return_value=types.SimpleNamespace(text='{"headline": "report"}'))
        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=generated)
        )

        with patch.object(coach, "client", fake_client):
            report = coach._generate_content_with_retries("gemini-2.5-flash", "prompt")

        self.assertEqual(report, {"headline": "report"})
        self.assertEqual(
            generated.call_args.kwargs["config"],
            {
                "response_mime_type": "application/json",
                "max_output_tokens": 65_536,
                "temperature": 0,
            },
        )

    def test_build_genai_client_prefers_google_api_key_over_legacy_gemini_key(self):
        fake_client = object()

        with patch.dict(
            os.environ,
            {
                "GOOGLE_API_KEY": "new-gcp-key",
                "GEMINI_KEY": "legacy-key",
            },
            clear=True,
        ), patch.object(coach.genai, "Client", return_value=fake_client) as client_mock:
            built_client = coach._build_genai_client()

        self.assertIs(built_client, fake_client)
        client_mock.assert_called_once_with(
            api_key="new-gcp-key",
            http_options={"api_version": "v1", "timeout": 300_000},
        )

    def test_client_construction_is_deferred_until_a_model_request(self):
        generated = Mock(return_value=types.SimpleNamespace(text='{"headline": "report"}'))
        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=generated)
        )

        with patch.object(coach, "client", None), patch.object(
            coach, "_build_genai_client", return_value=fake_client
        ) as build_client:
            report = coach._generate_content_with_retries("test-model", "prompt")

        self.assertEqual(report, {"headline": "report"})
        build_client.assert_called_once_with()
        generated.assert_called_once()

    def test_build_genai_client_uses_legacy_gemini_key_without_vertexai_flag(self):
        fake_client = object()

        with patch.dict(
            os.environ,
            {
                "GEMINI_KEY": "legacy-key",
            },
            clear=True,
        ), patch.object(coach.genai, "Client", return_value=fake_client) as client_mock:
            built_client = coach._build_genai_client()

        self.assertIs(built_client, fake_client)
        client_mock.assert_called_once_with(
            api_key="legacy-key",
            http_options={"api_version": "v1", "timeout": 300_000},
        )

    def test_build_genai_client_omits_project_location_for_vertexai_api_key(self):
        fake_client = object()

        with patch.dict(
            os.environ,
            {
                "GOOGLE_API_KEY": "gcp-key",
                "GOOGLE_GENAI_USE_VERTEXAI": "true",
                "GOOGLE_CLOUD_PROJECT": "demo-project",
                "GOOGLE_CLOUD_LOCATION": "global",
            },
            clear=True,
        ), patch.object(coach.genai, "Client", return_value=fake_client) as client_mock:
            built_client = coach._build_genai_client()

        self.assertIs(built_client, fake_client)
        client_mock.assert_called_once_with(
            api_key="gcp-key",
            http_options={"api_version": "v1", "timeout": 300_000},
            vertexai=True,
        )

    def test_coach_logs_underlying_model_error_without_retrying_spend_cap(self):
        spend_cap_error = Exception(
            "403 PERMISSION_DENIED. {'error': {'code': 403, 'message': "
            "'Spend cap breached for project: projects/demo for service: "
            "aiplatform.googleapis.com', 'status': 'PERMISSION_DENIED'}}"
        )
        spend_cap_error.code = 403
        spend_cap_error.status = "PERMISSION_DENIED"
        spend_cap_error.message = (
            "Spend cap breached for project: projects/demo for service: "
            "aiplatform.googleapis.com"
        )
        generate_content = Mock(side_effect=spend_cap_error)
        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=generate_content)
        )

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("model-a", "model-b")
        ), patch.object(coach.time, "sleep") as sleep_mock, patch(
            "builtins.print"
        ) as print_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        printed = " ".join(str(call.args[0]) for call in print_mock.call_args_list)
        self.assertEqual(generate_content.call_count, 1)
        sleep_mock.assert_not_called()
        self.assertIn("Exception", printed)
        self.assertIn("code=403", printed)
        self.assertIn("PERMISSION_DENIED", printed)
        self.assertIn("Spend cap breached", printed)
        self.assertIn("error", report)
        self.assertIn("Spend cap breached", report["error"]["message"])

    def test_coach_retries_quota_boilerplate_when_retry_delay_is_present(self):
        retryable_error = Exception(
            "429 RESOURCE_EXHAUSTED. You exceeded your current quota, "
            "please check your plan and billing details. "
            "{'retryDelay': '5s'}"
        )
        generate_content = Mock(
            side_effect=[
                retryable_error,
                types.SimpleNamespace(text='{"headline": "recovered report"}'),
            ]
        )
        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=generate_content)
        )

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("primary-model",)
        ), patch.object(
            coach, "MAX_RETRIES_PER_MODEL", 2
        ), patch.object(coach.time, "sleep") as sleep_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(report, {"headline": "recovered report"})
        self.assertEqual(generate_content.call_count, 2)
        sleep_mock.assert_called_once_with(5.0)

    def test_coach_retries_vertex_per_minute_quota_errors(self):
        retryable_error = Exception(
            "429 RESOURCE_EXHAUSTED. Quota exceeded for "
            "aiplatform.googleapis.com/generate_content_requests_per_minute_per_project_per_base_model"
        )
        generate_content = Mock(
            side_effect=[
                retryable_error,
                types.SimpleNamespace(text='{"headline": "recovered report"}'),
            ]
        )
        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=generate_content)
        )

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("primary-model",)
        ), patch.object(
            coach, "MAX_RETRIES_PER_MODEL", 2
        ), patch.object(
            coach, "RETRY_BACKOFF_SECONDS", 0.25
        ), patch.object(coach.time, "sleep") as sleep_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(report, {"headline": "recovered report"})
        self.assertEqual(generate_content.call_count, 2)
        sleep_mock.assert_called_once_with(0.25)

    def test_coach_does_not_retry_quota_boilerplate_without_retry_delay(self):
        call_counts = {"model-a": 0, "model-b": 0}

        def fake_generate_content(*, model, contents, **kwargs):
            call_counts[model] += 1
            if model == "model-a":
                raise Exception(
                    "429 RESOURCE_EXHAUSTED. You exceeded your current quota, "
                    "please check your plan and billing details."
                )
            return types.SimpleNamespace(text='{"headline": "fallback report"}')

        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=fake_generate_content)
        )

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("model-a", "model-b")
        ), patch.object(coach.time, "sleep") as sleep_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(report, {"headline": "fallback report"})
        self.assertEqual(call_counts["model-a"], 1)
        self.assertEqual(call_counts["model-b"], 1)
        sleep_mock.assert_not_called()

    def test_coach_does_not_retry_daily_quota_even_with_retry_delay(self):
        call_counts = {"model-a": 0, "model-b": 0}

        def fake_generate_content(*, model, contents, **kwargs):
            call_counts[model] += 1
            if model == "model-a":
                error = Exception(
                    "429 RESOURCE_EXHAUSTED. You exceeded your current quota, "
                    "please check your plan and billing details."
                )
                error.code = 429
                error.status = "RESOURCE_EXHAUSTED"
                error.message = (
                    "You exceeded your current quota, please check your plan "
                    "and billing details."
                )
                error.details = {
                    "error": {
                        "details": [
                            {
                                "quotaId": (
                                    "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
                                )
                            },
                            {"retryDelay": "29s"},
                        ]
                    }
                }
                raise error
            return types.SimpleNamespace(text='{"headline": "fallback report"}')

        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=fake_generate_content)
        )

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("model-a", "model-b")
        ), patch.object(coach.time, "sleep") as sleep_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(report, {"headline": "fallback report"})
        self.assertEqual(call_counts["model-a"], 1)
        self.assertEqual(call_counts["model-b"], 1)
        sleep_mock.assert_not_called()

    def test_coach_stops_fallback_when_billing_is_disabled(self):
        call_counts = {"model-a": 0, "model-b": 0}

        def fake_generate_content(*, model, contents, **kwargs):
            call_counts[model] += 1
            raise Exception("403 PERMISSION_DENIED. Billing is disabled for this project.")

        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=fake_generate_content)
        )

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("model-a", "model-b")
        ), patch.object(coach.time, "sleep") as sleep_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(call_counts["model-a"], 1)
        self.assertEqual(call_counts["model-b"], 0)
        sleep_mock.assert_not_called()
        self.assertIn("Billing is disabled", report["error"]["message"])

    def test_format_model_error_includes_quota_details(self):
        error = Exception("provider failed")
        error.code = 429
        error.status = "RESOURCE_EXHAUSTED"
        error.message = "You exceeded your current quota"
        error.details = {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}

        formatted = coach.format_model_error(error)

        self.assertIn("GenerateRequestsPerDayPerProjectPerModel-FreeTier", formatted)
        self.assertIn("code=429", formatted)

    def test_coach_does_not_retry_quota_exhausted_without_billing_language(self):
        call_counts = {"model-a": 0, "model-b": 0}

        def fake_generate_content(*, model, contents, **kwargs):
            call_counts[model] += 1
            if model == "model-a":
                raise Exception("429 RESOURCE_EXHAUSTED. quota_exceeded: daily quota reached")
            return types.SimpleNamespace(text='{"headline": "fallback report"}')

        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=fake_generate_content)
        )

        with patch.object(coach, "client", fake_client), patch.object(
            coach, "MODEL_FALLBACKS", ("model-a", "model-b")
        ), patch.object(coach.time, "sleep") as sleep_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(report, {"headline": "fallback report"})
        self.assertEqual(call_counts["model-a"], 1)
        self.assertEqual(call_counts["model-b"], 1)
        sleep_mock.assert_not_called()

    def test_coach_redacts_secrets_from_logged_model_errors(self):
        secret = "super-secret-api-key"
        generate_content = Mock(
            side_effect=Exception(f"401 UNAUTHENTICATED api_key={secret}")
        )
        fake_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=generate_content)
        )

        with patch.dict(os.environ, {"GOOGLE_API_KEY": secret}), patch.object(
            coach, "client", fake_client
        ), patch.object(coach, "MODEL_FALLBACKS", ("model-a",)), patch(
            "builtins.print"
        ) as print_mock:
            report = coach.coach(data=[{"activity_id": 1}])

        printed = " ".join(str(call.args[0]) for call in print_mock.call_args_list)
        self.assertNotIn(secret, printed)
        self.assertNotIn(secret, report["error"]["message"])
        self.assertIn("[redacted]", printed)

    def test_sanitize_error_text_redacts_bearer_and_query_credentials(self):
        sanitized = coach.sanitize_error_text(
            "Authorization: Bearer ya29.secret-token-value "
            "https://example.invalid/v1?key=abc123secret"
        )

        self.assertNotIn("ya29.secret-token-value", sanitized)
        self.assertNotIn("abc123secret", sanitized)
        self.assertIn("[redacted]", sanitized)

    def test_coach_switches_to_vertexai_after_payload_mismatch(self):
        mismatch_error = Exception(
            "400 INVALID_ARGUMENT. {'error': {'code': 400, 'message': "
            "\"Invalid JSON payload received. Unknown name \\\"responseMimeType\\\" "
            "at 'generation_config': Cannot find field.\"}}"
        )
        developer_generate = Mock(side_effect=[mismatch_error])
        vertex_generate = Mock(return_value=types.SimpleNamespace(text='{"headline": "vertex report"}'))
        developer_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=developer_generate),
            vertexai=False,
        )
        vertex_client = types.SimpleNamespace(
            models=types.SimpleNamespace(generate_content=vertex_generate),
            vertexai=True,
        )

        with patch.object(coach, "client", developer_client), patch.object(
            coach, "MODEL_FALLBACKS", ("model-a",)
        ), patch.object(coach, "_build_genai_client", return_value=vertex_client) as build_client:
            report = coach.coach(data=[{"activity_id": 1}])

        self.assertEqual(report, {"headline": "vertex report"})
        build_client.assert_called_once_with(vertexai=True)
        developer_generate.assert_called_once()
        vertex_generate.assert_called_once()


if __name__ == "__main__":
    unittest.main()


class ActivitySupplementPromptTest(unittest.TestCase):
    def _context(self):
        return {
            "meta": {"today": "2026-07-26"},
            "weekly_analysis": [
                {"sessions": [{"activity_id": 11, "source_activity_type": "running"}]}
            ],
        }

    def test_supplement_keeps_only_fields_missing_from_deterministic_context(self):
        record = {
            "activity_id": 11,
            "type": "running",
            "distance_km": 5.0,
            "avg_hr": 150,
            "max_hr": 181.0,
            "advanced_metrics": {"power_avg": 250.04, "avg_swolf": float("nan")},
            "splits": "[{'split_index': 1, 'pace': '4:00 /km', 'power_avg': 410.0, "
            "'average_heart_rate': 170.0, 'max_heart_rate': 178.0}]",
        }
        older = {"activity_id": 99, "type": "running", "max_hr": 170.0}

        supplement = coach._activity_supplement_for_prompt([record, older], self._context())

        self.assertEqual(
            supplement,
            {
                "11": {
                    "max_hr": 181.0,
                    "power_avg_w": 250.0,
                    "splits": [{"split_index": 1, "power_avg_w": 410.0, "max_hr": 178.0}],
                }
            },
        )

    def test_prompt_with_deterministic_context_omits_full_raw_dump(self):
        record = {"activity_id": 11, "type": "running", "max_hr": 181.0,
                  "splits": [{"split_index": 1, "pace": "4:00 /km", "power_avg": 410.0}]}

        prompt = coach._build_context([record], None, "", goal_text="goal",
                                      deterministic_context=self._context())

        self.assertIn('"power_avg_w": 410.0', prompt)
        self.assertNotIn("4:00 /km", prompt)
        self.assertNotIn('"type": "running"', prompt)
