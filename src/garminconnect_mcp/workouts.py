from __future__ import annotations

import math
from datetime import date
from typing import Any, TypedDict


class NormalizedWorkout(TypedDict):
    """Compact saved-workout metadata with explicit measurement units."""

    workout_id: str | None
    name: str | None
    sport_type: str | None
    description: str | None
    estimated_duration_s: float | None
    estimated_distance_m: float | None


class NormalizedScheduledWorkout(NormalizedWorkout):
    """Compact scheduled-workout metadata keyed by a Garmin calendar date."""

    scheduled_workout_id: str | None
    scheduled_date: str | None


class NormalizedWorkoutDetail(NormalizedWorkout):
    """Compact saved-workout detail including normalized structured steps."""

    step_count: int
    expanded_step_count: int
    steps: list[dict[str, Any]]


class MalformedWorkoutResponseError(RuntimeError):
    """Raised when Garmin returns an unexpected workout response shape."""


_KNOWN_WORKOUT_KEYS = {
    "description",
    "estimatedDistanceInMeters",
    "estimatedDurationInSecs",
    "sportType",
    "workoutId",
    "workoutName",
}
_SCHEDULE_ID_KEYS = (
    "scheduledWorkoutId",
    "workoutScheduleId",
    "calendarScheduleId",
    "scheduleId",
)
_SCHEDULE_DATE_KEYS = (
    "calendarDate",
    "scheduleDate",
    "workoutScheduleDate",
    "date",
)


def _first_present(data: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = data.get(key)
        if value is not None:
            return value
    return None


def _identifier(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, int | str):
        return None
    normalized = str(value).strip()
    return normalized or None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    normalized = float(value)
    return normalized if math.isfinite(normalized) and normalized >= 0 else None


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _sport_type(value: Any) -> str | None:
    if isinstance(value, dict):
        value = _first_present(value, ("sportTypeKey", "typeKey", "key"))
    return _text(value)


def normalize_workout(raw: Any) -> NormalizedWorkout:
    """Normalize one saved workout without retaining Garmin's raw response."""
    if (
        not isinstance(raw, dict)
        or not raw
        or not _KNOWN_WORKOUT_KEYS.intersection(raw)
    ):
        raise MalformedWorkoutResponseError(
            "Garmin returned an unrecognized workout response"
        )

    return {
        "workout_id": _identifier(_first_present(raw, ("workoutId", "id"))),
        "name": _text(_first_present(raw, ("workoutName", "name"))),
        "sport_type": _sport_type(
            _first_present(raw, ("sportType", "activityType", "sport"))
        ),
        "description": _text(raw.get("description")),
        "estimated_duration_s": _number(
            _first_present(
                raw,
                (
                    "estimatedDurationInSecs",
                    "estimatedDurationSecs",
                    "estimatedDurationSeconds",
                ),
            )
        ),
        "estimated_distance_m": _number(
            _first_present(
                raw,
                (
                    "estimatedDistanceInMeters",
                    "estimatedDistanceMeters",
                    "estimatedDistance",
                ),
            )
        ),
    }


def normalize_scheduled_workout(raw: Any) -> NormalizedScheduledWorkout:
    """Normalize one Garmin calendar workout without inferring an instant."""
    if not isinstance(raw, dict) or not raw:
        raise MalformedWorkoutResponseError(
            "Garmin returned an unrecognized scheduled-workout response"
        )

    template = raw.get("workout")
    if not isinstance(template, dict):
        if raw.get("itemType") == "workout":
            # Monthly calendar entries are flat. Their `id` identifies the
            # assignment, never the template. Generic duration/distance fields
            # have no verified units here and must not become estimates.
            template = {
                "workoutId": raw.get("workoutId"),
                "workoutName": raw.get("title"),
                "sportType": raw.get("sportTypeKey"),
            }
        else:
            template = raw
    workout = normalize_workout(template)

    schedule_id = _first_present(raw, _SCHEDULE_ID_KEYS)
    if schedule_id is None and raw.get("itemType") == "workout":
        schedule_id = raw.get("id")

    scheduled_date = _text(_first_present(raw, _SCHEDULE_DATE_KEYS))
    if scheduled_date is not None:
        try:
            if date.fromisoformat(scheduled_date).isoformat() != scheduled_date:
                raise ValueError
        except ValueError as exc:
            raise MalformedWorkoutResponseError(
                "Garmin returned a malformed scheduled-workout date"
            ) from exc

    return {
        "scheduled_workout_id": _identifier(schedule_id),
        "scheduled_date": scheduled_date,
        **workout,
    }


def workout_items(raw: Any) -> list[dict[str, Any]]:
    """Extract saved workouts from only supported response envelopes."""
    items: Any = raw
    if isinstance(raw, dict):
        items = raw.get("workouts")
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise MalformedWorkoutResponseError(
            "Garmin returned a malformed saved-workouts response"
        )
    return items


def scheduled_workout_items(raw: Any) -> list[dict[str, Any]]:
    """Extract only workout entries from Garmin's supported calendar envelopes."""
    items: Any = raw
    calendar_envelope = False
    if isinstance(raw, dict):
        if "scheduledWorkouts" in raw:
            items = raw["scheduledWorkouts"]
        elif "workouts" in raw:
            items = raw["workouts"]
        elif "calendarItems" in raw:
            items = raw["calendarItems"]
            calendar_envelope = True
        else:
            items = None

    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise MalformedWorkoutResponseError(
            "Garmin returned a malformed scheduled-workouts response"
        )
    if not calendar_envelope:
        return items

    return [
        item
        for item in items
        if item.get("itemType") == "workout"
        or (
            item.get("itemType") is None
            and isinstance(item.get("workout"), dict)
            and _first_present(item, _SCHEDULE_ID_KEYS) is not None
        )
    ]


def workout_is_running(workout: NormalizedWorkout) -> bool:
    sport_type = workout["sport_type"]
    return sport_type is not None and sport_type.casefold() in {
        "running",
        "trail_running",
    }


_STEP_TYPE_ALIASES = {
    "warmup": "warmup",
    "cooldown": "cooldown",
    "interval": "run",
    "run": "run",
    "recovery": "recovery",
    "rest": "rest",
    "repeat": "repeat",
}
_MAX_WORKOUT_DETAIL_DEPTH = 10


def _positive_int(value: Any) -> int | None:
    number = _number(value)
    if number is None or number <= 0 or not number.is_integer():
        return None
    return int(number)


def _int_or_float(value: float) -> int | float:
    return int(value) if value.is_integer() else round(value, 2)


def _normalize_step_duration(step: dict[str, Any]) -> dict[str, Any]:
    condition = step.get("endCondition")
    condition_key = (
        _text(_first_present(condition, ("conditionTypeKey", "key")))
        if isinstance(condition, dict)
        else _text(condition)
    )
    normalized_key = (condition_key or "").casefold()
    value = _number(step.get("endConditionValue"))

    if normalized_key == "time":
        return {"duration_type": "time", "duration_s": value}
    if normalized_key == "distance":
        return {"duration_type": "distance", "distance_m": value}
    if normalized_key in {"reps", "fixed.repetition"}:
        reps = _positive_int(value)
        return {"duration_type": "reps", "reps": reps}
    if normalized_key in {"lap.button", "open"}:
        return {"duration_type": "open"}
    if normalized_key:
        result: dict[str, Any] = {"duration_type": normalized_key}
        if value is not None:
            result["value"] = value
        return result
    return {"duration_type": "unknown"}


def _normalize_step_target(step: dict[str, Any]) -> dict[str, Any]:
    target = step.get("targetType")
    target_key = (
        _text(_first_present(target, ("workoutTargetTypeKey", "key")))
        if isinstance(target, dict)
        else _text(target)
    )
    normalized_key = (target_key or "").casefold()
    val_one = _number(step.get("targetValueOne"))
    val_two = _number(step.get("targetValueTwo"))
    zone_number = _positive_int(step.get("zoneNumber"))

    if not normalized_key or normalized_key == "no.target":
        return {"target_type": "none"}

    if normalized_key == "heart.rate.zone":
        if val_one is not None and val_two is not None and val_one > 0 and val_two > 0:
            low, high = min(val_one, val_two), max(val_one, val_two)
            return {
                "target_type": "heart_rate_range",
                "minimum_heart_rate_bpm": _int_or_float(low),
                "maximum_heart_rate_bpm": _int_or_float(high),
            }
        if zone_number is not None:
            return {"target_type": "heart_rate_zone", "zone_number": zone_number}
        return {"target_type": "heart_rate_zone"}

    if normalized_key in {"pace.zone", "speed.zone"}:
        if val_one is not None and val_two is not None and val_one > 0 and val_two > 0:
            slow_mps, fast_mps = min(val_one, val_two), max(val_one, val_two)
            return {
                "target_type": "pace_range",
                "minimum_pace_s_per_km": round(1000.0 / fast_mps, 2),
                "maximum_pace_s_per_km": round(1000.0 / slow_mps, 2),
            }
        if zone_number is not None:
            return {"target_type": "pace_zone", "zone_number": zone_number}
        return {"target_type": "pace_zone"}

    result: dict[str, Any] = {"target_type": normalized_key}
    if val_one is not None:
        result["value_one"] = val_one
    if val_two is not None:
        result["value_two"] = val_two
    if zone_number is not None:
        result["zone_number"] = zone_number
    return result


def _step_weight_kg(step: dict[str, Any]) -> float | None:
    raw_weight = _number(step.get("weightValue"))
    if raw_weight is None or raw_weight <= 0:
        return None
    unit = step.get("weightUnit")
    unit_key = (
        _text(_first_present(unit, ("unitKey", "key")))
        if isinstance(unit, dict)
        else None
    )
    factor = _number(unit.get("factor")) if isinstance(unit, dict) else None
    if unit_key and unit_key.casefold() == "pound":
        if factor is not None and factor > 0:
            return round(raw_weight / 1000.0, 2)
        return round(raw_weight * 0.45359237, 2)
    if factor is not None and factor > 0:
        return round(raw_weight / factor, 2)
    return (
        round(raw_weight / 1000.0, 2) if raw_weight >= 1000.0 else round(raw_weight, 2)
    )


def _normalize_workout_steps(
    raw_steps: Any, *, depth: int = 0, sport_type: str | None = None
) -> tuple[list[dict[str, Any]], int]:
    if depth > _MAX_WORKOUT_DETAIL_DEPTH:
        raise MalformedWorkoutResponseError(
            "Garmin returned workout steps exceeding supported nesting depth"
        )
    if not isinstance(raw_steps, list) or any(
        not isinstance(step, dict) for step in raw_steps
    ):
        raise MalformedWorkoutResponseError("Garmin returned malformed workout steps")

    normalized: list[dict[str, Any]] = []
    expanded_count = 0
    for index, step in enumerate(raw_steps, start=1):
        step_order = _positive_int(step.get("stepOrder")) or index
        raw_step_type = step.get("stepType")
        step_type_key = (
            _text(_first_present(raw_step_type, ("stepTypeKey", "key")))
            if isinstance(raw_step_type, dict)
            else _text(raw_step_type)
        )
        normalized_type = _STEP_TYPE_ALIASES.get(
            (step_type_key or "").casefold(),
            (step_type_key or "unknown").casefold(),
        )
        nested = step.get("workoutSteps")
        is_repeat = (
            normalized_type == "repeat"
            or step.get("type") == "RepeatGroupDTO"
            or isinstance(nested, list)
        )
        if is_repeat:
            repeat_count = _positive_int(
                _first_present(step, ("numberOfIterations", "endConditionValue"))
            )
            child_steps, child_expanded = _normalize_workout_steps(
                nested if nested is not None else [],
                depth=depth + 1,
                sport_type=sport_type,
            )
            expanded_count += child_expanded * (repeat_count or 1)
            normalized.append(
                {
                    "step_order": step_order,
                    "step_type": "repeat",
                    "repeat_count": repeat_count,
                    "steps": child_steps,
                }
            )
            continue

        category = _text(step.get("category"))
        if normalized_type == "run" and (
            category is not None
            or (sport_type is not None and "strength" in sport_type.casefold())
        ):
            normalized_type = "exercise"

        item: dict[str, Any] = {
            "step_order": step_order,
            "step_type": normalized_type,
            "duration": _normalize_step_duration(step),
            "target": _normalize_step_target(step),
        }
        if category is not None:
            item["category"] = category
        exercise_name = _text(step.get("exerciseName"))
        if exercise_name is not None:
            item["exercise_name"] = exercise_name
        weight_kg = _step_weight_kg(step)
        if weight_kg is not None:
            item["weight_kg"] = weight_kg
        note = _text(step.get("description"))
        if note is not None:
            item["description"] = note
        normalized.append(item)
        expanded_count += 1

    return normalized, expanded_count


def normalize_workout_detail(raw: Any) -> NormalizedWorkoutDetail:
    """Normalize one saved Garmin workout and its structured steps."""
    summary = normalize_workout(raw)
    segments = raw.get("workoutSegments")
    raw_steps: list[dict[str, Any]] = []
    if segments is not None:
        if not isinstance(segments, list) or any(
            not isinstance(segment, dict) for segment in segments
        ):
            raise MalformedWorkoutResponseError(
                "Garmin returned malformed workout segments"
            )
        for segment in segments:
            segment_steps = segment.get("workoutSteps")
            if segment_steps is None:
                continue
            if not isinstance(segment_steps, list):
                raise MalformedWorkoutResponseError(
                    "Garmin returned malformed workout steps"
                )
            raw_steps.extend(segment_steps)

    steps, expanded_count = _normalize_workout_steps(
        raw_steps, sport_type=summary["sport_type"]
    )
    return {
        **summary,
        "step_count": len(steps),
        "expanded_step_count": expanded_count,
        "steps": steps,
    }
