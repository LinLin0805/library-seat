"""좌석 조회·예약·취소·체크인·체크아웃 처리
(02-spec F-01~F-05, 7장 R-10~R-15, R-20~R-22, R-30~R-35, R-40~R-43, R-50, R-53).

시간 구간은 [시작, 종료)로 판단한다 (R-01).
거부 사유는 정해진 순서로 검사해 처음 걸린 사유 하나만 안내한다:
입력 형식 → 10분 단위 → 시작 < 종료 → 20분·4시간 → 운영 시간 → 현재 시각 이후
→ 예약 제한(R-16) → 좌석 존재·같은 좌석 중복 → 본인 예약 중복.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from . import clock, restrictions
from .db import SEAT_LAYOUT, write_transaction
from .reservation_state import (
    CHECK_IN_WINDOW,
    MSG_ALREADY_COMPLETED,
    MSG_CHECK_IN_EXPIRED,
    TIMEOUT_AUTO_END,
    TIMEOUT_NO_SHOW,
    Reservation,
    ReservationError,
)

OPEN_TIME = time(8, 0)
CLOSE_TIME = time(22, 0)
TIME_UNIT_MINUTES = 10
MIN_DURATION = timedelta(minutes=20)
MAX_DURATION = timedelta(hours=4)

MSG_BAD_FORMAT = "날짜와 시작·종료 시각을 올바르게 입력해 주세요."
MSG_TIME_UNIT = "예약 시각은 10분 단위로 선택해 주세요."
MSG_END_BEFORE_START = "종료 시각은 시작 시각보다 늦어야 합니다."
MSG_TOO_SHORT = "예약 시간은 최소 20분이어야 합니다."
MSG_TOO_LONG = "예약 시간은 최대 4시간까지 가능합니다."
MSG_OUTSIDE_HOURS = "운영 시간(08:00~22:00) 안에서만 예약할 수 있습니다."
MSG_NOT_FUTURE = "현재 시각 이후의 시간대를 선택해 주세요."
MSG_SEAT_TAKEN = "선택한 좌석은 해당 시간대에 이미 예약되어 있습니다."
MSG_USER_OVERLAP = "같은 시간대에 이미 예약한 좌석이 있습니다."
MSG_NO_SEAT = "존재하지 않는 좌석입니다."
MSG_NO_RESERVATION = "취소할 예약이 없습니다."
MSG_NO_TARGET = "처리할 예약이 없습니다."
MSG_RESTRICTED_PREFIX = "반복 No-show로 예약이 제한되어 있습니다."


def restriction_message(row) -> str:
    return (
        f"{MSG_RESTRICTED_PREFIX} 제한 종료 시각({restrictions.restriction_end_text(row)})"
        "까지 신규 예약을 할 수 없습니다."
    )

SEAT_AVAILABLE = "예약 가능"
SEAT_RESERVED = "예약 중"
SEAT_IN_USE = "이용 중"


@dataclass(frozen=True)
class TimeSlot:
    start: datetime
    end: datetime

    @property
    def date_text(self) -> str:
        return self.start.strftime("%Y-%m-%d")

    @property
    def label(self) -> str:
        return f"{self.date_text} {self.start:%H:%M}~{self.end:%H:%M}"


def time_options() -> list[str]:
    """UI-02 시각 선택지: 08:00~22:00, 10분 단위."""
    options = []
    minutes = OPEN_TIME.hour * 60
    while minutes <= CLOSE_TIME.hour * 60:
        options.append(f"{minutes // 60:02d}:{minutes % 60:02d}")
        minutes += TIME_UNIT_MINUTES
    return options


def _parse_time(text: str) -> time:
    text = (text or "").strip()
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    raise ReservationError(MSG_BAD_FORMAT)


def parse_slot(date_text: str, start_text: str, end_text: str) -> TimeSlot:
    """입력을 검증해 TimeSlot으로 만든다. 현재 시각과 DB는 보지 않는다."""
    try:
        day = date.fromisoformat((date_text or "").strip())
    except ValueError as error:
        raise ReservationError(MSG_BAD_FORMAT) from error
    start_time = _parse_time(start_text)
    end_time = _parse_time(end_text)

    for value in (start_time, end_time):
        if value.minute % TIME_UNIT_MINUTES or value.second or value.microsecond:
            raise ReservationError(MSG_TIME_UNIT)

    start = datetime.combine(day, start_time, tzinfo=clock.KST)
    end = datetime.combine(day, end_time, tzinfo=clock.KST)
    if start >= end:
        raise ReservationError(MSG_END_BEFORE_START)
    if end - start < MIN_DURATION:
        raise ReservationError(MSG_TOO_SHORT)
    if end - start > MAX_DURATION:
        raise ReservationError(MSG_TOO_LONG)
    if start_time < OPEN_TIME or end_time > CLOSE_TIME:
        raise ReservationError(MSG_OUTSIDE_HOURS)
    return TimeSlot(start, end)


# --- 점유 판단 -------------------------------------------------------------

# 시간대를 점유하는 예약: 취소되지 않았고, 이용이 종료되지 않았고,
# 체크인 기한(S + 15분)이 지난 미체크인 예약이 아닌 것 (R-22, D-02, D-06).
_OCCUPYING = """
    SELECT r.reservation_id, r.user_id, r.seat_id, r.start_at, r.end_at
    FROM Reservations r
    LEFT JOIN SeatUsages u ON u.reservation_id = r.reservation_id
    WHERE r.status = 'CONFIRMED'
      AND u.check_out_at IS NULL
      AND NOT (u.usage_id IS NULL AND r.start_at <= :expired_before)
      AND r.start_at < :slot_end
      AND r.end_at > :slot_start
"""


def _occupying_params(slot: TimeSlot, now: datetime) -> dict:
    return {
        "slot_start": clock.to_db(slot.start),
        "slot_end": clock.to_db(slot.end),
        # start_at <= now - 15분 이면 체크인 기한이 지난 예약이다.
        "expired_before": clock.to_db(now - CHECK_IN_WINDOW),
    }


def _seat_taken(db, seat_id: str, slot: TimeSlot, now: datetime) -> bool:
    row = db.execute(
        _OCCUPYING + " AND r.seat_id = :seat_id LIMIT 1",
        {**_occupying_params(slot, now), "seat_id": seat_id},
    ).fetchone()
    return row is not None


def _user_overlaps(db, user_id: str, slot: TimeSlot, now: datetime) -> bool:
    row = db.execute(
        _OCCUPYING + " AND r.user_id = :user_id LIMIT 1",
        {**_occupying_params(slot, now), "user_id": user_id},
    ).fetchone()
    return row is not None


def current_seat_statuses(db, now: datetime) -> dict[str, str]:
    """좌석별 현재 상태 (02-spec 3.1). 학생·관리자 화면이 같은 기준을 쓴다."""
    statuses = {row["seat_id"]: SEAT_AVAILABLE for row in db.execute("SELECT seat_id FROM Seats")}
    now_text = clock.to_db(now)
    rows = db.execute(
        """
        SELECT r.seat_id, r.start_at, u.usage_id, u.check_out_at
        FROM Reservations r
        LEFT JOIN SeatUsages u ON u.reservation_id = r.reservation_id
        WHERE r.status = 'CONFIRMED' AND r.start_at <= :now AND r.end_at > :now
        """,
        {"now": now_text},
    ).fetchall()
    for row in rows:
        if row["usage_id"] is not None:
            if row["check_out_at"] is None:
                statuses[row["seat_id"]] = SEAT_IN_USE
        elif now < clock.from_db(row["start_at"]) + CHECK_IN_WINDOW:
            # 체크인 기한이 지난 미체크인 예약은 제외한다 (D-06).
            statuses[row["seat_id"]] = SEAT_RESERVED
    return statuses


def seat_overview(db, now: datetime, slot: TimeSlot | None):
    """UI-02 배치도 데이터: 좌석별 현재 상태와 선택 시간대 예약 가능 여부."""
    current = current_seat_statuses(db, now)
    taken = set()
    if slot is not None:
        taken = {
            row["seat_id"]
            for row in db.execute(_OCCUPYING, _occupying_params(slot, now)).fetchall()
        }
    layout = []
    for row in SEAT_LAYOUT:
        layout.append(
            [
                {
                    "seat_id": seat_id,
                    "current_status": current.get(seat_id, SEAT_AVAILABLE),
                    "available": None if slot is None else seat_id not in taken,
                    "exists": seat_id in current,
                }
                for seat_id in row
            ]
        )
    return layout, len(current)


# --- 예약 ------------------------------------------------------------------

def create_reservation(db, user_id: str, seat_id: str, slot: TimeSlot, now: datetime) -> int:
    """예약을 저장한다. 중복 검사와 저장은 하나의 트랜잭션이다 (NFR-05)."""
    if slot.start <= now:
        raise ReservationError(MSG_NOT_FUTURE)
    with write_transaction(db):
        # R-16: 제한 중이면 신규 예약만 거부하고 종료 시각을 안내한다. 기존 예약 이용은 막지 않는다.
        restriction = restrictions.active_restriction(db, user_id, now)
        if restriction is not None:
            raise ReservationError(restriction_message(restriction))
        if db.execute("SELECT 1 FROM Seats WHERE seat_id = ?", (seat_id,)).fetchone() is None:
            raise ReservationError(MSG_NO_SEAT)
        if _seat_taken(db, seat_id, slot, now):
            raise ReservationError(MSG_SEAT_TAKEN)
        if _user_overlaps(db, user_id, slot, now):
            raise ReservationError(MSG_USER_OVERLAP)
        cursor = db.execute(
            "INSERT INTO Reservations (user_id, seat_id, start_at, end_at, status) "
            "VALUES (?, ?, ?, ?, 'CONFIRMED')",
            (user_id, seat_id, clock.to_db(slot.start), clock.to_db(slot.end)),
        )
        return cursor.lastrowid


# --- 조회·취소 -------------------------------------------------------------

def _load(db, reservation_id: int) -> Reservation | None:
    row = db.execute("SELECT * FROM Reservations WHERE reservation_id = ?", (reservation_id,)).fetchone()
    if row is None:
        return None
    usage = db.execute(
        "SELECT * FROM SeatUsages WHERE reservation_id = ?", (reservation_id,)
    ).fetchone()
    return Reservation(row, usage)


# --- 시간 초과 처리 (S-01, S-03, R-51, R-52, R-60~R-63, D-06) ---------------------
#
# 모든 쓰기는 BEGIN IMMEDIATE 트랜잭션 안에서 최신 상태를 다시 읽은 뒤 한다.
# 쓰기 트랜잭션은 한 번에 하나만 실행되므로, 정기 작업과 사용자 요청이 겹쳐도
# 나중에 실행된 쪽은 이미 바뀐 상태(Cancelled·Completed)를 보고 아무것도 하지 않는다.
# 추가로 UPDATE 조건(status = 'CONFIRMED', check_out_at IS NULL)과
# NoShowRecords.reservation_id UNIQUE 제약이 중복 기록과 덮어쓰기를 막는다.


def _save_timeout(db, reservation: Reservation, outcome: str | None) -> None:
    """handle_timeout 결과를 같은 트랜잭션에서 저장한다."""
    rid = reservation.reservation_id
    if outcome == TIMEOUT_NO_SHOW:
        updated = db.execute(
            "UPDATE Reservations SET status = 'CANCELLED', cancelled_at = ?, cancel_reason = 'NO_SHOW' "
            "WHERE reservation_id = ? AND status = 'CONFIRMED' "
            "AND NOT EXISTS (SELECT 1 FROM SeatUsages WHERE reservation_id = ?)",
            (reservation.cancelled_at, rid, rid),
        ).rowcount
        if updated != 1:
            raise RuntimeError(f"예약 {rid}의 자동 취소 조건이 맞지 않습니다.")
        # R-61, R-63: occurred_at = S + 15분, user_id = 예약의 user_id
        no_show_id = db.execute(
            "INSERT INTO NoShowRecords (reservation_id, user_id, occurred_at) VALUES (?, ?, ?)",
            (rid, reservation.user_id, reservation.cancelled_at),
        ).lastrowid
        # S-02: 반복 No-show 예약 제한 판단도 같은 트랜잭션에서 한다.
        restrictions.apply_after_no_show(db, no_show_id)
    elif outcome == TIMEOUT_AUTO_END:
        updated = db.execute(
            "UPDATE SeatUsages SET check_out_at = ?, end_type = 'AUTO' "
            "WHERE reservation_id = ? AND check_out_at IS NULL",
            (reservation.check_out_at, rid),
        ).rowcount
        if updated != 1:
            raise RuntimeError(f"예약 {rid}의 자동 종료 조건이 맞지 않습니다.")


def process_timeouts(db, now: datetime) -> dict[str, int]:
    """정기 실행: 기한이 지난 미체크인 예약과 종료 시각이 지난 이용을 처리한다.

    예약마다 별도 트랜잭션으로 최신 상태를 다시 확인한다. 이미 처리된 예약은 건너뛴다.
    """
    candidates = db.execute(
        """
        SELECT r.reservation_id
        FROM Reservations r
        LEFT JOIN SeatUsages u ON u.reservation_id = r.reservation_id
        WHERE r.status = 'CONFIRMED'
          AND (
                (u.usage_id IS NULL AND r.start_at <= :expired_before)
             OR (u.usage_id IS NOT NULL AND u.check_out_at IS NULL AND r.end_at <= :now)
          )
        ORDER BY r.start_at, r.reservation_id
        """,
        {"expired_before": clock.to_db(now - CHECK_IN_WINDOW), "now": clock.to_db(now)},
    ).fetchall()
    # 시작 시각 순서로 처리해 학생별 No-show가 occurred_at 순서대로 저장되게 한다.
    # 그래야 "2 → 3이 되는 순간"(R-71)을 기록마다 정확히 판단할 수 있다.

    counts = {TIMEOUT_NO_SHOW: 0, TIMEOUT_AUTO_END: 0}
    for (reservation_id,) in candidates:
        with write_transaction(db):
            reservation = _load(db, reservation_id)
            outcome = reservation.handle_timeout(now) if reservation is not None else None
            _save_timeout(db, reservation, outcome)
        if outcome is not None:
            counts[outcome] += 1
    return counts


# --- 사용자 요청: 직접 취소·체크인·체크아웃 ---------------------------------------


def _process_earlier_no_shows(db, reservation: Reservation, now: datetime) -> None:
    """요청 대상보다 먼저 시작한 같은 학생의 기한 지난 미체크인 예약을 시작 순서대로 처리한다."""
    rows = db.execute(
        """
        SELECT r.reservation_id
        FROM Reservations r
        LEFT JOIN SeatUsages u ON u.reservation_id = r.reservation_id
        WHERE r.user_id = :user_id AND r.status = 'CONFIRMED' AND u.usage_id IS NULL
          AND r.start_at <= :expired_before AND r.start_at < :target_start
        ORDER BY r.start_at, r.reservation_id
        """,
        {
            "user_id": reservation.user_id,
            "expired_before": clock.to_db(now - CHECK_IN_WINDOW),
            "target_start": clock.to_db(reservation.start_at),
        },
    ).fetchall()
    for (earlier_id,) in rows:
        earlier = _load(db, earlier_id)
        _save_timeout(db, earlier, earlier.handle_timeout(now))


def _handle_request(db, user_id, reservation_id, now, missing_message, action):
    """본인 예약을 읽고, 시간 초과 처리를 먼저 저장한 뒤 요청을 처리한다 (D-06, R-51).

    요청이 거부되어도 앞서 실행한 시간 초과 처리는 커밋한다. 거부 사유는 커밋 뒤에 알린다.
    """
    error = None
    with write_transaction(db):
        reservation = _load(db, reservation_id)
        # 다른 학생의 예약은 존재 여부도 알리지 않는다 (NFR-03).
        if reservation is None or reservation.user_id != user_id:
            raise ReservationError(missing_message)
        # 같은 학생의 더 이른 미처리 No-show가 있으면 먼저 처리한다 (occurred_at 순서 유지, R-71).
        _process_earlier_no_shows(db, reservation, now)
        reservation = _load(db, reservation_id)
        outcome = reservation.handle_timeout(now)
        _save_timeout(db, reservation, outcome)
        try:
            action(reservation, outcome)
        except ReservationError as rejected:
            error = rejected
    if error is not None:
        raise error
    return reservation


def cancel_reservation(db, user_id: str, reservation_id: int, now: datetime) -> Reservation:
    """본인 예약만 직접 취소한다 (R-30~R-35, D-01, D-06). 상태 판단은 상태 객체가 한다."""

    def action(reservation, outcome):
        if outcome == TIMEOUT_NO_SHOW:
            raise ReservationError(MSG_CHECK_IN_EXPIRED)
        reservation.cancel("USER_CANCEL", now)
        db.execute(
            "UPDATE Reservations SET status = ?, cancelled_at = ?, cancel_reason = ? "
            "WHERE reservation_id = ? AND status = 'CONFIRMED'",
            (reservation.status, reservation.cancelled_at, reservation.cancel_reason, reservation_id),
        )

    return _handle_request(db, user_id, reservation_id, now, MSG_NO_RESERVATION, action)


def check_in(db, user_id: str, reservation_id: int, now: datetime) -> Reservation:
    """본인 예약을 체크인한다 (R-40~R-43, D-06).

    SeatUsages.reservation_id의 UNIQUE 제약이 중복 이용 기록을 한 번 더 막는다.
    예약 제한 중이어도 기존 예약은 체크인할 수 있다 (R-43): 제한은 검사하지 않는다.
    """

    def action(reservation, outcome):
        if outcome == TIMEOUT_NO_SHOW:
            raise ReservationError(MSG_CHECK_IN_EXPIRED)
        reservation.check_in(now)
        db.execute(
            "INSERT INTO SeatUsages (reservation_id, check_in_at) VALUES (?, ?)",
            (reservation_id, reservation.check_in_at),
        )

    return _handle_request(db, user_id, reservation_id, now, MSG_NO_TARGET, action)


def check_out(db, user_id: str, reservation_id: int, now: datetime) -> Reservation:
    """본인의 이용 중 예약을 체크아웃한다.

    현재 < E 이면 MANUAL(R-50). 현재 ≥ E 이고 자동 종료 전이면 시간 초과 처리로
    AUTO, check_out_at = E (R-51). 이미 종료된 이용은 바꾸지 않는다 (R-53).
    결과는 반환된 예약의 end_type으로 구분한다.
    """

    def action(reservation, outcome):
        if outcome == TIMEOUT_AUTO_END:
            return
        if outcome == TIMEOUT_NO_SHOW:
            raise ReservationError(MSG_CHECK_IN_EXPIRED)
        reservation.check_out(now)
        updated = db.execute(
            "UPDATE SeatUsages SET check_out_at = ?, end_type = ? "
            "WHERE reservation_id = ? AND check_out_at IS NULL",
            (reservation.check_out_at, reservation.end_type, reservation_id),
        ).rowcount
        if updated != 1:
            raise ReservationError(MSG_ALREADY_COMPLETED)

    return _handle_request(db, user_id, reservation_id, now, MSG_NO_TARGET, action)


def list_user_reservations(db, user_id: str, now: datetime) -> list[dict]:
    """UI-03 본인 예약 목록과 항목별 표시 상태. 상태 이름은 reservation_status_label과 같다."""
    rows = db.execute(
        """
        SELECT r.*, u.usage_id, u.check_in_at, u.check_out_at, u.end_type
        FROM Reservations r
        LEFT JOIN SeatUsages u ON u.reservation_id = r.reservation_id
        WHERE r.user_id = ?
        ORDER BY r.start_at DESC, r.reservation_id DESC
        """,
        (user_id,),
    ).fetchall()
    items = []
    for row in rows:
        start = clock.from_db(row["start_at"])
        end = clock.from_db(row["end_at"])
        label = reservation_status_label(row, now)
        item = {
            "reservation_id": row["reservation_id"],
            "seat_id": row["seat_id"],
            "time_label": f"{start:%Y-%m-%d %H:%M}~{end:%H:%M}",
            "status_label": label,
            "detail": "",
            "can_cancel": False,
            "can_check_in": False,
            "can_check_out": False,
        }
        if label == "취소됨":
            item["detail"] = (
                "취소 사유: 미체크인 자동 취소 (No-show)"
                if row["cancel_reason"] == "NO_SHOW"
                else "취소 사유: 사용자 취소"
            )
        elif label == "이용 완료":
            checked_in = clock.from_db(row["check_in_at"])
            checked_out = clock.from_db(row["check_out_at"])
            kind = "수동 체크아웃" if row["end_type"] == "MANUAL" else "자동 종료"
            item["detail"] = f"체크인 {checked_in:%H:%M:%S} · 종료 {checked_out:%H:%M:%S} ({kind})"
        elif label == "이용 시간 종료":
            item["detail"] = (
                f"체크인 {clock.from_db(row['check_in_at']):%H:%M:%S} · "
                f"예약 종료 시각 {end:%H:%M:%S}에 자동 종료됩니다."
            )
        elif label == "이용 중":
            item["detail"] = f"체크인 {clock.from_db(row['check_in_at']):%H:%M:%S}"
            item["can_check_out"] = True
        elif label == "체크인 전":
            item["detail"] = "예약 시작 시각부터 15분 이내에 체크인할 수 있습니다."
            item["can_cancel"] = True
            item["can_check_in"] = True
        items.append(item)
    return items


def reservation_status_label(row, now: datetime) -> str:
    """예약 행(Reservations + SeatUsages 열)의 처리 상태 이름. 학생 UI-03과 관리자 UI-06이 같이 쓴다."""
    start = clock.from_db(row["start_at"])
    end = clock.from_db(row["end_at"])
    if row["status"] == "CANCELLED":
        return "취소됨"
    if row["usage_id"] is not None and row["check_out_at"] is not None:
        return "이용 완료"
    if row["usage_id"] is not None:
        # R-54: 종료 시각이 지난 이용은 자동 종료 처리 전이라도 "이용 중"으로 표시하지 않는다.
        return "이용 시간 종료" if now >= end else "이용 중"
    return "체크인 전" if now < start + CHECK_IN_WINDOW else "체크인 시간 만료"
