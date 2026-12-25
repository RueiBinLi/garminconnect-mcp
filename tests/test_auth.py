from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest
import requests
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

from garminconnect_mcp import auth, server
from garminconnect_mcp.provider import (
    ActivityAuthenticationError,
    GarminActivityProvider,
)


def _write_tokens(
    token_dir: Path,
    *,
    di_token: str | None = "token-1",
    di_refresh_token: str | None = "refresh-1",
    di_client_id: str | None = "GARMIN_CLIENT",
) -> Path:
    token_dir.mkdir(parents=True, exist_ok=True)
    path = token_dir / "garmin_tokens.json"
    path.write_text(
        json.dumps(
            {
                "di_token": di_token,
                "di_refresh_token": di_refresh_token,
                "di_client_id": di_client_id,
            }
        ),
        encoding="utf-8",
    )
    return path


class FakeTransport:
    def __init__(
        self,
        *,
        expires_soon_tokens: set[str] | None = None,
        refresh_handler: Any = None,
    ) -> None:
        self.di_token: str | None = None
        self.di_refresh_token: str | None = None
        self.di_client_id: str | None = None
        self.jwt_web: str | None = None
        self._tokenstore_path: str | None = None
        self._token_lock = threading.RLock()
        self._expires_soon_tokens = (
            set() if expires_soon_tokens is None else set(expires_soon_tokens)
        )
        self._refresh_handler = refresh_handler
        self.refresh_calls: list[str | None] = []
        self.dump_calls: list[str] = []

    @property
    def is_authenticated(self) -> bool:
        return bool(self.di_token or self.jwt_web)

    def _token_expires_soon(self) -> bool:
        return bool(self.di_token and self.di_token in self._expires_soon_tokens)

    def _refresh_di_token(self) -> None:
        self.refresh_calls.append(self.di_refresh_token)
        if self._refresh_handler is not None:
            self._refresh_handler(self)
            return
        self.di_token = f"refreshed-from-{self.di_refresh_token}"
        self.di_refresh_token = f"next-{self.di_refresh_token}"

    def _refresh_session(self) -> None:
        self._refresh_di_token()
        if self._tokenstore_path:
            self.dump(self._tokenstore_path)

    def load(self, path: str) -> None:
        self._tokenstore_path = path
        data = json.loads((Path(path) / "garmin_tokens.json").read_text())
        self.di_token = data.get("di_token")
        self.di_refresh_token = data.get("di_refresh_token")
        self.di_client_id = data.get("di_client_id")
        if not self.is_authenticated:
            raise GarminConnectConnectionError("Missing tokens")

    def dump(self, path: str) -> None:
        self.dump_calls.append(path)
        _write_tokens(
            Path(path),
            di_token=self.di_token,
            di_refresh_token=self.di_refresh_token,
            di_client_id=self.di_client_id,
        )


class FakeGarmin:
    def __init__(
        self,
        email: str | None = None,
        password: str | None = None,
        prompt_mfa: Any = None,
        *,
        transport: FakeTransport | None = None,
        login_handler: Any = None,
    ) -> None:
        self.email = email
        self.password = password
        self.prompt_mfa = prompt_mfa
        self.client = transport or FakeTransport()
        self._login_handler = login_handler
        self.login_calls: list[str | None] = []

    def login(self, tokenstore: str | None = None) -> tuple[None, None]:
        self.login_calls.append(tokenstore)
        if self._login_handler is not None:
            self._login_handler(self, tokenstore)
            return None, None
        if tokenstore is not None:
            self.client.load(tokenstore)
            if self.client.di_refresh_token and self.client._token_expires_soon():
                self.client._refresh_session()
            return None, None
        if not self.email or not self.password:
            raise GarminConnectAuthenticationError("Username and password are required")
        self.client.di_token = "fresh-credential-token"
        self.client.di_refresh_token = "fresh-credential-refresh"
        self.client.di_client_id = "GARMIN_CLIENT"
        return None, None


def _manager(
    tmp_path: Path,
    factory: Any,
    *,
    mfa_code: Any = lambda: "000000",
) -> auth.GarminSessionManager:
    env_file = tmp_path / ".env"
    token_dir = tmp_path / "tokens"
    return auth.GarminSessionManager(
        env_path=lambda: env_file,
        token_dir=lambda: str(token_dir),
        mfa_code=mfa_code,
        garmin_factory=factory,
        sleep=lambda _seconds: None,
        refresh_retry_attempts=2,
        refresh_retry_delay_s=0.0,
    )


def test_session_manager_hot_reloads_updated_disk_tokens_without_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GARMIN_EMAIL", raising=False)
    monkeypatch.delenv("GARMIN_PASSWORD", raising=False)
    token_dir = tmp_path / "tokens"
    token_file = _write_tokens(token_dir, di_token="t1", di_refresh_token="r1")

    created: list[FakeGarmin] = []

    def factory(email: str | None, password: str | None, prompt_mfa: Any) -> FakeGarmin:
        instance = FakeGarmin(email, password, prompt_mfa)
        created.append(instance)
        return instance

    manager = _manager(tmp_path, factory)
    client = manager.get_client()
    assert len(created) == 1
    assert client.client.di_token == "t1"
    assert client.client.di_refresh_token == "r1"

    # Simulate an external `garminconnect-mcp login` writing fresh tokens.
    _write_tokens(token_dir, di_token="t2-fresh", di_refresh_token="r2-fresh")
    stat = token_file.stat()
    os.utime(token_file, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))

    same_client = manager.get_client()
    assert same_client is client
    assert len(created) == 1
    assert same_client.client.di_token == "t2-fresh"
    assert same_client.client.di_refresh_token == "r2-fresh"


def test_session_manager_recovers_after_external_login_without_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GARMIN_EMAIL", raising=False)
    monkeypatch.delenv("GARMIN_PASSWORD", raising=False)
    token_dir = tmp_path / "tokens"

    manager = _manager(
        tmp_path,
        lambda email, password, prompt_mfa: FakeGarmin(email, password, prompt_mfa),
    )

    with pytest.raises(GarminConnectAuthenticationError, match="garminconnect-mcp"):
        manager.get_client()

    # User now runs `garminconnect-mcp login` in a terminal.
    _write_tokens(token_dir, di_token="new-token", di_refresh_token="new-refresh")

    client = manager.get_client()
    assert client.client.di_token == "new-token"
    assert client.client.di_refresh_token == "new-refresh"


def test_managed_refresh_adopts_fresh_tokens_rotated_by_another_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GARMIN_EMAIL", raising=False)
    monkeypatch.delenv("GARMIN_PASSWORD", raising=False)
    token_dir = tmp_path / "tokens"
    _write_tokens(token_dir, di_token="t1", di_refresh_token="r1")

    transport = FakeTransport(expires_soon_tokens=set())
    manager = _manager(
        tmp_path,
        lambda email, password, prompt_mfa: FakeGarmin(
            email, password, prompt_mfa, transport=transport
        ),
    )

    client = manager.get_client()
    # Another process rotated r1 -> r2 and saved fresh t2 on disk.
    _write_tokens(token_dir, di_token="t2", di_refresh_token="r2")

    # Now this process thinks t1 is expiring and triggers refresh.
    transport._expires_soon_tokens.add("t1")
    client.client._refresh_session()

    assert transport.di_token == "t2"
    assert transport.di_refresh_token == "r2"
    # Adopted disk tokens directly without hitting Garmin with dead r1.
    assert transport.refresh_calls == []


def test_managed_refresh_uses_newer_disk_refresh_token_when_disk_access_also_aged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GARMIN_EMAIL", raising=False)
    monkeypatch.delenv("GARMIN_PASSWORD", raising=False)
    token_dir = tmp_path / "tokens"
    _write_tokens(token_dir, di_token="t1", di_refresh_token="r1")

    transport = FakeTransport(expires_soon_tokens={"t2"})
    manager = _manager(
        tmp_path,
        lambda email, password, prompt_mfa: FakeGarmin(
            email, password, prompt_mfa, transport=transport
        ),
    )

    client = manager.get_client()
    _write_tokens(token_dir, di_token="t2", di_refresh_token="r2")

    client.client._refresh_session()

    assert transport.refresh_calls == ["r2"]
    assert transport.di_token == "refreshed-from-r2"
    assert transport.di_refresh_token == "next-r2"
    persisted = json.loads((token_dir / "garmin_tokens.json").read_text())
    assert persisted["di_token"] == "refreshed-from-r2"
    assert persisted["di_refresh_token"] == "next-r2"


def test_managed_refresh_retries_transient_5xx_and_preserves_refresh_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GARMIN_EMAIL", raising=False)
    monkeypatch.delenv("GARMIN_PASSWORD", raising=False)
    token_dir = tmp_path / "tokens"
    _write_tokens(token_dir, di_token="t1", di_refresh_token="r1")

    attempts = 0

    def flaky_refresh(transport: FakeTransport) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise GarminConnectAuthenticationError("DI token refresh failed: 503")
        transport.di_token = "t2"
        # Simulate response where refresh_token is omitted / None.
        transport.di_refresh_token = None

    transport = FakeTransport(refresh_handler=flaky_refresh)
    manager = _manager(
        tmp_path,
        lambda email, password, prompt_mfa: FakeGarmin(
            email, password, prompt_mfa, transport=transport
        ),
    )

    client = manager.get_client()
    client.client._refresh_session()

    assert attempts == 2
    assert transport.di_token == "t2"
    assert transport.di_refresh_token == "r1"
    persisted = json.loads((token_dir / "garmin_tokens.json").read_text())
    assert persisted["di_refresh_token"] == "r1"


@pytest.mark.parametrize(
    ("refresh_error", "expected_type", "expected_attempts"),
    [
        (
            GarminConnectAuthenticationError("DI token refresh failed: 503"),
            GarminConnectConnectionError,
            2,
        ),
        (
            requests.ConnectionError("dns blip"),
            GarminConnectConnectionError,
            2,
        ),
        (
            GarminConnectAuthenticationError("DI token refresh failed: 429"),
            GarminConnectTooManyRequestsError,
            1,
        ),
    ],
)
def test_managed_refresh_does_not_invalidate_session_on_transient_or_429_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    refresh_error: Exception,
    expected_type: type[Exception],
    expected_attempts: int,
) -> None:
    monkeypatch.delenv("GARMIN_EMAIL", raising=False)
    monkeypatch.delenv("GARMIN_PASSWORD", raising=False)
    token_dir = tmp_path / "tokens"
    _write_tokens(token_dir, di_token="t1", di_refresh_token="r1")

    def failing_refresh(_transport: FakeTransport) -> None:
        raise refresh_error

    transport = FakeTransport(refresh_handler=failing_refresh)
    created = 0

    def factory(email: str | None, password: str | None, prompt_mfa: Any) -> FakeGarmin:
        nonlocal created
        created += 1
        return FakeGarmin(email, password, prompt_mfa, transport=transport)

    manager = _manager(tmp_path, factory)
    client = manager.get_client()

    with pytest.raises(expected_type):
        client.client._refresh_session()

    assert len(transport.refresh_calls) == expected_attempts
    # Session was NOT invalidated; next get_client reuses cached client.
    assert manager.get_client() is client
    assert created == 1


def test_managed_refresh_invalidates_cache_on_genuine_400_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GARMIN_EMAIL", raising=False)
    monkeypatch.delenv("GARMIN_PASSWORD", raising=False)
    token_dir = tmp_path / "tokens"
    _write_tokens(token_dir, di_token="t1", di_refresh_token="r1")

    def rejected_refresh(_transport: FakeTransport) -> None:
        raise GarminConnectAuthenticationError("DI token refresh failed: 400")

    created: list[FakeGarmin] = []

    def factory(email: str | None, password: str | None, prompt_mfa: Any) -> FakeGarmin:
        transport = FakeTransport(refresh_handler=rejected_refresh)
        instance = FakeGarmin(email, password, prompt_mfa, transport=transport)
        created.append(instance)
        return instance

    manager = _manager(tmp_path, factory)
    client = manager.get_client()

    with pytest.raises(GarminConnectAuthenticationError, match="garminconnect-mcp"):
        client.client._refresh_session()

    assert len(client.client.refresh_calls) == 1
    # Cache was invalidated so subsequent calls rebuild cleanly.
    rebuilt = manager.get_client()
    assert rebuilt is not client
    assert len(created) == 2


@pytest.mark.parametrize(
    ("cause", "expected_type"),
    [
        (requests.ConnectionError("ssl eof"), GarminConnectConnectionError),
        (
            GarminConnectConnectionError("API Error 503 - Service Unavailable"),
            GarminConnectConnectionError,
        ),
        (
            GarminConnectConnectionError("API Error 429 - Too Many Requests"),
            GarminConnectTooManyRequestsError,
        ),
    ],
)
def test_startup_does_not_wipe_valid_tokens_or_relogin_on_transient_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cause: Exception,
    expected_type: type[Exception],
) -> None:
    monkeypatch.setenv("GARMIN_EMAIL", "runner@example.invalid")
    monkeypatch.setenv("GARMIN_PASSWORD", "synthetic-secret")
    token_dir = tmp_path / "tokens"
    _write_tokens(token_dir, di_token="valid-t1", di_refresh_token="valid-r1")

    attempts: list[tuple[str | None, str | None]] = []

    def simulate_0311_profile_failure(_garmin: FakeGarmin, _tokenstore: Any) -> None:
        raise GarminConnectAuthenticationError(
            "Failed to retrieve social profile"
        ) from cause

    def factory(email: str | None, password: str | None, prompt_mfa: Any) -> FakeGarmin:
        attempts.append((email, password))
        return FakeGarmin(
            email,
            password,
            prompt_mfa,
            login_handler=simulate_0311_profile_failure,
        )

    manager = _manager(tmp_path, factory)

    with pytest.raises(expected_type):
        manager.get_client()

    # Only the token-only resume ran; credentials were NEVER used!
    assert attempts == [(None, None)]


def test_startup_falls_back_to_credentials_only_on_genuine_401(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GARMIN_EMAIL", "runner@example.invalid")
    monkeypatch.setenv("GARMIN_PASSWORD", "synthetic-secret")
    token_dir = tmp_path / "tokens"
    _write_tokens(token_dir, di_token="expired-t1", di_refresh_token="expired-r1")

    attempts: list[tuple[str | None, str | None]] = []

    def login_handler(garmin: FakeGarmin, tokenstore: str | None) -> None:
        if garmin.email is None:
            raise GarminConnectAuthenticationError(
                "Failed to retrieve social profile"
            ) from GarminConnectConnectionError("API Error 401 - Token is not active")
        assert tokenstore is None
        garmin.client.di_token = "fresh-t2"
        garmin.client.di_refresh_token = "fresh-r2"
        garmin.client.di_client_id = "GARMIN_CLIENT"

    def factory(email: str | None, password: str | None, prompt_mfa: Any) -> FakeGarmin:
        attempts.append((email, password))
        return FakeGarmin(email, password, prompt_mfa, login_handler=login_handler)

    manager = _manager(tmp_path, factory)
    client = manager.get_client()

    assert attempts == [(None, None), ("runner@example.invalid", "synthetic-secret")]
    assert client.client.di_token == "fresh-t2"
    persisted = json.loads((token_dir / "garmin_tokens.json").read_text())
    assert persisted["di_token"] == "fresh-t2"
    assert persisted["di_refresh_token"] == "fresh-r2"


def test_non_interactive_mfa_maps_to_provider_authentication_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GARMIN_MFA_CODE", raising=False)

    class NonInteractiveStdin:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr(server.sys, "stdin", NonInteractiveStdin())

    def trigger_mfa() -> Any:
        server._mfa_code()
        return None  # pragma: no cover

    with pytest.raises(ActivityAuthenticationError, match="authentication failed"):
        GarminActivityProvider(trigger_mfa).recent_activities(
            start=0, limit=5, running_only=False
        )


def test_verify_persisted_session_detects_jwt_web_fallback_and_missing_refresh() -> (
    None
):
    web_only = FakeGarmin()
    web_only.client.jwt_web = "ephemeral-cookie"
    with pytest.raises(auth.GarminTokenPersistenceError, match="non-persistent"):
        auth.verify_persisted_session(web_only)

    access_only = FakeGarmin()
    access_only.client.di_token = "t1"
    access_only.client.di_refresh_token = None
    assert auth.verify_persisted_session(access_only) == {
        "ok": True,
        "renewable": False,
    }

    renewable = FakeGarmin()
    renewable.client.di_token = "t1"
    renewable.client.di_refresh_token = "r1"
    assert auth.verify_persisted_session(renewable) == {
        "ok": True,
        "renewable": True,
    }


def test_interactive_login_prompts_credentials_and_supports_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GARMIN_EMAIL", raising=False)
    monkeypatch.delenv("GARMIN_PASSWORD", raising=False)
    token_dir = tmp_path / "tokens"
    _write_tokens(token_dir, di_token="old-t", di_refresh_token="old-r")

    class InteractiveStdin:
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(auth.sys, "stdin", InteractiveStdin())
    monkeypatch.setattr("builtins.input", lambda _prompt: "runner@example.invalid")
    monkeypatch.setattr(auth.getpass, "getpass", lambda _prompt: "synthetic-pass")

    manager = _manager(
        tmp_path,
        lambda email, password, prompt_mfa: FakeGarmin(email, password, prompt_mfa),
    )
    client = manager.get_client(force_login=True, allow_interactive_credentials=True)

    assert client.client.di_token == "fresh-credential-token"
    persisted = json.loads((token_dir / "garmin_tokens.json").read_text())
    assert persisted["di_token"] == "fresh-credential-token"
    assert persisted["di_refresh_token"] == "fresh-credential-refresh"


def test_ensure_session_ready_refreshes_expiring_real_transport() -> None:
    transport = FakeTransport(expires_soon_tokens={"expiring-token"})
    transport.di_token = "expiring-token"
    transport.di_refresh_token = "r1"
    client = FakeGarmin(transport=transport)

    auth.ensure_session_ready(client)

    assert transport.refresh_calls == ["r1"]
    assert transport.di_token == "refreshed-from-r1"


def test_symlinked_lock_file_is_rejected(tmp_path: Path) -> None:
    token_dir = tmp_path / "tokens"
    token_dir.mkdir()
    target = tmp_path / "outside.txt"
    target.write_text("do not touch")
    lock_file = token_dir / ".garmin_tokens.json.lock"
    lock_file.symlink_to(target)

    with pytest.raises(ValueError, match="symlink"):
        with auth._token_file_lock(token_dir / "garmin_tokens.json"):
            pass


def _synthetic_jwt(exp: int, client_id: str = "GARMIN_SYNTHETIC") -> str:
    import base64

    def encode(obj: dict[str, Any]) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    return (
        f"{encode({'alg': 'HS256'})}.{encode({'exp': exp, 'client_id': client_id})}.sig"
    )


def test_real_garmin_client_proactive_refresh_and_single_attempt_write_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Offline test exercising real garminconnect 0.3.11 Client + WorkoutProvider."""
    import time

    from garminconnect import Garmin
    from garminconnect.client import Client as GarminTransport

    from garminconnect_mcp.provider import (
        GarminWorkoutProvider,
        WorkoutAuthenticationError,
    )
    from garminconnect_mcp.workout_builder import WorkoutDefinition

    monkeypatch.delenv("GARMIN_EMAIL", raising=False)
    monkeypatch.delenv("GARMIN_PASSWORD", raising=False)
    token_dir = tmp_path / "tokens"
    now = int(time.time())
    expired_jwt = _synthetic_jwt(now - 120)
    fresh_jwt_1 = _synthetic_jwt(now + 36_000)
    fresh_jwt_2 = _synthetic_jwt(now + 72_000)
    _write_tokens(
        token_dir,
        di_token=expired_jwt,
        di_refresh_token="r1",
        di_client_id="GARMIN_SYNTHETIC",
    )

    refresh_tokens_sent: list[str] = []
    http_posts: list[str] = []

    class FakeResponse:
        def __init__(self, status_code: int, payload: Any) -> None:
            self.status_code = status_code
            self.ok = 200 <= status_code < 300
            self._payload = payload
            self.text = json.dumps(payload)
            self.content = self.text.encode("utf-8")

        def json(self) -> Any:
            return self._payload

    def fake_http_post(self: Any, url: str, **kwargs: Any) -> FakeResponse:
        token = kwargs["data"]["refresh_token"]
        refresh_tokens_sent.append(token)
        if token == "r1":
            return FakeResponse(
                200, {"access_token": fresh_jwt_1, "refresh_token": "r2"}
            )
        if token == "r2":
            return FakeResponse(
                200, {"access_token": fresh_jwt_2, "refresh_token": "r3"}
            )
        raise AssertionError(f"unexpected refresh token: {token}")

    write_status = 200

    def fake_request(self: Any, method: str, url: str, **kwargs: Any) -> FakeResponse:
        if method == "GET" and url.endswith("/userprofile-service/socialProfile"):
            return FakeResponse(
                200, {"displayName": "synthetic-runner", "fullName": "Synthetic Runner"}
            )
        if method == "GET" and url.endswith(
            "/userprofile-service/userprofile/user-settings"
        ):
            return FakeResponse(200, {"userData": {"measurementSystem": "metric"}})
        if method == "POST":
            http_posts.append(kwargs["headers"]["Authorization"])
            if write_status == 401:
                return FakeResponse(401, {"message": "Token is not active"})
            return FakeResponse(
                200,
                {
                    "workoutId": 8100000123,
                    "workoutName": "Synthetic Write Test",
                    "sportType": {"sportTypeKey": "running"},
                },
            )
        raise AssertionError(f"unexpected HTTP call: {method} {url}")

    monkeypatch.setattr(GarminTransport, "_http_post", fake_http_post)
    monkeypatch.setattr(requests.Session, "request", fake_request)

    manager = _manager(tmp_path, Garmin)
    client = manager.get_client()

    # Startup proactively refreshed r1 -> r2 and persisted it.
    assert refresh_tokens_sent == ["r1"]
    assert client.client.di_token == fresh_jwt_1
    assert client.client.di_refresh_token == "r2"
    persisted = json.loads((token_dir / "garmin_tokens.json").read_text())
    assert persisted["di_refresh_token"] == "r2"

    # Simulate the token ageing before a write with no preceding read.
    client.client.di_token = expired_jwt
    _write_tokens(
        token_dir,
        di_token=expired_jwt,
        di_refresh_token="r2",
        di_client_id="GARMIN_SYNTHETIC",
    )

    definition = WorkoutDefinition.model_validate(
        {
            "name": "Synthetic Write Test",
            "steps": [
                {
                    "step_type": "run",
                    "duration": {"duration_type": "time", "duration_s": 300},
                }
            ],
        },
        strict=True,
    )
    workout_provider = GarminWorkoutProvider(manager.get_client)
    created = workout_provider.create_running_workout(definition)

    assert created["created"] is True
    assert created["workout_id"] == "8100000123"
    assert refresh_tokens_sent == ["r1", "r2"]
    assert http_posts == [f"Bearer {fresh_jwt_2}"]
    persisted = json.loads((token_dir / "garmin_tokens.json").read_text())
    assert persisted["di_refresh_token"] == "r3"

    # Even with managed refresh installed, an HTTP 401 AFTER a write POST must
    # still be blocked from replaying, and managed refresh must be restored.
    write_status = 401
    managed_before = client.client._refresh_session
    with pytest.raises(WorkoutAuthenticationError, match="authentication failed"):
        workout_provider.create_running_workout(definition)

    assert len(http_posts) == 2  # Exactly one additional POST, never replayed!
    assert refresh_tokens_sent == ["r1", "r2"]  # No refresh during 401 write replay!
    assert client.client._refresh_session is managed_before
