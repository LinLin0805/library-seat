"""작업 1: 테스트 전용 서버 시각 지정, 비밀 설정 처리."""

import secrets
from datetime import datetime, timedelta

import pytest

from app import create_app
from app.clock import KST, FixedClock, from_db, now, set_clock, to_db
from app.local_setup import write_config


def test_system_clock_uses_asia_seoul(app):
    with app.app_context():
        current = now()
    assert current.utcoffset() == timedelta(hours=9)


def test_fixed_clock_controls_server_time(app, fixed_clock):
    with app.app_context():
        assert now() == datetime(2026, 12, 15, 9, 0, 0, tzinfo=KST)
        fixed_clock.set(datetime(2026, 12, 15, 14, 14, 59))
        assert to_db(now()) == "2026-12-15T14:14:59+09:00"
        fixed_clock.advance(seconds=1)
        assert to_db(now()) == "2026-12-15T14:15:00+09:00"


def test_server_time_cannot_be_set_outside_tests(tmp_path):
    app = create_app({"SECRET_KEY": secrets.token_hex(16), "DATABASE": str(tmp_path / "x.sqlite")})
    assert not app.testing
    with pytest.raises(RuntimeError, match="테스트에서만"):
        set_clock(app, FixedClock(datetime(2026, 12, 15, 9, 0)))


def test_db_time_format_round_trip():
    value = datetime(2026, 12, 31, 10, 15, 0, tzinfo=KST)
    assert to_db(value) == "2026-12-31T10:15:00+09:00"
    assert from_db(to_db(value)) == value


def test_app_refuses_to_start_without_secret_key(tmp_path):
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app({"DATABASE": str(tmp_path / "x.sqlite")})


def test_local_setup_creates_secret_config_once(tmp_path):
    path = write_config(tmp_path)
    content = path.read_text(encoding="utf-8")
    assert content.startswith('SECRET_KEY = "') and len(content.strip()) > 60
    with pytest.raises(FileExistsError):
        write_config(tmp_path)
    assert path.read_text(encoding="utf-8") == content


def _create_app_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("SECRET_KEY", secrets.token_hex(16))
    monkeypatch.setenv("LIBRARY_DATABASE", str(tmp_path / "env.sqlite"))
    return create_app()


def test_session_cookie_secure_from_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("FLASK_SESSION_COOKIE_SECURE", "true")
    app = _create_app_from_env(monkeypatch, tmp_path)
    assert app.config["SESSION_COOKIE_SECURE"] is True
    assert app.config["DATABASE"] == str(tmp_path / "env.sqlite")


def test_session_cookie_not_secure_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("FLASK_SESSION_COOKIE_SECURE", raising=False)
    app = _create_app_from_env(monkeypatch, tmp_path)
    assert app.config["SESSION_COOKIE_SECURE"] is False
