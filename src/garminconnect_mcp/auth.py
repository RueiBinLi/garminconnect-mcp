from __future__ import annotations

import contextlib
import getpass
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from garminconnect.client import token_file_path

try:
    import fcntl
except ImportError:  # pragma: no cover - POSIX platforms provide fcntl
    fcntl = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)
_HTTP_STATUS_RE = re.compile(r"(?:failed:|API Error|Error|HTTP)\s*(\d{3})")


class GarminMFARequiredError(GarminConnectAuthenticationError, RuntimeError):
    """Raised when non-interactive authentication requires an MFA code."""


class GarminTokenPersistenceError(GarminConnectAuthenticationError):
    """Raised when login succeeds without persisting reusable DI tokens."""


@dataclass
class _LockState:
    thread_lock: threading.RLock
    depth: int = 0
    fd: int | None = None


_LOCK_STATES_GUARD = threading.Lock()
_LOCK_STATES: dict[Path, _LockState] = {}


def _lock_state_for(lock_path: Path) -> _LockState:
    with _LOCK_STATES_GUARD:
        state = _LOCK_STATES.get(lock_path)
        if state is None:
            state = _LockState(thread_lock=threading.RLock())
            _LOCK_STATES[lock_path] = state
        return state


def _validate_no_symlink_ancestry(path: Path) -> None:
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise ValueError(f"Token lock path must not be a symlink: {path}")


@contextlib.contextmanager
def _token_file_lock(token_path: Path) -> Iterator[None]:
    """Acquire a re-entrant in-process + cross-process lock for one token file."""
    lock_path = token_path.with_name(f".{token_path.name}.lock")
    state = _lock_state_for(lock_path)
    state.thread_lock.acquire()
    try:
        if state.depth == 0:
            _validate_no_symlink_ancestry(lock_path)
            lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                lock_path.parent.chmod(0o700)
            flags = os.O_RDWR | os.O_CREAT
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(lock_path, flags, 0o600)
            try:
                with contextlib.suppress(OSError):
                    os.fchmod(fd, 0o600)
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
            except Exception:
                os.close(fd)
                raise
            state.fd = fd
        state.depth += 1
        try:
            yield
        finally:
            state.depth -= 1
            if state.depth == 0 and state.fd is not None:
                fd = state.fd
                state.fd = None
                try:
                    if fcntl is not None:
                        with contextlib.suppress(OSError):
                            fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    with contextlib.suppress(OSError):
                        os.close(fd)
    finally:
        state.thread_lock.release()


def _token_file_signature(token_path: Path) -> tuple[int, int, int] | None:
    try:
        stat = os.stat(token_path, follow_symlinks=False)
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size, stat.st_ino)


def _read_disk_tokens(
    token_path: Path,
) -> tuple[dict[str, str | None], tuple[int, int, int]] | None:
    """Safely read persisted DI tokens without logging or following symlinks."""
    try:
        _validate_no_symlink_ancestry(token_path)
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(token_path, flags)
    except (OSError, ValueError):
        return None
    try:
        stat = os.fstat(fd)
        signature = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            raw = json.loads(handle.read())
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    di_token = raw.get("di_token")
    di_refresh_token = raw.get("di_refresh_token")
    di_client_id = raw.get("di_client_id")
    if di_token is not None and not isinstance(di_token, str):
        return None
    if di_refresh_token is not None and not isinstance(di_refresh_token, str):
        return None
    if di_client_id is not None and not isinstance(di_client_id, str):
        return None
    if not di_token:
        return None
    return (
        {
            "di_token": di_token,
            "di_refresh_token": di_refresh_token or None,
            "di_client_id": di_client_id or None,
        },
        signature,
    )


def _extract_http_status(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        return status
    match = _HTTP_STATUS_RE.search(str(exc))
    return int(match.group(1)) if match else None


def _iter_exception_chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def classify_token_resume_error(exc: BaseException) -> Exception:
    """Distinguish genuine token rejection from transient 0.3.11 startup errors.

    ``garminconnect 0.3.11`` wraps any profile/settings fetch failure inside
    ``Garmin._load_profile_and_settings()`` as ``GarminConnectAuthenticationError``.
    Inspecting its cause chain prevents transient network/5xx/429 glitches from
    being misclassified as expired credentials or discarding valid saved tokens.
    """
    chain = list(_iter_exception_chain(exc))
    saw_network_or_server = False
    saw_auth_rejection = False

    for index, item in enumerate(chain):
        status = _extract_http_status(item)
        if isinstance(item, GarminConnectTooManyRequestsError) or status == 429:
            return GarminConnectTooManyRequestsError(
                "Garmin session verification rate limit was reached"
            )
        if status in (400, 401, 403):
            saw_auth_rejection = True
        elif status is not None and 500 <= status < 600:
            saw_network_or_server = True
        elif isinstance(item, (requests.ConnectionError, requests.Timeout, OSError)):
            saw_network_or_server = True
        elif (
            index > 0
            and isinstance(item, GarminConnectAuthenticationError)
            and status is None
        ):
            saw_auth_rejection = True
        elif isinstance(item, GarminConnectConnectionError) and status is None:
            saw_network_or_server = True

    if saw_auth_rejection:
        if isinstance(exc, GarminConnectAuthenticationError):
            return exc
        return GarminConnectAuthenticationError(
            "Garmin saved login expired or was rejected"
        )
    if saw_network_or_server:
        return GarminConnectConnectionError(
            "Garmin connection failed while verifying the saved session"
        )
    if isinstance(exc, Exception):
        return exc
    return GarminConnectAuthenticationError("Garmin authentication failed")


def _classify_refresh_error(exc: BaseException) -> tuple[str, Exception]:
    """Return ('rate_limit' | 'transient' | 'auth', mapped_error)."""
    status = _extract_http_status(exc)
    if isinstance(exc, GarminConnectTooManyRequestsError) or status == 429:
        return (
            "rate_limit",
            GarminConnectTooManyRequestsError(
                "Garmin token refresh rate limit was reached"
            ),
        )
    if status is not None and 500 <= status < 600:
        return (
            "transient",
            GarminConnectConnectionError(
                "Garmin token refresh service was temporarily unavailable"
            ),
        )
    if status in (400, 401, 403):
        return (
            "auth",
            GarminConnectAuthenticationError(
                "Garmin saved login expired; run garminconnect-mcp login to refresh"
            ),
        )
    if isinstance(exc, GarminConnectAuthenticationError):
        return (
            "auth",
            GarminConnectAuthenticationError(
                "Garmin saved login expired; run garminconnect-mcp login to refresh"
            ),
        )
    return (
        "transient",
        GarminConnectConnectionError(
            "Garmin token refresh failed due to a connection error"
        ),
    )


def ensure_session_ready(client: Any) -> None:
    """Proactively refresh an expiring session on a real Garmin transport.

    Safe no-op for synthetic clients that do not expose ``garminconnect``'s
    internal transport attributes.
    """
    transport = getattr(client, "client", None)
    if transport is None:
        return
    if not getattr(transport, "is_authenticated", False):
        return
    expires_soon = getattr(transport, "_token_expires_soon", None)
    refresh = getattr(transport, "_refresh_session", None)
    if not callable(expires_soon) or not callable(refresh):
        return

    token_lock = getattr(transport, "_token_lock", None)
    if token_lock is not None:
        with token_lock:
            if expires_soon():
                refresh()
    elif expires_soon():
        refresh()


def verify_persisted_session(client: Any) -> dict[str, bool]:
    """Verify whether a real Garmin client has persistent, auto-refreshable tokens."""
    transport = getattr(client, "client", None)
    if transport is None:
        return {"ok": True, "renewable": True}

    di_token = getattr(transport, "di_token", None)
    di_refresh_token = getattr(transport, "di_refresh_token", None)
    if not di_token:
        raise GarminTokenPersistenceError(
            "Garmin login fell back to a non-persistent web session and could not "
            "store reusable tokens. Retry 'garminconnect-mcp login' in a moment."
        )
    return {"ok": True, "renewable": bool(di_refresh_token)}


class GarminSessionManager:
    """Manage a persistent, disk-synchronized, thread- and process-safe session."""

    def __init__(
        self,
        *,
        env_path: Callable[[], Path],
        token_dir: Callable[[], str],
        mfa_code: Callable[[], str],
        garmin_factory: Callable[..., Any] = Garmin,
        sleep: Callable[[float], None] = time.sleep,
        refresh_retry_attempts: int = 2,
        refresh_retry_delay_s: float = 0.5,
    ) -> None:
        self._env_path = env_path
        self._token_dir = token_dir
        self._mfa_code = mfa_code
        self._garmin_factory = garmin_factory
        self._sleep = sleep
        self._refresh_retry_attempts = max(1, refresh_retry_attempts)
        self._refresh_retry_delay_s = max(0.0, refresh_retry_delay_s)

        self._lock = threading.RLock()
        self._cached_client: Any | None = None
        self._cached_token_dir: str | None = None
        self._cached_token_path: Path | None = None
        self._cached_signature: tuple[int, int, int] | None = None

    def invalidate(self) -> None:
        with self._lock:
            self._cached_client = None
            self._cached_token_dir = None
            self._cached_token_path = None
            self._cached_signature = None

    def get_client(
        self,
        *,
        force_login: bool = False,
        allow_interactive_credentials: bool = False,
    ) -> Any:
        token_dir = self._token_dir()
        token_path = token_file_path(token_dir)

        with self._lock:
            if not force_login and (
                self._cached_client is not None and self._cached_token_dir == token_dir
            ):
                if self._sync_cached_client_if_disk_changed(token_path):
                    return self._cached_client

            client = self._build_client(
                token_dir=token_dir,
                token_path=token_path,
                force_login=force_login,
                allow_interactive_credentials=allow_interactive_credentials,
            )
            self._cached_client = client
            self._cached_token_dir = token_dir
            self._cached_token_path = token_path
            self._cached_signature = _token_file_signature(token_path)
            return client

    def _sync_cached_client_if_disk_changed(self, token_path: Path) -> bool:
        """Keep the cached client synchronized with external token updates."""
        current_sig = _token_file_signature(token_path)
        if current_sig == self._cached_signature:
            return True
        if current_sig is None:
            # Token file disappeared on disk; keep current state only if no
            # disk file was ever loaded, otherwise rebuild cleanly.
            if self._cached_signature is None:
                return True
            self.invalidate()
            return False

        transport = getattr(self._cached_client, "client", None)
        if transport is None:
            self._cached_signature = current_sig
            return True

        token_lock = getattr(transport, "_token_lock", None)
        lock_ctx = token_lock if token_lock is not None else contextlib.nullcontext()
        with lock_ctx:
            with _token_file_lock(token_path):
                disk = _read_disk_tokens(token_path)
                if disk is None:
                    self.invalidate()
                    return False
                disk_tokens, disk_sig = disk
                transport.di_token = disk_tokens["di_token"]
                transport.di_refresh_token = disk_tokens["di_refresh_token"]
                transport.di_client_id = disk_tokens["di_client_id"]
                self._cached_signature = disk_sig
                return True

    def _load_credentials(
        self, *, allow_interactive_credentials: bool
    ) -> tuple[str | None, str | None]:
        load_dotenv(self._env_path())
        email = os.getenv("GARMIN_EMAIL") or None
        password = os.getenv("GARMIN_PASSWORD") or None
        if (not email or not password) and (
            allow_interactive_credentials and sys.stdin.isatty()
        ):
            if not email:
                email = input("Garmin email: ").strip() or None
            if not password:
                password = getpass.getpass("Garmin password: ") or None
        return email, password

    def _build_client(
        self,
        *,
        token_dir: str,
        token_path: Path,
        force_login: bool,
        allow_interactive_credentials: bool,
    ) -> Any:
        load_dotenv(self._env_path())

        # Step 1: When not forcing a fresh login and saved tokens exist on disk,
        # attempt token-only resumption first so transient 0.3.11 startup errors
        # cannot wipe valid saved tokens or trigger headless MFA/429 cascades.
        attempted_token_resume = False
        if not force_login and token_path.exists():
            attempted_token_resume = True
            token_client = self._garmin_factory(None, None, prompt_mfa=self._mfa_code)
            self._install_managed_refresh(token_client, token_dir, token_path)
            try:
                with _token_file_lock(token_path):
                    token_client.login(token_dir)
                return token_client
            except Exception as exc:
                classified = classify_token_resume_error(exc)
                if not isinstance(classified, GarminConnectAuthenticationError):
                    raise classified from exc
                _LOGGER.debug("Saved Garmin tokens were rejected; falling back")

        # Step 2: Saved tokens are absent, genuinely rejected, or force_login=True.
        email, password = self._load_credentials(
            allow_interactive_credentials=allow_interactive_credentials
        )
        if not email or not password:
            raise GarminConnectAuthenticationError(
                "Garmin saved login is missing or expired. Run "
                "'garminconnect-mcp login' in a terminal to sign in; "
                "no MCP server restart is required."
            )

        fresh_client = self._garmin_factory(email, password, prompt_mfa=self._mfa_code)
        self._install_managed_refresh(fresh_client, token_dir, token_path)
        with _token_file_lock(token_path):
            if force_login or attempted_token_resume:
                # Login directly with credentials so stale/existing tokens do not
                # short-circuit a forced or fallback login, then persist only if
                # reusable DI tokens were obtained.
                transport = getattr(fresh_client, "client", None)
                if transport is not None:
                    transport._tokenstore_path = token_dir
                fresh_client.login(None)
                if (
                    transport is not None
                    and getattr(transport, "di_token", None)
                    and callable(getattr(transport, "dump", None))
                ):
                    transport.dump(token_dir)
            else:
                fresh_client.login(token_dir)
        return fresh_client

    def _install_managed_refresh(
        self, client: Any, token_dir: str, token_path: Path
    ) -> None:
        transport = getattr(client, "client", None)
        if transport is None:
            return
        raw_refresh = getattr(transport, "_refresh_session", None)
        if not callable(raw_refresh):
            return

        def managed_refresh() -> None:
            token_lock = getattr(transport, "_token_lock", None)
            lock_ctx = (
                token_lock if token_lock is not None else contextlib.nullcontext()
            )
            with lock_ctx:
                if not getattr(transport, "di_token", None):
                    raw_refresh()
                    return

                with _token_file_lock(token_path):
                    # Check whether another process or `garminconnect-mcp login`
                    # already rotated or replaced the token file on disk.
                    disk = _read_disk_tokens(token_path)
                    if disk is not None:
                        disk_tokens, disk_sig = disk
                        disk_di = disk_tokens["di_token"]
                        disk_refresh = disk_tokens["di_refresh_token"]
                        disk_client_id = disk_tokens["di_client_id"]

                        if disk_di and disk_di != transport.di_token:
                            transport.di_token = disk_di
                            transport.di_refresh_token = disk_refresh
                            transport.di_client_id = disk_client_id
                            self._update_signature_if_current(token_path, disk_sig)
                            expires_soon = getattr(
                                transport, "_token_expires_soon", None
                            )
                            if not callable(expires_soon) or not expires_soon():
                                return
                        elif disk_refresh and disk_refresh != getattr(
                            transport, "di_refresh_token", None
                        ):
                            transport.di_refresh_token = disk_refresh
                            if disk_client_id:
                                transport.di_client_id = disk_client_id
                            self._update_signature_if_current(token_path, disk_sig)

                    self._refresh_di_token_locked(transport, token_dir, token_path)

        transport._refresh_session = managed_refresh

    def _refresh_di_token_locked(
        self, transport: Any, token_dir: str, token_path: Path
    ) -> None:
        refresh_di = getattr(transport, "_refresh_di_token", None)
        if not callable(refresh_di):
            raise GarminConnectAuthenticationError(
                "Garmin saved login expired; run garminconnect-mcp login to refresh"
            )

        previous_refresh_token = getattr(transport, "di_refresh_token", None)
        last_error: Exception | None = None

        for attempt in range(self._refresh_retry_attempts):
            try:
                refresh_di()
                if (
                    not getattr(transport, "di_refresh_token", None)
                    and previous_refresh_token
                ):
                    transport.di_refresh_token = previous_refresh_token
                dump = getattr(transport, "dump", None)
                if callable(dump):
                    try:
                        dump(token_dir)
                    except Exception:
                        _LOGGER.warning(
                            "Garmin token refreshed in memory, but saving the "
                            "updated token file failed."
                        )
                self._update_signature_if_current(
                    token_path, _token_file_signature(token_path)
                )
                return
            except Exception as exc:
                kind, mapped = _classify_refresh_error(exc)
                last_error = mapped
                if kind == "transient" and attempt + 1 < self._refresh_retry_attempts:
                    if self._refresh_retry_delay_s > 0:
                        self._sleep(self._refresh_retry_delay_s)
                    continue
                if kind == "auth":
                    self.invalidate()
                raise mapped from exc

        assert last_error is not None  # pragma: no cover - loop always raises/returns
        raise last_error

    def _update_signature_if_current(
        self, token_path: Path, signature: tuple[int, int, int] | None
    ) -> None:
        with self._lock:
            if self._cached_token_path == token_path:
                self._cached_signature = signature
