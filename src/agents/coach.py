import ast
from copy import deepcopy
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
from dotenv import load_dotenv
from google import genai

load_dotenv()

PROMPT_PATH = Path("prompts/coach.md")
DEFAULT_GOAL_PATH = Path("prompts/goal.md")
OUTPUT_DIR = Path("output")
MODEL_FALLBACKS = (
    "gemini-helium",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
)
MAX_RETRIES_PER_MODEL = 3
RETRY_BACKOFF_SECONDS = 1
# Models that Vertex AI requests must address through the global endpoint.
VERTEX_GLOBAL_MODELS = ("gemini-helium", "gemini-4-hydrogen")
MODEL_REQUEST_TIMEOUT_MS = 300_000
MODEL_MAX_OUTPUT_TOKENS = 65_536
MODEL_THINKING_LEVEL = "medium"
# Models older than Gemini 3 do not accept thinking_level.
LEGACY_MODEL_PREFIXES = ("gemini-1", "gemini-2")
_SECRET_ENV_NAMES = (
    "GOOGLE_API_KEY",
    "GEMINI_KEY",
    "GEMINI_API_KEY",
    "LINE_CHANNEL_ACCESS_TOKEN",
    "NEON_DATABASE_URL",
    "NEON_DATABASE_DIRECT_URL",
    "DATABASE_URL",
    "LOCAL_DATABASE_URL",
)
_URL_CREDENTIAL_RE = re.compile(r"(://[^:/?#\s]+:)([^@/\s]+)@")
_KEY_VALUE_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|password)\b(\s*[:=]\s*|\s+)(\S+)"
)
_AUTHORIZATION_SECRET_RE = re.compile(
    r"(?i)\b(authorization)\s*[:=]\s*(?:bearer\s+)?\S+"
)
_BEARER_SECRET_RE = re.compile(r"(?i)\bbearer\s+\S+")
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:key|api[_-]?key|access[_-]?token)=)[^&\s]+"
)
# Project-wide provider blocks: retrying or switching models cannot succeed.
_PROJECT_WIDE_PROVIDER_MARKERS = (
    "spend cap",
    "spending cap",
    "spend limit",
    "billing_disabled",
    "billing disabled",
    "billing is disabled",
    "billing account",
    "billing to be enabled",
    "enable billing",
    "requires billing",
    "service_disabled",
    "service disabled",
    "has not been used in project",
    "api has not been enabled",
    "consumer_suspended",
    "project is suspended",
)
_HARD_QUOTA_MARKERS = (
    "quota_exceeded",
    "daily quota",
    "quota exhausted",
    "per_day",
    "per day",
    "per-day",
    "perday",
    "達到上限",
)
_TRANSIENT_RATE_MARKERS = (
    "per minute",
    "per-minute",
    "per_minute",
    "perminute",
    "per second",
    "per-second",
    "per_second",
    "rate limit",
    "rate_limit",
    "too many requests",
    "high demand",
    "try again later",
    "retrydelay",
)


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _build_genai_client(*, vertexai: bool | None = None) -> genai.Client:
    api_key = (
        os.getenv("GOOGLE_API_KEY")
        or os.getenv("GEMINI_KEY")
        or os.getenv("GEMINI_API_KEY")
    )
    if vertexai is None:
        vertexai = _env_flag("GOOGLE_GENAI_USE_VERTEXAI") or _env_flag("GEMINI_USE_VERTEXAI")

    client_kwargs: Dict[str, Any] = {
        "api_key": api_key,
        "http_options": {
            "api_version": "v1",
            "timeout": MODEL_REQUEST_TIMEOUT_MS,
        },
    }

    if vertexai:
        client_kwargs["vertexai"] = True
        if not api_key:
            project = os.getenv("GOOGLE_CLOUD_PROJECT")
            location = os.getenv("GOOGLE_CLOUD_LOCATION")
            if project:
                client_kwargs["project"] = project
            if location:
                client_kwargs["location"] = location

    return genai.Client(**client_kwargs)


# Creating a Gemini client validates credentials in newer SDK releases.  Keep
# imports usable in commands and test collection that do not invoke the model.
client: Any | None = None


def _get_genai_client() -> Any:
    """Return the process client, constructing it only for a model request."""
    global client
    if client is None:
        client = _build_genai_client()
    return client


class ReportParseError(ValueError):
    pass


def _read_text_file(path: Path) -> str:
    with path.open("r", encoding="utf-8") as file_obj:
        return file_obj.read()


def _build_context(
    data: List[Dict[str, Any]],
    user_data: Optional[Dict[str, Any]],
    goal_path: Optional[str],
    goal_text: Optional[str] = None,
    deterministic_context: Optional[Dict[str, Any]] = None,
) -> str:
    sections = []

    if goal_text is not None:
        sections.append(f"### 我的訓練目標 (My Goals):\n{goal_text}")
    elif goal_path:
        goal_file = Path(goal_path)
        if goal_file.exists():
            sections.append(f"### 我的訓練目標 (My Goals):\n{_read_text_file(goal_file)}")

    if user_data:
        user_context = json.dumps(user_data, ensure_ascii=False, indent=2)
    else:
        user_context = "- No biometric data available"
    sections.append(f"### User Biometric Data & PRs:\n{user_context}")

    if deterministic_context:
        context_json = json.dumps(
            _sanitize_deterministic_context_for_prompt(deterministic_context),
            ensure_ascii=False,
        )
        sections.append(
            "### Deterministic Coach Context (code-calculated source of truth):\n"
            f"{context_json}"
        )
        supplement = _activity_supplement_for_prompt(data, deterministic_context)
        if supplement:
            sections.append(
                "### Processed Activity Data Reference "
                "(only fields missing from the deterministic context, keyed by activity_id):\n"
                f"{json.dumps(supplement, ensure_ascii=False)}"
            )
        return "\n\n".join(sections)

    data_context = json.dumps(_sanitize_processed_activity_data_for_prompt(data), ensure_ascii=False, indent=2)
    sections.append(f"### Processed Activity Data Reference:\n{data_context}")

    return "\n\n".join(sections)


# Raw activity fields the deterministic Session facts do not carry. Everything
# else in a processed record (distance, pace, HR, TE, load, splits' pace/HR/
# cadence/stride, strength sets, zones) is already in the deterministic context.
_SUPPLEMENT_ACTIVITY_FIELDS = {
    "max_hr": "max_hr",
    "advanced_metrics.power_avg": "power_avg_w",
    "advanced_metrics.power_max": "power_max_w",
    "advanced_metrics.elevation_gain": "elevation_gain_m",
    "advanced_metrics.elevation_loss": "elevation_loss_m",
    "advanced_metrics.ground_contact_time": "ground_contact_ms",
    "advanced_metrics.vertical_oscillation": "vertical_oscillation_cm",
    "advanced_metrics.avg_swolf": "avg_swolf",
    "advanced_metrics.stroke_style": "stroke_style",
    "advanced_metrics.pool_length": "pool_length_m",
}
_SUPPLEMENT_SPLIT_FIELDS = {
    "power_avg": "power_avg_w",
    "max_heart_rate": "max_hr",
    "ground_contact_time": "ground_contact_ms",
}


def _flatten_record(record: Dict[str, Any], prefix: str = "") -> Dict[str, Any]:
    flat: Dict[str, Any] = {}
    for key, value in record.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict) and key != "strength":
            flat.update(_flatten_record(value, f"{name}."))
        else:
            flat[name] = value
    return flat


def _present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, float) and value != value:  # NaN from pandas
        return False
    return not (isinstance(value, str) and not value.strip())


def _compact_number(value: Any) -> Any:
    return round(value, 1) if isinstance(value, float) else value


def _parse_splits(raw_splits: Any) -> List[Dict[str, Any]]:
    if isinstance(raw_splits, str):
        try:
            raw_splits = ast.literal_eval(raw_splits)
        except (ValueError, SyntaxError):
            return []
    if not isinstance(raw_splits, list):
        return []
    return [split for split in raw_splits if isinstance(split, dict)]


def _activity_supplement_for_prompt(
    data: List[Dict[str, Any]],
    deterministic_context: Dict[str, Any],
) -> Dict[str, Dict[str, Any]]:
    """Keep only raw facts that the deterministic Session facts lack.

    Activities outside the deterministic analysis weeks are dropped: the
    twelve-week summary already covers longer trends.
    """

    session_ids = {
        str(session.get("activity_id"))
        for week in deterministic_context.get("weekly_analysis") or []
        if isinstance(week, dict)
        for session in week.get("sessions") or []
        if isinstance(session, dict) and session.get("activity_id") is not None
    }
    supplement: Dict[str, Dict[str, Any]] = {}
    for record in data or []:
        if not isinstance(record, dict):
            continue
        activity_id = str(record.get("activity_id"))
        if activity_id not in session_ids:
            continue
        flat = _flatten_record(record)
        entry = {
            target: _compact_number(flat[source])
            for source, target in _SUPPLEMENT_ACTIVITY_FIELDS.items()
            if _present(flat.get(source))
        }
        split_rows = []
        for split in _parse_splits(flat.get("splits")):
            row = {
                target: _compact_number(split[source])
                for source, target in _SUPPLEMENT_SPLIT_FIELDS.items()
                if _present(split.get(source))
            }
            if row:
                split_rows.append({"split_index": split.get("split_index"), **row})
        if split_rows:
            entry["splits"] = split_rows
        if entry:
            supplement[activity_id] = entry
    return supplement


def _sanitize_deterministic_context_for_prompt(deterministic_context: Dict[str, Any]) -> Dict[str, Any]:
    sanitized = deepcopy(deterministic_context)
    for week in sanitized.get("weekly_analysis") or []:
        if not isinstance(week, dict):
            continue
        session_counts = week.get("session_counts")
        if isinstance(session_counts, dict):
            session_counts.pop("by_type", None)
        for session in week.get("sessions") or []:
            if isinstance(session, dict):
                session.pop("type", None)
    return sanitized


def _sanitize_processed_activity_data_for_prompt(data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    sanitized: List[Dict[str, Any]] = []
    for record in data or []:
        if not isinstance(record, dict):
            sanitized.append(record)
            continue
        copy = deepcopy(record)
        activity_type = copy.get("type")
        if activity_type in {"running", "cycling", "swimming", "lap_swimming", "strength_training"}:
            copy["source_activity_type"] = activity_type
            copy.pop("type", None)
        sanitized.append(copy)
    return sanitized


def sanitize_error_text(text: str) -> str:
    """Redact credentials that may appear in provider or transport errors."""
    sanitized = text
    for name in _SECRET_ENV_NAMES:
        value = os.getenv(name, "")
        if value and len(value) >= 6:
            sanitized = sanitized.replace(value, "[redacted]")
    sanitized = _URL_CREDENTIAL_RE.sub(r"\1[redacted]@", sanitized)
    sanitized = _AUTHORIZATION_SECRET_RE.sub(r"\1: [redacted]", sanitized)
    sanitized = _BEARER_SECRET_RE.sub("Bearer [redacted]", sanitized)
    sanitized = _QUERY_SECRET_RE.sub(r"\1[redacted]", sanitized)
    return _KEY_VALUE_SECRET_RE.sub(r"\1\2[redacted]", sanitized)


def _error_field(exc: Exception, name: str) -> Optional[str]:
    value = getattr(exc, name, None)
    if value is None or value == "":
        return None
    return str(value)


def _combined_error_text(exc: Exception) -> str:
    parts = [str(exc)]
    for name in ("message", "status", "code", "status_code"):
        field = _error_field(exc, name)
        if field:
            parts.append(field)
    details = getattr(exc, "details", None)
    if details is not None:
        parts.append(str(details))
    return " ".join(parts)


def format_model_error(exc: Exception) -> str:
    """Return a log-safe summary of a model/SDK failure."""
    pieces = [type(exc).__name__]
    code = _error_field(exc, "code") or _error_field(exc, "status_code")
    status = _error_field(exc, "status")
    if code:
        pieces.append(f"code={code}")
    if status:
        pieces.append(f"status={status}")
    message = _error_field(exc, "message") or str(exc)
    details = getattr(exc, "details", None)
    detail_text = ""
    if details is not None:
        rendered_details = str(details)
        if rendered_details and rendered_details not in message:
            detail_text = f" details={rendered_details}"
    return sanitize_error_text(f"{' '.join(pieces)}: {message}{detail_text}")


def _is_project_wide_provider_error(exc: Exception) -> bool:
    error_message = _combined_error_text(exc).lower()
    return any(marker in error_message for marker in _PROJECT_WIDE_PROVIDER_MARKERS)


def _is_hard_limit_error(exc: Exception) -> bool:
    """True when the provider has hit a non-retryable quota, billing, or cap."""
    if _is_project_wide_provider_error(exc):
        return True
    error_message = _combined_error_text(exc).lower()
    if any(marker in error_message for marker in _HARD_QUOTA_MARKERS):
        return True
    has_transient_hint = any(
        marker in error_message for marker in _TRANSIENT_RATE_MARKERS
    ) or _retry_delay_seconds(exc) is not None
    if has_transient_hint:
        return False
    return (
        "quota exceeded" in error_message
        or "exceeded your current quota" in error_message
    )


def _is_retryable_model_error(exc: Exception) -> bool:
    if _is_hard_limit_error(exc):
        return False
    error_message = str(exc).lower()
    return (
        "503" in error_message
        or "429" in error_message
        or ("unavailable" in error_message and "high demand" in error_message)
        or "high demand" in error_message
        or "try again later" in error_message
    )


def _retry_delay_seconds(exc: Exception) -> Optional[float]:
    retry_delay_match = re.search(
        r"['\"]?retryDelay['\"]?\s*:\s*['\"]?([0-9]+(?:\.[0-9]+)?)s",
        str(exc),
    )
    if not retry_delay_match:
        return None
    return float(retry_delay_match.group(1))


def _is_vertexai_payload_mismatch(exc: Exception) -> bool:
    error_message = str(exc)
    return (
        "responseMimeType" in error_message
        and "generation_config" in error_message
    )


def _generation_config(model_name: str) -> Dict[str, Any]:
    config: Dict[str, Any] = {
        "response_mime_type": "application/json",
        "max_output_tokens": MODEL_MAX_OUTPUT_TOKENS,
    }
    if model_name.startswith(LEGACY_MODEL_PREFIXES):
        config["temperature"] = 0
    else:
        # Newer models (including ones swapped in by the model watch) take a
        # thinking level instead of temperature.
        config["thinking_config"] = {
            "thinking_level": MODEL_THINKING_LEVEL,
        }
    return config


def _extract_json_document(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    start_index = cleaned.find("{")
    end_index = cleaned.rfind("}")
    if start_index == -1 or end_index == -1 or end_index <= start_index:
        raise ReportParseError("AI 回傳內容不是 JSON 物件")

    return cleaned[start_index : end_index + 1]


def _parse_report_json(text: str) -> Dict[str, Any]:
    json_text = _extract_json_document(text)
    try:
        payload = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise ReportParseError("AI 回傳內容不是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise ReportParseError("AI 回傳內容必須是 JSON 物件")
    return payload


def _build_failure_report(reason: str) -> Dict[str, Any]:
    now = datetime.now().astimezone()
    return {
        "meta": {
            "generated_at": now.isoformat(timespec="seconds"),
            "analysis_period_weeks": 4,
            "today": now.date().isoformat(),
        },
        "error": {
            "message": reason,
            "source": "gemini",
        },
    }


def _generate_content_with_retries(model_name: str, full_prompt: str) -> Dict[str, Any]:
    for attempt in range(1, MAX_RETRIES_PER_MODEL + 1):
        try:
            print(f"正在嘗試使用模型: {model_name} (第 {attempt}/{MAX_RETRIES_PER_MODEL} 次)...")
            model_client = _get_genai_client()
            request_model = model_name
            config = _generation_config(model_name)
            if model_name in VERTEX_GLOBAL_MODELS and getattr(model_client, "vertexai", False):
                # These models aren't assumed to be on regional endpoints or every
                # API key's default route. Specify both the global resource and host.
                project = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
                if not project:
                    raise ValueError(f"GOOGLE_CLOUD_PROJECT is required for {model_name} on Vertex AI")
                request_model = f"projects/{project}/locations/global/publishers/google/models/{model_name}"
                config["http_options"] = {"base_url": "https://aiplatform.googleapis.com/"}
            response = model_client.models.generate_content(
                model=request_model,
                contents=full_prompt,
                config=config,
            )
            response_text = getattr(response, "text", "") or ""
            return _parse_report_json(response_text)
        except Exception as exc:
            print(
                f"模型 {model_name} 第 {attempt}/{MAX_RETRIES_PER_MODEL} 次失敗: "
                f"{format_model_error(exc)}"
            )
            should_retry = (
                attempt < MAX_RETRIES_PER_MODEL
                and not _is_hard_limit_error(exc)
                and (
                    _is_retryable_model_error(exc)
                    or isinstance(exc, ReportParseError)
                )
            )
            if should_retry:
                retry_delay_seconds = _retry_delay_seconds(exc)
                wait_seconds = (
                    retry_delay_seconds
                    if retry_delay_seconds is not None
                    else RETRY_BACKOFF_SECONDS * attempt
                )
                print(
                    f"模型 {model_name} 暫時高負載，第 {attempt} 次失敗，"
                    f"{wait_seconds} 秒後重試..."
                )
                time.sleep(wait_seconds)
                continue
            raise


def coach(
    data: List[Dict[str, Any]],
    user_data: Optional[Dict[str, Any]] = None,
    deterministic_context: Optional[Dict[str, Any]] = None,
    goal_path: str = "",
    goal_text: Optional[str] = None,
) -> Dict[str, Any]:
    global client
    system_prompt = _read_text_file(PROMPT_PATH)
    full_prompt = f"{system_prompt}\n\n{_build_context(data, user_data, goal_path, goal_text=goal_text, deterministic_context=deterministic_context)}"
    switched_to_vertexai = False

    for model_name in MODEL_FALLBACKS:
        try:
            return _generate_content_with_retries(model_name, full_prompt)
        except Exception as exc:
            if (
                not switched_to_vertexai
                and not getattr(client, "vertexai", False)
                and _is_vertexai_payload_mismatch(exc)
            ):
                print("偵測到 GCP API key 需走 Vertex AI 模式，切換後重試同一模型...")
                client = _build_genai_client(vertexai=True)
                switched_to_vertexai = True
                try:
                    return _generate_content_with_retries(model_name, full_prompt)
                except Exception as vertex_exc:
                    exc = vertex_exc
            formatted_error = format_model_error(exc)
            if _is_project_wide_provider_error(exc):
                print(
                    f"所有模型皆調用失敗: {formatted_error}。"
                    "偵測到專案層級的計費、額度或服務停用錯誤，停止切換備援模型。"
                )
                return _build_failure_report(formatted_error)
            if model_name == MODEL_FALLBACKS[-1]:
                print(f"所有模型皆調用失敗: {formatted_error}")
                return _build_failure_report(formatted_error)
            print(f"模型 {model_name} 暫時無法使用: {formatted_error}，準備切換備援模型...")

    return _build_failure_report("AI 服務暫時無法連線。建議根據近期體感調整訓練量。")


def _load_processed_records(csv_path: str) -> Optional[List[Dict[str, Any]]]:
    try:
        data_frame = pd.read_csv(csv_path)
        running_data = data_frame.to_dict(orient="records")
        print(f"成功讀取活動數據: {csv_path} (共 {len(running_data)} 筆)")
        return running_data
    except Exception as exc:
        print(f"讀取 CSV 失敗: {exc}")
        return None


def _load_user_biometrics(json_path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(json_path, "r", encoding="utf-8") as file_obj:
            user_biometrics = json.load(file_obj)
        print(f"成功讀取使用者數據: {json_path}")
        return user_biometrics
    except Exception as exc:
        print(f"讀取 JSON 失敗: {exc}")
        return None


def _write_local_report(report: Dict[str, Any], _source_csv_path: str) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d")
    report_path = OUTPUT_DIR / f"ai_report_{timestamp}.json"

    with report_path.open("w", encoding="utf-8") as file_obj:
        json.dump(report, file_obj, ensure_ascii=False, indent=2)
        file_obj.write("\n")

    return report_path


def run_local_analysis(
    csv_path: str,
    json_path: str,
    goal_path: str = str(DEFAULT_GOAL_PATH),
) -> None:
    running_data = _load_processed_records(csv_path)
    if running_data is None:
        return

    user_biometrics = _load_user_biometrics(json_path)
    if not Path(goal_path).exists():
        print(f"警告: 找不到 {goal_path}，將進行無目標分析。")

    print("正在送往 Gemini 進行深度分析...")
    report = coach(running_data, user_biometrics, goal_path=goal_path)
    report_path = _write_local_report(report, csv_path)
    print(f"✨ 分析完成！報告已存至: {report_path}")


if __name__ == "__main__":
    csv_file = "data/processed/processed_20260509_222333.csv"
    json_file = "data/raw/garmin_user_20260509_222333.json"
    goal_file = str(DEFAULT_GOAL_PATH)

    run_local_analysis(csv_file, json_file, goal_file)
