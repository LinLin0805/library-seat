"""반복 No-show 예약 제한 (02-spec S-02, R-16, R-70~R-76, D-03, D-07, D-08).

- 30일 범위: [새 occurred_at − 720시간, 새 occurred_at], 양 끝 포함 (D-07)
- 횟수가 2에서 3이 될 때만, 그 occurred_at 시점에 유효한 제한이 없으면 제한을 만든다 (D-03, D-08)
- 제한 기간: [occurred_at, occurred_at + 7일) (R-75)
- 4회째 이후, 제한 중 발생, 같은 No-show 재처리로는 새 제한을 만들거나 연장하지 않는다 (R-72, R-73, R-76)

시각은 모두 같은 형식(Asia/Seoul ISO 8601)으로 저장하므로 문자열 비교가 시각 비교와 같다.
"""

from datetime import datetime, timedelta

from . import clock

COUNT_WINDOW = timedelta(hours=720)
RESTRICTION_PERIOD = timedelta(days=7)
RESTRICTION_THRESHOLD = 3


def _restriction_at(db, user_id: str, at_text: str):
    """at 시각에 유효한 제한: start_at ≤ at < end_at."""
    return db.execute(
        "SELECT * FROM ReservationRestrictions "
        "WHERE user_id = ? AND start_at <= ? AND end_at > ? "
        "ORDER BY end_at DESC LIMIT 1",
        (user_id, at_text, at_text),
    ).fetchone()


def count_recent_no_shows(db, user_id: str, occurred_at: datetime) -> int:
    """[occurred_at − 720시간, occurred_at] 범위의 No-show 수. 양 끝을 포함한다 (D-07)."""
    return db.execute(
        "SELECT COUNT(*) FROM NoShowRecords WHERE user_id = ? AND occurred_at >= ? AND occurred_at <= ?",
        (user_id, clock.to_db(occurred_at - COUNT_WINDOW), clock.to_db(occurred_at)),
    ).fetchone()[0]


def apply_after_no_show(db, no_show_id: int) -> int | None:
    """No-show를 저장한 직후 같은 트랜잭션에서 호출한다. 만든 제한의 id를 돌려준다.

    처리 시각이 늦어져도 판단과 제한 시작은 모두 No-show의 occurred_at 기준이다 (D-08).
    """
    record = db.execute(
        "SELECT no_show_id, user_id, occurred_at FROM NoShowRecords WHERE no_show_id = ?",
        (no_show_id,),
    ).fetchone()
    if record is None:
        return None
    # 같은 No-show로 이미 만든 제한이 있으면 다시 만들지 않는다 (R-76, trigger_no_show_id UQ).
    if db.execute(
        "SELECT 1 FROM ReservationRestrictions WHERE trigger_no_show_id = ?", (no_show_id,)
    ).fetchone():
        return None

    user_id = record["user_id"]
    occurred_at = clock.from_db(record["occurred_at"])
    # 2 → 3 이 되는 순간만 (4회째 이후는 기록만, R-73)
    if count_recent_no_shows(db, user_id, occurred_at) != RESTRICTION_THRESHOLD:
        return None
    # occurred_at 시점에 유효한 제한이 있으면 연장하지도 새로 만들지도 않는다 (R-72, D-08)
    if _restriction_at(db, user_id, record["occurred_at"]) is not None:
        return None

    cursor = db.execute(
        "INSERT INTO ReservationRestrictions (user_id, trigger_no_show_id, start_at, end_at) "
        "VALUES (?, ?, ?, ?)",
        (
            user_id,
            no_show_id,
            record["occurred_at"],
            clock.to_db(occurred_at + RESTRICTION_PERIOD),
        ),
    )
    return cursor.lastrowid


def active_restriction(db, user_id: str, now: datetime):
    """현재 적용 중인 제한. 종료 시각에 도달하면 적용하지 않는다 (R-75)."""
    return _restriction_at(db, user_id, clock.to_db(now))


def restriction_end_text(row) -> str:
    return f"{clock.from_db(row['end_at']):%Y-%m-%d %H:%M:%S}"
