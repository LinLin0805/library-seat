"""예약의 State 패턴 (design.pdf 7.4.6, 02-spec 3.2~3.3).

Reservation이 Context이고, 상태별 동작은 ReservationState 구현 클래스가 판단한다.
상태 객체는 DB에 저장하지 않고 Reservations.status와 SeatUsages 기록으로 매번 구성한다.

작업 2에서는 취소 동작과 PendingCheckIn·Cancelled 상태를 구현한다.
체크인·체크아웃(작업 3)과 시간 초과 처리(작업 4)는 해당 작업에서 채운다.
InUse·Completed는 상태 판별과 취소 거부 안내에 필요한 만큼만 둔다.
"""

from datetime import datetime, timedelta

from .clock import from_db, to_db

CHECK_IN_WINDOW = timedelta(minutes=15)

MSG_ALREADY_CANCELLED = "이미 취소된 예약입니다."
MSG_ALREADY_COMPLETED = "이미 이용이 종료된 예약입니다."
MSG_IN_USE_CANCEL = "이용 중인 예약은 취소할 수 없습니다. 이용을 마치려면 체크아웃해 주세요."
MSG_CHECK_IN_EXPIRED = "체크인 가능 시간이 지났습니다."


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
        self.usage = usage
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


class ReservationState:
    name = ""

    def cancel(self, reservation: Reservation, reason: str, now: datetime) -> None:
        raise NotImplementedError

    def check_in(self, reservation: Reservation, now: datetime) -> None:
        raise NotImplementedError("체크인은 작업 3에서 구현한다.")

    def check_out(self, reservation: Reservation, now: datetime) -> None:
        raise NotImplementedError("체크아웃은 작업 3에서 구현한다.")

    def handle_timeout(self, reservation: Reservation, now: datetime) -> None:
        raise NotImplementedError("시간 초과 처리는 작업 4에서 구현한다.")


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


class InUseState(ReservationState):
    name = "IN_USE"

    def cancel(self, reservation, reason, now):
        raise ReservationError(MSG_IN_USE_CANCEL)


class CancelledState(ReservationState):
    name = "CANCELLED"

    def cancel(self, reservation, reason, now):
        raise ReservationError(MSG_ALREADY_CANCELLED)


class CompletedState(ReservationState):
    name = "COMPLETED"

    def cancel(self, reservation, reason, now):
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
