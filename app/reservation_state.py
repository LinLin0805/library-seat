"""예약의 State 패턴 (design.pdf 7.4.6, 02-spec 3.2~3.3).

Reservation이 Context이고, 상태별 동작은 ReservationState 구현 클래스가 판단한다.
상태 객체는 DB에 저장하지 않고 Reservations.status와 SeatUsages 기록으로 매번 구성한다.

작업 2: 취소 동작. 작업 3: 체크인·체크아웃. 작업 4: 시간 초과 처리(handle_timeout).

handle_timeout은 기한이 지났을 때만 상태를 바꾸고, 바꾼 결과를 TIMEOUT_NO_SHOW 또는
TIMEOUT_AUTO_END로 돌려준다. 저장은 reservations 모듈이 같은 트랜잭션에서 한다.
"""

from datetime import datetime, timedelta

from .clock import from_db, to_db

CHECK_IN_WINDOW = timedelta(minutes=15)

MSG_ALREADY_CANCELLED = "이미 취소된 예약입니다."
MSG_ALREADY_COMPLETED = "이미 이용이 종료된 예약입니다."
MSG_IN_USE_CANCEL = "이용 중인 예약은 취소할 수 없습니다. 이용을 마치려면 체크아웃해 주세요."
MSG_CHECK_IN_EXPIRED = "체크인 가능 시간이 지났습니다."
MSG_ALREADY_CHECKED_IN = "이미 체크인한 예약입니다. 현재 이용 중입니다."
MSG_NOT_CHECKED_IN = "아직 이용이 시작되지 않았습니다. 먼저 체크인해 주세요."

TIMEOUT_NO_SHOW = "NO_SHOW"
TIMEOUT_AUTO_END = "AUTO_END"


def check_in_too_early_message(reservation) -> str:
    return (
        "예약 시작 시각 전에는 체크인할 수 없습니다. "
        f"(예약 시간: {reservation.start_at:%Y-%m-%d %H:%M}~{reservation.end_at:%H:%M})"
    )


class ReservationError(Exception):
    """요청을 거부할 때 사용자에게 보여 줄 사유를 담는다."""


class Reservation:
    """Context. 요청을 현재 상태 객체에 위임한다."""

    def __init__(self, row, usage=None):
        self.reservation_id = row["reservation_id"]
        self.user_id = row["user_id"]
        self.seat_id = row["seat_id"]
        self.start_at = from_db(row["start_at"])
        self.end_at = from_db(row["end_at"])
        self.status = row["status"]
        self.cancelled_at = row["cancelled_at"]
        self.cancel_reason = row["cancel_reason"]
        self.check_in_at = usage["check_in_at"] if usage is not None else None
        self.check_out_at = usage["check_out_at"] if usage is not None else None
        self.end_type = usage["end_type"] if usage is not None else None
        self._state = state_for(self.status, usage)

    @property
    def state(self) -> "ReservationState":
        return self._state

    def set_state(self, state: "ReservationState") -> None:
        self._state = state

    @property
    def check_in_deadline(self) -> datetime:
        """체크인·직접 취소 마감 시각(S + 15분). 이 시각부터는 불가능하다 (D-01)."""
        return self.start_at + CHECK_IN_WINDOW

    def cancel(self, reason: str, now: datetime) -> None:
        self._state.cancel(self, reason, now)

    def check_in(self, now: datetime) -> None:
        self._state.check_in(self, now)

    def check_out(self, now: datetime) -> None:
        self._state.check_out(self, now)

    def handle_timeout(self, now: datetime) -> str | None:
        return self._state.handle_timeout(self, now)


class ReservationState:
    name = ""

    def cancel(self, reservation: Reservation, reason: str, now: datetime) -> None:
        raise NotImplementedError

    def check_in(self, reservation: Reservation, now: datetime) -> None:
        raise NotImplementedError

    def check_out(self, reservation: Reservation, now: datetime) -> None:
        raise NotImplementedError

    def handle_timeout(self, reservation: Reservation, now: datetime) -> str | None:
        """기본: 처리할 것이 없다. Cancelled·Completed는 변경하지 않는다 (3.3)."""
        return None


class PendingCheckInState(ReservationState):
    """예약 생성 후 체크인 전. 예약 시작 전과 체크인 가능 시간대를 모두 포함한다."""

    name = "PENDING_CHECK_IN"

    def cancel(self, reservation, reason, now):
        # D-01: 현재 < S + 15분이면 직접 취소 가능. S + 15분부터는 불가.
        if now >= reservation.check_in_deadline:
            raise ReservationError(MSG_CHECK_IN_EXPIRED)
        reservation.status = "CANCELLED"
        reservation.cancelled_at = to_db(now)
        reservation.cancel_reason = reason
        reservation.set_state(CANCELLED)

    def check_in(self, reservation, now):
        # R-40, D-01: S ≤ 현재 < S + 15분
        if now < reservation.start_at:
            raise ReservationError(check_in_too_early_message(reservation))
        if now >= reservation.check_in_deadline:
            # 서비스가 시간 초과 처리를 먼저 하므로 보통은 여기까지 오지 않는다 (R-41, D-06).
            raise ReservationError(MSG_CHECK_IN_EXPIRED)
        reservation.check_in_at = to_db(now)
        reservation.set_state(IN_USE)

    def check_out(self, reservation, now):
        raise ReservationError(MSG_NOT_CHECKED_IN)

    def handle_timeout(self, reservation, now):
        # R-60, R-61: S + 15분에 도달한 미체크인 예약은 NO_SHOW로 자동 취소한다.
        # 취소 시각과 No-show 발생 시각은 실제 처리 시각이 아니라 S + 15분이다.
        if now < reservation.check_in_deadline:
            return None
        reservation.status = "CANCELLED"
        reservation.cancelled_at = to_db(reservation.check_in_deadline)
        reservation.cancel_reason = "NO_SHOW"
        reservation.set_state(CANCELLED)
        return TIMEOUT_NO_SHOW


class InUseState(ReservationState):
    name = "IN_USE"

    def cancel(self, reservation, reason, now):
        raise ReservationError(MSG_IN_USE_CANCEL)

    def check_in(self, reservation, now):
        # R-42: 기록을 중복 생성하지 않고 현재 상태를 안내한다.
        raise ReservationError(MSG_ALREADY_CHECKED_IN)

    def check_out(self, reservation, now):
        # R-50: 현재 < E 이면 MANUAL, check_out_at = 요청 시각
        if now >= reservation.end_at:
            # R-51: 종료 시각이 지났으면 MANUAL이 아니라 시간 초과 처리(AUTO)로 끝낸다.
            self.handle_timeout(reservation, now)
            return
        reservation.check_out_at = to_db(now)
        reservation.end_type = "MANUAL"
        reservation.set_state(COMPLETED)

    def handle_timeout(self, reservation, now):
        # R-51, R-52: 예약 종료 시각에 도달한 이용은 AUTO로 종료한다. check_out_at = E.
        if now < reservation.end_at:
            return None
        reservation.check_out_at = to_db(reservation.end_at)
        reservation.end_type = "AUTO"
        reservation.set_state(COMPLETED)
        return TIMEOUT_AUTO_END


class CancelledState(ReservationState):
    name = "CANCELLED"

    def cancel(self, reservation, reason, now):
        raise ReservationError(MSG_ALREADY_CANCELLED)

    def check_in(self, reservation, now):
        raise ReservationError(MSG_ALREADY_CANCELLED)

    def check_out(self, reservation, now):
        raise ReservationError(MSG_ALREADY_CANCELLED)


class CompletedState(ReservationState):
    name = "COMPLETED"

    def cancel(self, reservation, reason, now):
        raise ReservationError(MSG_ALREADY_COMPLETED)

    def check_in(self, reservation, now):
        raise ReservationError(MSG_ALREADY_COMPLETED)

    def check_out(self, reservation, now):
        # R-53: 이미 종료된 이용은 다시 처리하지 않는다. 기존 종료 시각을 유지한다.
        raise ReservationError(MSG_ALREADY_COMPLETED)


PENDING_CHECK_IN = PendingCheckInState()
IN_USE = InUseState()
CANCELLED = CancelledState()
COMPLETED = CompletedState()


def state_for(status: str, usage) -> ReservationState:
    """저장 데이터에서 상태 객체를 구성한다 (design.pdf 7.4.6 마)."""
    if status == "CANCELLED":
        return CANCELLED
    if usage is None:
        return PENDING_CHECK_IN
    if usage["check_out_at"] is None:
        return IN_USE
    return COMPLETED
