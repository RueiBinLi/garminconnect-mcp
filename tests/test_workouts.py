from __future__ import annotations

import pytest

from garminconnect_mcp.workout_builder import (
    WorkoutDefinition,
    serialize_running_workout,
)
from garminconnect_mcp.workouts import (
    MalformedWorkoutResponseError,
    normalize_scheduled_workout,
    normalize_workout,
    normalize_workout_detail,
    scheduled_workout_items,
    workout_is_running,
    workout_items,
)


def synthetic_workout(workout_id: int = 8100000001) -> dict[str, object]:
    return {
        "workoutId": workout_id,
        "workoutName": "Synthetic Running Template",
        "description": "Synthetic fixture only",
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running"},
        "estimatedDurationInSecs": 1800,
        "estimatedDistanceInMeters": 5000,
        "ownerId": 8200000001,
        "workoutSegments": [{"largeNestedPayload": [1, 2, 3]}],
    }


def test_normalize_workout_preserves_only_compact_fields() -> None:
    assert normalize_workout(synthetic_workout()) == {
        "workout_id": "8100000001",
        "name": "Synthetic Running Template",
        "sport_type": "running",
        "description": "Synthetic fixture only",
        "estimated_duration_s": 1800.0,
        "estimated_distance_m": 5000.0,
    }


def test_normalize_workout_represents_unavailable_fields_as_none() -> None:
    result = normalize_workout({"workoutId": 8100000002})

    assert result["workout_id"] == "8100000002"
    assert all(value is None for key, value in result.items() if key != "workout_id")


def test_normalize_workout_rejects_invalid_measurements() -> None:
    result = normalize_workout(
        {
            "workoutId": 8100000003,
            "estimatedDurationInSecs": "1800",
            "estimatedDistanceInMeters": -1,
        }
    )

    assert result["estimated_duration_s"] is None
    assert result["estimated_distance_m"] is None


@pytest.mark.parametrize("raw", [None, [], {}, {"unexpected": "shape"}])
def test_normalize_workout_rejects_malformed_response(raw: object) -> None:
    with pytest.raises(MalformedWorkoutResponseError, match="workout response"):
        normalize_workout(raw)


def test_normalize_scheduled_workout_uses_calendar_date_without_timezone() -> None:
    result = normalize_scheduled_workout(
        {
            "workoutScheduleId": 8300000001,
            "calendarDate": "2030-04-12",
            "workout": synthetic_workout(),
            "createdDate": "2030-04-01",
        }
    )

    assert result == {
        "scheduled_workout_id": "8300000001",
        "scheduled_date": "2030-04-12",
        "workout_id": "8100000001",
        "name": "Synthetic Running Template",
        "sport_type": "running",
        "description": "Synthetic fixture only",
        "estimated_duration_s": 1800.0,
        "estimated_distance_m": 5000.0,
    }


def test_normalize_scheduled_workout_keeps_missing_schedule_fields_null() -> None:
    result = normalize_scheduled_workout({"workout": synthetic_workout()})

    assert result["scheduled_workout_id"] is None
    assert result["scheduled_date"] is None


def test_normalize_scheduled_workout_rejects_timestamp_as_calendar_date() -> None:
    with pytest.raises(MalformedWorkoutResponseError, match="date"):
        normalize_scheduled_workout(
            {
                "workoutScheduleId": 8300000002,
                "calendarDate": "2030-04-12T06:00:00Z",
                "workout": synthetic_workout(),
            }
        )


def test_workout_items_accepts_list_and_known_envelope() -> None:
    items = [synthetic_workout()]

    assert workout_items(items) is items
    assert workout_items({"workouts": items}) is items


def test_scheduled_items_discard_non_workout_calendar_items() -> None:
    scheduled = {
        "workoutScheduleId": 8300000003,
        "calendarDate": "2030-04-13",
        "workout": synthetic_workout(),
    }
    other_calendar_item = {
        "calendarDate": "2030-04-13",
        "activity": {"ignored": True},
    }

    assert scheduled_workout_items(
        {"calendarItems": [other_calendar_item, scheduled]}
    ) == [scheduled]


def test_flat_calendar_workout_does_not_use_assignment_id_as_template_id() -> None:
    result = normalize_scheduled_workout(
        {"itemType": "workout", "id": 8300000004, "date": "2030-04-14"}
    )

    assert result["scheduled_workout_id"] == "8300000004"
    assert result["workout_id"] is None
    assert result["name"] is None
    assert result["sport_type"] is None


def test_calendar_workout_without_assignment_id_is_still_visible() -> None:
    item = {"itemType": "workout", "workoutId": 8100000005, "date": "2030-04-14"}

    assert scheduled_workout_items({"calendarItems": [item]}) == [item]
    result = normalize_scheduled_workout(item)
    assert result["scheduled_workout_id"] is None
    assert result["workout_id"] == "8100000005"


@pytest.mark.parametrize("item_type", ["activity", "weight", "nap", "event"])
def test_calendar_explicit_non_workout_type_is_excluded(item_type: str) -> None:
    item = {
        "itemType": item_type,
        "workoutId": 8100000006,
        "workout": synthetic_workout(),
        "workoutScheduleId": 8300000006,
    }

    assert scheduled_workout_items({"calendarItems": [item]}) == []


def test_flat_calendar_workout_rejects_invalid_date() -> None:
    with pytest.raises(MalformedWorkoutResponseError, match="date"):
        normalize_scheduled_workout({"itemType": "workout", "date": "2030-02-30"})


@pytest.mark.parametrize(
    "raw",
    [None, {}, {"workouts": {}}, {"calendarItems": ["bad item"]}],
)
def test_item_extractors_reject_malformed_envelopes(raw: object) -> None:
    with pytest.raises(MalformedWorkoutResponseError):
        workout_items(raw)
    with pytest.raises(MalformedWorkoutResponseError):
        scheduled_workout_items(raw)


def test_running_filter_requires_known_running_sport() -> None:
    assert workout_is_running(normalize_workout(synthetic_workout())) is True
    assert (
        workout_is_running(
            normalize_workout(
                {
                    "workoutId": 8100000004,
                    "sportType": {"sportTypeKey": "cycling"},
                }
            )
        )
        is False
    )


def test_workout_detail_round_trips_serialized_steps_and_strips_private_fields() -> (
    None
):
    definition = WorkoutDefinition.model_validate(
        {
            "name": "Synthetic Interval Detail",
            "description": "4x400m with HR recovery",
            "steps": [
                {
                    "step_type": "warmup",
                    "duration": {"duration_type": "time", "duration_s": 600},
                },
                {
                    "step_type": "repeat",
                    "repeat_count": 4,
                    "steps": [
                        {
                            "step_type": "run",
                            "duration": {
                                "duration_type": "distance",
                                "distance_m": 400,
                            },
                            "target": {
                                "target_type": "pace_range",
                                "minimum_pace_s_per_km": 270,
                                "maximum_pace_s_per_km": 285,
                            },
                        },
                        {
                            "step_type": "recovery",
                            "duration": {"duration_type": "time", "duration_s": 90},
                            "target": {
                                "target_type": "heart_rate_range",
                                "minimum_heart_rate_bpm": 120,
                                "maximum_heart_rate_bpm": 138,
                            },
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
    raw = {
        **serialize_running_workout(definition),
        "workoutId": 8100000077,
        "ownerId": 999999,
        "url": "https://private.invalid/workout",
    }

    detail = normalize_workout_detail(raw)

    assert detail["workout_id"] == "8100000077"
    assert detail["name"] == "Synthetic Interval Detail"
    assert detail["step_count"] == 3
    assert detail["expanded_step_count"] == 10
    assert detail["steps"][0] == {
        "step_order": 1,
        "step_type": "warmup",
        "duration": {"duration_type": "time", "duration_s": 600.0},
        "target": {"target_type": "none"},
    }
    repeat_step = detail["steps"][1]
    assert repeat_step["step_type"] == "repeat"
    assert repeat_step["repeat_count"] == 4
    assert repeat_step["steps"][0]["step_type"] == "run"
    assert repeat_step["steps"][0]["duration"] == {
        "duration_type": "distance",
        "distance_m": 400.0,
    }
    assert repeat_step["steps"][0]["target"] == {
        "target_type": "pace_range",
        "minimum_pace_s_per_km": 270.0,
        "maximum_pace_s_per_km": 285.0,
    }
    assert repeat_step["steps"][1]["target"] == {
        "target_type": "heart_rate_range",
        "minimum_heart_rate_bpm": 120,
        "maximum_heart_rate_bpm": 138,
    }
    assert detail["steps"][2]["duration"] == {"duration_type": "open"}
    rendered = repr(detail).casefold()
    assert "owner" not in rendered
    assert "url" not in rendered


def test_workout_detail_supports_hr_zone_number_and_rejects_malformed_segments() -> (
    None
):
    detail = normalize_workout_detail(
        {
            "workoutId": 8100000078,
            "workoutName": "Zone 2 Run",
            "sportType": {"sportTypeKey": "running"},
            "workoutSegments": [
                {
                    "workoutSteps": [
                        {
                            "stepOrder": 1,
                            "stepType": {"stepTypeKey": "interval"},
                            "endCondition": {"conditionTypeKey": "time"},
                            "endConditionValue": 1800,
                            "targetType": {"workoutTargetTypeKey": "heart.rate.zone"},
                            "zoneNumber": 2,
                            "description": "Stay relaxed",
                        }
                    ]
                }
            ],
        }
    )
    assert detail["steps"] == [
        {
            "step_order": 1,
            "step_type": "run",
            "duration": {"duration_type": "time", "duration_s": 1800.0},
            "target": {"target_type": "heart_rate_zone", "zone_number": 2},
            "description": "Stay relaxed",
        }
    ]

    with pytest.raises(MalformedWorkoutResponseError, match="segments"):
        normalize_workout_detail(
            {
                "workoutId": 8100000079,
                "workoutSegments": "invalid",
            }
        )


def test_workout_detail_normalizes_strength_reps_category_and_weight_kg() -> None:
    detail = normalize_workout_detail(
        {
            "workoutId": 8100000080,
            "workoutName": "Synthetic Strength Template",
            "sportType": {"sportTypeKey": "strength_training"},
            "workoutSegments": [
                {
                    "workoutSteps": [
                        {
                            "stepOrder": 1,
                            "stepType": {"stepTypeKey": "interval"},
                            "endCondition": {"conditionTypeKey": "reps"},
                            "endConditionValue": 10.0,
                            "targetType": {"workoutTargetTypeKey": "no.target"},
                            "category": "BENCH_PRESS",
                            "exerciseName": "BARBELL_BENCH_PRESS",
                            "weightValue": 72500.0,
                            "weightUnit": {
                                "unitId": 8,
                                "unitKey": "kilogram",
                                "factor": 1000.0,
                            },
                        },
                        {
                            "stepOrder": 2,
                            "stepType": {"stepTypeKey": "rest"},
                            "endCondition": {"conditionTypeKey": "time"},
                            "endConditionValue": 90.0,
                            "targetType": {"workoutTargetTypeKey": "no.target"},
                        },
                    ]
                }
            ],
        }
    )
    assert detail["sport_type"] == "strength_training"
    assert detail["steps"] == [
        {
            "step_order": 1,
            "step_type": "exercise",
            "duration": {"duration_type": "reps", "reps": 10},
            "target": {"target_type": "none"},
            "category": "BENCH_PRESS",
            "exercise_name": "BARBELL_BENCH_PRESS",
            "weight_kg": 72.5,
        },
        {
            "step_order": 2,
            "step_type": "rest",
            "duration": {"duration_type": "time", "duration_s": 90.0},
            "target": {"target_type": "none"},
        },
    ]
