from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest

from src.ingestion.garmin_client import (
    GarminIngestionError,
    get_all_strength_training_activities,
    get_garmin_activities,
)
from src.ingestion.strength_training import (
    label_strength_payload,
    parse_strength_training,
    strength_for_coach_context,
)
from src.notifications.formatter import format_activity_message, format_weekly_report_messages
from src.preprocessing.activity_window import normalize_activity_window
from src.preprocessing.coach_context import (
    build_deterministic_coach_context,
    enforce_deterministic_report_fields,
)
from src.preprocessing.coach_context_session_facts import SessionFacts
from src.scripts.backfill_strength_weights import recover_strength_weights
from src.services.garmin_import_service import strength_backfill_baseline_ids


def _fixture_payload() -> dict:
    return json.loads(
        (Path(__file__).parent / "fixtures" / "garmin_strength_training_deidentified.json").read_text(
            encoding="utf-8"
        )
    )


def test_strength_parser_uses_summary_aliases_preserves_order_and_converts_explicit_units():
    payload = _fixture_payload()
    strength = parse_strength_training(payload["summary"], payload["exercise_sets"])

    assert strength["total_sets"] == 3
    assert strength["active_sets"] == 2
    assert strength["total_reps"] == 18
    assert strength["total_volume_kg"] == 5.4
    assert [item["set_type"] for item in strength["sets"]] == ["active", "rest", "active"]
    assert strength["sets"][0]["weight_kg"] == 20
    assert strength["sets"][2]["weight_kg"] == 25
    assert strength["sets"][0]["exercise_names"] == ["Deidentified Exercise A"]
    assert strength["sets"][0]["category"] == "Strength"
    assert strength["sets"][2]["exercise_names"] == ["Deidentified Exercise B"]


def test_strength_parser_derives_only_missing_counts_and_rejects_unknown_weight_units():
    strength = parse_strength_training(
        {},
        [
            {"setType": "ACTIVE", "reps": 5, "weight": 100, "weightUnit": "stone"},
            {"setType": "REST", "duration": 30},
            {"setType": "ACTIVE", "reps": float("nan"), "weight": float("inf"), "weightUnit": "kg"},
        ],
    )

    assert strength["total_sets"] == 3
    assert strength["active_sets"] == 2
    assert strength["total_reps"] == 5
    assert strength["total_volume_kg"] is None
    assert strength["sets"][0]["weight_kg"] is None
    assert strength["sets"][2]["reps"] == 0
    assert strength["sets"][2]["weight_kg"] is None


def test_strength_parser_defaults_omitted_per_set_reps_to_zero():
    strength = parse_strength_training(
        {},
        [
            {"setType": "ACTIVE"},
            {"setType": "ACTIVE", "reps": float("nan")},
        ],
    )

    assert [item["reps"] for item in strength["sets"]] == [0, 0]
    assert strength["total_sets"] == 2
    assert strength["active_sets"] == 2
    assert strength["total_reps"] == 0


def test_garmin_exercise_weights_display_in_kg_and_can_be_recovered_from_saved_sets():
    raw = {"exerciseSets": [
        {"setType": "ACTIVE", "weight": 7500, "repetitionCount": 8, "exercises": [{"name": "CURL"}]},
        {"setType": "REST", "weight": -1},
        {"setType": "ACTIVE", "weight": 7500, "repetitionCount": 8, "exercises": [{"name": "CURL"}]},
        {"setType": "ACTIVE", "weight": None, "repetitionCount": 8},
        {"setType": "ACTIVE", "weight": 0, "repetitionCount": 8},
    ]}
    strength = parse_strength_training({}, raw)
    assert [item["weight_kg"] for item in strength["sets"]] == [7.5, None, 7.5, None, 0]
    assert strength["total_volume_kg"] is None
    saved = {**strength, "sets": [{**item, "weight_kg": None} for item in strength["sets"]]}
    saved["sets"][1]["reps"] = None
    metrics = {"strength_raw_exercise_sets": raw, "strength": saved}
    assert recover_strength_weights(metrics) == ("recoverable", strength)
    assert recover_strength_weights({**metrics, "strength": strength}) == ("already_current", None)

    message = format_activity_message({"source_activity_type": "strength_training", "strength": strength}, None)
    assert "二頭彎舉｜7.5 kg · 8 次 × 2 組" in message
    assert "0 kg · 8 次 × 1 組" in message
    assert "總容量" not in message


def test_strength_parser_derives_reps_only_when_every_active_set_has_a_valid_source_count():
    derived = parse_strength_training(
        {},
        [
            {"setType": "ACTIVE", "reps": 0},
            {"setType": "ACTIVE", "reps": 8},
        ],
    )
    rest_only = parse_strength_training(
        {},
        [{"setType": "REST", "duration": 30}, {"setType": "unknown"}],
    )

    assert derived["total_sets"] == 2
    assert derived["active_sets"] == 2
    assert derived["total_reps"] == 8
    assert rest_only["total_sets"] == 2
    assert rest_only["active_sets"] is None
    assert rest_only["total_reps"] is None


def test_strength_parser_accepts_nested_garmin_wrapper_aliases():
    strength = parse_strength_training(
        {"activityInfo": {"totalSets": 1, "totalReps": 6}},
        {"exerciseSets": {"exerciseSetDTOs": [{"setType": "ACTIVE", "repCount": 6, "weightLb": 10}]}},
    )

    assert strength["total_sets"] == 1
    assert strength["total_reps"] == 6
    assert strength["sets"][0]["weight_kg"] == pytest.approx(4.5359)


def test_strength_parser_preserves_names_from_garmin_exercise_candidates():
    strength = parse_strength_training(
        {},
        {
            "activityId": 123,
            "exerciseSets": [
                {
                    "setType": "ACTIVE",
                    "repetitionCount": 15,
                    "exercises": [
                        {"category": "UNKNOWN", "name": None},
                        {"category": "LATERAL_RAISE", "name": "SEATED_REAR_LATERAL_RAISE"},
                    ],
                },
                {"setType": "REST", "duration": 30, "exercises": []},
            ],
        },
    )

    assert strength["sets"][0]["exercise_names"] == ["坐姿反向飛鳥"]
    assert strength["sets"][0]["category"] == "側平舉"
    assert strength["sets"][1]["exercise_names"] == []


def test_strength_parser_preserves_zero_based_garmin_set_indices():
    strength = parse_strength_training(
        {},
        {
            "exerciseSets": [
                {"setIndex": 0, "setType": "active", "reps": 8},
                {"setIndex": 1, "setType": "active", "reps": 8},
            ]
        },
    )

    assert [item["set_index"] for item in strength["sets"]] == [0, 1]


def test_strength_context_keeps_distance_unavailable_and_adds_load_effect_and_aggregates():
    strength = parse_strength_training(*(_fixture_payload()[key] for key in ("summary", "exercise_sets")))
    context = build_deterministic_coach_context(
        normalize_activity_window(
            [
                {
                    "activity_id": 1,
                    "type": "running",
                    "date": "2026-08-18",
                    "distance": 5.0,
                    "duration": 30,
                    "raw_data": {"training_stress_score": 30, "hr_zone_1": 50},
                },
                {
                    "activity_id": 2,
                    "type": "strength_training",
                    "date": "2026-08-19",
                    "duration": 45,
                    "average_heart_rate": 125,
                    "raw_data": {
                        "training_stress_score": 22,
                        "aerobic_training_effect": 1.4,
                        "anaerobic_training_effect": 0.8,
                        "strength": strength,
                        "strength_sets_available": True,
                    },
                },
            ]
        ),
        today="2026-08-20",
    )

    week = context["weekly_analysis"][0]
    session = next(item for item in week["sessions"] if item["activity_id"] == 2)
    assert session["distance_km"] is None
    assert session["avg_pace"] is None
    assert session["training_load"] == 22
    assert session["training_effect_aerobic"] == 1.4
    assert session["strength"] == strength
    assert "distance_km" not in session["data_quality"]["missing_fields"]
    assert week["derived_total_distance_km"] == 5
    assert week["derived_training_load"] == 52
    assert context["cross_training"]["strength_training"] == {
        "sessions_count": 1,
        "total_sets": 3.0,
        "total_reps": 18.0,
        "total_volume_kg": 5.4,
    }
    assert context["hr_zone_distribution"]["total_minutes"] == 0.8
    assert {
        fact["fact_id"] for fact in context["evidence_facts"]
    } >= {
        "strength_2_total_sets",
        "strength_2_total_reps",
        "strength_2_total_volume_kg",
    }

    enforced = enforce_deterministic_report_fields(
        {
            "weekly_analysis": [
                {"week_start": item["week_start"], "sessions": []}
                for item in context["weekly_analysis"]
            ],
            "evidence_links": [{
                "supporting_sessions": [{"activity_id": 2}],
            }],
        },
        context,
    )
    assert enforced["evidence_links"][0]["supporting_sessions"][0]["strength"] == strength


def test_strength_context_marks_empty_exercise_sets_partial_and_nulls_weekly_aggregates():
    parsed_strength = parse_strength_training({}, [])
    assert parsed_strength["total_sets"] is None
    assert parsed_strength["active_sets"] is None
    assert parsed_strength["total_reps"] is None
    context = build_deterministic_coach_context(
        normalize_activity_window(
            [{
                "activity_id": 2,
                "type": "strength_training",
                "date": "2026-08-19",
                "duration": 45,
                "raw_data": {
                    "training_stress_score": 22,
                    "strength": parsed_strength,
                    "strength_sets_available": False,
                },
            }]
        ),
        today="2026-08-20",
    )
    session = context["weekly_analysis"][0]["sessions"][0]
    assert session["strength"]["sets"] == []
    assert session["strength"]["total_sets"] is None
    assert session["strength"]["active_sets"] is None
    assert session["strength"]["total_reps"] is None
    assert session["data_quality"] == {"status": "partial", "missing_fields": ["strength.sets"]}
    assert context["cross_training"]["strength_training"]["total_sets"] is None
    validated = SessionFacts.from_context_payload(
        session,
        location="strength session",
    ).strength
    assert validated is not None
    assert (validated.total_sets, validated.active_sets, validated.total_reps) == (None, None, None)
    message = format_activity_message(session, None)
    assert "總組數" not in message
    assert "總次數" not in message


def test_strength_context_keeps_missing_strength_payload_counts_unavailable():
    context = build_deterministic_coach_context(
        normalize_activity_window(
            [{
                "activity_id": 3,
                "type": "strength_training",
                "date": "2026-08-19",
                "duration": 45,
                "raw_data": {"training_stress_score": 22},
            }]
        ),
        today="2026-08-20",
    )

    session = context["weekly_analysis"][0]["sessions"][0]
    assert session["strength"] == {
        "total_sets": None,
        "active_sets": None,
        "total_reps": None,
        "total_volume_kg": None,
        "sets": [],
    }
    assert session["data_quality"] == {"status": "partial", "missing_fields": ["strength.sets"]}


def test_strength_context_preserves_zero_per_set_reps_for_coaching():
    parsed_strength = parse_strength_training(
        {},
        [
            {"setType": "ACTIVE", "exerciseName": "DEIDENTIFIED"},
            {"setType": "ACTIVE", "exerciseName": "DEIDENTIFIED", "reps": float("nan")},
        ],
    )
    context = build_deterministic_coach_context(
        normalize_activity_window(
            [{
                "activity_id": 4,
                "type": "strength_training",
                "date": "2026-08-19",
                "duration": 45,
                "raw_data": {
                    "training_stress_score": 22,
                    "strength": parsed_strength,
                    "strength_sets_available": True,
                },
            }]
        ),
        today="2026-08-20",
    )

    session = context["weekly_analysis"][0]["sessions"][0]
    assert [item["reps"] for item in session["strength"]["sets"]] == [0, 0]
    validated = SessionFacts.from_context_payload(session, location="strength session")
    assert validated.strength is not None
    assert [item["reps"] for item in validated.strength.projection()["sets"]] == [0, 0]


def test_strength_activity_fetch_uses_exercise_sets_and_never_requests_lap_splits():
    class Client:
        split_calls = 0

        def __init__(self, *_args):
            pass

        def login(self):
            pass

        def get_rhr_day(self, _date):
            return {}

        def get_user_profile(self):
            return {}

        def get_personal_record(self):
            return []

        def get_activities(self, start, _limit):
            return [{
                "activityId": 2,
                "activityType": {"typeKey": "strength_training"},
                "startTimeLocal": "2026-08-19 08:00:00",
                "duration": 2700,
            }] if start == 0 else []

        def get_activity(self, _id):
            return {"totalSets": 1, "totalReps": 5}

        def get_activity_exercise_sets(self, _id):
            return [{"setType": "ACTIVE", "reps": 5}]

        def get_activity_splits(self, _id):
            Client.split_calls += 1
            return {"lapDTOs": []}

    with patch.dict("os.environ", {"GARMIN_ACCOUNT": "test", "GARMIN_PASSWORD": "test"}), patch(
        "src.ingestion.garmin_client.Garmin", Client
    ):
        payload = get_garmin_activities(
            n=1,
            activity_types={"strength_training": "strength_training"},
        )
    assert payload["activities"][0]["type"] == "strength_training"
    assert payload["activities"][0]["splits"] == []
    assert Client.split_calls == 0


def test_all_strength_fetch_fails_fast_on_rate_limit_before_artifacts_exist():
    class Client:
        def __init__(self, *_args):
            pass

        def login(self):
            pass

        def get_activities(self, _start, _limit):
            raise RuntimeError("429 rate limited")

    with patch.dict("os.environ", {"GARMIN_ACCOUNT": "test", "GARMIN_PASSWORD": "test"}), patch(
        "src.ingestion.garmin_client.Garmin", Client
    ), pytest.raises(GarminIngestionError):
        get_all_strength_training_activities()


def test_all_strength_fetch_tolerates_only_missing_exercise_sets_and_scans_to_empty_page():
    class Client:
        starts: list[int] = []

        def __init__(self, *_args):
            Client.starts = []

        def login(self):
            pass

        def get_activities(self, start, _limit):
            Client.starts.append(start)
            return [{
                "activityId": 9,
                "activityType": {"typeKey": "strength_training"},
                "startTimeLocal": "2026-08-19 08:00:00",
                "duration": 60,
            }] if start == 0 else []

        def get_activity(self, _id):
            return {"totalSets": 1, "totalReps": 5}

        def get_activity_exercise_sets(self, _id):
            raise RuntimeError("HTTP 404 Not Found")

    with patch.dict("os.environ", {"GARMIN_ACCOUNT": "test", "GARMIN_PASSWORD": "test"}), patch(
        "src.ingestion.garmin_client.Garmin", Client
    ):
        payload = get_all_strength_training_activities()
    assert Client.starts == [0, 50]
    assert payload["activities"][0]["raw_data"]["strength"]["sets"] == []
    assert payload["activities"][0]["raw_data"]["strength_sets_available"] is False


def test_all_strength_fetch_does_not_treat_a_rate_limit_message_with_404_as_missing_sets():
    class Client:
        def __init__(self, *_args):
            pass

        def login(self):
            pass

        def get_activities(self, start, _limit):
            return [{
                "activityId": "9",
                "activityType": {"typeKey": "strength_training"},
                "startTimeLocal": "2026-08-19 08:00:00",
                "duration": 60,
            }] if start == 0 else []

        def get_activity(self, _id):
            return {"totalSets": 1, "totalReps": 5}

        def get_activity_exercise_sets(self, _id):
            raise RuntimeError("429 rate limit while fetching activity 404")

    with patch.dict("os.environ", {"GARMIN_ACCOUNT": "test", "GARMIN_PASSWORD": "test"}), patch(
        "src.ingestion.garmin_client.Garmin", Client
    ), pytest.raises(GarminIngestionError):
        get_all_strength_training_activities()


def test_strength_line_and_weekly_line_never_render_zero_kilometres():
    activity = {
        "activity_id": 2,
        "date": "2026-08-19",
        "source_activity_type": "strength_training",
        "distance_km": None,
        "duration_min": 45,
        "training_load": 22,
        "avg_hr": 125,
        "strength": {"total_sets": 3, "total_reps": 18, "total_volume_kg": 5.4, "sets": []},
    }
    message = format_activity_message(activity, None)
    assert "肌力訓練" in message
    assert "總組數：3" in message and "總容量：5.4 kg" in message
    assert "0 km" not in message
    weekly_messages = format_weekly_report_messages(
        {
            "week_start": "2026-08-17",
            "week_end": "2026-08-23",
            "totals": {"workout_count": 1, "distance_km": None, "duration_min": 45},
            "sports": [{"display_name": "肌力訓練", "count": 1, "distance_km": None, "duration_min": 45}],
            "training_load": {"garmin_weekly_load": 22},
            "next_week_plan_seed": {"days": [{"date": f"2026-08-{24 + day}", "day_of_week": weekday} for day, weekday in enumerate(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])]},
        },
        report_text="本週肌力課已納入跑步恢復判讀。",
        report_json={
            "analysis": "本週肌力課已納入跑步恢復判讀。",
            "recommendation": "保留跑課間距。",
            "next_week_plan": [{"session": "休息", "description": "恢復"} for _ in range(7)],
        },
    )
    assert "肌力訓練：1 次｜45 分" in "\n".join(weekly_messages)
    assert "肌力訓練：1 次｜0 km" not in "\n".join(weekly_messages)
    assert "總計：1 次｜45 分" in "\n".join(weekly_messages)
    assert "總計：1 次｜0 km" not in "\n".join(weekly_messages)


def test_strength_backfill_baseline_leaves_only_three_newest_in_current_window_unseeded():
    activities = [
        {"activity_id": activity_id, "type": "strength_training", "date": day}
        for activity_id, day in [(1, "2026-07-01"), (2, "2026-08-04"), (3, "2026-08-10"), (4, "2026-08-18"), (5, "2026-08-19")]
    ]
    assert strength_backfill_baseline_ids(activities, today=date(2026, 8, 20)) == [1, 2]


def test_strength_backfill_baseline_normalizes_string_garmin_ids():
    activities = [{"activity_id": str(activity_id), "type": "strength_training", "date": "2026-07-01"} for activity_id in (1, 2)]

    assert strength_backfill_baseline_ids(activities, today=date(2026, 8, 20)) == [1, 2]


def test_strength_backfill_baseline_rejects_non_integral_activity_ids():
    with pytest.raises(ValueError, match="positive integer"):
        strength_backfill_baseline_ids(
            [{"activity_id": 1.5, "type": "strength_training", "date": "2026-07-01"}],
            today=date(2026, 8, 20),
        )


def _constructed_garmin_strength_case() -> tuple[dict, dict]:
    """Build a Garmin exerciseSets payload shaped like activity 25245807533.

    This is a constructed fixture, not a download of that activity. Garmin
    Connect showed bench press then lateral raise (15 reps, 10 kg) before
    cat-cow and pectoral stretches (12 reps). 6×15 + 8×12 = 186 reps, and
    14 ACTIVE sets plus one REST after each set is 28 sets. The last two
    active sets stand in for the further sets the coach text called
    WEIGHTED_DEAD_BUG; their order is not claimed to be the real activity.
    """
    plan = (
        [("BENCH_PRESS", None, 15, 10000)] * 3
        + [("LATERAL_RAISE", None, 15, 10000)] * 3
        + [("STRETCH", "STRETCH_CAT_COW", 12, None)] * 3
        + [("STRETCH", "STRETCH_PECTORAL", 12, None)] * 3
        + [("CORE", "WEIGHTED_DEAD_BUG", 12, None)] * 2
    )
    sets: list[dict] = []
    for category, name, reps, weight in plan:
        sets.append({
            "setType": "ACTIVE",
            "repetitionCount": reps,
            "weight": weight,
            "exercises": [{"category": category, "name": name, "probability": 100}],
        })
        sets.append({"setType": "REST", "duration": 30, "exercises": []})
    return {}, {"exerciseSets": sets}


def test_constructed_strength_case_names_sets_without_merging_or_raw_keys():
    summary, exercise_sets = _constructed_garmin_strength_case()
    strength = parse_strength_training(summary, exercise_sets)

    assert strength["total_sets"] == 28
    assert strength["active_sets"] == 14
    assert strength["total_reps"] == 186
    active = [item for item in strength["sets"] if item["set_type"] == "active"]
    assert [item["exercise_names"] for item in active[:6]] == [["臥推"]] * 3 + [["側平舉"]] * 3
    assert active[0]["category"] == "臥推"
    assert active[3]["category"] == "側平舉"
    assert [item["weight_kg"] for item in active[:6]] == [10] * 6
    assert [item["reps"] for item in active[:6]] == [15] * 6
    assert [item["exercise_names"][0] for item in active[6:]] == (
        ["貓牛式"] * 3 + ["胸肌伸展"] * 3 + ["負重死蟲式"] * 2
    )
    assert [item["weight_kg"] for item in active[6:]] == [None] * 8
    assert [item["reps"] for item in active[6:]] == [12] * 8

    message = format_activity_message(
        {
            "source_activity_type": "strength_training",
            "date": "2026-11-30",
            "strength": strength,
        },
        None,
    )
    assert "臥推｜10 kg · 15 次 × 3 組" in message
    assert "側平舉｜10 kg · 15 次 × 3 組" in message
    assert "未辨識動作" not in message
    assert "× 6 組" not in message
    assert "STRETCH_CAT_COW" not in message
    assert "貓牛式" not in message

    stale = {
        **strength,
        "sets": [
            {**item, "exercise_names": [], "category": None}
            for item in strength["sets"]
        ],
    }
    refreshed = strength_for_coach_context({
        "strength": stale,
        "strength_raw_summary": summary,
        "strength_raw_exercise_sets": exercise_sets,
    })
    assert refreshed is not None
    refreshed_active = [item for item in refreshed["sets"] if item["set_type"] == "active"]
    assert refreshed_active[0]["exercise_names"] == ["臥推"]
    assert refreshed_active[3]["exercise_names"] == ["側平舉"]
    assert refreshed_active[0]["weight_kg"] == 10
    assert refreshed["total_reps"] == 186

    context = build_deterministic_coach_context(
        normalize_activity_window([{
            "activity_id": 25245807533,
            "type": "strength_training",
            "date": "2026-11-30",
            "duration": 45,
            "raw_data": {
                "training_stress_score": 20,
                "strength": stale,
                "strength_sets_available": True,
                "strength_raw_summary": summary,
                "strength_raw_exercise_sets": exercise_sets,
            },
        }]),
        today="2026-12-02",
    )
    session = context["weekly_analysis"][0]["sessions"][0]
    session_active = [
        item for item in session["strength"]["sets"] if item["set_type"] == "active"
    ]
    assert [item["exercise_names"] for item in session_active] == (
        [["臥推"]] * 3
        + [["側平舉"]] * 3
        + [["貓牛式"]] * 3
        + [["胸肌伸展"]] * 3
        + [["負重死蟲式"]] * 2
    )
    assert [item["weight_kg"] for item in session_active[:6]] == [10] * 6
    assert [item["weight_kg"] for item in session_active[6:]] == [None] * 8
    rendered = json.dumps(session["strength"], ensure_ascii=False)
    for raw_key in (
        "BENCH_PRESS",
        "LATERAL_RAISE",
        "STRETCH_CAT_COW",
        "STRETCH_PECTORAL",
        "WEIGHTED_DEAD_BUG",
    ):
        assert raw_key not in rendered
    assert session["strength"]["active_sets"] == 14
    assert session["strength"]["total_reps"] == 186
    coach_input = label_strength_payload(session["strength"])
    assert "STRETCH_CAT_COW" not in json.dumps(coach_input, ensure_ascii=False)


def test_strength_name_resolution_keeps_every_concrete_name_and_ranks_categories():
    named = parse_strength_training({}, {"exerciseSets": [{
        "setType": "ACTIVE",
        "repetitionCount": 8,
        "exerciseName": "SQUAT",
        "exercises": [
            {"category": "SQUAT", "name": "BACK_SQUAT", "probability": 20},
            {"category": "LUNGE", "name": "WALKING_LUNGE", "probability": 90},
        ],
    }]})
    assert named["sets"][0]["exercise_names"] == ["背蹲", "行走弓步"]

    category_only = parse_strength_training({}, {"exerciseSets": [{
        "setType": "ACTIVE",
        "repetitionCount": 8,
        "exercises": [
            {"category": "SQUAT", "name": None, "probability": 10},
            {"category": "BENCH_PRESS", "name": "", "probability": 80},
        ],
    }]})
    assert category_only["sets"][0]["exercise_names"] == ["臥推"]

    set_level_name = parse_strength_training({}, {"exerciseSets": [{
        "setType": "ACTIVE",
        "exerciseName": "DEADLIFT",
        "category": "SQUAT",
        "repetitionCount": 5,
        "weight": 60000,
        "exercises": [{"category": "BENCH_PRESS", "name": None, "probability": 99}],
    }]})
    assert set_level_name["sets"][0]["exercise_names"] == ["硬舉"]
    assert set_level_name["sets"][0]["weight_kg"] == 60

    unknown_only = parse_strength_training({}, {"exerciseSets": [{
        "setType": "ACTIVE",
        "exercises": [{"category": "UNKNOWN", "name": None}],
    }]})
    assert unknown_only["sets"][0]["exercise_names"] == []
    assert unknown_only["sets"][0]["category"] is None

    stored_keys = label_strength_payload({
        "sets": [{
            "exercise_names": ["STRETCH_CAT_COW", "WEIGHTED_DEAD_BUG"],
            "category": "STRETCH",
            "reps": 12,
            "weight_kg": None,
        }]
    })
    rendered = json.dumps(stored_keys, ensure_ascii=False)
    assert stored_keys["sets"][0]["exercise_names"] == ["貓牛式", "負重死蟲式"]
    assert stored_keys["sets"][0]["category"] == "伸展"
    assert "STRETCH_CAT_COW" not in rendered
    assert "WEIGHTED_DEAD_BUG" not in rendered


def test_strength_message_does_not_merge_unresolved_sets_with_the_same_load():
    message = format_activity_message(
        {
            "source_activity_type": "strength_training",
            "strength": {
                "total_sets": 2,
                "total_reps": 30,
                "total_volume_kg": None,
                "sets": [
                    {
                        "set_type": "active",
                        "exercise_names": [],
                        "category": None,
                        "reps": 15,
                        "weight_kg": 10,
                    },
                    {
                        "set_type": "active",
                        "exercise_names": [],
                        "category": None,
                        "reps": 15,
                        "weight_kg": 10,
                    },
                ],
            },
        },
        None,
    )
    assert message.count("未辨識動作｜10 kg · 15 次 × 1 組") == 2
    assert "× 2 組" not in message

    labeled = format_activity_message(
        {
            "source_activity_type": "strength_training",
            "strength": {
                "sets": [
                    {
                        "set_type": "active",
                        "exercise_names": [],
                        "category": "BENCH_PRESS",
                        "reps": 15,
                        "weight_kg": 10,
                    },
                    {
                        "set_type": "active",
                        "exercise_names": ["STRETCH_CAT_COW"],
                        "category": "STRETCH",
                        "reps": 12,
                        "weight_kg": 10,
                    },
                ],
            },
        },
        None,
    )
    assert "臥推｜10 kg · 15 次 × 1 組" in labeled
    assert "貓牛式｜10 kg · 12 次 × 1 組" in labeled
    assert "BENCH_PRESS" not in labeled
    assert "STRETCH_CAT_COW" not in labeled


def test_all_three_coaching_prompts_define_strength_guardrails():
    for prompt_name in ("activity_coach.md", "weekly_coach.md", "coach.md"):
        prompt = Path("prompts") / prompt_name
        contents = prompt.read_text(encoding="utf-8")
        assert "strength_training" in contents
        assert "不得" in contents
        assert "不是 0" in contents
    activity_prompt = (Path("prompts") / "activity_coach.md").read_text(encoding="utf-8")
    assert "沒有記錄外加重量" in activity_prompt


def _weighted_set(index: int, weight_kg: float | None, reps: int, *, set_type: str = "active") -> dict:
    return {
        "set_index": index,
        "set_type": set_type,
        "exercise_names": ["Deidentified Exercise"],
        "category": None,
        "reps": reps,
        "weight_kg": weight_kg,
        "duration_sec": 30.0,
    }


def _strength_session_context(strength: dict) -> dict:
    context = build_deterministic_coach_context(
        normalize_activity_window(
            [{
                "activity_id": 9,
                "type": "strength_training",
                "date": "2026-08-19",
                "duration": 55,
                "raw_data": {
                    "training_stress_score": 25,
                    "strength": strength,
                    "strength_sets_available": True,
                },
            }]
        ),
        today="2026-08-20",
    )
    return context


def test_strength_coach_context_compute_missing_volume_from_weighted_active_sets():
    # Squat 30x14, 80x11, 90x8, 90x8; a bodyweight row with no weight; a rest set.
    # Expected by hand: 420 + 880 + 720 + 720 = 2740 kg; the unweighted and rest sets add nothing.
    sets = [
        _weighted_set(1, 30.0, 14),
        _weighted_set(2, None, 0, set_type="rest"),
        _weighted_set(3, 80.0, 11),
        _weighted_set(4, 90.0, 8),
        _weighted_set(5, 90.0, 8),
        _weighted_set(6, None, 24),
    ]
    strength = {"total_sets": 6, "active_sets": 5, "total_reps": 65, "total_volume_kg": None, "sets": sets}

    context = _strength_session_context(strength)

    session = context["weekly_analysis"][0]["sessions"][0]
    assert session["strength"]["total_volume_kg"] == 2740
    assert session["strength"]["sets"] == sets
    assert context["cross_training"]["strength_training"]["total_volume_kg"] == 2740
    assert "總容量：2740 kg" in format_activity_message(session, None)


def test_strength_coach_context_keep_garmin_volume_over_computed_volume():
    strength = {
        "total_sets": 1,
        "active_sets": 1,
        "total_reps": 10,
        "total_volume_kg": 123.4,
        "sets": [_weighted_set(1, 30.0, 10)],
    }

    session = _strength_session_context(strength)["weekly_analysis"][0]["sessions"][0]

    assert session["strength"]["total_volume_kg"] == 123.4


def test_strength_coach_context_leave_volume_null_when_no_active_set_has_a_weight():
    strength = {
        "total_sets": 2,
        "active_sets": 1,
        "total_reps": 24,
        "total_volume_kg": None,
        "sets": [_weighted_set(1, None, 24), _weighted_set(2, 20.0, 10, set_type="rest")],
    }

    session = _strength_session_context(strength)["weekly_analysis"][0]["sessions"][0]

    assert session["strength"]["total_volume_kg"] is None
    assert "總容量" not in format_activity_message(session, None)


def test_strength_coach_context_leave_volume_null_for_the_coach_when_computation_fails(monkeypatch):
    from src.preprocessing import strength_training

    def broken(_sets):
        raise RuntimeError("unexpected set shape")

    monkeypatch.setattr(strength_training, "derive_total_volume_kg", broken)
    strength = {
        "total_sets": 1,
        "active_sets": 1,
        "total_reps": 10,
        "total_volume_kg": None,
        "sets": [_weighted_set(1, 30.0, 10)],
    }

    session = _strength_session_context(strength)["weekly_analysis"][0]["sessions"][0]

    assert session["strength"]["total_volume_kg"] is None


def test_activity_prompt_lets_the_model_estimate_volume_only_when_code_returns_null():
    activity_prompt = (Path("prompts") / "activity_coach.md").read_text(encoding="utf-8")
    assert "`total_volume_kg` 為 `null`" in activity_prompt
    assert "依各組重量與次數估算" in activity_prompt


def test_volume_is_not_computed_from_a_weighted_set_with_unusable_reps():
    from src.preprocessing.strength_training import derive_total_volume_kg

    assert derive_total_volume_kg([_weighted_set(1, 30.0, 10), {**_weighted_set(2, 30.0, 10), "reps": "ten"}]) is None
    assert derive_total_volume_kg([{**_weighted_set(1, 30.0, 10), "weight_kg": -5}]) is None
    assert derive_total_volume_kg(None) is None


def test_volume_is_unknown_when_a_weighted_set_has_no_recorded_reps():
    # Garmin omitted repetitionCount; normalization stores it as 0 reps.
    strength = parse_strength_training(
        {},
        [
            {"setType": "ACTIVE", "weight": 30000, "repetitionCount": 10},
            {"setType": "ACTIVE", "weight": 30000},
        ],
    )
    assert strength["sets"][1]["reps"] == 0

    session = _strength_session_context(strength)["weekly_analysis"][0]["sessions"][0]

    assert session["strength"]["total_volume_kg"] is None
