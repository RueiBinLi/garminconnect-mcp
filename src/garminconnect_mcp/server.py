from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from garminconnect import Garmin
from mcp.server.fastmcp import FastMCP
from pydantic import StrictBool, StrictInt, StrictStr

from .auth import (
    GarminMFARequiredError,
    GarminSessionManager,
    ensure_session_ready,
    verify_persisted_session,
)
from .planner import (
    ProposalConstraints,
    WeeklyProposalService,
    validate_proposal_request,
)
from .provider import (
    GarminActivityProvider,
    GarminHeartRateZoneProvider,
    GarminRecoveryProvider,
    GarminWorkoutProvider,
    InvalidActivityRequestError,
    InvalidWorkoutRequestError,
    validate_workout_date,
    validate_workout_identifier,
)
from .strength import (
    ExerciseSetUpdateItem,
    StrengthDefinitionError,
    StrengthWorkoutDefinition,
    aggregate_strength_workout,
    normalize_activity_exercise_sets,
    preview_strength_workout,
    search_strength_exercises,
    serialize_exercise_sets_update,
    validate_exercise_set_updates,
)
from .training import (
    compare_recent_weekly_longest_runs,
    compare_week_summaries,
    summarize_running_weeks,
)
from .weekly_scheduler import ApprovalStore, WeeklyPlanSchedulingService
from .workout_builder import (
    WorkoutDefinition,
    aggregate_workout,
    preview_running_workout,
)

mcp = FastMCP("Garmin Connect")
_weekly_approval_store = ApprovalStore()
PositiveIdentifier = StrictStr | StrictInt


def _forbid_unknown_tool_arguments(tool_name: str) -> None:
    """Tighten one generated FastMCP argument model without changing other tools."""
    tool = mcp._tool_manager.get_tool(tool_name)
    if tool is None:  # pragma: no cover - registration is adjacent and deterministic
        raise RuntimeError(f"MCP tool was not registered: {tool_name}")
    argument_model = tool.fn_metadata.arg_model
    argument_model.model_config["extra"] = "forbid"
    argument_model.model_rebuild(force=True)
    tool.parameters = argument_model.model_json_schema(by_alias=True)


def _env_path() -> Path:
    return Path(__file__).resolve().parents[2] / ".env"


def _today() -> str:
    return date.today().isoformat()


def _day_or_today(day: str | None) -> str:
    return _today() if day is None else day


def _token_dir() -> str:
    configured = os.getenv("GARMINCONNECT_TOKEN_DIR", "~/.garminconnect")
    return str(Path(configured).expanduser())


def _mfa_code() -> str:
    code = os.getenv("GARMIN_MFA_CODE")
    if code:
        return code

    if sys.stdin.isatty():
        code = input("Garmin MFA code: ").strip()

    if not code:
        raise GarminMFARequiredError(
            "Garmin MFA is required. Set GARMIN_MFA_CODE temporarily, or login "
            "once from an interactive terminal to create saved tokens."
        )
    return code


_session_manager = GarminSessionManager(
    env_path=_env_path,
    token_dir=_token_dir,
    mfa_code=_mfa_code,
)


def _default_client() -> Garmin:
    return _session_manager.get_client()


_client = _default_client


def _call(method_name: str, *args: Any, **kwargs: Any) -> Any:
    method = getattr(_client(), method_name)
    return method(*args, **kwargs)


def _call_first(method_names: tuple[str, ...], *args: Any, **kwargs: Any) -> Any:
    client = _client()
    missing: list[str] = []

    for method_name in method_names:
        method = getattr(client, method_name, None)
        if method is None:
            missing.append(method_name)
            continue
        return method(*args, **kwargs)

    raise AttributeError(f"None of these garminconnect methods exist: {missing}")


def _activity_provider() -> GarminActivityProvider:
    return GarminActivityProvider(_client)


def _recovery_provider() -> GarminRecoveryProvider:
    return GarminRecoveryProvider(_client)


def _workout_provider() -> GarminWorkoutProvider:
    return GarminWorkoutProvider(_client)


def _heart_rate_zone_provider() -> GarminHeartRateZoneProvider:
    return GarminHeartRateZoneProvider(_client)


def _weekly_proposal_service() -> WeeklyProposalService:
    return WeeklyProposalService(
        _activity_provider,
        _recovery_provider,
        _workout_provider,
        _heart_rate_zone_provider,
    )


def _weekly_scheduling_service() -> WeeklyPlanSchedulingService:
    return WeeklyPlanSchedulingService(
        _weekly_proposal_service,
        _workout_provider,
        _workout_provider,
        _weekly_approval_store,
    )


def _first_present(data: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = data.get(key)
        if value is not None:
            return value
    return None


def _find_first_key(data: Any, keys: tuple[str, ...]) -> Any:
    if isinstance(data, dict):
        found = _first_present(data, keys)
        if found is not None:
            return found
        for value in data.values():
            found = _find_first_key(value, keys)
            if found is not None:
                return found

    if isinstance(data, list):
        for item in data:
            found = _find_first_key(item, keys)
            if found is not None:
                return found

    return None


def _sport_type_key(value: Any) -> str | None:
    if isinstance(value, dict):
        sport = _first_present(value, ("sportTypeKey", "key", "typeKey"))
        return str(sport) if sport is not None else None
    return str(value) if value is not None else None


def _summarize_workout(workout: dict[str, Any]) -> dict[str, Any]:
    sport_type = _first_present(workout, ("sportType", "activityType", "sport"))

    return {
        "workout_id": _first_present(workout, ("workoutId", "id")),
        "name": _first_present(workout, ("workoutName", "name")),
        "sport_type": _sport_type_key(sport_type),
        "estimated_duration_secs": _first_present(
            workout, ("estimatedDurationInSecs", "estimatedDurationSecs", "duration")
        ),
    }


def _summarize_scheduled_workout(workout: dict[str, Any]) -> dict[str, Any]:
    template = workout.get("workout")
    if not isinstance(template, dict):
        template = workout

    return {
        "scheduled_workout_id": _first_present(
            workout,
            (
                "scheduledWorkoutId",
                "workoutScheduleId",
                "calendarScheduleId",
                "id",
            ),
        ),
        "date": _first_present(
            workout, ("date", "scheduleDate", "workoutScheduleDate", "calendarDate")
        ),
        **_summarize_workout(template),
    }


@mcp.tool()
def garmin_connection_status() -> dict[str, bool]:
    """Check Garmin Connect login and refresh expiring tokens without personal data."""
    client = _client()
    ensure_session_ready(client)
    return {"ok": True}


def garmin_ping() -> dict[str, bool]:
    """Compatibility alias for garmin_connection_status (not exposed on MCP)."""
    return garmin_connection_status()


@mcp.tool()
def garmin_profile() -> dict[str, Any]:
    """Get the raw private Garmin Connect user profile."""
    profile = _call("get_user_profile")
    full_name = _call("get_full_name")
    return {"full_name": full_name, "profile": profile}


@mcp.tool()
def garmin_recovery_summary(
    start_date: StrictStr, end_date: StrictStr
) -> dict[str, Any]:
    """Get compact daily recovery metrics across an inclusive range of up to 14 days.

    Combines normalized daily sleep, HRV, resting/min/max heart rate, Body
    Battery, stress, and step counts in one read-only tool call. Dates must use
    YYYY-MM-DD. Durations use seconds, heart rate uses bpm, HRV uses
    milliseconds, and stress/Body Battery retain Garmin's native scales.
    Missing values are null without estimation or medical interpretation.
    """
    return _recovery_provider().recovery_summary(start_date, end_date)


_forbid_unknown_tool_arguments("garmin_recovery_summary")


@mcp.tool()
def garmin_daily_stats(day: str | None = None) -> dict[str, Any]:
    """Get compact normalized daily statistics for a YYYY-MM-DD date.

    Durations use seconds, distance uses meters, energy uses kcal, and heart
    rate uses bpm. Stress and Body Battery retain Garmin's native scales.
    Missing Garmin fields are null. This tool is read-only.
    """
    return _recovery_provider().daily_statistics(_day_or_today(day))


@mcp.tool()
def garmin_heart_rate(day: str | None = None) -> dict[str, Any]:
    """Get normalized daily and resting heart-rate summaries in bpm.

    The date must use YYYY-MM-DD. Per-sample heart-rate data is discarded,
    unavailable fields are null, and this tool is read-only.
    """
    return _recovery_provider().heart_rate(_day_or_today(day))


@mcp.tool()
def garmin_sleep(day: str | None = None) -> dict[str, Any]:
    """Get normalized sleep for a YYYY-MM-DD date.

    Sleep and stage durations use seconds. Times are UTC ISO 8601 strings.
    Garmin score/status fields are factual values, missing fields are null,
    and detailed sample arrays are discarded. This tool is read-only.
    """
    return _recovery_provider().sleep(_day_or_today(day))


@mcp.tool()
def garmin_hrv(day: str | None = None) -> dict[str, Any]:
    """Get normalized nightly HRV summary values in milliseconds.

    The date must use YYYY-MM-DD. Garmin's status is returned without medical
    interpretation, unavailable fields are null, and this tool is read-only.
    """
    return _recovery_provider().hrv(_day_or_today(day))


@mcp.tool()
def garmin_hrv_range(start_date: str, end_date: str) -> dict[str, Any]:
    """Get normalized HRV summaries for an inclusive range of up to 31 days.

    Dates must use YYYY-MM-DD. Values use milliseconds, missing days are
    omitted by Garmin, unavailable fields are null, and this tool is read-only.
    """
    items = _recovery_provider().hrv_range(start_date, end_date)
    return {
        "start_date": start_date,
        "end_date": end_date,
        "count": len(items),
        "items": items,
    }


@mcp.tool()
def garmin_body_battery(day: str | None = None) -> dict[str, Any]:
    """Get normalized Body Battery summary values for a YYYY-MM-DD date.

    Values retain Garmin's native scale. Sample timestamps and event details
    are discarded, unavailable fields are null, and this tool is read-only.
    """
    return _recovery_provider().body_battery(_day_or_today(day))


@mcp.tool()
def garmin_body_composition(
    start_date: StrictStr, end_date: StrictStr
) -> dict[str, Any]:
    """Get normalized body composition entries and averages for up to 120 days.

    Dates must use strict YYYY-MM-DD. Weight, muscle mass, and bone mass use
    kilograms (converted from Garmin grams); body fat and body water use
    percentages. Private account/device IDs and raw timestamps are discarded,
    unavailable fields are null, and this tool is read-only.
    """
    return _recovery_provider().body_composition(start_date, end_date)


_forbid_unknown_tool_arguments("garmin_body_composition")


@mcp.tool()
def garmin_stress(day: str | None = None) -> dict[str, Any]:
    """Get normalized daily stress summary values for a YYYY-MM-DD date.

    Values retain Garmin's native scale. Per-sample stress and Body Battery
    data are discarded, unavailable fields are null, and this tool is read-only.
    """
    return _recovery_provider().stress(_day_or_today(day))


@mcp.tool()
def garmin_training_readiness(day: str | None = None) -> dict[str, Any]:
    """Get normalized Garmin Training Readiness for a YYYY-MM-DD date.

    Returns compact score, level, recovery time in minutes, and factor
    percentages without device/account IDs. When the watch/account has no
    readiness reading for that date, available is false and fields are null.
    This tool is read-only and non-medical.
    """
    return _recovery_provider().training_readiness(_day_or_today(day))


@mcp.tool()
def garmin_training_status(day: str | None = None) -> dict[str, Any]:
    """Get normalized Training Status, load balance, and VO2 max for YYYY-MM-DD.

    Summarizes Garmin's aggregated training status, acute/chronic load, ACWR,
    monthly aerobic/anaerobic load balance, and running/cycling VO2 max while
    discarding user and device identifiers. When unavailable on a device,
    available is false and fields are null. This tool is read-only.
    """
    return _recovery_provider().training_status(_day_or_today(day))


@mcp.tool()
def garmin_running_heart_rate_zones() -> dict[str, Any]:
    """Get configured running heart-rate zones as compact bpm ranges.

    Garmin's running profile is preferred; the default profile is used only
    when a running-specific profile is unavailable and source_sport exposes
    that fallback. Raw biometric settings, profile fields, and device data are
    discarded. This tool is read-only.
    """
    return _heart_rate_zone_provider().running_zones()


@mcp.tool()
def garmin_recent_activities(
    start: int = 0, limit: int = 10, running_only: bool = False
) -> dict[str, Any]:
    """List normalized activities; start >= 0 and limit is 1-100.

    Set running_only to filter at Garmin's activity endpoint. Returned measurements
    use meters, seconds, seconds per kilometer, bpm, and spm. Missing fields are null.
    This tool is read-only.
    """
    items = _activity_provider().recent_activities(
        start=start, limit=limit, running_only=running_only
    )
    return {
        "start": start,
        "limit": limit,
        "running_only": running_only,
        "count": len(items),
        "items": items,
    }


@mcp.tool()
def garmin_activity(activity_id: PositiveIdentifier) -> dict[str, Any]:
    """Get one normalized activity by numeric ID; this tool is read-only.

    Accepts a positive numeric ID string or integer. Returned measurements use
    meters, seconds, seconds per kilometer, bpm, spm, kcal, and watts, plus
    training effect/load and VO2 max when supplied. Missing fields are null.
    """
    return _activity_provider().activity(activity_id)


_forbid_unknown_tool_arguments("garmin_activity")


@mcp.tool()
def garmin_activity_temperature(activity_id: PositiveIdentifier) -> dict[str, Any]:
    """Get compact activity/device-recorded temperature statistics in Celsius.

    Garmin's descriptor-resolved directAirTemperature samples are summarized
    with an arithmetic mean plus minimum and maximum. Invalid samples are
    ignored, the full time series is never returned, and unavailable data is
    represented by null statistics and sample_count=0. Device placement, body
    heat, sunlight, and local exposure can affect these measurements. Read-only.
    """
    return _activity_provider().activity_temperature(activity_id)


_forbid_unknown_tool_arguments("garmin_activity_temperature")


@mcp.tool()
def garmin_activity_weather(activity_id: PositiveIdentifier) -> dict[str, Any]:
    """Get historical weather-station data associated with a completed activity.

    This is not device-recorded activity temperature, current weather, or a
    forecast. The timestamp preserves Garmin's ISO 8601 offset. Temperatures
    are returned in both Celsius and Fahrenheit (verified from Garmin's raw
    Fahrenheit station output; temperature_units_verified is true). Wind speed
    and gust remain unit-neutral (wind_units_verified is false). Coordinates,
    station name, and raw Garmin payloads are discarded. This tool is read-only.
    """
    return _activity_provider().activity_weather(activity_id)


_forbid_unknown_tool_arguments("garmin_activity_weather")


@mcp.tool()
def garmin_activity_splits(
    activity_id: PositiveIdentifier, mode: StrictStr = "laps"
) -> dict[str, Any]:
    """Get compact normalized Garmin-recorded laps for one activity.

    Only mode="laps" is supported. Recorded laps may be manual, Auto Lap,
    interval, mile-based, or partial; they are not guaranteed kilometers.
    Pace uses Garmin average moving speed and is returned in seconds per
    kilometer. Other units are meters, seconds, bpm, and spm. Missing fields
    are null, and no raw Garmin lap payload is returned. This tool is read-only.
    """
    return _activity_provider().activity_splits(activity_id, mode=mode)


_forbid_unknown_tool_arguments("garmin_activity_splits")


@mcp.tool()
def garmin_activity_aerobic_drift(activity_id: PositiveIdentifier) -> dict[str, Any]:
    """Calculate compact factual aerobic drift metrics for one activity.

    Garmin detail samples are processed locally and never returned. Usable
    running distance is divided into equal distance halves; HR is time-weighted,
    speed is distance divided by moving time, and positive decoupling means
    speed/HR efficiency worsened in the second half. Garmin may downsample long
    activities to the requested 1000 chart points. Warnings identify unsuitable
    data or activity structure. This tool is read-only and offers no medical or
    coaching classification.
    """
    return _activity_provider().aerobic_drift(activity_id)


_forbid_unknown_tool_arguments("garmin_activity_aerobic_drift")


@mcp.tool()
def garmin_activities_by_date(
    start_date: StrictStr,
    end_date: StrictStr,
    activity_type: StrictStr | None = None,
) -> dict[str, Any]:
    """List normalized activities across any sport for up to 120 inclusive days.

    Dates must use strict YYYY-MM-DD. Optional activity_type filters activities
    (for example: 'running', 'strength_training', 'strength', 'cycling',
    'swimming', 'walking', 'hiking', or 'fitness_equipment'). Strength queries
    automatically use Garmin's fitness_equipment filter and post-filter locally.
    Measurements use meters, seconds, seconds per kilometer, bpm, spm, kcal,
    watts, plus total_sets, active_sets, and total_reps for strength sessions.
    Missing fields are null. This tool is read-only.
    """
    items = _activity_provider().activities_by_date(
        start_date, end_date, activity_type=activity_type
    )
    return {
        "start_date": start_date,
        "end_date": end_date,
        "activity_type": activity_type.strip().casefold()
        if isinstance(activity_type, str) and activity_type.strip()
        else None,
        "inclusive": True,
        "count": len(items),
        "items": items,
    }


_forbid_unknown_tool_arguments("garmin_activities_by_date")


@mcp.tool()
def garmin_activity_exercise_sets(
    activity_id: PositiveIdentifier,
) -> dict[str, Any]:
    """Get normalized strength exercise sets, weights (kg), and volume summary.

    Accepts a positive numeric activity_id string or integer. Converts Garmin's
    gram weights to weight_kg, summarizes per-exercise active sets, reps, max
    weight, and total volume_kg, and strips empty raw velocity/ROM fields.
    Missing or bodyweight loads are null. This tool is read-only.
    """
    return _activity_provider().activity_exercise_sets(activity_id)


_forbid_unknown_tool_arguments("garmin_activity_exercise_sets")


@mcp.tool()
def garmin_update_activity_exercise_sets(
    activity_id: StrictStr,
    sets: list[ExerciseSetUpdateItem],
    confirmed: StrictBool = False,
) -> dict[str, Any]:
    """Preview or replace strength exercise sets on one completed activity.

    Because Garmin's exerciseSets endpoint replaces all sets for an activity,
    supply the full ordered list of active/rest sets using Garmin's validated
    exercise categories and names (look up via garmin_search_strength_exercises)
    with weights in kg. The default confirmed=false reads the current sets and
    returns a compact before/after comparison without modifying Garmin. Set
    confirmed=true only after reviewing the preview to issue a single PUT once.
    """
    if (
        not isinstance(activity_id, str)
        or not activity_id.isascii()
        or not activity_id.isdecimal()
        or activity_id.startswith("0")
        or len(activity_id) > 20
    ):
        raise InvalidActivityRequestError(
            "activity_id must be a positive numeric identifier"
        )
    try:
        validated_sets = validate_exercise_set_updates(sets)
    except StrengthDefinitionError as exc:
        raise InvalidActivityRequestError(str(exc)) from exc
    if not isinstance(confirmed, bool):
        raise InvalidActivityRequestError("confirmed must be a boolean")

    if confirmed:
        return _activity_provider().update_activity_exercise_sets(
            activity_id, validated_sets
        )

    current = _activity_provider().activity_exercise_sets(activity_id)
    proposed_payload = serialize_exercise_sets_update(activity_id, validated_sets)
    proposed = normalize_activity_exercise_sets(
        proposed_payload, activity_id=activity_id
    )
    return {
        "updated": False,
        "activity_id": activity_id,
        "current": {
            "total_set_count": current["total_set_count"],
            "active_set_count": current["active_set_count"],
            "rest_set_count": current["rest_set_count"],
            "total_reps": current["total_reps"],
            "total_volume_kg": current["total_volume_kg"],
            "exercises_performed": current["exercises_performed"],
        },
        "proposed": {
            "total_set_count": proposed["total_set_count"],
            "active_set_count": proposed["active_set_count"],
            "rest_set_count": proposed["rest_set_count"],
            "total_reps": proposed["total_reps"],
            "total_volume_kg": proposed["total_volume_kg"],
            "exercises_performed": proposed["exercises_performed"],
        },
        "message": (
            "Preview only: Garmin exercise sets were not modified. Call again "
            "with confirmed=true to replace all sets on this activity once."
        ),
    }


_forbid_unknown_tool_arguments("garmin_update_activity_exercise_sets")


@mcp.tool()
def garmin_running_activities_by_date(start_date: str, end_date: str) -> dict[str, Any]:
    """List normalized runs in an inclusive YYYY-MM-DD range of at most 120 days.

    Measurements use meters, seconds, seconds per kilometer, bpm, spm, kcal,
    watts, and meters of elevation gain. Missing fields are null. The Garmin
    endpoint is running-filtered and checked again after normalization. Read-only.
    """
    items = _activity_provider().running_activities_by_date(start_date, end_date)
    return {
        "start_date": start_date,
        "end_date": end_date,
        "inclusive": True,
        "count": len(items),
        "items": items,
    }


@mcp.tool()
def garmin_weekly_running_summary(start_date: str, end_date: str) -> dict[str, Any]:
    """Summarize runs by Monday-Sunday week for an inclusive range up to 120 days.

    Dates require strict YYYY-MM-DD. Totals use distance_m and duration_s;
    counts and coverage show missing measurements. A total is null when every
    activity lacks that measurement, while an empty week totals zero. Longest
    runs require supplied distance. No interpretation is added. Read-only.
    """
    items = _activity_provider().running_activities_by_date(start_date, end_date)
    return summarize_running_weeks(items, start_date, end_date)


@mcp.tool()
def garmin_compare_running_weeks(
    current_week_start: str, previous_week_start: str
) -> dict[str, Any]:
    """Compare two adjacent Monday-Sunday running weeks using YYYY-MM-DD starts.

    The previous start must be exactly seven days before the current start.
    Distance changes use meters and duration changes use seconds. Coverage
    flags expose partial totals caused by unavailable fields. Read-only.
    """
    try:
        current = date.fromisoformat(current_week_start)
        previous = date.fromisoformat(previous_week_start)
    except (TypeError, ValueError):
        current = previous = date.min
    if (
        current.isoformat() != current_week_start
        or previous.isoformat() != previous_week_start
        or current.weekday() != 0
        or previous.weekday() != 0
    ):
        raise InvalidActivityRequestError(
            "week starts must be valid YYYY-MM-DD Mondays"
        )
    if previous + timedelta(days=7) != current:
        raise InvalidActivityRequestError(
            "previous_week_start must be exactly seven days before current_week_start"
        )

    end_date = (current + timedelta(days=6)).isoformat()
    items = _activity_provider().running_activities_by_date(
        previous_week_start, end_date
    )
    weeks = summarize_running_weeks(items, previous_week_start, end_date)["weeks"]
    return compare_week_summaries(weeks[0], weeks[1])


@mcp.tool()
def garmin_compare_recent_long_runs(end_date: str, limit: int = 3) -> dict[str, Any]:
    """Compare the latest weekly longest run with up to 1-8 preceding candidates.

    The lookback covers the current partial week plus limit preceding calendar
    weeks and ends on strict YYYY-MM-DD end_date (at most 63 days for limit 8).
    A long run is the greatest supplied distance_m in a Monday-Sunday week;
    distance changes use meters and duration changes use seconds. Weeks without
    supplied distance have no candidate, and unavailable duration changes are
    null. This is factual and read-only.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 8:
        raise InvalidActivityRequestError("limit must be between 1 and 8")
    try:
        end = date.fromisoformat(end_date)
    except (TypeError, ValueError):
        end = date.min
    if end.isoformat() != end_date:
        raise InvalidActivityRequestError("end_date must use valid YYYY-MM-DD format")
    try:
        current_week_start = end - timedelta(days=end.weekday())
        start_date = (current_week_start - timedelta(days=limit * 7)).isoformat()
    except OverflowError as exc:
        raise InvalidActivityRequestError(
            "end_date is too early for the requested comparison range"
        ) from exc
    items = _activity_provider().running_activities_by_date(start_date, end_date)
    result = compare_recent_weekly_longest_runs(items, start_date, end_date, limit)
    return {
        "start_date": start_date,
        "end_date": end_date,
        "requested_preceding_limit": limit,
        **result,
    }


@mcp.tool()
def garmin_weekly_running_proposal(
    week_start: StrictStr, constraints: ProposalConstraints | None = None
) -> dict[str, Any]:
    """Propose running sessions for exactly one Monday-Sunday week, read-only.

    constraints is optional and accepts plan_type ('half_marathon' or
    'general_running'), optional Monday plan_start_date, available_dates,
    desired_sessions, maximum_sessions, preferred_long_run_date,
    maximum_weekly_distance_m, and Unicode user_note. Reads 28 preceding
    activity days, 7 preceding HRV days, configured running heart-rate zones,
    and scheduled workouts in the requested week through normalized providers.
    Preserves existing commitments and never creates, schedules, modifies,
    unschedules, deletes, or pushes.
    """
    monday, normalized = validate_proposal_request(week_start, constraints)
    return _weekly_proposal_service().propose(monday.isoformat(), normalized)


_forbid_unknown_tool_arguments("garmin_weekly_running_proposal")


@mcp.tool()
def garmin_preview_weekly_running_plan(
    week_start: StrictStr, constraints: ProposalConstraints | None = None
) -> dict[str, Any]:
    """Preview one approval-bound Monday-Sunday running plan, without writes.

    This reuses the normalized reads, optional constraints, and deterministic
    planner. It returns the exact proposed WorkoutDefinitions, aggregates,
    ordered intended writes, a deterministic fingerprint, and an opaque 60-minute
    approval token. It creates no workout and makes no calendar change.
    """
    monday, normalized = validate_proposal_request(week_start, constraints)
    return _weekly_scheduling_service().preview(monday.isoformat(), normalized)


_forbid_unknown_tool_arguments("garmin_preview_weekly_running_plan")


@mcp.tool()
def garmin_schedule_weekly_running_plan(
    approval_token: StrictStr,
    proposal_fingerprint: StrictStr,
    confirmed: StrictBool = False,
) -> dict[str, Any]:
    """Schedule one exact reviewed weekly proposal, at most once.

    The default confirmed=false is fully offline and performs no Garmin client,
    read, creation, scheduling, retry, rollback, cleanup, deletion, modification,
    unscheduling, cloning, or device-push call. confirmed=true consumes the
    expiring approval, strictly revalidates every cached WorkoutDefinition and
    aggregate, rereads only the normalized proposal-week calendar, and stops
    before writes if it changed. Sessions execute by approved date/order through
    the existing safe create-and-schedule boundary and stop after any failure or
    uncertain outcome.
    """
    return _weekly_scheduling_service().schedule(
        approval_token,
        proposal_fingerprint,
        confirmed=confirmed,
    )


_forbid_unknown_tool_arguments("garmin_schedule_weekly_running_plan")


@mcp.tool()
def garmin_workouts(
    start: StrictInt = 0, limit: StrictInt = 20, running_only: StrictBool = False
) -> dict[str, Any]:
    """List one read-only page of compact saved Garmin workout templates.

    start is a zero-based public offset; limit is 1-100. The provider translates
    this to Garmin's current My Workouts pagination and running_only sport filter,
    then defensively checks normalized sport types. Results use Garmin's updated-
    date-descending UI order. Duration uses seconds and distance uses meters;
    unavailable fields are null. Raw steps are discarded.
    """
    source_count, items = _workout_provider().saved_workouts(
        start=start, limit=limit, running_only=running_only
    )
    return {
        "start": start,
        "limit": limit,
        "running_only": running_only,
        "source_count": source_count,
        "count": len(items),
        "items": items,
    }


@mcp.tool()
def garmin_workout_detail(workout_id: PositiveIdentifier) -> dict[str, Any]:
    """Get one saved Garmin workout template with normalized structured steps.

    workout_id accepts a positive numeric Garmin identifier string or integer.
    Step durations use seconds or meters, heart-rate targets use bpm, and pace
    targets use seconds per kilometer. Raw Garmin DTO noise, account metadata,
    and URLs are discarded. This tool is read-only.
    """
    return _workout_provider().workout_detail(workout_id)


_forbid_unknown_tool_arguments("garmin_workout_detail")


@mcp.tool()
def garmin_scheduled_workouts(start_date: str, end_date: str) -> dict[str, Any]:
    """List past or future scheduled workouts in an inclusive range up to 62 days.

    Dates must be strict YYYY-MM-DD Garmin calendar dates. The provider fetches
    the intersecting Garmin calendar month(s), reads flat and embedded workout
    entries, discards non-workout items, and orders results by scheduled date
    and IDs. Dates are date-only: no timezone or instant is inferred.
    Duration uses seconds, distance uses meters,
    unavailable fields are null, and raw calendar/step payloads are discarded.
    This tool is read-only. Generic calendar duration/distance fields are not
    used because their units are unverified. Only workouts returned by Garmin's
    calendar endpoint are visible; saved templates alone are not a schedule.
    """
    items = _workout_provider().scheduled_workouts(start_date, end_date)
    return {
        "start_date": start_date,
        "end_date": end_date,
        "inclusive": True,
        "count": len(items),
        "items": items,
    }


@mcp.tool()
def garmin_preview_running_workout(
    definition: WorkoutDefinition,
) -> dict[str, Any]:
    """Validate and preview a structured running workout entirely offline.

    Public measurements use duration_s, distance_m, heart_rate_bpm, and
    pace_s_per_km fields. Supported executable steps are warmup, run, recovery,
    and cooldown; bounded repeat groups may nest up to two levels. This tool
    performs no Garmin client or network call, exposes no Garmin JSON payload,
    and does not upload, create, schedule, modify, or delete anything.
    """
    if not isinstance(definition, WorkoutDefinition):
        definition = WorkoutDefinition.model_validate(definition, strict=True)
    return preview_running_workout(definition)


@mcp.tool()
def garmin_create_running_workout(
    definition: WorkoutDefinition, confirmed: StrictBool = False
) -> dict[str, Any]:
    """Create exactly one validated running workout, without scheduling it.

    The definition uses the same strict schema and explicit units as
    garmin_preview_running_workout. The default confirmed=false performs no
    Garmin client or network call. Set confirmed=true only after reviewing the
    exact preview. A confirmed call uploads once, does not retry, and cannot
    schedule, modify, unschedule, delete, or push a workout to a device.
    """
    if not isinstance(definition, WorkoutDefinition):
        definition = WorkoutDefinition.model_validate(definition, strict=True)
    if not isinstance(confirmed, bool):
        raise InvalidWorkoutRequestError("confirmed must be a boolean")
    if not confirmed:
        aggregates = aggregate_workout(definition)
        return {
            "created": False,
            "workout_id": None,
            "name": definition.name,
            "sport_type": definition.sport_type,
            "total_duration_s": aggregates["total_duration_s"],
            "total_distance_m": aggregates["total_distance_m"],
            "scheduled": False,
            "message": (
                "Not created; preview the validated workout, then call again with "
                "confirmed=true to create exactly one unscheduled workout."
            ),
        }
    return _workout_provider().create_running_workout(definition)


def _combined_workout_preview(
    definition: WorkoutDefinition, scheduled_date: Any
) -> dict[str, Any]:
    scheduled_date = validate_workout_date(scheduled_date, name="scheduled_date")
    preview = preview_running_workout(definition)
    return {
        "definition": preview["definition"],
        "expanded_steps": preview["expanded_steps"],
        "aggregates": preview["aggregates"],
        "scheduled_date": scheduled_date,
        "created": False,
        "scheduled": False,
        "preview_only": True,
        "message": "Preview only: no Garmin workout or calendar change occurred.",
        "device_sync_warning": (
            "Garmin may later synchronize scheduled calendar state to connected "
            "devices; this server will not call a device-push method."
        ),
    }


@mcp.tool()
def garmin_preview_create_and_schedule_running_workout(
    definition: WorkoutDefinition, scheduled_date: StrictStr
) -> dict[str, Any]:
    """Preview one validated running-workout creation and date entirely offline.

    The definition uses the strict public WorkoutDefinition with explicit units,
    and scheduled_date must be exactly YYYY-MM-DD. The result shows normalized
    execution order and aggregates only. No Garmin client, network, creation,
    scheduling, calendar, cleanup, or device-push call is made.
    """
    if not isinstance(definition, WorkoutDefinition):
        definition = WorkoutDefinition.model_validate(definition, strict=True)
    return _combined_workout_preview(definition, scheduled_date)


_forbid_unknown_tool_arguments("garmin_preview_create_and_schedule_running_workout")


@mcp.tool()
def garmin_create_and_schedule_running_workout(
    definition: WorkoutDefinition,
    scheduled_date: StrictStr,
    confirmed: StrictBool = False,
) -> dict[str, Any]:
    """Create one new running workout and schedule only that new workout once.

    The default confirmed=false is fully offline. Set confirmed=true only after
    approving the exact preview. A confirmed call uploads exactly one serializer-
    produced workout, uses only its returned ID for an exact duplicate read, and
    schedules at most once. It never retries, rolls back, cleans up, unschedules,
    deletes, modifies, clones, or directly pushes to a device.
    """
    if not isinstance(definition, WorkoutDefinition):
        definition = WorkoutDefinition.model_validate(definition, strict=True)
    preview = _combined_workout_preview(definition, scheduled_date)
    if not isinstance(confirmed, bool):
        raise InvalidWorkoutRequestError("confirmed must be a boolean")
    if not confirmed:
        return preview
    return _workout_provider().create_and_schedule_running_workout(
        definition, scheduled_date
    )


_forbid_unknown_tool_arguments("garmin_create_and_schedule_running_workout")


@mcp.tool()
def garmin_search_strength_exercises(
    query: StrictStr = "",
    category: StrictStr | None = None,
    limit: StrictInt = 20,
) -> dict[str, Any]:
    """Search Garmin's offline catalog of 1,527 strength exercises and 47 categories.

    Returns exact Garmin category and exercise_name values required when
    creating structured strength workouts or updating activity exercise sets.
    Pass an empty query without a category to also inspect all 47 valid
    categories. Fully offline and read-only (no Garmin client or network call).
    """
    return search_strength_exercises(query, category=category, limit=limit)


_forbid_unknown_tool_arguments("garmin_search_strength_exercises")


@mcp.tool()
def garmin_preview_strength_workout(
    definition: StrengthWorkoutDefinition,
) -> dict[str, Any]:
    """Validate and preview a structured strength workout entirely offline.

    Supports warmup, exercise, rest, cooldown, and bounded repeat groups (sets
    blocks). Exercise steps validate category and optional exercise_name
    against Garmin's official catalog, accept reps/time/open durations, and
    express loads in weight_kg (serialized to Garmin grams internally).
    Performs no Garmin client, network, creation, or scheduling call.
    """
    if not isinstance(definition, StrengthWorkoutDefinition):
        definition = StrengthWorkoutDefinition.model_validate(definition, strict=True)
    return preview_strength_workout(definition)


_forbid_unknown_tool_arguments("garmin_preview_strength_workout")


@mcp.tool()
def garmin_create_strength_workout(
    definition: StrengthWorkoutDefinition, confirmed: StrictBool = False
) -> dict[str, Any]:
    """Create exactly one validated strength workout, without scheduling it.

    Uses the same strict StrengthWorkoutDefinition schema as
    garmin_preview_strength_workout. The default confirmed=false is fully
    offline and performs no Garmin client or network call. Set confirmed=true
    only after reviewing the exact preview to upload once without retries.
    """
    if not isinstance(definition, StrengthWorkoutDefinition):
        definition = StrengthWorkoutDefinition.model_validate(definition, strict=True)
    if not isinstance(confirmed, bool):
        raise InvalidWorkoutRequestError("confirmed must be a boolean")
    if not confirmed:
        aggregates = aggregate_strength_workout(definition)
        return {
            "created": False,
            "workout_id": None,
            "name": definition.name,
            "sport_type": definition.sport_type,
            "exercise_step_count": aggregates["exercise_step_count"],
            "rest_step_count": aggregates["rest_step_count"],
            "known_reps": aggregates["known_reps"],
            "known_duration_s": aggregates["known_duration_s"],
            "estimated_volume_kg": aggregates["estimated_volume_kg"],
            "scheduled": False,
            "message": (
                "Not created; preview the validated strength workout, then call "
                "again with confirmed=true to create exactly one unscheduled "
                "strength workout."
            ),
        }
    return _workout_provider().create_strength_workout(definition)


_forbid_unknown_tool_arguments("garmin_create_strength_workout")


def _combined_strength_workout_preview(
    definition: StrengthWorkoutDefinition, scheduled_date: Any
) -> dict[str, Any]:
    scheduled_date = validate_workout_date(scheduled_date, name="scheduled_date")
    preview = preview_strength_workout(definition)
    return {
        "definition": preview["definition"],
        "expanded_steps": preview["expanded_steps"],
        "aggregates": preview["aggregates"],
        "scheduled_date": scheduled_date,
        "created": False,
        "scheduled": False,
        "preview_only": True,
        "message": "Preview only: no Garmin workout or calendar change occurred.",
        "device_sync_warning": (
            "Garmin may later synchronize scheduled calendar state to connected "
            "devices; this server will not call a device-push method."
        ),
    }


@mcp.tool()
def garmin_preview_create_and_schedule_strength_workout(
    definition: StrengthWorkoutDefinition, scheduled_date: StrictStr
) -> dict[str, Any]:
    """Preview one validated strength-workout creation and date entirely offline.

    The definition uses the strict StrengthWorkoutDefinition schema with
    explicit weight_kg/duration_s/reps units, and scheduled_date must be
    strict YYYY-MM-DD. No Garmin client, network, creation, or calendar call
    is made.
    """
    if not isinstance(definition, StrengthWorkoutDefinition):
        definition = StrengthWorkoutDefinition.model_validate(definition, strict=True)
    return _combined_strength_workout_preview(definition, scheduled_date)


_forbid_unknown_tool_arguments("garmin_preview_create_and_schedule_strength_workout")


@mcp.tool()
def garmin_create_and_schedule_strength_workout(
    definition: StrengthWorkoutDefinition,
    scheduled_date: StrictStr,
    confirmed: StrictBool = False,
) -> dict[str, Any]:
    """Create one new strength workout and schedule only that workout once.

    The default confirmed=false is fully offline. Set confirmed=true only after
    approving the exact preview. A confirmed call uploads exactly one validated
    strength workout, uses only its returned ID for an exact duplicate read,
    and schedules at most once without retries, cleanup, or direct device push.
    """
    if not isinstance(definition, StrengthWorkoutDefinition):
        definition = StrengthWorkoutDefinition.model_validate(definition, strict=True)
    preview = _combined_strength_workout_preview(definition, scheduled_date)
    if not isinstance(confirmed, bool):
        raise InvalidWorkoutRequestError("confirmed must be a boolean")
    if not confirmed:
        return preview
    return _workout_provider().create_and_schedule_strength_workout(
        definition, scheduled_date
    )


_forbid_unknown_tool_arguments("garmin_create_and_schedule_strength_workout")


def _schedule_preview(workout_id: Any, scheduled_date: Any) -> dict[str, Any]:
    workout_id = validate_workout_identifier(workout_id, name="workout_id")
    scheduled_date = validate_workout_date(scheduled_date, name="scheduled_date")
    return {
        "scheduled": False,
        "already_scheduled": False,
        "scheduled_workout_id": None,
        "workout_id": workout_id,
        "scheduled_date": scheduled_date,
        "message": (
            "Preview only: no Garmin calendar change occurred. A confirmed "
            "schedule may later be synchronized by Garmin to connected devices; "
            "this server will not call a device-push method."
        ),
    }


@mcp.tool()
def garmin_preview_workout_schedule(
    workout_id: StrictStr, scheduled_date: StrictStr
) -> dict[str, Any]:
    """Preview scheduling one existing workout entirely offline.

    workout_id must be one positive numeric Garmin identifier and scheduled_date
    must be exactly YYYY-MM-DD. This tool validates the complete request without
    constructing a Garmin client and makes no network, calendar, workout, or
    device-push call.
    """
    return _schedule_preview(workout_id, scheduled_date)


_forbid_unknown_tool_arguments("garmin_preview_workout_schedule")


@mcp.tool()
def garmin_schedule_existing_workout(
    workout_id: StrictStr,
    scheduled_date: StrictStr,
    confirmed: StrictBool = False,
) -> dict[str, Any]:
    """Schedule exactly one existing workout after preview and confirmation.

    The default confirmed=false is an offline no-write path and directs the
    caller to garmin_preview_workout_schedule. A confirmed call first performs
    one normalized read-only duplicate check for the same workout and date. An
    exact duplicate is idempotent and causes no schedule call. Otherwise the
    provider invokes scheduling once, without create, upload, modify, delete,
    retry, rollback, or direct device push.
    """
    preview = _schedule_preview(workout_id, scheduled_date)
    if not isinstance(confirmed, bool):
        raise InvalidWorkoutRequestError("confirmed must be a boolean")
    if not confirmed:
        preview["message"] = (
            "Not scheduled: review garmin_preview_workout_schedule, then call "
            "again with confirmed=true. No Garmin client or calendar change "
            "occurred."
        )
        return preview
    return _workout_provider().schedule_existing_workout(workout_id, scheduled_date)


_forbid_unknown_tool_arguments("garmin_schedule_existing_workout")


@mcp.tool()
def garmin_unschedule_existing_workout(
    scheduled_workout_id: StrictStr, confirmed: StrictBool = False
) -> dict[str, Any]:
    """Preview or remove exactly one existing Garmin calendar assignment.

    The default confirmed=false uses Garmin's read-only scheduled-workout lookup
    to expose the exact normalized assignment and makes no write call. After
    reviewing that result, confirmed=true repeats the safe lookup and invokes
    unscheduling exactly once. It never deletes or modifies the underlying
    workout template and never retries, rolls back, or pushes to a device.
    """
    scheduled_workout_id = validate_workout_identifier(
        scheduled_workout_id, name="scheduled_workout_id"
    )
    if not isinstance(confirmed, bool):
        raise InvalidWorkoutRequestError("confirmed must be a boolean")
    if confirmed:
        return _workout_provider().unschedule_existing_workout(scheduled_workout_id)

    assignment = _workout_provider().scheduled_workout(scheduled_workout_id)
    return {
        "unscheduled": False,
        "scheduled_workout_id": scheduled_workout_id,
        "workout_id": assignment["workout_id"],
        "scheduled_date": assignment["scheduled_date"],
        "workout_deleted": False,
        "message": (
            "Preview only: no calendar assignment was removed. Call again with "
            "confirmed=true only after reviewing this exact assignment; the "
            "underlying workout template will not be deleted."
        ),
    }


_forbid_unknown_tool_arguments("garmin_unschedule_existing_workout")


@mcp.tool()
def garmin_reschedule_existing_workout(
    scheduled_workout_id: StrictStr,
    new_scheduled_date: StrictStr,
    confirmed: StrictBool = False,
) -> dict[str, Any]:
    """Preview or safely move one Garmin calendar assignment to a new date.

    The default confirmed=false reads the exact current assignment and checks
    whether the target date already has that workout without making any write.
    With confirmed=true, the server schedules the workout on new_scheduled_date
    first and removes the old assignment only after the new assignment succeeds,
    without modifying or deleting the underlying workout template.
    """
    scheduled_workout_id = validate_workout_identifier(
        scheduled_workout_id, name="scheduled_workout_id"
    )
    new_scheduled_date = validate_workout_date(
        new_scheduled_date, name="new_scheduled_date"
    )
    if not isinstance(confirmed, bool):
        raise InvalidWorkoutRequestError("confirmed must be a boolean")
    if confirmed:
        return _workout_provider().reschedule_existing_workout(
            scheduled_workout_id, new_scheduled_date
        )
    return _workout_provider().preview_reschedule_existing_workout(
        scheduled_workout_id, new_scheduled_date
    )


_forbid_unknown_tool_arguments("garmin_reschedule_existing_workout")


@mcp.tool()
def garmin_delete_workout(
    workout_id: StrictStr, confirmed: StrictBool = False
) -> dict[str, Any]:
    """Preview or permanently delete exactly one saved Garmin workout template.

    The default confirmed=false reads the normalized workout metadata without
    deleting anything. After reviewing the exact workout_id and name, call
    again with confirmed=true to permanently delete that single template once.
    """
    workout_id = validate_workout_identifier(workout_id, name="workout_id")
    if not isinstance(confirmed, bool):
        raise InvalidWorkoutRequestError("confirmed must be a boolean")
    if confirmed:
        return _workout_provider().delete_workout(workout_id)

    detail = _workout_provider().workout_detail(workout_id)
    return {
        "deleted": False,
        "workout_id": workout_id,
        "name": detail["name"],
        "sport_type": detail["sport_type"],
        "estimated_duration_s": detail["estimated_duration_s"],
        "estimated_distance_m": detail["estimated_distance_m"],
        "step_count": detail["step_count"],
        "message": (
            "Preview only: no workout template was deleted. Call again with "
            "confirmed=true only after reviewing this exact workout; deletion "
            "permanently removes the saved template from Garmin Connect."
        ),
    }


_forbid_unknown_tool_arguments("garmin_delete_workout")


def garmin_schedule_workout(workout_id: str, day: str) -> dict[str, Any]:
    """Legacy Python helper (not registered on MCP; use guarded tools instead)."""
    result = _call("schedule_workout", workout_id, day)
    summary = (
        _summarize_scheduled_workout(result)
        if isinstance(result, dict)
        else {"scheduled_workout_id": None, "date": day, "workout_id": workout_id}
    )
    summary["scheduled"] = True
    return summary


def garmin_create_scheduled_workout(
    workout_json: dict[str, Any] | list[Any] | str, day: str
) -> dict[str, Any]:
    """Legacy Python helper (not registered on MCP; use guarded tools instead)."""
    uploaded = _call("upload_workout", workout_json)
    workout_id = _find_first_key(uploaded, ("workoutId", "workout_id", "id"))
    if workout_id is None:
        raise ValueError("Garmin upload response did not include a workout ID")

    scheduled = _call("schedule_workout", workout_id, day)
    summary = (
        _summarize_scheduled_workout(scheduled)
        if isinstance(scheduled, dict)
        else {"scheduled_workout_id": None, "date": day, "workout_id": workout_id}
    )
    summary["uploaded_workout_id"] = workout_id
    summary["scheduled"] = True
    return summary


def garmin_unschedule_workout(scheduled_workout_id: str) -> dict[str, Any]:
    """Legacy Python helper (not registered on MCP; use guarded tools instead)."""
    _call("unschedule_workout", scheduled_workout_id)
    return {"unscheduled": True, "scheduled_workout_id": scheduled_workout_id}


def login_once(*, force: bool = False) -> dict[str, bool]:
    if force:
        client = _session_manager.get_client(
            force_login=True,
            allow_interactive_credentials=True,
        )
    elif _client is _default_client:
        client = _session_manager.get_client(allow_interactive_credentials=True)
    else:
        client = _client()
    ensure_session_ready(client)
    status = verify_persisted_session(client)
    if not status["renewable"]:
        print(
            "Warning: Garmin did not issue a refresh token; this session "
            "cannot auto-refresh after the access token expires.",
            file=sys.stderr,
        )
    return {"ok": status["ok"]}


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if args == ["login"]:
        login_once()
        print(f"Garmin login ok. Tokens stored in {_token_dir()}.")
        return
    if args == ["login", "--force"]:
        login_once(force=True)
        print(f"Garmin login ok. Tokens stored in {_token_dir()}.")
        return
    if args and args != ["serve"]:
        raise SystemExit("usage: garminconnect-mcp [serve|login] [--force]")
    mcp.run()


if __name__ == "__main__":
    main()
