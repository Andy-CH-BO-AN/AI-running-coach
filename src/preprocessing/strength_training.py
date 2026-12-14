"""Deterministic normalization for Garmin strength-training payloads.

Garmin has used more than one wrapper and field spelling for exercise sets.
This module deliberately keeps the accepted surface small: values must be
finite and non-negative. Garmin's exerciseSets endpoint expresses bare
numeric weight in grams.
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from src.preprocessing.strength_exercise_labels import label_exercise_key


_SUMMARY_WRAPPERS = (
    "summaryDTO",
    "activityInfo",
    "activity_info",
    "activityDTO",
    "activityDetail",
    "activityDetails",
    "summary",
)
_SET_WRAPPERS = (
    "exerciseSets",
    "exerciseSetDTOs",
    "exerciseSetSummaries",
    "exerciseSetSummariesDTO",
    "sets",
    "setDTOs",
)


def _number(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _integer(value: Any) -> int | None:
    number = _number(value)
    if number is None or not number.is_integer():
        return None
    return int(number)


def _first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _summary_value(payload: Any, *keys: str) -> Any:
    if not isinstance(payload, Mapping):
        return None
    value = _first(payload, *keys)
    if value is not None:
        return value
    for wrapper in _SUMMARY_WRAPPERS:
        value = _summary_value(payload.get(wrapper), *keys)
        if value is not None:
            return value
    return None


def _nested_mapping(mapping: Mapping[str, Any], *keys: str) -> Mapping[str, Any]:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, Mapping):
            return value
    return {}


_IGNORED_EXERCISE_KEYS = frozenset({"UNKNOWN", "NONE", "NULL", "INVALID"})


def _exercise_token(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text.upper() in _IGNORED_EXERCISE_KEYS:
        return None
    return text


def _token_from(mapping: Mapping[str, Any], *keys: str) -> str | None:
    return _exercise_token(_first(mapping, *keys))


def _exercise_candidates(set_payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    exercises = set_payload.get("exercises")
    if not isinstance(exercises, Sequence) or isinstance(exercises, (str, bytes, bytearray)):
        return []
    return [item for item in exercises if isinstance(item, Mapping)]


def _candidate_probability(item: Mapping[str, Any]) -> float:
    """Rank Garmin candidates. Missing probability sorts after a real score."""
    number = _number(item.get("probability"))
    if number is None:
        return -1.0
    if number > 1:
        return number / 100
    return number


def _best_category(candidates: Sequence[Mapping[str, Any]]) -> str | None:
    best: str | None = None
    best_rank: tuple[float, int] | None = None
    for index, item in enumerate(candidates):
        category = _token_from(item, "category", "exerciseCategory", "categoryName")
        if category is None:
            continue
        rank = (_candidate_probability(item), -index)
        if best_rank is None or rank > best_rank:
            best = category
            best_rank = rank
    return best


def _label_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    labeled = label_exercise_key(value)
    return labeled or None


def _dedupe_labels(values: Sequence[str]) -> list[str]:
    labels: list[str] = []
    for value in values:
        labeled = label_exercise_key(value)
        if labeled and labeled not in labels:
            labels.append(labeled)
    return labels


def _resolve_exercise_identity(
    set_payload: Mapping[str, Any],
) -> tuple[list[str], str | None]:
    """Prefer a concrete exercise name, then the best category.

    Every non-empty candidate name is kept in Garmin order. Probability is
    used only when no candidate has a name, so a lower-probability named
    movement is not dropped, and two unnamed movements are not merged later
    just because both names were null.
    """
    candidates = _exercise_candidates(set_payload)
    named = [
        (
            name,
            _token_from(item, "category", "exerciseCategory", "categoryName"),
        )
        for item in candidates
        if (name := _token_from(item, "name", "exerciseName", "exercise_name")) is not None
    ]
    nested = _nested_mapping(set_payload, "exercise", "exerciseDTO", "exerciseInfo")
    set_name = _token_from(set_payload, "exerciseName", "exercise_name")
    nested_name = _token_from(nested, "name", "exerciseName", "exercise_name") if nested else None
    set_category = _token_from(set_payload, "category", "exerciseCategory", "categoryName")
    nested_category = (
        _token_from(nested, "category", "exerciseCategory", "categoryName") if nested else None
    )

    if named:
        raw_category = next((category for _, category in named if category), None)
        raw_category = raw_category or set_category or nested_category
        return _dedupe_labels([name for name, _ in named]), _label_or_none(raw_category)
    if set_name:
        raw_category = set_category or nested_category or _best_category(candidates)
        return _dedupe_labels([set_name]), _label_or_none(raw_category)
    if nested_name:
        raw_category = nested_category or set_category or _best_category(candidates)
        return _dedupe_labels([nested_name]), _label_or_none(raw_category)

    raw_category = _best_category(candidates) or set_category or nested_category
    labeled_category = _label_or_none(raw_category)
    if labeled_category is None:
        return [], None
    return [labeled_category], labeled_category


def _weight_kg(
    set_payload: Mapping[str, Any], *, bare_weight_unit: str | None = None
) -> float | None:
    nested = _nested_mapping(set_payload, "weight", "weightDTO", "weightInfo")
    raw = _first(set_payload, "weightKg", "weight_kg")
    unit: Any = "kg" if raw is not None else None
    if raw is None:
        raw = _first(set_payload, "weightInGrams", "weightGrams", "weight_g")
        unit = "g" if raw is not None else None
    if raw is None:
        raw = _first(set_payload, "weightLb", "weightLbs", "weight_lb")
        unit = "lb" if raw is not None else None
    if raw is None and nested:
        raw = _first(nested, "value", "weight", "amount")
        unit = _first(nested, "unit", "weightUnit", "unitKey")
    if raw is None:
        raw = _first(set_payload, "weight", "weightValue", "weightValueInUnit")
        unit = unit or _first(set_payload, "weightUnit", "unit", "weightUnitKey")
        if unit is None and isinstance(set_payload.get("weight"), (int, float)):
            unit = bare_weight_unit
    value = _number(raw)
    if value is None or not isinstance(unit, str):
        return None
    normalized = unit.strip().lower()
    if normalized in {"kg", "kilogram", "kilograms"}:
        return round(value, 4)
    if normalized in {"g", "gram", "grams"}:
        return round(value / 1000, 4)
    if normalized in {"lb", "lbs", "pound", "pounds"}:
        return round(value * 0.45359237, 4)
    return None


def _set_payloads(payload: Any) -> list[Mapping[str, Any]]:
    if isinstance(payload, Sequence) and not isinstance(payload, (str, bytes, bytearray)):
        return [item for item in payload if isinstance(item, Mapping)]
    if not isinstance(payload, Mapping):
        return []
    for key in _SET_WRAPPERS:
        value = payload.get(key)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            return [item for item in value if isinstance(item, Mapping)]
        if isinstance(value, Mapping):
            return _set_payloads(value)
    for wrapper in ("exerciseSetSummary", "exerciseSetSummaryDTO", "data"):
        nested = payload.get(wrapper)
        if nested is not None:
            parsed = _set_payloads(nested)
            if parsed:
                return parsed
    return []


def _normalize_set(set_payload: Mapping[str, Any], index: int) -> dict[str, Any]:
    names, category = _resolve_exercise_identity(set_payload)
    set_type = _first(set_payload, "setType", "set_type", "type")
    normalized_type = str(set_type).strip().lower() if set_type is not None else "unknown"
    if normalized_type not in {"active", "rest"}:
        normalized_type = "unknown"
    duration = _first(set_payload, "durationSec", "durationSeconds", "duration", "timeSeconds")
    set_index = _integer(_first(set_payload, "setIndex", "set_index", "index"))
    return {
        "set_index": index if set_index is None else set_index,
        "set_type": normalized_type,
        "exercise_names": names,
        "category": category,
        "reps": _integer(_first(set_payload, "reps", "repCount", "repetitionCount", "totalReps")) or 0,
        "weight_kg": _weight_kg(set_payload, bare_weight_unit="g"),
        "duration_sec": _number(duration),
    }


def _volume_kg(summary: Any) -> float | None:
    value = _summary_value(summary, "totalVolumeKg", "totalVolume_kg")
    if value is not None:
        return _number(value)
    value = _summary_value(summary, "totalVolumeInGrams", "totalVolumeGrams", "totalVolume_g")
    if value is not None:
        value = _number(value)
        return round(value / 1000, 4) if value is not None else None
    value = _summary_value(summary, "totalVolumeLb", "totalVolumeLbs", "totalVolume_lb")
    if value is not None:
        value = _number(value)
        return round(value * 0.45359237, 4) if value is not None else None
    raw = _summary_value(summary, "totalVolume")
    unit = _summary_value(summary, "totalVolumeUnit", "volumeUnit", "totalVolumeUnitKey")
    if raw is None or not isinstance(unit, str):
        return None
    return _weight_kg({"weight": raw, "weightUnit": unit})


def derive_total_volume_kg(sets: Any) -> float | None:
    """Sum ``weight_kg x reps`` over active sets with a recorded external weight.

    Used only when Garmin does not report a session volume. Rest and unknown
    sets are skipped. An active set whose ``weight_kg`` is ``None`` has no
    recorded external load (bodyweight, stretching) and adds nothing. Weight
    is taken as recorded per set; dumbbell or single-leg sets are not doubled.

    Returns ``None`` when no active set has a recorded weight, when an active
    set with a weight holds a value that is not a finite, non-negative number,
    or when a set with a positive weight has 0 reps (Garmin omitted the count),
    so callers report volume as unavailable instead of a misleading partial.
    """
    if isinstance(sets, (str, bytes, bytearray)) or not isinstance(sets, Sequence):
        return None
    total = 0.0
    weighted_sets = 0
    for item in sets:
        if not isinstance(item, Mapping) or item.get("set_type") != "active":
            continue
        raw_weight = item.get("weight_kg")
        if raw_weight is None:
            continue
        weight = _number(raw_weight)
        reps = _integer(item.get("reps"))
        if weight is None or reps is None:
            return None
        if weight > 0 and reps == 0:
            # Normalization stores a missing repetitionCount as 0, so a
            # weighted set with 0 reps cannot be told apart from unknown reps.
            return None
        total += weight * reps
        weighted_sets += 1
    if weighted_sets == 0 or not math.isfinite(total):
        return None
    return round(total, 2)


def parse_strength_training(
    summary: Any,
    exercise_sets: Any,
) -> dict[str, Any]:
    """Produce the public strength contract without deriving unverified volume."""
    source_sets = _set_payloads(exercise_sets)
    sets = [_normalize_set(item, index) for index, item in enumerate(source_sets, start=1)]
    active_set_reps = [
        normalized_set["reps"]
        for normalized_set in sets
        if normalized_set["set_type"] == "active"
    ]
    total_sets = _integer(_summary_value(summary, "totalSets", "total_sets", "setCount"))
    active_count = _integer(_summary_value(summary, "activeSets", "active_sets"))
    total_reps = _integer(_summary_value(summary, "totalReps", "total_reps", "repCount"))
    derived_total_count = len(sets) if sets else None
    derived_active_count = len(active_set_reps) if active_set_reps else None
    derived_reps = (
        sum(rep for rep in active_set_reps if rep is not None)
        if active_set_reps and all(rep is not None for rep in active_set_reps)
        else None
    )
    return {
        "total_sets": total_sets if total_sets is not None else derived_total_count,
        "active_sets": active_count if active_count is not None else derived_active_count,
        "total_reps": total_reps if total_reps is not None else derived_reps,
        "total_volume_kg": _volume_kg(summary),
        "sets": sets,
    }


def label_strength_payload(strength: Mapping[str, Any]) -> dict[str, Any]:
    """Label exercise keys already stored on a normalized strength payload."""
    labeled = dict(strength)
    sets = strength.get("sets")
    if isinstance(sets, (str, bytes, bytearray)) or not isinstance(sets, Sequence):
        return labeled
    labeled_sets: list[Any] = []
    for item in sets:
        if not isinstance(item, Mapping):
            labeled_sets.append(item)
            continue
        row = dict(item)
        names = _dedupe_labels(
            [
                name
                for name in row.get("exercise_names") or []
                if isinstance(name, str)
            ]
        )
        category = row.get("category")
        labeled_category = _label_or_none(category.strip() if isinstance(category, str) else None)
        if not names and labeled_category:
            names = [labeled_category]
        row["exercise_names"] = names
        if "category" in row:
            row["category"] = labeled_category
        labeled_sets.append(row)
    labeled["sets"] = labeled_sets
    return labeled


def _is_garmin_exercise_payload(payload: Any) -> bool:
    sets = _set_payloads(payload)
    if not sets or any("exercise_names" in item for item in sets):
        return False
    return any(
        any(key in item for key in ("setType", "exercises", "exerciseName", "repetitionCount"))
        for item in sets
    )


def strength_for_coach_context(raw_data: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project strength for coaching and fill a missing volume from the sets.

    Garmin's own volume always wins. Without it, ``total_volume_kg`` is
    computed by :func:`derive_total_volume_kg`. If that cannot produce a value,
    or fails unexpectedly, the volume stays ``None``; the activity coach prompt
    treats ``None`` as the signal to let the model estimate it from the sets.
    """
    strength = _strength_projection_for_coach(raw_data)
    if strength is None or strength.get("total_volume_kg") is not None:
        return strength
    try:
        derived = derive_total_volume_kg(strength.get("sets"))
    except Exception:  # never let a volume bug break the coaching pipeline
        return strength
    if derived is None:
        return strength
    return {**strength, "total_volume_kg": derived}


def _strength_projection_for_coach(raw_data: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project strength for coaching, recovering names from saved Garmin sets.

    Stored ``strength`` can predate name resolution and therefore have empty
    ``exercise_names`` even when ``strength_raw_exercise_sets`` still has the
    category. Re-read that raw payload and keep the stored reps and weight.
    """
    stored = raw_data.get("strength")
    stored_mapping = stored if isinstance(stored, Mapping) else None
    raw_sets = raw_data.get("strength_raw_exercise_sets")
    if _is_garmin_exercise_payload(raw_sets):
        parsed = parse_strength_training(raw_data.get("strength_raw_summary"), raw_sets)
        parsed_sets = list(parsed.get("sets") or [])
        stored_sets = stored_mapping.get("sets") if stored_mapping is not None else None
        stored_set_list = (
            list(stored_sets)
            if isinstance(stored_sets, Sequence) and not isinstance(stored_sets, (str, bytes, bytearray))
            else None
        )
        if (
            stored_set_list
            and len(stored_set_list) == len(parsed_sets)
        ):
            merged = dict(stored_mapping)
            merged_sets: list[Any] = []
            for old, new in zip(stored_set_list, parsed_sets):
                if isinstance(old, Mapping) and isinstance(new, Mapping):
                    row = dict(old)
                    row["exercise_names"] = list(new.get("exercise_names") or [])
                    row["category"] = new.get("category")
                    merged_sets.append(row)
                else:
                    merged_sets.append(old)
            merged["sets"] = merged_sets
            return merged
        if parsed_sets and not stored_set_list:
            return parsed
    if stored_mapping is not None:
        return label_strength_payload(stored_mapping)
    return None
