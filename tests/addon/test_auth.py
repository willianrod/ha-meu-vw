"""Tests for auth boundaries and session persistence."""

from __future__ import annotations

import json
import stat
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from vwlib.auth import (
    AuthError,
    MockAuthClient,
    Session,
    SessionStore,
    SessionStoreError,
)


def test_mock_auth_login_and_refresh(fixed_clock) -> None:
    auth = MockAuthClient(clock=fixed_clock, ttl_seconds=600)
    session = auth.login("user", "pass")
    assert session.access_token == "mock-access-token"
    assert session.refresh_token == "mock-refresh-token"
    assert session.expires_at == fixed_clock() + timedelta(seconds=600)
    assert auth.login_calls == 1

    refreshed = auth.refresh(session)
    assert refreshed.access_token == "mock-access-token"
    assert auth.login_calls == 1

    auth.login("user", "pass")
    assert auth.login_calls == 2


def test_session_expiry(fixed_clock) -> None:
    now = fixed_clock()
    assert not Session("t", expires_at=now + timedelta(seconds=120)).is_expired(now)
    assert Session("t", expires_at=now + timedelta(seconds=30)).is_expired(now)
    assert Session("t", expires_at=now - timedelta(seconds=1)).is_expired(now)
    assert not Session("t").is_expired(now)  # unknown expiry is not assumed expired

    naive = Session("t", expires_at=datetime(2026, 1, 1, 0, 0, 0))
    with pytest.raises(ValueError, match="timezone-aware"):
        naive.is_expired(now)


def test_session_dict_roundtrip(fixed_clock) -> None:
    session = Session(
        access_token="access",
        refresh_token="refresh",
        expires_at=fixed_clock(),
        token_type="Bearer",
        id_token="id-token",
    )
    data = session.to_dict()
    assert data["expires_at"] == "2026-12-21T12:00:00Z"
    assert data["id_token"] == "id-token"
    assert Session.from_dict(data) == session
    legacy = Session.from_dict(
        {"access_token": "only", "refresh_token": None, "expires_at": None, "token_type": "Bearer"}
    )
    assert legacy.refresh_token is None
    assert legacy.id_token is None

    for bad in (
        "not-a-dict",
        {},
        {"access_token": ""},
        {"access_token": "a", "refresh_token": 5},
        {"access_token": "a", "token_type": 5},
        {"access_token": "a", "id_token": 5},
    ):
        with pytest.raises(AuthError):
            Session.from_dict(bad)


def test_session_store_save_load_permissions_and_clear(tmp_path: Path, fixed_clock) -> None:
    path = tmp_path / "data" / "session.json"
    store = SessionStore(path)
    assert store.load() is None

    session = Session(
        access_token="access-secret",
        refresh_token="refresh-secret",
        expires_at=fixed_clock(),
    )
    store.save(session)
    assert path.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert store.load() == session

    # overwrite is atomic and leaves no temp files behind
    updated = Session(access_token="access-2", refresh_token="refresh-2")
    store.save(updated)
    assert store.load() == updated
    assert [entry.name for entry in path.parent.iterdir()] == ["session.json"]

    store.clear()
    assert not path.exists()
    store.clear()  # idempotent


def test_session_store_rejects_corrupt_file(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    store = SessionStore(path)
    path.write_text("{bad json", encoding="utf-8")
    with pytest.raises(SessionStoreError, match="not valid JSON"):
        store.load()

    path.write_text(json.dumps({"no": "token"}), encoding="utf-8")
    with pytest.raises(SessionStoreError, match="invalid"):
        store.load()


def test_session_store_unreadable_path_raises(tmp_path: Path) -> None:
    directory = tmp_path / "session-dir"
    directory.mkdir()
    store = SessionStore(directory)
    with pytest.raises(SessionStoreError):
        store.load()
    with pytest.raises(SessionStoreError):
        store.save(Session("a"))


def test_auth_error_is_runtime_error() -> None:
    assert issubclass(AuthError, RuntimeError)
