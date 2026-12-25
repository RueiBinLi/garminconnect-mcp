from __future__ import annotations

import pytest
from pydantic import ValidationError

from garminconnect_mcp.strength import (
    ExerciseSetUpdateItem,
    MalformedExerciseSetsResponseError,
    StrengthDefinitionError,
    StrengthWorkoutDefinition,
    aggregate_strength_workout,
    normalize_activity_exercise_sets,
    preview_strength_workout,
    search_strength_exercises,
    serialize_exercise_sets_update,
    serialize_strength_workout,
    validate_exercise_set_updates,
    validate_strength_exercise,
)
from garminconnect_mcp.workouts import normalize_workout_detail


def sample_strength_workout() -> StrengthWorkoutDefinition:
    return StrengthWorkoutDefinition.model_validate(
        {
            "name": "Upper Push Strength",
            "description": "Synthetic bench and overhead session",
            "steps": [
                {
                    "step_type": "warmup",
                    "duration": {"duration_type": "time", "duration_s": 300},
                },
                {
                    "step_type": "repeat",
                    "repeat_count": 3,
                    "steps": [
                        {
                            "step_type": "exercise",
                            "category": "bench_press",
                            "exercise_name": "barbell_bench_press",
                            "duration": {"duration_type": "reps", "reps": 8},
                            "weight_kg": 60.0,
                            "notes": "Control eccentric",
                        },
                        {
                            "step_type": "rest",
                            "duration": {"duration_type": "time", "duration_s": 90},
                        },
                    ],
                },
                {
                    "step_type": "cooldown",
                    "duration": {"duration_type": "open"},
                },
            ],
        },
        strict=True,
    )


def test_search_strength_exercises_supports_tokens_category_and_catalog_listing() -> (
    None
):
    listing = search_strength_exercises("", limit=5)
    assert listing["total_matches"] > 1000
    assert listing["count"] == 5
    assert len(listing["items"]) == 5
    assert "available_categories" in listing
    assert len(listing["available_categories"]) == 47
    assert "BENCH_PRESS" in listing["available_categories"]

    bench = search_strength_exercises("barbell bench press", category="bench_press")
    assert bench["category"] == "BENCH_PRESS"
    assert any(
        item["category"] == "BENCH_PRESS"
        and item["exercise_name"] == "BARBELL_BENCH_PRESS"
        for item in bench["items"]
    )

    no_match = search_strength_exercises("nonexistent_movement_xyz")
    assert no_match["total_matches"] == 0
    assert no_match["items"] == []
    assert "available_categories" in no_match


@pytest.mark.parametrize(
    ("query", "category", "limit"),
    [
        ("", "UNKNOWN_CATEGORY", 10),
        ("", "   ", 10),
        ("", None, 0),
        ("", None, 51),
        ("", None, True),
    ],
)
def test_search_strength_exercises_rejects_invalid_arguments(
    query: str, category: str | None, limit: int
) -> None:
    with pytest.raises(StrengthDefinitionError):
        search_strength_exercises(query, category=category, limit=limit)


def test_validate_strength_exercise_normalizes_case_and_rejects_unknown() -> None:
    assert validate_strength_exercise("squat", "barbell_back_squat") == (
        "SQUAT",
        "BARBELL_BACK_SQUAT",
    )
    assert validate_strength_exercise("BENCH_PRESS", None) == ("BENCH_PRESS", None)

    with pytest.raises(ValueError, match="unknown Garmin exercise category"):
        validate_strength_exercise("FAKE_CAT")
    with pytest.raises(ValueError, match="unknown Garmin exercise"):
        validate_strength_exercise("BENCH_PRESS", "FAKE_MOVE")


def test_normalize_activity_exercise_sets_converts_grams_and_groups_exercises() -> None:
    raw = {
        "activityId": 9000000301,
        "exerciseSets": [
            {
                "messageIndex": 0,
                "setType": "ACTIVE",
                "startTime": "2030-05-01T10:00:00.0",
                "duration": 38.5,
                "repetitionCount": 8,
                "weight": 60000.0,
                "wktStepIndex": None,
                "exercises": [
                    {
                        "category": "BENCH_PRESS",
                        "name": "BARBELL_BENCH_PRESS",
                        "probability": 98.5,
                    },
                    {
                        "category": "PUSH_UP",
                        "name": "PUSH_UP",
                        "probability": 1.5,
                    },
                ],
                "meanConcentricVelocity": None,
            },
            {
                "messageIndex": 1,
                "setType": "REST",
                "startTime": "2030-05-01T10:00:40.0",
                "duration": 90.0,
                "repetitionCount": None,
                "weight": -1.0,
                "exercises": [],
            },
            {
                "messageIndex": 2,
                "setType": "ACTIVE",
                "startTime": "2030-05-01T10:02:10.0",
                "duration": 42.0,
                "repetitionCount": 10,
                "weight": 65000.0,
                "exercises": [
                    {
                        "category": "BENCH_PRESS",
                        "name": "BARBELL_BENCH_PRESS",
                        "probability": 100.0,
                    }
                ],
            },
            {
                "messageIndex": 3,
                "setType": "ACTIVE",
                "duration": 30.0,
                "repetitionCount": 12,
                "weight": None,
                "exercises": [
                    {
                        "category": "PULL_UP",
                        "name": "PULL_UP",
                        "probability": 100.0,
                    }
                ],
            },
        ],
    }

    normalized = normalize_activity_exercise_sets(raw, activity_id="9000000301")

    assert normalized["activity_id"] == "9000000301"
    assert normalized["total_set_count"] == 4
    assert normalized["active_set_count"] == 3
    assert normalized["rest_set_count"] == 1
    assert normalized["total_reps"] == 30
    assert normalized["total_volume_kg"] == 1130.0
    assert normalized["exercises_performed"] == [
        {
            "category": "BENCH_PRESS",
            "exercise_name": "BARBELL_BENCH_PRESS",
            "active_sets": 2,
            "total_reps": 18,
            "max_weight_kg": 65.0,
            "total_volume_kg": 1130.0,
        },
        {
            "category": "PULL_UP",
            "exercise_name": "PULL_UP",
            "active_sets": 1,
            "total_reps": 12,
            "max_weight_kg": None,
            "total_volume_kg": None,
        },
    ]
    assert normalized["sets"][0] == {
        "set_index": 1,
        "set_type": "active",
        "category": "BENCH_PRESS",
        "exercise_name": "BARBELL_BENCH_PRESS",
        "repetition_count": 8,
        "weight_kg": 60.0,
        "duration_s": 38.5,
        "start_time_utc": "2030-05-01T10:00:00Z",
        "volume_kg": 480.0,
    }
    assert normalized["sets"][1]["set_type"] == "rest"
    assert normalized["sets"][1]["weight_kg"] is None
    assert "meanConcentricVelocity" not in repr(normalized)


@pytest.mark.parametrize(
    "raw", [None, [], {"exerciseSets": "bad"}, {"exerciseSets": [1]}]
)
def test_normalize_activity_exercise_sets_rejects_malformed(raw: object) -> None:
    with pytest.raises(MalformedExerciseSetsResponseError):
        normalize_activity_exercise_sets(raw, activity_id="9000000301")


def test_strength_workout_serializes_previews_and_round_trips_through_detail() -> None:
    definition = sample_strength_workout()

    aggregates = aggregate_strength_workout(definition)
    assert aggregates == {
        "expanded_step_count": 8,
        "exercise_step_count": 3,
        "rest_step_count": 3,
        "known_reps": 24,
        "known_duration_s": 570.0,
        "estimated_volume_kg": 1440.0,
    }

    payload = serialize_strength_workout(definition)
    assert payload["sportType"]["sportTypeId"] == 5
    assert payload["sportType"]["sportTypeKey"] == "strength_training"
    assert payload["estimatedDurationInSecs"] == 570
    repeat_group = payload["workoutSegments"][0]["workoutSteps"][1]
    assert repeat_group["type"] == "RepeatGroupDTO"
    assert repeat_group["numberOfIterations"] == 3
    ex_step = repeat_group["workoutSteps"][0]
    assert ex_step["category"] == "BENCH_PRESS"
    assert ex_step["exerciseName"] == "BARBELL_BENCH_PRESS"
    assert ex_step["endCondition"]["conditionTypeKey"] == "reps"
    assert ex_step["endConditionValue"] == 8.0
    assert ex_step["weightValue"] == 60000.0
    assert ex_step["weightUnit"]["unitKey"] == "kilogram"

    # Round-trip through workout detail normalizer!
    detail = normalize_workout_detail({**payload, "workoutId": 8200000001})
    assert detail["sport_type"] == "strength_training"
    assert detail["step_count"] == 3
    assert detail["expanded_step_count"] == 8
    round_tripped_ex = detail["steps"][1]["steps"][0]
    assert round_tripped_ex["step_type"] == "exercise"
    assert round_tripped_ex["category"] == "BENCH_PRESS"
    assert round_tripped_ex["exercise_name"] == "BARBELL_BENCH_PRESS"
    assert round_tripped_ex["duration"] == {"duration_type": "reps", "reps": 8}
    assert round_tripped_ex["weight_kg"] == 60.0

    preview = preview_strength_workout(definition)
    assert preview["status"] == "preview_only"
    assert preview["uploaded"] is False
    assert preview["scheduled"] is False
    assert len(preview["expanded_steps"]) == 8
    assert "workoutSegments" not in repr(preview)


@pytest.mark.parametrize(
    "bad_step",
    [
        {
            "step_type": "exercise",
            "category": "INVALID_CATEGORY",
            "duration": {"duration_type": "reps", "reps": 8},
        },
        {
            "step_type": "exercise",
            "category": "BENCH_PRESS",
            "exercise_name": "NOT_REAL",
            "duration": {"duration_type": "reps", "reps": 8},
        },
        {
            "step_type": "rest",
            "duration": {"duration_type": "reps", "reps": 5},
        },
        {
            "step_type": "rest",
            "category": "BENCH_PRESS",
            "duration": {"duration_type": "time", "duration_s": 60},
        },
        {
            "step_type": "repeat",
            "repeat_count": 1,
            "steps": [
                {
                    "step_type": "rest",
                    "duration": {"duration_type": "time", "duration_s": 60},
                }
            ],
        },
    ],
)
def test_strength_workout_definition_rejects_invalid_steps(
    bad_step: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        StrengthWorkoutDefinition.model_validate(
            {"name": "Bad Strength", "steps": [bad_step]}, strict=True
        )


def test_exercise_set_update_validates_and_serializes_to_grams() -> None:
    items = validate_exercise_set_updates(
        [
            {
                "set_type": "active",
                "category": "squat",
                "exercise_name": "barbell_back_squat",
                "repetition_count": 5,
                "weight_kg": 100.0,
                "duration_s": 35.0,
            },
            {
                "set_type": "rest",
                "duration_s": 120.0,
            },
        ]
    )
    assert all(isinstance(item, ExerciseSetUpdateItem) for item in items)
    payload = serialize_exercise_sets_update("9000000301", items)
    assert payload == {
        "activityId": 9000000301,
        "exerciseSets": [
            {
                "setType": "ACTIVE",
                "messageIndex": 0,
                "duration": 35.0,
                "repetitionCount": 5,
                "weight": 100000.0,
                "exercises": [
                    {
                        "category": "SQUAT",
                        "name": "BARBELL_BACK_SQUAT",
                        "probability": 100.0,
                    }
                ],
            },
            {
                "setType": "REST",
                "messageIndex": 1,
                "duration": 120.0,
                "repetitionCount": None,
                "weight": None,
                "exercises": [],
            },
        ],
    }

    with pytest.raises(StrengthDefinitionError, match="non-empty"):
        validate_exercise_set_updates([])
    with pytest.raises(ValidationError):
        ExerciseSetUpdateItem.model_validate(
            {"set_type": "rest", "weight_kg": 20.0}, strict=True
        )
