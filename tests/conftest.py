import secrets
from datetime import datetime

import pytest

from app import create_app
from app.clock import KST, FixedClock, set_clock
from app.db import init_db, seed_db


@pytest.fixture
def passwords():
    # 테스트마다 무작위 비밀번호를 만든다. 실제 비밀번호는 코드에 두지 않는다.
    return {"student": secrets.token_urlsafe(12), "admin": secrets.token_urlsafe(12)}


@pytest.fixture
def app(tmp_path, passwords):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": secrets.token_hex(16),
            "DATABASE": str(tmp_path / "test.sqlite"),
        }
    )
    with app.app_context():
        init_db()
        seed_db(passwords["student"], passwords["admin"])
    yield app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def login(client, passwords):
    def _login(login_id, password=None):
        if password is None:
            password = passwords["admin" if login_id.startswith("admin") else "student"]
        return client.post("/login", data={"login_id": login_id, "password": password})

    return _login


@pytest.fixture
def fixed_clock(app):
    """서버 시각을 2026-12-15 09:00:00 (Asia/Seoul)로 고정한다."""
    clock = FixedClock(datetime(2026, 12, 15, 9, 0, 0, tzinfo=KST))
    set_clock(app, clock)
    return clock
