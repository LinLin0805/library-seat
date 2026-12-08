"""AdminQueryService: 관리자 조회 (02-spec F-10~F-12, UI-05~07).

조회 전용이다. 시간 초과 처리를 실행하지 않고 데이터를 바꾸지 않는다.
좌석 상태와 예약 처리 상태는 학생 화면과 같은 함수(current_seat_statuses,
_OCCUPYING, reservation_status_label)로 계산한다.
"""

from datetime import datetime

from . import clock
from .reservations import (
    SEAT_AVAILABLE,
    TimeSlot,
    _OCCUPYING,
    _occupying_params,
    current_seat_statuses,
    reservation_status_label,
)
from .restrictions import COUNT_WINDOW

CANCEL_KIND = {"USER_CANCEL": "사용자 취소", "NO_SHOW": "미체크인 자동 취소 (No-show)"}
END_KIND = {"MANUAL": "수동 체크아웃", "AUTO": "자동 종료"}

_RESERVATION_COLUMNS = """
    SELECT r.reservation_id, r.user_id, r.seat_id, r.start_at, r.end_at, r.status,
           r.cancelled_at, r.cancel_reason,
           u.usage_id, u.check_in_at, u.check_out_at, u.end_type
    FROM Reservations r
    LEFT JOIN SeatUsages u ON u.reservation_id = r.reservation_id
"""


def _fmt(value: str | None) -> str | None:
    return None if value is None else f"{clock.from_db(value):%Y-%m-%d %H:%M:%S}"


def _time_label(row) -> str:
    start = clock.from_db(row["start_at"])
    end = clock.from_db(row["end_at"])
    return f"{start:%Y-%m-%d %H:%M}~{end:%H:%M}"


# --- F-10 좌석 현황 (UI-05) -------------------------------------------------------

def seat_status(db, now: datetime, slot: TimeSlot | None) -> dict:
    """현재 좌석 상태와 선택 시간대 예약 현황을 따로 돌려준다."""
    current = current_seat_statuses(db, now)
    seats = sorted(current)
    result = {
        "now": _fmt(clock.to_db(now)),
        "current": [{"seat_id": seat, "status": current[seat]} for seat in seats],
        "slot": None,
    }
    if slot is None:
        return result

    occupying = [
        row["reservation_id"] for row in db.execute(_OCCUPYING, _occupying_params(slot, now)).fetchall()
    ]
    by_seat = {seat: [] for seat in seats}
    if occupying:
        marks = ",".join("?" * len(occupying))
        rows = db.execute(
            _RESERVATION_COLUMNS + f" WHERE r.reservation_id IN ({marks}) ORDER BY r.seat_id, r.start_at",
            occupying,
        ).fetchall()
        for row in rows:
            by_seat.setdefault(row["seat_id"], []).append(
                {
                    "reservation_id": row["reservation_id"],
                    "user_id": row["user_id"],
                    "time": _time_label(row),
                    "status": reservation_status_label(row, now),
                }
            )
    result["slot"] = {
        "label": slot.label,
        "seats": [
            {
                "seat_id": seat,
                "available": not by_seat[seat],
                "label": SEAT_AVAILABLE if not by_seat[seat] else "예약 불가",
                "reservations": by_seat[seat],
            }
            for seat in seats
        ],
    }
    return result


# --- F-11 예약·이용 기록 (UI-06) -----------------------------------------------------

def reservation_records(db, now: datetime) -> list[dict]:
    """예약마다 예약·취소(사용자/자동)·체크인·이용 종료(수동/자동) 기록을 구분해 돌려준다."""
    rows = db.execute(
        _RESERVATION_COLUMNS + " ORDER BY r.start_at DESC, r.reservation_id DESC"
    ).fetchall()
    records = []
    for row in rows:
        records.append(
            {
                "reservation_id": row["reservation_id"],
                "user_id": row["user_id"],
                "seat_id": row["seat_id"],
                "time": _time_label(row),
                "status": reservation_status_label(row, now),
                "cancel": None
                if row["cancel_reason"] is None
                else {"type": CANCEL_KIND[row["cancel_reason"]], "code": row["cancel_reason"],
                      "at": _fmt(row["cancelled_at"])},
                "check_in_at": _fmt(row["check_in_at"]),
                "end": None
                if row["end_type"] is None
                else {"type": END_KIND[row["end_type"]], "code": row["end_type"],
                      "at": _fmt(row["check_out_at"])},
            }
        )
    return records


# --- F-12 No-show·예약 제한 현황 (UI-07) ----------------------------------------------

def no_show_overview(db, now: datetime) -> dict:
    now_text = clock.to_db(now)
    no_shows = [
        {
            "no_show_id": row["no_show_id"],
            "user_id": row["user_id"],
            "reservation_id": row["reservation_id"],
            "seat_id": row["seat_id"],
            "reservation_time": _time_label(row),
            "occurred_at": _fmt(row["occurred_at"]),
        }
        for row in db.execute(
            """
            SELECT n.no_show_id, n.user_id, n.reservation_id, n.occurred_at,
                   r.seat_id, r.start_at, r.end_at
            FROM NoShowRecords n JOIN Reservations r ON r.reservation_id = n.reservation_id
            ORDER BY n.occurred_at DESC, n.no_show_id DESC
            """
        ).fetchall()
    ]

    restrictions = [
        {
            "restriction_id": row["restriction_id"],
            "user_id": row["user_id"],
            "trigger_no_show_id": row["trigger_no_show_id"],
            "start_at": _fmt(row["start_at"]),
            "end_at": _fmt(row["end_at"]),
            # [start, end): 종료 시각에 도달하면 기간 종료 (R-75)
            "state": "적용 중" if row["start_at"] <= now_text < row["end_at"] else "기간 종료",
        }
        for row in db.execute(
            "SELECT * FROM ReservationRestrictions ORDER BY start_at DESC, restriction_id DESC"
        ).fetchall()
    ]

    window_start = clock.to_db(now - COUNT_WINDOW)
    users = []
    for row in db.execute(
        """
        SELECT u.user_id,
               COUNT(n.no_show_id) AS total,
               SUM(CASE WHEN n.occurred_at >= :window_start AND n.occurred_at <= :now THEN 1 ELSE 0 END)
                   AS recent,
               MAX(n.occurred_at) AS latest
        FROM Users u LEFT JOIN NoShowRecords n ON n.user_id = u.user_id
        WHERE u.role = 'USER'
        GROUP BY u.user_id
        ORDER BY u.user_id
        """,
        {"window_start": window_start, "now": now_text},
    ).fetchall():
        active = next(
            (r for r in restrictions if r["user_id"] == row["user_id"] and r["state"] == "적용 중"), None
        )
        users.append(
            {
                "user_id": row["user_id"],
                "no_show_total": row["total"],
                "no_show_recent_30d": row["recent"] or 0,
                "latest_occurred_at": _fmt(row["latest"]),
                "restricted": active is not None,
                "restriction_end_at": active["end_at"] if active else None,
            }
        )

    return {"now": _fmt(now_text), "no_shows": no_shows, "users": users, "restrictions": restrictions}
