"""Tests for /api/logs — the in-app view of today's add-on log."""

import sys

import pytest
from api import router
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.bess import time_utils

_test_app = FastAPI()
_test_app.include_router(router)
_client = TestClient(_test_app, raise_server_exceptions=False)


@pytest.fixture
def log_dir(tmp_path, monkeypatch):
    # conftest stubs log_config with a MagicMock, so LOG_DIR does not exist yet.
    monkeypatch.setattr(sys.modules["log_config"], "LOG_DIR", tmp_path, raising=False)
    return tmp_path


def _write_todays_log(log_dir, lines: list[str]) -> None:
    today = time_utils.now().strftime("%Y-%m-%d")
    (log_dir / f"bess-{today}.log").write_text("".join(f"{line}\n" for line in lines))


def test_returns_the_most_recent_lines_in_order(log_dir):
    _write_todays_log(log_dir, [f"line {i}" for i in range(10)])

    response = _client.get("/api/logs", params={"lines": 3})

    assert response.status_code == 200
    assert response.text.splitlines() == ["line 7", "line 8", "line 9"]


def test_returns_whole_log_when_shorter_than_requested(log_dir):
    _write_todays_log(log_dir, ["only line"])

    response = _client.get("/api/logs", params={"lines": 500})

    assert response.text.splitlines() == ["only line"]


def test_missing_log_file_is_reported_not_empty(log_dir):
    response = _client.get("/api/logs")

    assert response.status_code == 404
    assert time_utils.now().strftime("%Y-%m-%d") in response.json()["detail"]
