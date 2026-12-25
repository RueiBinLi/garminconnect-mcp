from __future__ import annotations

from typing import Any

import pytest
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectNotFoundError,
    GarminConnectTooManyRequestsError,
)

from garminconnect_mcp.activities import MalformedActivityResponseError
from garminconnect_mcp.provider import (
    ActivityAuthenticationError,
    ActivityEndpointError,
    ActivityNotFoundError,
    GarminActivityProvider,
    InvalidActivityRequestError,
)


class SyntheticClient:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    def _result(self) -> Any:
        if self.error is not None:
            raise self.error
        return self.response

    def get_activities(
        self, start: int, limit: int, activitytype: str | None = None
    ) -> Any:
        self.calls.append(
            ("get_activities", (start, limit), {"activitytype": activitytype})
        )
        return self._result()

    def get_activity(self, activity_id: str) -> Any:
        self.calls.append(("get_activity", (activity_id,), {}))
        return self._result()

    def get_activity_weather(self, activity_id: str) -> Any:
        self.calls.append(("get_activity_weather", (activity_id,), {}))
        return self._result()

    def get_activity_splits(self, activity_id: str) -> Any:
        self.calls.append(("get_activity_splits", (activity_id,), {}))
        return self._result()

    def get_activity_typed_splits(self, activity_id: str) -> Any:
        self.calls.append(("get_activity_typed_splits", (activity_id,), {}))
        return self._result()

    def get_activity_exercise_sets(self, activity_id: str) -> Any:
        self.calls.append(("get_activity_exercise_sets", (activity_id,), {}))
        return self._result()

    def set_activity_exercise_sets(
        self, activity_id: str, payload: dict[str, Any]
    ) -> Any:
        self.calls.append(("set_activity_exercise_sets", (activity_id, payload), {}))
        return self._result()

    def get_activity_details(
        self, activity_id: str, maxchart: int = 2000, maxpoly: int = 4000
    ) -> Any:
        self.calls.append(
            (
                "get_activity_details",
                (activity_id,),
                {"maxchart": maxchart, "maxpoly": maxpoly},
            )
        )
        return self._result()

    def get_activities_by_date(
        self,
        startdate: str,
        enddate: str | None = None,
        activitytype: str | None = None,
        sortorder: str | None = None,
    ) -> Any:
        self.calls.append(
            (
                "get_activities_by_date",
                (startdate, enddate),
                {"activitytype": activitytype, "sortorder": sortorder},
            )
        )
        return self._result()


def provider(client: SyntheticClient) -> GarminActivityProvider:
    return GarminActivityProvider(lambda: client)


def test_recent_activities_has_bounded_pagination() -> None:
    client = SyntheticClient(response=[])

    assert (
        provider(client).recent_activities(start=10, limit=100, running_only=False)
        == []
    )
    assert client.calls == [("get_activities", (10, 100), {"activitytype": None})]

    for start, limit in [(-1, 5), (0, 0), (0, 101)]:
        with pytest.raises(InvalidActivityRequestError):
            provider(client).recent_activities(
                start=start, limit=limit, running_only=False
            )

    with pytest.raises(InvalidActivityRequestError, match="running_only"):
        provider(client).recent_activities(
            start=0,
            limit=5,
            running_only="yes",  # type: ignore[arg-type]
        )


def test_recent_activities_filters_running_at_endpoint_and_boundary() -> None:
    client = SyntheticClient(
        response=[
            {"activityId": 9000000010, "activityType": {"typeKey": "running"}},
            {"activityId": 9000000011, "activityType": {"typeKey": "cycling"}},
        ]
    )

    result = provider(client).recent_activities(start=0, limit=5, running_only=True)

    assert [activity["activity_id"] for activity in result] == ["9000000010"]
    assert client.calls == [("get_activities", (0, 5), {"activitytype": "running"})]


def test_activity_retrieves_one_normalized_summary() -> None:
    client = SyntheticClient(
        response={
            "activityId": 9000000012,
            "activityName": "Synthetic Easy Run",
            "activityTypeDTO": {"typeKey": "running"},
            "summaryDTO": {"distance": 6000, "duration": 1800},
        }
    )

    result = provider(client).activity(" 9000000012 ")

    assert result["activity_id"] == "9000000012"
    assert result["distance_m"] == 6000.0
    assert client.calls == [("get_activity", ("9000000012",), {})]


def test_activity_splits_returns_only_normalized_recorded_laps() -> None:
    client = SyntheticClient(
        response={
            "activityId": 9000000017,
            "lapDTOs": [
                {
                    "lapIndex": 1,
                    "distance": 1000,
                    "averageMovingSpeed": 3.2,
                    "private": "discarded",
                }
            ],
        }
    )

    result = provider(client).activity_splits(" 9000000017 ")

    assert result["activity_id"] == "9000000017"
    assert result["split_type"] == "lap"
    assert result["splits"][0]["distance_m"] == 1000.0
    assert "private" not in result["splits"][0]
    assert client.calls == [("get_activity_splits", ("9000000017",), {})]


def test_activity_temperature_uses_bounded_descriptor_resolved_details() -> None:
    client = SyntheticClient(
        response={
            "metricDescriptors": [{"key": "directAirTemperature", "metricsIndex": 1}],
            "activityDetailMetrics": [
                {"metrics": ["ignored", 20]},
                {"metrics": ["ignored", 22]},
            ],
        }
    )

    result = provider(client).activity_temperature(" 9000000019 ")

    assert result["average_temperature_c"] == 21.0
    assert result["sample_count"] == 2
    assert client.calls == [
        (
            "get_activity_details",
            ("9000000019",),
            {"maxchart": 10000, "maxpoly": 0},
        )
    ]


def test_activity_weather_returns_only_normalized_station_observation() -> None:
    client = SyntheticClient(
        response={
            "issueDate": "2030-04-12T06:15:00+08:00",
            "temp": 24,
            "weatherStationDTO": {
                "name": "Synthetic Hidden Station",
                "timezone": "Asia/Example",
            },
            "latitude": 1.0,
            "longitude": 2.0,
        }
    )

    result = provider(client).activity_weather("9000000020")

    assert result["temperature_f"] == 24.0
    assert result["temperature_c"] == -4.4
    assert result["temperature_units_verified"] is True
    assert result["wind_units_verified"] is False
    assert result["weather_station_present"] is True
    assert result["weather_station_timezone"] == "Asia/Example"
    assert "weather_station_name" not in result
    assert client.calls == [("get_activity_weather", ("9000000020",), {})]


def test_activity_read_methods_accept_positive_integer_ids() -> None:
    client = SyntheticClient(
        response={"activityId": 9000000025, "activityType": {"typeKey": "running"}}
    )
    result = provider(client).activity(9000000025)  # type: ignore[arg-type]
    assert result["activity_id"] == "9000000025"
    assert client.calls == [("get_activity", ("9000000025",), {})]

    for invalid in (True, False, 0, -5):
        with pytest.raises(InvalidActivityRequestError):
            provider(client).activity(invalid)  # type: ignore[arg-type]


@pytest.mark.parametrize("mode", ["kilometers", "mile", "LAPS", ""])
def test_activity_splits_rejects_unsupported_mode_before_call(mode: str) -> None:
    client = SyntheticClient(response={"lapDTOs": []})

    with pytest.raises(InvalidActivityRequestError, match="mode"):
        provider(client).activity_splits("9000000017", mode=mode)

    assert client.calls == []


@pytest.mark.parametrize("activity_id", ["", "abc", "0", "-1"])
def test_activity_rejects_invalid_identifier(activity_id: str) -> None:
    with pytest.raises(InvalidActivityRequestError, match="positive numeric"):
        provider(SyntheticClient()).activity(activity_id)


@pytest.mark.parametrize("method", ["activity_temperature", "activity_weather"])
@pytest.mark.parametrize("activity_id", ["", "abc", "0", "-1"])
def test_environment_tools_reject_invalid_identifier_before_call(
    method: str, activity_id: str
) -> None:
    client = SyntheticClient()

    with pytest.raises(InvalidActivityRequestError, match="positive numeric"):
        getattr(provider(client), method)(activity_id)

    assert client.calls == []


@pytest.mark.parametrize(
    ("upstream_error", "expected_error", "message"),
    [
        (
            GarminConnectAuthenticationError("private upstream text"),
            ActivityAuthenticationError,
            "authentication failed",
        ),
        (
            GarminConnectConnectionError("private upstream text"),
            ActivityEndpointError,
            "endpoint failed",
        ),
        (
            GarminConnectTooManyRequestsError("private upstream text"),
            ActivityEndpointError,
            "rate limit",
        ),
    ],
)
def test_activity_weather_maps_upstream_failures_safely(
    upstream_error: Exception,
    expected_error: type[Exception],
    message: str,
) -> None:
    with pytest.raises(expected_error, match=message) as raised:
        provider(SyntheticClient(error=upstream_error)).activity_weather("9000000021")

    assert "private upstream text" not in str(raised.value)


@pytest.mark.parametrize(
    ("upstream_error", "expected_error", "message"),
    [
        (
            GarminConnectAuthenticationError("private upstream text"),
            ActivityAuthenticationError,
            "authentication failed",
        ),
        (
            GarminConnectConnectionError("private upstream text"),
            ActivityEndpointError,
            "endpoint failed",
        ),
        (
            GarminConnectTooManyRequestsError("private upstream text"),
            ActivityEndpointError,
            "rate limit",
        ),
    ],
)
def test_provider_maps_upstream_failures_to_safe_errors(
    upstream_error: Exception,
    expected_error: type[Exception],
    message: str,
) -> None:
    with pytest.raises(expected_error, match=message) as raised:
        provider(SyntheticClient(error=upstream_error)).recent_activities(
            start=0, limit=5, running_only=False
        )

    assert "private upstream text" not in str(raised.value)


def test_provider_maps_unknown_activity() -> None:
    client = SyntheticClient(error=GarminConnectNotFoundError("private upstream text"))

    with pytest.raises(ActivityNotFoundError, match="was not found") as raised:
        provider(client).activity("9000000013")

    assert "private upstream text" not in str(raised.value)


def test_provider_preserves_malformed_response_category() -> None:
    with pytest.raises(MalformedActivityResponseError):
        provider(SyntheticClient(response={"unexpected": "shape"})).recent_activities(
            start=0, limit=5, running_only=False
        )


def test_running_activities_by_date_uses_bounded_filtered_endpoint() -> None:
    client = SyntheticClient(
        response=[
            {
                "activityId": 9000000014,
                "startTimeLocal": "2030-04-01 06:00:00",
                "activityType": {"typeKey": "running"},
            },
            {
                "activityId": 9000000015,
                "startTimeLocal": "2030-04-02 06:00:00",
                "activityType": {"typeKey": "cycling"},
            },
            {
                "activityId": 9000000016,
                "startTimeLocal": "2030-05-13 06:00:00",
                "activityType": {"typeKey": "running"},
            },
        ]
    )

    result = provider(client).running_activities_by_date("2030-04-01", "2030-05-12")

    assert [item["activity_id"] for item in result] == ["9000000014"]
    assert client.calls == [
        (
            "get_activities_by_date",
            ("2030-04-01", "2030-05-12"),
            {"activitytype": "running", "sortorder": "asc"},
        )
    ]


@pytest.mark.parametrize(
    ("start_date", "end_date"),
    [
        ("2030-4-01", "2030-04-02"),
        ("2030-02-30", "2030-04-02"),
        ("2030-04-02", "2030-04-01"),
        ("2030-04-01", "2030-07-30"),
    ],
)
def test_running_activities_by_date_rejects_invalid_ranges(
    start_date: str, end_date: str
) -> None:
    client = SyntheticClient(response=[])

    with pytest.raises(InvalidActivityRequestError):
        provider(client).running_activities_by_date(start_date, end_date)

    assert client.calls == []


def test_running_activities_by_date_allows_up_to_120_days() -> None:
    client = SyntheticClient(response=[])
    assert provider(client).running_activities_by_date("2030-04-01", "2030-07-29") == []
    assert len(client.calls) == 1


def test_aerobic_drift_uses_bounded_details_and_read_only_evidence() -> None:
    class DriftClient(SyntheticClient):
        def get_activity_details(
            self, activity_id: str, maxchart: int = 2000, maxpoly: int = 4000
        ) -> Any:
            self.calls.append(
                (
                    "get_activity_details",
                    (activity_id,),
                    {"maxchart": maxchart, "maxpoly": maxpoly},
                )
            )
            return {
                "metricDescriptors": [
                    {"key": key, "metricsIndex": index}
                    for index, key in enumerate(
                        (
                            "directTimestamp",
                            "sumDistance",
                            "directSpeed",
                            "directHeartRate",
                        )
                    )
                ],
                "activityDetailMetrics": [
                    {"metrics": [index * 60, index * 180, 3.0, 150.0]}
                    for index in range(21)
                ],
            }

        def get_activity_splits(self, activity_id: str) -> Any:
            self.calls.append(("get_activity_splits", (activity_id,), {}))
            return {"activityId": activity_id, "lapDTOs": []}

        def get_activity_typed_splits(self, activity_id: str) -> Any:
            self.calls.append(("get_activity_typed_splits", (activity_id,), {}))
            return {"activityId": activity_id, "splits": []}

    client = DriftClient()

    result = provider(client).aerobic_drift("9000000018")

    assert result["activity_id"] == "9000000018"
    assert result["aerobic_decoupling_pct"] == pytest.approx(0)
    assert client.calls == [
        (
            "get_activity_details",
            ("9000000018",),
            {"maxchart": 1000, "maxpoly": 0},
        ),
        ("get_activity_splits", ("9000000018",), {}),
        ("get_activity_typed_splits", ("9000000018",), {}),
    ]


def test_activities_by_date_supports_strength_and_all_sports() -> None:
    client = SyntheticClient(
        response=[
            {
                "activityId": 9000000101,
                "startTimeLocal": "2030-04-02 07:00:00",
                "activityType": {"typeKey": "strength_training"},
                "activityName": "Push",
                "duration": 3000,
                "totalSets": 15,
                "activeSets": 15,
                "totalReps": 120,
            },
            {
                "activityId": 9000000102,
                "startTimeLocal": "2030-04-03 07:00:00",
                "activityType": {"typeKey": "indoor_cardio"},
                "activityName": "Cardio",
                "duration": 1800,
            },
        ]
    )

    strength = provider(client).activities_by_date(
        "2030-04-01", "2030-04-10", activity_type="strength_training"
    )
    assert [item["activity_id"] for item in strength] == ["9000000101"]
    assert strength[0]["total_reps"] == 120
    assert client.calls == [
        (
            "get_activities_by_date",
            ("2030-04-01", "2030-04-10"),
            {"activitytype": "fitness_equipment", "sortorder": "asc"},
        )
    ]

    all_items = provider(client).activities_by_date("2030-04-01", "2030-04-10")
    assert len(all_items) == 2
    assert client.calls[-1][2]["activitytype"] is None

    with pytest.raises(InvalidActivityRequestError):
        provider(client).activities_by_date(
            "2030-04-01", "2030-04-10", activity_type="   "
        )
    with pytest.raises(InvalidActivityRequestError):
        provider(client).activities_by_date("2030-04-01", "2030-07-30")


def test_activity_exercise_sets_reads_and_normalizes_grams_to_kg() -> None:
    client = SyntheticClient(
        response={
            "activityId": 9000000201,
            "exerciseSets": [
                {
                    "messageIndex": 0,
                    "setType": "ACTIVE",
                    "duration": 35.0,
                    "repetitionCount": 8,
                    "weight": 50000.0,
                    "exercises": [
                        {
                            "category": "BENCH_PRESS",
                            "name": "BARBELL_BENCH_PRESS",
                            "probability": 100.0,
                        }
                    ],
                }
            ],
        }
    )

    result = provider(client).activity_exercise_sets(9000000201)
    assert result["activity_id"] == "9000000201"
    assert result["total_volume_kg"] == 400.0
    assert client.calls == [("get_activity_exercise_sets", ("9000000201",), {})]

    not_found_client = SyntheticClient(error=GarminConnectNotFoundError("private"))
    with pytest.raises(ActivityNotFoundError):
        provider(not_found_client).activity_exercise_sets("9000000201")


def test_update_activity_exercise_sets_verifies_then_puts_once_and_blocks_replay() -> (
    None
):
    from garminconnect_mcp.strength import ExerciseSetUpdateItem

    class ExerciseSetsUpdateClient:
        def __init__(self) -> None:
            self.calls: list[tuple[str, tuple[object, ...]]] = []

        def get_activity_exercise_sets(self, activity_id: str) -> dict[str, object]:
            self.calls.append(("get_activity_exercise_sets", (activity_id,)))
            return {
                "activityId": int(activity_id),
                "exerciseSets": [
                    {
                        "messageIndex": 0,
                        "setType": "ACTIVE",
                        "repetitionCount": 5,
                        "weight": 40000.0,
                        "exercises": [
                            {
                                "category": "PUSH_UP",
                                "name": "PUSH_UP",
                                "probability": 50,
                            }
                        ],
                    }
                ],
            }

        def set_activity_exercise_sets(
            self, activity_id: str, payload: dict[str, Any]
        ) -> dict[str, object]:
            self.calls.append(("set_activity_exercise_sets", (activity_id, payload)))
            return payload

    sets = [
        ExerciseSetUpdateItem.model_validate(
            {
                "set_type": "active",
                "category": "BENCH_PRESS",
                "exercise_name": "BARBELL_BENCH_PRESS",
                "repetition_count": 8,
                "weight_kg": 60.0,
                "duration_s": 35.0,
            },
            strict=True,
        )
    ]

    client = ExerciseSetsUpdateClient()
    result = GarminActivityProvider(
        lambda: client  # type: ignore[arg-type]
    ).update_activity_exercise_sets("9000000201", sets)

    assert result["updated"] is True
    assert result["previous_total_reps"] == 5
    assert result["total_reps"] == 8
    assert result["total_volume_kg"] == 480.0
    assert [c[0] for c in client.calls] == [
        "get_activity_exercise_sets",
        "set_activity_exercise_sets",
    ]

    # Single-attempt replay guard check
    class ReplayTransport:
        def __init__(self) -> None:
            self.http_attempts = 0
            self.refreshes = 0

        def _refresh_session(self) -> None:
            self.refreshes += 1

    class ReplayPutClient(ExerciseSetsUpdateClient):
        def __init__(self) -> None:
            super().__init__()
            self.client = ReplayTransport()

        def set_activity_exercise_sets(
            self, activity_id: str, payload: dict[str, Any]
        ) -> dict[str, object]:
            self.client.http_attempts += 1
            self.client._refresh_session()
            self.client.http_attempts += 1
            return {}

    replay_client = ReplayPutClient()
    with pytest.raises(ActivityAuthenticationError, match="authentication failed"):
        GarminActivityProvider(
            lambda: replay_client  # type: ignore[arg-type]
        ).update_activity_exercise_sets("9000000201", sets)
    assert replay_client.client.http_attempts == 1
    assert replay_client.client.refreshes == 0
