"""서버 시각 제공.

모든 시각 판단은 이 모듈의 now()를 거친다. 운영에서는 시스템 시각을 쓰고,
테스트에서만 set_clock()으로 FixedClock을 주입해 서버 시각을 지정할 수 있다.

기준 시간대는 Asia/Seoul이다. 한국은 일광 절약 시간을 쓰지 않으므로
tzdata 패키지 없이 UTC+9 고정 오프셋으로 표현한다.
"""

from datetime import datetime, timedelta, timezone

from flask import current_app

KST = timezone(timedelta(hours=9), "Asia/Seoul")

_EXTENSION_KEY = "clock"


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(KST)


class FixedClock:
    """테스트 전용 시계. set()과 advance()로 서버 시각을 옮긴다."""

    def __init__(self, at: datetime):
        self.set(at)

    def set(self, at: datetime) -> None:
        if at.tzinfo is None:
            at = at.replace(tzinfo=KST)
        self._now = at.astimezone(KST)

    def advance(self, **delta) -> None:
        self._now += timedelta(**delta)

    def now(self) -> datetime:
        return self._now


def init_app(app) -> None:
    app.extensions[_EXTENSION_KEY] = SystemClock()


def set_clock(app, clock) -> None:
    """서버 시각을 바꾼다. TESTING 모드가 아니면 거부한다."""
    if not app.testing:
        raise RuntimeError("서버 시각은 테스트에서만 지정할 수 있습니다.")
    app.extensions[_EXTENSION_KEY] = clock


def now() -> datetime:
    return current_app.extensions[_EXTENSION_KEY].now()


def to_db(value: datetime) -> str:
    """DB 저장 형식: Asia/Seoul 기준 ISO 8601, 초 단위 (예: 2026-12-15T14:00:00+09:00)."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=KST)
    return value.astimezone(KST).isoformat(timespec="seconds")


def from_db(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(KST)
