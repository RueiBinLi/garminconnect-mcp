from __future__ import annotations

import math
import unicodedata
from datetime import UTC, datetime
from typing import Any, Literal, TypedDict

from garminconnect import exercises as garmin_exercises
from garminconnect.workout import WEIGHT_UNIT_KILOGRAM
from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_SEARCH_LIMIT = 50
MAX_NAME_LENGTH = 80
MAX_DESCRIPTION_LENGTH = 500
MAX_NOTE_LENGTH = 200
MAX_REPS = 500
MAX_STEP_DURATION_S = 86_400.0
MAX_WEIGHT_KG = 1_000.0
MAX_REPEAT_COUNT = 50
MAX_REPEAT_NESTING_DEPTH = 2
MAX_STRUCTURAL_STEP_COUNT = 100
MAX_EXPANDED_STEP_COUNT = 150
MAX_TOTAL_DURATION_S = 86_400.0
MAX_UPDATE_SET_COUNT = 200

_VALID_CATEGORIES: frozenset[str] = frozenset(garmin_exercises.CATEGORIES)
_VALID_EXERCISES_BY_CATEGORY: dict[str, frozenset[str]] = {}
for _cat in garmin_exercises.CATEGORIES:
    _VALID_EXERCISES_BY_CATEGORY[_cat] = frozenset(
        item["exercise"]
        for item in garmin_exercises.EXERCISES
        if item["category"] == _cat and item["exercise"]
    )


class StrengthDefinitionError(ValueError):
    """Raised when a strength workout or set-update definition is invalid."""


class MalformedExerciseSetsResponseError(RuntimeError):
    """Raised when Garmin returns an unexpected exercise-sets payload."""


class NormalizedExerciseSet(TypedDict):
    set_index: int
    set_type: str
    category: str | None
    exercise_name: str | None
    repetition_count: int | None
    weight_kg: float | None
    duration_s: float | None
    start_time_utc: str | None
    volume_kg: float | None


class ExerciseSummaryItem(TypedDict):
    category: str | None
    exercise_name: str | None
    active_sets: int
    total_reps: int
    max_weight_kg: float | None
    total_volume_kg: float | None


class NormalizedActivityExerciseSets(TypedDict):
    activity_id: str
    total_set_count: int
    active_set_count: int
    rest_set_count: int
    total_reps: int
    total_volume_kg: float | None
    exercises_performed: list[ExerciseSummaryItem]
    sets: list[NormalizedExerciseSet]


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _non_negative_int(value: Any) -> int | None:
    number = _number(value)
    if number is None or number < 0 or not number.is_integer():
        return None
    return int(number)


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    result = value.strip()
    return result or None


def _timestamp_utc(value: Any) -> str | None:
    text = _text(value)
    if text is None:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _validate_text(value: str, *, field: str) -> None:
    if value != value.strip():
        raise ValueError(f"{field} must not have leading or trailing whitespace")
    if any(
        unicodedata.category(ch).startswith("C")
        or unicodedata.category(ch) in {"Zl", "Zp"}
        for ch in value
    ):
        raise ValueError(f"{field} must not contain control characters")


def validate_strength_exercise(
    category: str, exercise_name: str | None = None
) -> tuple[str, str | None]:
    """Validate category and optional exercise_name against Garmin's catalog."""
    cat = category.strip().upper()
    if cat not in _VALID_CATEGORIES:
        raise ValueError(
            f"unknown Garmin exercise category '{cat}'; use "
            "garmin_search_strength_exercises to look up valid categories"
        )
    if exercise_name is None or exercise_name == "":
        return cat, None
    ex = exercise_name.strip().upper()
    if ex not in _VALID_EXERCISES_BY_CATEGORY[cat]:
        raise ValueError(
            f"unknown Garmin exercise '{ex}' for category '{cat}'; use "
            "garmin_search_strength_exercises to look up valid exercise names"
        )
    return cat, ex


def search_strength_exercises(
    query: str = "",
    *,
    category: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Search Garmin's offline catalog of 1,527 exercises across 47 categories."""
    if not isinstance(query, str):
        raise StrengthDefinitionError("query must be a string")
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not (1 <= limit <= MAX_SEARCH_LIMIT)
    ):
        raise StrengthDefinitionError(f"limit must be between 1 and {MAX_SEARCH_LIMIT}")

    normalized_category: str | None = None
    if category is not None:
        if not isinstance(category, str) or not category.strip():
            raise StrengthDefinitionError("category must be a non-empty string")
        normalized_category = category.strip().upper()
        if normalized_category not in _VALID_CATEGORIES:
            raise StrengthDefinitionError(
                f"unknown category '{normalized_category}'; valid categories: "
                f"{', '.join(garmin_exercises.CATEGORIES)}"
            )

    tokens = [tok.casefold() for tok in query.strip().split() if tok]
    matches: list[dict[str, str]] = []
    for item in garmin_exercises.EXERCISES:
        if normalized_category and item["category"] != normalized_category:
            continue
        haystack = f"{item['name']} {item['category']} {item['exercise']}".casefold()
        if all(token in haystack for token in tokens):
            matches.append(
                {
                    "display_name": item["name"],
                    "category": item["category"],
                    "exercise_name": item["exercise"],
                }
            )

    result: dict[str, Any] = {
        "query": query.strip(),
        "category": normalized_category,
        "total_matches": len(matches),
        "count": min(len(matches), limit),
        "items": matches[:limit],
    }
    if not tokens and normalized_category is None or not matches:
        result["available_categories"] = list(garmin_exercises.CATEGORIES)
    return result


def normalize_activity_exercise_sets(
    raw: Any, *, activity_id: str
) -> NormalizedActivityExerciseSets:
    """Normalize Garmin strength exerciseSets with explicit kg/second units."""
    if not isinstance(raw, dict):
        raise MalformedExerciseSetsResponseError(
            "Garmin returned a malformed exercise-sets response"
        )
    raw_sets = raw.get("exerciseSets")
    if raw_sets is None:
        raw_sets = []
    if not isinstance(raw_sets, list) or any(
        not isinstance(item, dict) for item in raw_sets
    ):
        raise MalformedExerciseSetsResponseError(
            "Garmin returned malformed exerciseSets entries"
        )

    sets: list[NormalizedExerciseSet] = []
    active_count = 0
    rest_count = 0
    total_reps = 0
    known_volumes: list[float] = []
    summary_map: dict[tuple[str | None, str | None], dict[str, Any]] = {}

    for position, entry in enumerate(raw_sets, start=1):
        raw_index = _non_negative_int(entry.get("messageIndex"))
        set_index = (raw_index + 1) if raw_index is not None else position
        raw_set_type = _text(entry.get("setType")) or "unknown"
        set_type = raw_set_type.casefold()

        category: str | None = None
        exercise_name: str | None = None
        raw_exercises = entry.get("exercises")
        if isinstance(raw_exercises, list):
            candidates = [ex for ex in raw_exercises if isinstance(ex, dict)]
            if candidates:
                best = max(
                    candidates,
                    key=lambda ex: _number(ex.get("probability")) or -1.0,
                )
                category = _text(best.get("category"))
                exercise_name = _text(best.get("name"))

        reps = _non_negative_int(entry.get("repetitionCount"))
        raw_weight_g = _number(entry.get("weight"))
        weight_kg = (
            round(raw_weight_g / 1000.0, 2)
            if raw_weight_g is not None and raw_weight_g > 0
            else None
        )
        raw_duration = _number(entry.get("duration"))
        duration_s = (
            round(raw_duration, 2)
            if raw_duration is not None and raw_duration >= 0
            else None
        )

        volume_kg: float | None = None
        if set_type == "active":
            active_count += 1
            if reps is not None:
                total_reps += reps
            if weight_kg is not None and reps is not None and reps > 0:
                volume_kg = round(weight_kg * reps, 2)
                known_volumes.append(volume_kg)

            key = (category, exercise_name)
            bucket = summary_map.get(key)
            if bucket is None:
                bucket = {
                    "category": category,
                    "exercise_name": exercise_name,
                    "active_sets": 0,
                    "total_reps": 0,
                    "weights": [],
                    "volumes": [],
                }
                summary_map[key] = bucket
            bucket["active_sets"] += 1
            if reps is not None:
                bucket["total_reps"] += reps
            if weight_kg is not None:
                bucket["weights"].append(weight_kg)
            if volume_kg is not None:
                bucket["volumes"].append(volume_kg)
        elif set_type == "rest":
            rest_count += 1

        sets.append(
            {
                "set_index": set_index,
                "set_type": set_type,
                "category": category,
                "exercise_name": exercise_name,
                "repetition_count": reps,
                "weight_kg": weight_kg,
                "duration_s": duration_s,
                "start_time_utc": _timestamp_utc(entry.get("startTime")),
                "volume_kg": volume_kg,
            }
        )

    exercises_performed: list[ExerciseSummaryItem] = [
        {
            "category": bucket["category"],
            "exercise_name": bucket["exercise_name"],
            "active_sets": bucket["active_sets"],
            "total_reps": bucket["total_reps"],
            "max_weight_kg": max(bucket["weights"]) if bucket["weights"] else None,
            "total_volume_kg": (
                round(math.fsum(bucket["volumes"]), 2) if bucket["volumes"] else None
            ),
        }
        for bucket in summary_map.values()
    ]

    return {
        "activity_id": activity_id,
        "total_set_count": len(sets),
        "active_set_count": active_count,
        "rest_set_count": rest_count,
        "total_reps": total_reps,
        "total_volume_kg": (
            round(math.fsum(known_volumes), 2) if known_volumes else None
        ),
        "exercises_performed": exercises_performed,
        "sets": sets,
    }


class StrictStrengthModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StrengthDurationDefinition(StrictStrengthModel):
    """Explicit end condition for a strength workout step."""

    duration_type: Literal["reps", "time", "open"]
    reps: int | None = Field(default=None, strict=True, ge=1, le=MAX_REPS)
    duration_s: float | None = Field(
        default=None, gt=0, le=MAX_STEP_DURATION_S, allow_inf_nan=False
    )

    @model_validator(mode="after")
    def validate_measurement(self) -> StrengthDurationDefinition:
        if self.duration_type == "reps":
            if self.reps is None or self.duration_s is not None:
                raise ValueError("reps duration requires only reps")
        elif self.duration_type == "time":
            if self.duration_s is None or self.reps is not None:
                raise ValueError("time duration requires only duration_s")
        elif self.reps is not None or self.duration_s is not None:
            raise ValueError("open duration does not accept reps or duration_s")
        return self


class StrengthStep(StrictStrengthModel):
    """Executable strength step or bounded repeat group (sets block)."""

    step_type: Literal["warmup", "exercise", "rest", "cooldown", "repeat"]
    category: str | None = Field(default=None, min_length=1, max_length=64, strict=True)
    exercise_name: str | None = Field(
        default=None, min_length=1, max_length=100, strict=True
    )
    duration: StrengthDurationDefinition | None = None
    weight_kg: float | None = Field(
        default=None, gt=0, le=MAX_WEIGHT_KG, allow_inf_nan=False
    )
    notes: str | None = Field(
        default=None, min_length=1, max_length=MAX_NOTE_LENGTH, strict=True
    )
    repeat_count: int | None = Field(
        default=None, strict=True, ge=2, le=MAX_REPEAT_COUNT
    )
    steps: list[StrengthStep] | None = None

    @model_validator(mode="after")
    def validate_shape(self) -> StrengthStep:
        if self.notes is not None:
            _validate_text(self.notes, field="notes")

        if self.step_type == "repeat":
            if any(
                v is not None
                for v in (
                    self.category,
                    self.exercise_name,
                    self.duration,
                    self.weight_kg,
                    self.notes,
                )
            ):
                raise ValueError(
                    "repeat steps accept only repeat_count and nested steps"
                )
            if self.repeat_count is None:
                raise ValueError("repeat steps require repeat_count")
            if not self.steps:
                raise ValueError("repeat steps require a non-empty nested sequence")
            return self

        if self.repeat_count is not None or self.steps is not None:
            raise ValueError("only repeat steps accept repeat_count or nested steps")
        if self.duration is None:
            raise ValueError("executable strength steps require a duration definition")

        if self.step_type == "exercise":
            if self.category is None:
                raise ValueError("exercise steps require a Garmin category")
            cat, ex = validate_strength_exercise(self.category, self.exercise_name)
            self.category = cat
            self.exercise_name = ex
            return self

        if any(
            v is not None for v in (self.category, self.exercise_name, self.weight_kg)
        ):
            raise ValueError(
                "only exercise steps accept category, exercise_name, or weight_kg"
            )
        if self.duration.duration_type == "reps":
            raise ValueError(f"{self.step_type} steps do not accept reps duration")
        return self


class StrengthWorkoutDefinition(StrictStrengthModel):
    """Validated internal definition for one structured strength workout."""

    sport_type: Literal["strength_training"] = "strength_training"
    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH, strict=True)
    description: str | None = Field(
        default=None, min_length=1, max_length=MAX_DESCRIPTION_LENGTH, strict=True
    )
    steps: list[StrengthStep] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_workout(self) -> StrengthWorkoutDefinition:
        _validate_text(self.name, field="name")
        if self.description is not None:
            _validate_text(self.description, field="description")
        _validate_strength_limits(self.steps)
        return self


StrengthStep.model_rebuild()


def _walk_structural(
    steps: list[StrengthStep], *, repeat_depth: int = 0
) -> list[StrengthStep]:
    result: list[StrengthStep] = []
    for step in steps:
        result.append(step)
        if step.step_type == "repeat":
            next_depth = repeat_depth + 1
            if next_depth > MAX_REPEAT_NESTING_DEPTH:
                raise StrengthDefinitionError(
                    f"repeat nesting depth must not exceed {MAX_REPEAT_NESTING_DEPTH}"
                )
            result.extend(_walk_structural(step.steps or [], repeat_depth=next_depth))
    return result


def _expanded_steps(steps: list[StrengthStep]) -> list[StrengthStep]:
    result: list[StrengthStep] = []
    for step in steps:
        if step.step_type == "repeat":
            nested = _expanded_steps(step.steps or [])
            result.extend(nested * (step.repeat_count or 0))
        else:
            result.append(step)
    return result


def _validate_strength_limits(steps: list[StrengthStep]) -> None:
    structural = _walk_structural(steps)
    if len(structural) > MAX_STRUCTURAL_STEP_COUNT:
        raise StrengthDefinitionError(
            f"structural step count must not exceed {MAX_STRUCTURAL_STEP_COUNT}"
        )
    expanded = _expanded_steps(steps)
    if len(expanded) > MAX_EXPANDED_STEP_COUNT:
        raise StrengthDefinitionError(
            f"expanded step count must not exceed {MAX_EXPANDED_STEP_COUNT}"
        )
    known_duration_s = math.fsum(
        step.duration.duration_s
        for step in expanded
        if step.duration is not None and step.duration.duration_s is not None
    )
    if known_duration_s > MAX_TOTAL_DURATION_S:
        raise StrengthDefinitionError(
            f"known expanded duration must not exceed {MAX_TOTAL_DURATION_S:g} seconds"
        )


def aggregate_strength_workout(definition: StrengthWorkoutDefinition) -> dict[str, Any]:
    expanded = _expanded_steps(definition.steps)
    exercise_steps = [s for s in expanded if s.step_type == "exercise"]
    rest_steps = [s for s in expanded if s.step_type == "rest"]
    known_reps = sum(
        s.duration.reps
        for s in expanded
        if s.duration is not None and s.duration.reps is not None
    )
    known_duration_s = math.fsum(
        s.duration.duration_s
        for s in expanded
        if s.duration is not None and s.duration.duration_s is not None
    )
    volumes = [
        s.weight_kg * s.duration.reps
        for s in exercise_steps
        if s.weight_kg is not None
        and s.duration is not None
        and s.duration.reps is not None
    ]
    return {
        "expanded_step_count": len(expanded),
        "exercise_step_count": len(exercise_steps),
        "rest_step_count": len(rest_steps),
        "known_reps": known_reps,
        "known_duration_s": known_duration_s,
        "estimated_volume_kg": round(math.fsum(volumes), 2) if volumes else None,
    }


_STRENGTH_STEP_TYPES = {
    "warmup": (1, "warmup", 1),
    "cooldown": (2, "cooldown", 2),
    "exercise": (3, "interval", 3),
    "rest": (5, "rest", 5),
    "repeat": (6, "repeat", 6),
}
_STRENGTH_END_CONDITIONS = {
    "open": (1, "lap.button", 1),
    "time": (2, "time", 2),
    "reps": (10, "reps", 10),
}


def serialize_strength_workout(definition: StrengthWorkoutDefinition) -> dict[str, Any]:
    """Serialize a validated strength workout into Garmin's exact DTO structure."""
    aggregates = aggregate_strength_workout(definition)
    next_order = 0

    def serialize_steps(steps: list[StrengthStep]) -> list[dict[str, Any]]:
        nonlocal next_order
        serialized: list[dict[str, Any]] = []
        for step in steps:
            next_order += 1
            step_order = next_order
            step_id, step_key, display_order = _STRENGTH_STEP_TYPES[step.step_type]
            step_type = {
                "stepTypeId": step_id,
                "stepTypeKey": step_key,
                "displayOrder": display_order,
            }
            if step.step_type == "repeat":
                iterations = step.repeat_count
                serialized.append(
                    {
                        "type": "RepeatGroupDTO",
                        "stepOrder": step_order,
                        "stepType": step_type,
                        "numberOfIterations": iterations,
                        "workoutSteps": serialize_steps(step.steps or []),
                        "endCondition": {
                            "conditionTypeId": 7,
                            "conditionTypeKey": "iterations",
                            "displayOrder": 7,
                            "displayable": False,
                        },
                        "endConditionValue": float(iterations or 0),
                        "smartRepeat": False,
                    }
                )
                continue

            assert step.duration is not None
            cond_id, cond_key, cond_order = _STRENGTH_END_CONDITIONS[
                step.duration.duration_type
            ]
            item: dict[str, Any] = {
                "type": "ExecutableStepDTO",
                "stepOrder": step_order,
                "stepType": step_type,
                "endCondition": {
                    "conditionTypeId": cond_id,
                    "conditionTypeKey": cond_key,
                    "displayOrder": cond_order,
                    "displayable": True,
                },
                "targetType": {
                    "workoutTargetTypeId": 1,
                    "workoutTargetTypeKey": "no.target",
                    "displayOrder": 1,
                },
            }
            if step.duration.duration_type == "reps":
                item["endConditionValue"] = float(step.duration.reps or 0)
            elif step.duration.duration_type == "time":
                item["endConditionValue"] = step.duration.duration_s
            if step.step_type == "exercise":
                item["category"] = step.category
                item["exerciseName"] = step.exercise_name or ""
                if step.weight_kg is not None:
                    item["weightValue"] = round(step.weight_kg * 1000.0, 1)
                    item["weightUnit"] = dict(WEIGHT_UNIT_KILOGRAM)
            if step.notes is not None:
                item["description"] = step.notes
            serialized.append(item)
        return serialized

    sport_type = {
        "sportTypeId": 5,
        "sportTypeKey": "strength_training",
        "displayOrder": 5,
    }
    payload: dict[str, Any] = {
        "workoutName": definition.name,
        "sportType": sport_type,
        "estimatedDurationInSecs": math.ceil(aggregates["known_duration_s"] or 0.0),
        "workoutSegments": [
            {
                "segmentOrder": 1,
                "sportType": dict(sport_type),
                "workoutSteps": serialize_steps(definition.steps),
            }
        ],
        "author": {},
    }
    if definition.description is not None:
        payload["description"] = definition.description
    return payload


def preview_strength_workout(definition: StrengthWorkoutDefinition) -> dict[str, Any]:
    """Return a compact normalized preview without exposing raw Garmin JSON."""
    aggregates = aggregate_strength_workout(definition)
    expanded_preview: list[dict[str, Any]] = []
    for order, step in enumerate(_expanded_steps(definition.steps), start=1):
        assert step.duration is not None
        item: dict[str, Any] = {
            "order": order,
            "step_type": step.step_type,
            "duration": step.duration.model_dump(exclude_none=True),
        }
        if step.category is not None:
            item["category"] = step.category
        if step.exercise_name is not None:
            item["exercise_name"] = step.exercise_name
        if step.weight_kg is not None:
            item["weight_kg"] = step.weight_kg
        if step.notes is not None:
            item["notes"] = step.notes
        expanded_preview.append(item)

    serialized = serialize_strength_workout(definition)
    return {
        "status": "preview_only",
        "uploaded": False,
        "scheduled": False,
        "message": (
            "Validated locally; this strength workout has not been uploaded or "
            "scheduled."
        ),
        "definition": definition.model_dump(exclude_none=True),
        "aggregates": aggregates,
        "expanded_steps": expanded_preview,
        "serialization_diagnostic": {
            "garmin_workout_classification": "strength_training",
            "garmin_sport_classification": "strength_training",
            "top_level_serialized_step_count": len(
                serialized["workoutSegments"][0]["workoutSteps"]
            ),
        },
    }


class ExerciseSetUpdateItem(StrictStrengthModel):
    """One validated strength set entry for replacing an activity's exerciseSets."""

    set_type: Literal["active", "rest"]
    category: str | None = Field(default=None, min_length=1, max_length=64, strict=True)
    exercise_name: str | None = Field(
        default=None, min_length=1, max_length=100, strict=True
    )
    repetition_count: int | None = Field(default=None, strict=True, ge=0, le=MAX_REPS)
    weight_kg: float | None = Field(
        default=None, ge=0, le=MAX_WEIGHT_KG, allow_inf_nan=False
    )
    duration_s: float | None = Field(
        default=None, gt=0, le=MAX_STEP_DURATION_S, allow_inf_nan=False
    )

    @model_validator(mode="after")
    def validate_item(self) -> ExerciseSetUpdateItem:
        if self.set_type == "active":
            if self.category is None:
                raise ValueError("active sets require a Garmin category")
            cat, ex = validate_strength_exercise(self.category, self.exercise_name)
            self.category = cat
            self.exercise_name = ex
        else:
            if any(
                v is not None
                for v in (
                    self.category,
                    self.exercise_name,
                    self.repetition_count,
                    self.weight_kg,
                )
            ):
                raise ValueError(
                    "rest sets accept only set_type='rest' and optional duration_s"
                )
        return self


def validate_exercise_set_updates(
    sets: list[ExerciseSetUpdateItem] | list[dict[str, Any]],
) -> list[ExerciseSetUpdateItem]:
    if not isinstance(sets, list) or not sets:
        raise StrengthDefinitionError("sets must be a non-empty list")
    if len(sets) > MAX_UPDATE_SET_COUNT:
        raise StrengthDefinitionError(
            f"sets must contain at most {MAX_UPDATE_SET_COUNT} entries"
        )
    return [
        item
        if isinstance(item, ExerciseSetUpdateItem)
        else ExerciseSetUpdateItem.model_validate(item, strict=True)
        for item in sets
    ]


def serialize_exercise_sets_update(
    activity_id: str, sets: list[ExerciseSetUpdateItem]
) -> dict[str, Any]:
    """Serialize validated strength sets into Garmin's replace-all PUT payload."""
    serialized_sets: list[dict[str, Any]] = []
    for index, item in enumerate(sets):
        entry: dict[str, Any] = {
            "setType": item.set_type.upper(),
            "messageIndex": index,
            "duration": item.duration_s,
            "repetitionCount": item.repetition_count,
            "weight": (
                round(item.weight_kg * 1000.0, 1)
                if item.weight_kg is not None and item.weight_kg > 0
                else None
            ),
            "exercises": (
                [
                    {
                        "category": item.category,
                        "name": item.exercise_name,
                        "probability": 100.0,
                    }
                ]
                if item.set_type == "active"
                else []
            ),
        }
        serialized_sets.append(entry)
    return {
        "activityId": int(activity_id),
        "exerciseSets": serialized_sets,
    }
