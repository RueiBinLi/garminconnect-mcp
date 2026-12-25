from __future__ import annotations

from typing import Any

import pytest
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

from garminconnect_mcp.provider import (
    GarminRecoveryProvider,
    InvalidRecoveryRequestError,
    RecoveryAuthenticationError,
    RecoveryEndpointError,
)
from garminconnect_mcp.recovery import MalformedRecoveryResponseError


class SyntheticRecoveryClient:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    def _result(self, name: str, *args: object) -> Any:
        self.calls.append((name, args))
        if self.error is not None:
            raise self.error
        return self.response

    def get_stats(self, day: str) -> Any:
        return self._result("get_stats", day)

    def get_heart_rates(self, day: str) -> Any:
        return self._result("get_heart_rates", day)

    def get_sleep_data(self, day: str) -> Any:
        return self._result("get_sleep_data", day)

    def get_hrv_data(self, day: str) -> Any:
        return self._result("get_hrv_data", day)

    def get_hrv_data_range(self, start: str, end: str) -> Any:
        return self._result("get_hrv_data_range", start, end)

    def get_body_battery(self, day: str, end: str | None = None) -> Any:
        return self._result("get_body_battery", day, end)

    def get_stress_data(self, day: str) -> Any:
        return self._result("get_stress_data", day)

    def get_training_readiness(self, day: str) -> Any:
        return self._result("get_training_readiness", day)

    def get_training_status(self, day: str) -> Any:
        return self._result("get_training_status", day)


def provider(client: SyntheticRecoveryClient) -> GarminRecoveryProvider:
    return GarminRecoveryProvider(lambda: client)


def test_recovery_provider_dispatches_each_read_only_endpoint() -> None:
    cases = [
        ("daily_statistics", {"calendarDate": "2030-04-12"}, "get_stats"),
        ("heart_rate", {"calendarDate": "2030-04-12"}, "get_heart_rates"),
        ("sleep", {"dailySleepDTO": None}, "get_sleep_data"),
        ("hrv", {"hrvSummary": None}, "get_hrv_data"),
        ("body_battery", [], "get_body_battery"),
        ("stress", {"calendarDate": "2030-04-12"}, "get_stress_data"),
        ("training_readiness", [], "get_training_readiness"),
        (
            "training_status",
            {"mostRecentTrainingStatus": None},
            "get_training_status",
        ),
    ]
    for method_name, response, endpoint in cases:
        client = SyntheticRecoveryClient(response=response)
        result = getattr(provider(client), method_name)("2030-04-12")
        assert result["date"] == "2030-04-12"
        expected_args = (
            ("2030-04-12", None) if endpoint == "get_body_battery" else ("2030-04-12",)
        )
        assert client.calls == [(endpoint, expected_args)]


@pytest.mark.parametrize("invalid", ["", "2030-4-12", "2030-02-30", "tomorrow"])
def test_recovery_provider_rejects_invalid_dates_before_call(invalid: str) -> None:
    client = SyntheticRecoveryClient()
    with pytest.raises(InvalidRecoveryRequestError):
        provider(client).daily_statistics(invalid)
    assert client.calls == []


def test_hrv_range_is_inclusive_ordered_and_bounded() -> None:
    client = SyntheticRecoveryClient(response={"hrvSummaries": []})
    assert provider(client).hrv_range("2030-04-01", "2030-05-01") == []
    assert client.calls == [("get_hrv_data_range", ("2030-04-01", "2030-05-01"))]

    for start, end in [
        ("2030-04-15", "2030-04-14"),
        ("2030-04-01", "2030-05-02"),
    ]:
        with pytest.raises(InvalidRecoveryRequestError):
            provider(SyntheticRecoveryClient()).hrv_range(start, end)


@pytest.mark.parametrize(
    ("upstream_error", "expected_error", "message"),
    [
        (
            GarminConnectAuthenticationError("private upstream text"),
            RecoveryAuthenticationError,
            "authentication failed",
        ),
        (
            GarminConnectConnectionError("private upstream text"),
            RecoveryEndpointError,
            "endpoint failed",
        ),
        (
            GarminConnectTooManyRequestsError("private upstream text"),
            RecoveryEndpointError,
            "rate limit",
        ),
    ],
)
def test_recovery_provider_maps_upstream_failures_to_safe_errors(
    upstream_error: Exception,
    expected_error: type[Exception],
    message: str,
) -> None:
    with pytest.raises(expected_error, match=message) as raised:
        provider(SyntheticRecoveryClient(error=upstream_error)).heart_rate("2030-04-12")
    assert "private upstream text" not in str(raised.value)


def test_recovery_provider_preserves_malformed_response_category() -> None:
    with pytest.raises(MalformedRecoveryResponseError):
        provider(SyntheticRecoveryClient(response={"unexpected": 1})).stress(
            "2030-04-12"
        )


def test_recovery_summary_combines_range_and_daily_endpoints_with_coverage() -> None:
    class MultiDayRecoveryClient(SyntheticRecoveryClient):
        def get_hrv_data_range(self, start: str, end: str) -> Any:
            self.calls.append(("get_hrv_data_range", (start, end)))
            return {
                "hrvSummaries": [
                    {
                        "calendarDate": "2030-04-01",
                        "weeklyAvg": 55,
                        "lastNightAvg": 58,
                        "lastNight5MinHigh": 72,
                        "status": "BALANCED",
                    }
                ]
            }

        def get_body_battery(self, day: str, end: str | None = None) -> Any:
            self.calls.append(("get_body_battery", (day, end)))
            return [
                {
                    "date": "2030-04-01",
                    "charged": 60,
                    "drained": 45,
                    "bodyBatteryValuesArray": [[1, 80], [2, 35], [3, 50]],
                }
            ]

        def get_stats(self, day: str) -> Any:
            self.calls.append(("get_stats", (day,)))
            if day == "2030-04-01":
                return {
                    "calendarDate": day,
                    "totalSteps": 9000,
                    "restingHeartRate": 48,
                    "minHeartRate": 44,
                    "maxHeartRate": 140,
                    "averageStressLevel": 24,
                    "maxStressLevel": 68,
                }
            return {
                "calendarDate": day,
                "bodyBatteryHighestValue": 75,
                "bodyBatteryLowestValue": 30,
            }

        def get_sleep_data(self, day: str) -> Any:
            self.calls.append(("get_sleep_data", (day,)))
            if day == "2030-04-01":
                return {
                    "dailySleepDTO": {
                        "sleepTimeSeconds": 27000,
                        "deepSleepSeconds": 5400,
                        "lightSleepSeconds": 16200,
                        "remSleepSeconds": 5400,
                        "awakeSleepSeconds": 600,
                        "sleepScores": {
                            "overall": {"value": 84, "qualifierKey": "GOOD"}
                        },
                    }
                }
            return {"dailySleepDTO": None}

    client = MultiDayRecoveryClient()
    result = provider(client).recovery_summary("2030-04-01", "2030-04-02")

    assert result["start_date"] == "2030-04-01"
    assert result["end_date"] == "2030-04-02"
    assert result["inclusive"] is True
    assert result["day_count"] == 2
    assert result["coverage"] == {
        "sleep_available_days": 1,
        "hrv_available_days": 1,
        "resting_heart_rate_available_days": 1,
        "body_battery_available_days": 2,
        "stress_available_days": 1,
    }
    first, second = result["days"]
    assert first["resting_heart_rate_bpm"] == 48.0
    assert first["total_sleep_duration_s"] == 27000.0
    assert first["sleep_score"] == 84.0
    assert first["hrv_last_night_average_ms"] == 58.0
    assert first["body_battery_highest_native"] == 80.0
    assert first["body_battery_latest_native"] == 50.0
    assert first["average_stress_native"] == 24.0
    assert second["hrv_last_night_average_ms"] is None
    assert second["total_sleep_duration_s"] is None
    assert second["body_battery_highest_native"] == 75.0
    assert second["body_battery_latest_native"] is None
    assert client.calls == [
        ("get_hrv_data_range", ("2030-04-01", "2030-04-02")),
        ("get_body_battery", ("2030-04-01", "2030-04-02")),
        ("get_stats", ("2030-04-01",)),
        ("get_sleep_data", ("2030-04-01",)),
        ("get_stats", ("2030-04-02",)),
        ("get_sleep_data", ("2030-04-02",)),
    ]


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2030-04-15", "2030-04-14"),
        ("2030-04-01", "2030-04-15"),
        ("2030-4-01", "2030-04-02"),
    ],
)
def test_recovery_summary_rejects_invalid_ranges_before_call(
    start: str, end: str
) -> None:
    client = SyntheticRecoveryClient()
    with pytest.raises(InvalidRecoveryRequestError):
        provider(client).recovery_summary(start, end)
    assert client.calls == []


def test_body_composition_provider_validates_bounds_and_normalizes() -> None:
    class BodyCompClient(SyntheticRecoveryClient):
        def get_body_composition(
            self, startdate: str, enddate: str | None = None
        ) -> Any:
            self.calls.append(("get_body_composition", (startdate, enddate)))
            return {
                "dateWeightList": [
                    {
                        "calendarDate": "2030-04-02",
                        "weight": 70000.0,
                        "bodyFat": 14.5,
                    }
                ],
                "totalAverage": {"weight": 70000.0, "bodyFat": 14.5},
            }

    client = BodyCompClient()
    result = provider(client).body_composition("2030-04-01", "2030-07-29")
    assert result["entry_count"] == 1
    assert result["entries"][0]["weight_kg"] == 70.0
    assert client.calls == [("get_body_composition", ("2030-04-01", "2030-07-29"))]

    with pytest.raises(InvalidRecoveryRequestError):
        provider(client).body_composition("2030-04-01", "2030-07-30")
    assert len(client.calls) == 1
