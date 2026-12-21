from __future__ import annotations

import pytest

from src.agents import weekly_coach
from src.services.ai_report_resolution import AIReportSpec


def _spec(*, input_json: dict | None = None) -> AIReportSpec:
    import uuid

    return AIReportSpec(
        idempotency_key="weekly:2026-08-03:test",
        user_id=uuid.uuid4(),
        report_scope="weekly",
        input_json=input_json or {"week_start": "2026-08-03"},
        prompt_version=weekly_coach.WEEKLY_PROMPT_VERSION,
        weekly_summary_id=uuid.uuid4(),
        feature_version="weekly:v5",
    )


def _payload() -> dict:
    return {
        "analysis": "這是一段依據固定週訓練事實撰寫的分析。" * 9,
        "recommendation": "本週優先安排恢復。",
        "next_week_plan": [
            {"session": "恢復", "description": "依體感安排。"}
            for _ in range(7)
        ],
    }


def test_weekly_coach_returns_validated_structured_draft(monkeypatch, tmp_path):
    prompt = tmp_path / "weekly.md"
    prompt.write_text("system prompt", encoding="utf-8")
    monkeypatch.setattr(weekly_coach, "WEEKLY_PROMPT_PATH", prompt)
    monkeypatch.setattr(
        weekly_coach.coach_agent,
        "_generate_content_with_retries",
        lambda _model, _prompt: _payload(),
    )
    monkeypatch.setattr(weekly_coach.coach_agent, "MODEL_FALLBACKS", ("provider",))

    draft = weekly_coach.generate_weekly_report(_spec())

    assert draft.report_json == _payload()
    assert "建議：本週優先安排恢復。" in draft.report_text


def test_weekly_coach_rejects_incomplete_plan(monkeypatch, tmp_path):
    prompt = tmp_path / "weekly.md"
    prompt.write_text("system prompt", encoding="utf-8")
    monkeypatch.setattr(weekly_coach, "WEEKLY_PROMPT_PATH", prompt)
    monkeypatch.setattr(
        weekly_coach.coach_agent,
        "_generate_content_with_retries",
        lambda _model, _prompt: {**_payload(), "next_week_plan": []},
    )
    monkeypatch.setattr(weekly_coach.coach_agent, "MODEL_FALLBACKS", ("provider",))

    with pytest.raises(weekly_coach.WeeklyCoachError, match="unavailable"):
        weekly_coach.generate_weekly_report(_spec())


def test_weekly_coach_rejects_oversized_analysis_before_persistence(monkeypatch, tmp_path):
    prompt = tmp_path / "weekly.md"
    prompt.write_text("system prompt", encoding="utf-8")
    monkeypatch.setattr(weekly_coach, "WEEKLY_PROMPT_PATH", prompt)
    monkeypatch.setattr(
        weekly_coach.coach_agent,
        "_generate_content_with_retries",
        lambda _model, _prompt: {**_payload(), "analysis": "過長" * 400},
    )
    monkeypatch.setattr(weekly_coach.coach_agent, "MODEL_FALLBACKS", ("provider",))

    with pytest.raises(weekly_coach.WeeklyCoachError, match="unavailable"):
        weekly_coach.generate_weekly_report(_spec())


def test_weekly_coach_includes_underlying_provider_error(monkeypatch, tmp_path):
    prompt = tmp_path / "weekly.md"
    prompt.write_text("system prompt", encoding="utf-8")
    monkeypatch.setattr(weekly_coach, "WEEKLY_PROMPT_PATH", prompt)

    def fail(_model, _prompt):
        error = RuntimeError("provider failed")
        error.code = 403
        error.status = "PERMISSION_DENIED"
        error.message = (
            "Spend cap breached for project: projects/demo for service: "
            "aiplatform.googleapis.com"
        )
        raise error

    monkeypatch.setattr(
        weekly_coach.coach_agent,
        "_generate_content_with_retries",
        fail,
    )
    monkeypatch.setattr(
        weekly_coach.coach_agent,
        "MODEL_FALLBACKS",
        ("model-a", "model-b"),
    )

    with pytest.raises(weekly_coach.WeeklyCoachError, match="Spend cap breached") as raised:
        weekly_coach.generate_weekly_report(_spec())

    assert "unavailable" in str(raised.value)
    assert "RuntimeError" in str(raised.value)
    assert "code=403" in str(raised.value)
    assert "PERMISSION_DENIED" in str(raised.value)


def test_weekly_coach_stops_fallback_after_project_wide_limit(monkeypatch, tmp_path):
    prompt = tmp_path / "weekly.md"
    prompt.write_text("system prompt", encoding="utf-8")
    monkeypatch.setattr(weekly_coach, "WEEKLY_PROMPT_PATH", prompt)
    attempted: list[str] = []

    def fail(model, _prompt):
        attempted.append(model)
        raise RuntimeError(
            "403 PERMISSION_DENIED. Spend cap breached for project: projects/demo"
        )

    monkeypatch.setattr(
        weekly_coach.coach_agent,
        "_generate_content_with_retries",
        fail,
    )
    monkeypatch.setattr(
        weekly_coach.coach_agent,
        "MODEL_FALLBACKS",
        ("model-a", "model-b"),
    )

    with pytest.raises(weekly_coach.WeeklyCoachError, match="Spend cap breached"):
        weekly_coach.generate_weekly_report(_spec())

    assert attempted == ["model-a"]


def test_weekly_coach_falls_back_after_model_specific_error(monkeypatch, tmp_path):
    prompt = tmp_path / "weekly.md"
    prompt.write_text("system prompt", encoding="utf-8")
    monkeypatch.setattr(weekly_coach, "WEEKLY_PROMPT_PATH", prompt)
    attempted: list[str] = []

    def generate(model, _prompt):
        attempted.append(model)
        if model == "model-a":
            raise RuntimeError("404 NOT_FOUND. model is not available")
        return _payload()

    monkeypatch.setattr(
        weekly_coach.coach_agent,
        "_generate_content_with_retries",
        generate,
    )
    monkeypatch.setattr(
        weekly_coach.coach_agent,
        "MODEL_FALLBACKS",
        ("model-a", "model-b"),
    )

    draft = weekly_coach.generate_weekly_report(_spec())

    assert attempted == ["model-a", "model-b"]
    assert draft.model_name == "model-b"


def test_weekly_coach_preserves_cross_training_on_unavailable_day(monkeypatch, tmp_path):
    prompt = tmp_path / "weekly.md"
    prompt.write_text("system prompt", encoding="utf-8")
    payload = _payload()
    payload["next_week_plan"][1] = {
        "session": "固定游泳",
        "description": "45 分鐘輕鬆游泳，維持可對話強度，作為低衝擊有氧與跑步恢復。",
    }
    monkeypatch.setattr(weekly_coach, "WEEKLY_PROMPT_PATH", prompt)
    monkeypatch.setattr(
        weekly_coach.coach_agent,
        "_generate_content_with_retries",
        lambda _model, _prompt: payload,
    )
    monkeypatch.setattr(weekly_coach.coach_agent, "MODEL_FALLBACKS", ("provider",))

    draft = weekly_coach.generate_weekly_report(
        _spec(
            input_json={
                "week_start": "2026-08-03",
                "next_week_plan_seed": {
                    "days": [
                        {"available_for_training": index != 1}
                        for index in range(7)
                    ]
                },
            }
        )
    )

    assert draft.report_json is not None
    assert draft.report_json["next_week_plan"][1] == {
        "session": "固定游泳",
        "description": "45 分鐘輕鬆游泳，維持可對話強度，作為低衝擊有氧與跑步恢復。",
    }
