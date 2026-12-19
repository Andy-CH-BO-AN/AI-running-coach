from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.pipeline.activity_payloads import ActivityPayloadProvider
from src.pipeline.goal_prompt import GoalPromptOverrides
from src.preprocessing.activity_window import normalize_activity_window
from src.preprocessing.coach_context import build_deterministic_coach_context
from src.services.artifacts import (
    persist_daily_context_artifacts,
    persist_pipeline_artifacts,
)
from src.services.report_generator import generate_coach_report

RAW_DATA_DIR = Path("data/raw")
PROCESSED_DATA_DIR = Path("data/processed")
OUTPUT_DIR = Path("output")
GOAL_PROMPT_PATH = Path("prompts/goal.md")


def _build_timestamp() -> str:
    return datetime.now().strftime("%Y%m%d")


def _persist_pipeline_artifacts(
    timestamp: str,
    processed_data: List[Dict[str, Any]],
    deterministic_context: Dict[str, Any],
    response: Dict[str, Any],
) -> Path:
    return persist_pipeline_artifacts(
        timestamp=timestamp,
        processed_data=processed_data,
        deterministic_context=deterministic_context,
        response=response,
        processed_dir=PROCESSED_DATA_DIR,
        output_dir=OUTPUT_DIR,
    )


def _load_or_fetch_activity_payloads(
    activity_limit: int,
    fetch_limit: int,
    timestamp: str,
) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    return ActivityPayloadProvider(raw_data_dir=RAW_DATA_DIR).load_or_fetch(
        activity_limit=activity_limit,
        fetch_limit=fetch_limit,
        timestamp=timestamp,
    )


def _generate_coach_report(
    processed_data: List[Dict[str, Any]],
    user_data: Dict[str, Any],
    deterministic_context: Dict[str, Any],
    goal_overrides: GoalPromptOverrides | None = None,
) -> Dict[str, Any]:
    return generate_coach_report(
        processed_data=processed_data,
        user_data=user_data,
        deterministic_context=deterministic_context,
        goal_overrides=goal_overrides,
        goal_prompt_path=GOAL_PROMPT_PATH,
    )


def run_pipeline(
    activity_limit: int | None = None,
    fetch_limit: int | None = None,
    goal_overrides: GoalPromptOverrides | None = None,
) -> Optional[str]:
    print("🚀 Starting Garmin AI Coach Pipeline...")

    if activity_limit is None:
        activity_limit = 75

    timestamp = _build_timestamp()
    raw_activities, user_data = _load_or_fetch_activity_payloads(
        activity_limit=activity_limit,
        fetch_limit=activity_limit if fetch_limit is None else fetch_limit,
        timestamp=timestamp,
    )

    report_path = _run_pipeline_from_payloads(
        timestamp=timestamp,
        raw_activities=raw_activities,
        user_data=user_data,
        goal_overrides=goal_overrides,
    )
    if report_path is None:
        return None

    _run_line_notification(timestamp, goal_overrides=goal_overrides)
    return str(report_path)


def _build_deterministic_stage(
    *,
    timestamp: str,
    raw_activities: List[Dict[str, Any]],
    user_data: Dict[str, Any],
) -> tuple[List[Dict[str, Any]], Dict[str, Any]] | None:
    """Normalize activities and build the deterministic coach context (no LLM)."""

    if not raw_activities:
        print("❌ No activities found.")
        return None

    print("🧹 Preprocessing data...")
    activity_window = normalize_activity_window(raw_activities)
    processed_data = activity_window.processed_data()
    if not processed_data:
        print("⚠️ No data left after preprocessing.")
        return None

    print("🧮 Building deterministic coach context...")
    deterministic_context = build_deterministic_coach_context(
        activity_window=activity_window,
        user_data=user_data,
        today=timestamp,
    )
    return processed_data, deterministic_context


def _run_daily_context_from_payloads(
    *,
    timestamp: str,
    raw_activities: List[Dict[str, Any]],
    user_data: Dict[str, Any],
) -> Path | None:
    """Daily stage: persist only the deterministic context used by LINE notifications.

    The full AI coach report is intentionally skipped here; run it manually
    via ``run_pipeline.py`` or ``src.scripts.generate_local_report``.
    """

    stage = _build_deterministic_stage(
        timestamp=timestamp,
        raw_activities=raw_activities,
        user_data=user_data,
    )
    if stage is None:
        return None
    processed_data, deterministic_context = stage
    return persist_daily_context_artifacts(
        timestamp=timestamp,
        processed_data=processed_data,
        deterministic_context=deterministic_context,
        processed_dir=PROCESSED_DATA_DIR,
    )


def _run_pipeline_from_payloads(
    *,
    timestamp: str,
    raw_activities: List[Dict[str, Any]],
    user_data: Dict[str, Any],
    goal_overrides: GoalPromptOverrides | None = None,
) -> Path | None:
    """Run deterministic stages plus the full AI coach report (manual runs)."""

    stage = _build_deterministic_stage(
        timestamp=timestamp,
        raw_activities=raw_activities,
        user_data=user_data,
    )
    if stage is None:
        return None
    processed_data, deterministic_context = stage

    print("🤖 Analyzing data with AI Coach...")
    response = _generate_coach_report(
        processed_data=processed_data,
        user_data=user_data,
        deterministic_context=deterministic_context,
        goal_overrides=goal_overrides,
    )

    print("💾 Generating structured JSON report...")
    report_path = _persist_pipeline_artifacts(
        timestamp=timestamp,
        processed_data=processed_data,
        deterministic_context=deterministic_context,
        response=response,
    )

    print("✨ Pipeline completed!")
    print(f"📄 JSON Report: {report_path}")
    return report_path


def _run_line_notification(
    timestamp: str,
    *,
    goal_overrides: GoalPromptOverrides | None = None,
) -> Any:
    """執行 LINE 群組通知（pipeline 最後一步）。

    使用 persist_pipeline_artifacts 寫出的實際 coach_context 路徑，
    不自行掃描資料夾或猜測檔名。

    未預期錯誤向上拋出，避免把非 DB 程式錯誤誤判成 persistence loss。
    """
    from src.notifications.notifier import run_line_notification
    from src.services.artifacts import pipeline_artifact_paths

    coach_context_path = pipeline_artifact_paths(
        timestamp,
        processed_dir=PROCESSED_DATA_DIR,
        output_dir=OUTPUT_DIR,
    )["coach_context"]

    result = run_line_notification(
        str(coach_context_path),
        core_goal=goal_overrides.core_goal if goal_overrides else None,
        training_preferences=(
            goal_overrides.training_preferences if goal_overrides else None
        ),
    )
    print(f"📱 LINE notification: {result}")
    return result
