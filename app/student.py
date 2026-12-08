"""학생 화면: UI-02 좌석 조회 및 예약, UI-03 나의 예약 및 이용."""

import sqlite3

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from . import clock, restrictions
from .auth import role_required
from .db import get_db
from .reservation_state import ReservationError
from .reservations import (
    CLOSE_TIME,
    OPEN_TIME,
    cancel_reservation,
    check_in,
    check_out,
    create_reservation,
    list_user_reservations,
    parse_slot,
    seat_overview,
    time_options,
)

bp = Blueprint("student", __name__)

MSG_LOAD_FAILED = "좌석 정보를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요."
MSG_SAVE_FAILED = "처리하지 못했습니다. 잠시 후 다시 시도해 주세요."


def _query_args(source) -> dict:
    return {key: source.get(key, "").strip() for key in ("date", "start", "end")}


@bp.route("/seats")
@role_required("USER")
def seats():
    now = clock.now()
    query = _query_args(request.args)
    selected_seat = request.args.get("seat", "").strip()
    if not query["date"]:
        query["date"] = now.strftime("%Y-%m-%d")

    slot = None
    query_error = None
    queried = bool(query["start"] or query["end"])
    if queried:
        try:
            slot = parse_slot(query["date"], query["start"], query["end"])
        except ReservationError as error:
            query_error = str(error)

    layout, seat_count, load_error = [], 0, None
    try:
        layout, seat_count = seat_overview(get_db(), now, slot)
    except sqlite3.Error:
        load_error = MSG_LOAD_FAILED

    selected = None
    if slot is not None and selected_seat:
        selected = next(
            (seat for row in layout for seat in row if seat["seat_id"] == selected_seat and seat["exists"]),
            None,
        )

    return render_template(
        "student/seats.html",
        query=query,
        slot=slot,
        queried=queried,
        query_error=query_error,
        load_error=load_error,
        layout=layout,
        seat_count=seat_count,
        selected=selected,
        time_options=time_options(),
        open_time=OPEN_TIME,
        close_time=CLOSE_TIME,
    )


@bp.post("/seats/reserve")
@role_required("USER")
def reserve():
    query = _query_args(request.form)
    seat_id = request.form.get("seat_id", "").strip()
    back = url_for("student.seats", **query, seat=seat_id)
    try:
        slot = parse_slot(query["date"], query["start"], query["end"])
        create_reservation(get_db(), g.user["user_id"], seat_id, slot, clock.now())
    except ReservationError as error:
        flash(str(error), "error")
        return redirect(back)
    except sqlite3.Error:
        flash(MSG_SAVE_FAILED, "error")
        return redirect(back)
    flash(f"예약이 완료되었습니다. ({seat_id}, {slot.label})", "success")
    return redirect(back)


@bp.route("/my/reservations")
@role_required("USER")
def my_reservations():
    load_error = None
    items = []
    try:
        items = list_user_reservations(get_db(), g.user["user_id"], clock.now())
    except sqlite3.Error:
        load_error = "예약 내역을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요."
    return render_template("student/my_reservations.html", items=items, load_error=load_error)


@bp.route("/my/restriction")
@role_required("USER")
def my_restriction():
    """UI-04: 본인의 예약 제한 여부와 종료 시각 (F-06). 조회 실패를 '제한 없음'으로 표시하지 않는다."""
    load_error = None
    restriction = None
    try:
        row = restrictions.active_restriction(get_db(), g.user["user_id"], clock.now())
        if row is not None:
            restriction = {"end_text": restrictions.restriction_end_text(row)}
    except sqlite3.Error:
        load_error = "예약 제한 상태를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요."
    return render_template(
        "student/restriction.html", restriction=restriction, load_error=load_error
    )


@bp.post("/my/reservations/<int:reservation_id>/cancel")
@role_required("USER")
def cancel(reservation_id):
    try:
        cancel_reservation(get_db(), g.user["user_id"], reservation_id, clock.now())
    except ReservationError as error:
        flash(str(error), "error")
    except sqlite3.Error:
        flash(MSG_SAVE_FAILED, "error")
    else:
        flash("예약을 취소했습니다.", "success")
    return redirect(url_for("student.my_reservations"))


@bp.post("/my/reservations/<int:reservation_id>/check-in")
@role_required("USER")
def check_in_view(reservation_id):
    try:
        reservation = check_in(get_db(), g.user["user_id"], reservation_id, clock.now())
    except ReservationError as error:
        flash(str(error), "error")
    except sqlite3.Error:
        flash(MSG_SAVE_FAILED, "error")
    else:
        at = clock.from_db(reservation.check_in_at)
        flash(f"체크인했습니다. 좌석 {reservation.seat_id} 이용을 시작합니다. ({at:%H:%M:%S})", "success")
    return redirect(url_for("student.my_reservations"))


@bp.post("/my/reservations/<int:reservation_id>/check-out")
@role_required("USER")
def check_out_view(reservation_id):
    try:
        reservation = check_out(get_db(), g.user["user_id"], reservation_id, clock.now())
    except ReservationError as error:
        flash(str(error), "error")
    except sqlite3.Error:
        flash(MSG_SAVE_FAILED, "error")
    else:
        at = clock.from_db(reservation.check_out_at)
        if reservation.end_type == "AUTO":
            # R-51: 종료 시각이 지난 요청은 시간 초과 처리로 자동 종료한 결과를 안내한다.
            flash(
                f"예약 종료 시각이 지나 자동으로 이용을 종료했습니다. "
                f"(좌석 {reservation.seat_id}, 종료 시각 {at:%H:%M:%S})",
                "info",
            )
        else:
            flash(f"체크아웃했습니다. 좌석 {reservation.seat_id} 이용을 종료했습니다. ({at:%H:%M:%S})", "success")
    return redirect(url_for("student.my_reservations"))
