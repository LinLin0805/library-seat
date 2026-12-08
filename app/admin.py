"""관리자 화면 UI-05~07과 조회 API (02-spec F-10~F-12). 조회 전용이다.

- 화면과 API 모두 요청마다 서버에서 관리자 권한을 확인한다 (NFR-02, 테스트 8).
- 관리자 요청의 DB 연결은 PRAGMA query_only로 열어, 조회 중 업무 데이터가 바뀌지 않게 한다.
- 조회 실패와 조회 결과 없음, 권한 없음을 구분해 안내한다 (설계 7.3.4 마).
"""

import functools
import sqlite3

from flask import Blueprint, g, jsonify, render_template, request

from . import admin_queries, clock
from .auth import role_required
from .db import get_db
from .reservation_state import ReservationError
from .reservations import CLOSE_TIME, OPEN_TIME, parse_slot, time_options

bp = Blueprint("admin", __name__, url_prefix="/admin")

MSG_LOAD_FAILED = "조회에 실패했습니다. 잠시 후 다시 시도해 주세요."
MSG_API_LOGIN = "로그인이 필요합니다."
MSG_API_FORBIDDEN = "접근 권한이 없습니다. 관리자만 조회할 수 있습니다."


@bp.before_request
def _read_only_connection():
    # 관리자 기능은 조회만 한다. 이 요청의 연결에서는 쓰기가 거부된다.
    get_db().execute("PRAGMA query_only = ON")


def admin_api(view):
    """API용 권한 확인: 화면 이동 대신 JSON 오류(401/403)를 돌려준다."""

    @functools.wraps(view)
    def wrapped(**kwargs):
        if g.user is None:
            return jsonify(error=MSG_API_LOGIN), 401
        if g.user["role"] != "ADMIN":
            return jsonify(error=MSG_API_FORBIDDEN), 403
        try:
            result = view(**kwargs)
            if isinstance(result, tuple):
                body, status = result
                return jsonify(body), status
            return jsonify(result)
        except sqlite3.Error:
            return jsonify(error=MSG_LOAD_FAILED), 500

    return wrapped


def _slot_query():
    query = {key: request.args.get(key, "").strip() for key in ("date", "start", "end")}
    slot, error = None, None
    if query["start"] or query["end"]:
        try:
            slot = parse_slot(query["date"], query["start"], query["end"])
        except ReservationError as rejected:
            error = str(rejected)
    return query, slot, error


# --- 화면 -------------------------------------------------------------------------

@bp.route("/seats")
@role_required("ADMIN")
def seats():
    """UI-05 관리자 좌석 현황."""
    now = clock.now()
    query, slot, query_error = _slot_query()
    if not query["date"]:
        query["date"] = now.strftime("%Y-%m-%d")
    data, load_error = None, None
    try:
        data = admin_queries.seat_status(get_db(), now, slot)
    except sqlite3.Error:
        load_error = MSG_LOAD_FAILED
    return render_template(
        "admin/seats.html",
        query=query,
        slot=slot,
        query_error=query_error,
        data=data,
        load_error=load_error,
        time_options=time_options(),
        open_time=OPEN_TIME,
        close_time=CLOSE_TIME,
    )


@bp.route("/records")
@role_required("ADMIN")
def records():
    """UI-06 관리자 예약 및 이용 기록."""
    items, load_error = [], None
    try:
        items = admin_queries.reservation_records(get_db(), clock.now())
    except sqlite3.Error:
        load_error = MSG_LOAD_FAILED
    return render_template("admin/records.html", items=items, load_error=load_error)


@bp.route("/no-shows")
@role_required("ADMIN")
def no_shows():
    """UI-07 관리자 No-show 및 예약 제한 현황."""
    data, load_error = None, None
    try:
        data = admin_queries.no_show_overview(get_db(), clock.now())
    except sqlite3.Error:
        load_error = MSG_LOAD_FAILED
    return render_template("admin/no_shows.html", data=data, load_error=load_error)


# --- 조회 API ----------------------------------------------------------------------

@bp.route("/api/seats")
@admin_api
def api_seats():
    _query, slot, query_error = _slot_query()
    if query_error:
        return {"error": query_error}, 400
    return admin_queries.seat_status(get_db(), clock.now(), slot)


@bp.route("/api/records")
@admin_api
def api_records():
    return {"records": admin_queries.reservation_records(get_db(), clock.now())}


@bp.route("/api/no-shows")
@admin_api
def api_no_shows():
    return admin_queries.no_show_overview(get_db(), clock.now())
