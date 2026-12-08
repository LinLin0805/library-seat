"""작업 6: 관리자 조회 UI-05~07과 조회 API (02-spec F-10~F-12, 테스트 8)."""

import sqlite3

import pytest

from app import admin_queries
from app.db import get_db
from app.reservations import check_in, check_out, process_timeouts

from test_reservations import DAY, at, insert_reservation
from test_restrictions import run_at, setup_test_7
from test_usage import post

API_PATHS = ("/admin/api/seats", "/admin/api/records", "/admin/api/no-shows")
PAGE_PATHS = ("/admin/seats", "/admin/records", "/admin/no-shows")


def dump(app):
    with app.app_context():
        return list(get_db().iterdump())


@pytest.fixture
def scenario(app):
    """작업 2~4에서 생기는 기록 종류를 모두 만든다 (12-15 기준)."""
    ids = {}
    ids["manual"] = insert_reservation(app, "U-001", "A-01", "10:00", "12:00")
    ids["auto"] = insert_reservation(app, "U-002", "A-02", "10:00", "12:00")
    ids["user_cancel"] = insert_reservation(app, "U-002", "A-03", "14:00", "16:00")
    ids["no_show"] = insert_reservation(app, "U-001", "A-04", "14:00", "16:00")
    ids["pending"] = insert_reservation(app, "U-002", "A-05", "16:00", "18:00")
    with app.app_context():
        db = get_db()
        from app.reservations import cancel_reservation

        cancel_reservation(db, "U-002", ids["user_cancel"], at(f"{DAY} 09:00:00"))
        check_in(db, "U-001", ids["manual"], at(f"{DAY} 10:05:00"))
        check_in(db, "U-002", ids["auto"], at(f"{DAY} 10:06:00"))
        check_out(db, "U-001", ids["manual"], at(f"{DAY} 11:30:00"))
        process_timeouts(db, at(f"{DAY} 12:00:00"))
        process_timeouts(db, at(f"{DAY} 14:15:00"))
    return ids


def row_html(html, attr, value):
    start = html.index(f'{attr}="{value}"')
    return html[start : html.index("</tr>", start)]


# --- 테스트 8: 학생의 관리자 기능 접근 거부 ---------------------------------------------

def test_8_1_student_cannot_open_admin_records_page(client, login, fixed_clock, scenario):
    login("student1")
    response = client.get("/admin/records")
    html = response.get_data(as_text=True)
    assert response.status_code == 403
    assert "접근 권한이 없습니다" in html
    assert 'data-screen="UI-06"' not in html
    assert "U-002" not in html


def test_8_2_student_cannot_call_admin_api(client, login, fixed_clock, scenario):
    login("student1")
    for path in API_PATHS:
        response = client.get(path)
        body = response.get_data(as_text=True)
        assert response.status_code == 403, path
        assert response.get_json() == {"error": "접근 권한이 없습니다. 관리자만 조회할 수 있습니다."}, path
        assert "U-002" not in body, path


def test_admin_pages_and_api_require_login(client):
    for path in PAGE_PATHS:
        response = client.get(path)
        assert response.status_code == 302 and response.headers["Location"] == "/login", path
    for path in API_PATHS:
        response = client.get(path)
        assert response.status_code == 401, path
        assert "error" in response.get_json(), path


def test_all_student_pages_of_admin_are_forbidden(client, login, scenario):
    login("student2")
    for path in PAGE_PATHS:
        assert client.get(path).status_code == 403, path


# --- UI-05 좌석 현황 ----------------------------------------------------------------

def test_ui05_current_and_slot_are_separate_and_match_student(client, login, fixed_clock, app):
    in_use = insert_reservation(app, "U-001", "A-01", "10:00", "12:00")
    insert_reservation(app, "U-002", "A-06", "10:20", "11:00")
    cancelled = insert_reservation(app, "U-002", "A-03", "15:00", "16:00")
    pending = insert_reservation(app, "U-002", "A-05", "16:00", "18:00")
    with app.app_context():
        from app.reservations import cancel_reservation

        check_in(get_db(), "U-001", in_use, at(f"{DAY} 10:05:00"))
        cancel_reservation(get_db(), "U-002", cancelled, at(f"{DAY} 10:10:00"))

    # 10:30 현재: A-01 이용 중, A-06 예약 중 / 15:00~17:00 조회: A-03(취소)은 가능, A-05는 불가
    login("admin1")
    fixed_clock.set(at(f"{DAY} 10:30:00"))
    html = client.get(f"/admin/seats?date={DAY}&start=15:00&end=17:00").get_data(as_text=True)
    assert 'data-table="current"' in html and 'data-table="slot"' in html

    current = html[html.index('data-table="current"') : html.index('data-table="slot"')]
    assert "이용 중" in row_html(current, "data-seat", "A-01")
    assert "예약 중" in row_html(current, "data-seat", "A-06")
    assert "예약 가능" in row_html(current, "data-seat", "A-05")  # 미래 예약은 현재 상태에 영향 없음

    slot = html[html.index('data-table="slot"') :]
    assert "예약 가능" in row_html(slot, "data-seat", "A-03")  # 사용자 취소는 제외
    assert "예약 가능" in row_html(slot, "data-seat", "A-01")  # 시간대가 겹치지 않음
    assert "예약 불가" in row_html(slot, "data-seat", "A-05")
    assert f'data-reservation="{pending}"' in row_html(slot, "data-seat", "A-05")

    # 학생 화면과 같은 기준
    client.post("/logout")
    login("student1")
    student = client.get(f"/seats?date={DAY}&start=15:00&end=17:00&seat=A-05").get_data(as_text=True)
    assert 'data-seat="A-05" data-available="no"' in student
    assert 'data-seat="A-03" data-available="yes"' in student
    assert '<span data-field="current-status">예약 가능</span>' in student  # A-05는 지금 예약 가능

    # API도 같은 결과
    client.post("/logout")
    login("admin1")
    data = client.get(f"/admin/api/seats?date={DAY}&start=15:00&end=17:00").get_json()
    current_map = {s["seat_id"]: s["status"] for s in data["current"]}
    assert current_map["A-01"] == "이용 중" and current_map["A-06"] == "예약 중"
    slot_map = {s["seat_id"]: s for s in data["slot"]["seats"]}
    assert slot_map["A-05"]["available"] is False and slot_map["A-03"]["available"] is True
    assert slot_map["A-05"]["reservations"][0]["user_id"] == "U-002"


def test_ui05_guide_and_invalid_slot(client, login, fixed_clock):
    login("admin1")
    html = client.get("/admin/seats").get_data(as_text=True)
    assert 'data-result="guide"' in html and 'data-table="current"' in html
    html = client.get(f"/admin/seats?date={DAY}&start=09:07&end=09:37").get_data(as_text=True)
    assert "예약 시각은 10분 단위로 선택해 주세요." in html
    response = client.get(f"/admin/api/seats?date={DAY}&start=09:07&end=09:37")
    assert response.status_code == 400


# --- UI-06 예약·이용 기록 -------------------------------------------------------------

def test_ui06_distinguishes_every_record_type(client, login, fixed_clock, scenario):
    login("admin1")
    fixed_clock.set(at(f"{DAY} 15:00:00"))
    html = client.get("/admin/records").get_data(as_text=True)
    assert 'data-screen="UI-06"' in html

    manual = row_html(html, "data-reservation", scenario["manual"])
    assert "U-001" in manual and "A-01" in manual and "이용 완료" in manual
    assert f"{DAY} 10:05:00" in manual and f"수동 체크아웃 · {DAY} 11:30:00" in manual

    auto = row_html(html, "data-reservation", scenario["auto"])
    assert "U-002" in auto and f"{DAY} 10:06:00" in auto and f"자동 종료 · {DAY} 12:00:00" in auto

    user_cancel = row_html(html, "data-reservation", scenario["user_cancel"])
    assert "취소됨" in user_cancel and f"사용자 취소 · {DAY} 09:00:00" in user_cancel

    no_show = row_html(html, "data-reservation", scenario["no_show"])
    assert f"미체크인 자동 취소 (No-show) · {DAY} 14:15:00" in no_show

    pending = row_html(html, "data-reservation", scenario["pending"])
    assert "체크인 전" in pending

    records = {r["reservation_id"]: r for r in client.get("/admin/api/records").get_json()["records"]}
    assert records[scenario["manual"]]["end"]["code"] == "MANUAL"
    assert records[scenario["auto"]]["end"]["code"] == "AUTO"
    assert records[scenario["user_cancel"]]["cancel"]["code"] == "USER_CANCEL"
    assert records[scenario["no_show"]]["cancel"]["code"] == "NO_SHOW"
    assert records[scenario["pending"]]["cancel"] is None and records[scenario["pending"]]["end"] is None


# --- UI-07 No-show·예약 제한 현황 ------------------------------------------------------

def test_ui07_no_show_history_and_restrictions(client, login, fixed_clock, app):
    setup_test_7(app, "2026-12-01 10:15:00")
    run_at(app, "2026-12-31 10:20:00")
    login("admin1")

    fixed_clock.set(at("2027-01-07 10:14:59"))
    html = client.get("/admin/no-shows").get_data(as_text=True)
    user = row_html(html, "data-user", "U-001")
    assert '<td data-field="total">3</td>' in user
    # 최근 30일은 조회 시각 기준: [12-08 10:14:59, 01-07 10:14:59] → 12-15, 12-31 두 건
    assert '<td data-field="recent">2</td>' in user
    assert "적용 중 (종료 2027-01-07 10:15:00)" in user
    assert "없음" in row_html(html, "data-user", "U-002")
    restrictions = html[html.index('data-table="restrictions"') :]
    assert "적용 중" in restrictions
    assert "2026-12-31 10:15:00" in restrictions and "2027-01-07 10:15:00" in restrictions
    assert html.count("data-no-show=") == 3

    data = client.get("/admin/api/no-shows").get_json()
    [restriction] = data["restrictions"]
    trigger = max(data["no_shows"], key=lambda n: n["occurred_at"])
    assert restriction["trigger_no_show_id"] == trigger["no_show_id"]
    assert trigger["occurred_at"] == "2026-12-31 10:15:00"

    # 정확한 종료 시각에는 기간 종료
    fixed_clock.set(at("2027-01-07 10:15:00"))
    data = client.get("/admin/api/no-shows").get_json()
    assert data["restrictions"][0]["state"] == "기간 종료"
    assert {u["user_id"]: u["restricted"] for u in data["users"]} == {"U-001": False, "U-002": False}


# --- 조회 전용, 기록 없음·조회 실패 구분 --------------------------------------------------

def test_admin_queries_do_not_change_data(client, login, fixed_clock, app, scenario):
    """기한이 지났지만 아직 처리되지 않은 예약·이용이 있어도 관리자 조회는 처리하지 않는다."""
    expired = insert_reservation(app, "U-001", "A-08", "17:00", "18:00")
    in_use = insert_reservation(app, "U-002", "A-09", "18:00", "18:30")
    with app.app_context():
        check_in(get_db(), "U-002", in_use, at(f"{DAY} 18:01:00"))
    login("admin1")
    fixed_clock.set(at(f"{DAY} 18:40:00"))
    before = dump(app)
    for path in PAGE_PATHS + API_PATHS + (f"/admin/seats?date={DAY}&start=17:00&end=18:00",):
        assert client.get(path).status_code == 200, path
    assert dump(app) == before
    html = client.get("/admin/records").get_data(as_text=True)
    assert "체크인 시간 만료" in row_html(html, "data-reservation", expired)
    assert "이용 시간 종료" in row_html(html, "data-reservation", in_use)


def test_admin_connection_is_read_only(client, login, monkeypatch):
    def tries_to_write(db, now):
        db.execute("DELETE FROM Reservations")
        return []

    monkeypatch.setattr(admin_queries, "reservation_records", tries_to_write)
    login("admin1")
    html = client.get("/admin/records").get_data(as_text=True)
    assert "조회에 실패했습니다." in html


def test_empty_results_are_distinguished(client, login, fixed_clock):
    login("admin1")
    records = client.get("/admin/records").get_data(as_text=True)
    assert 'data-result="empty"' in records and "조회에 실패했습니다" not in records
    no_shows = client.get("/admin/no-shows").get_data(as_text=True)
    assert 'data-result="no-no-shows"' in no_shows and 'data-result="no-restrictions"' in no_shows
    assert client.get("/admin/api/records").get_json() == {"records": []}


@pytest.mark.parametrize(
    ("path", "func"),
    [
        ("/admin/seats", "seat_status"),
        ("/admin/records", "reservation_records"),
        ("/admin/no-shows", "no_show_overview"),
    ],
)
def test_load_failure_is_distinguished(client, login, monkeypatch, path, func):
    def broken(*_args, **_kwargs):
        raise sqlite3.OperationalError("db down")

    monkeypatch.setattr(admin_queries, func, broken)
    login("admin1")
    html = client.get(path).get_data(as_text=True)
    assert 'data-result="load-error"' in html
    assert "조회 결과가 없습니다" not in html
    api = client.get(path.replace("/admin/", "/admin/api/"))
    assert api.status_code == 500 and api.get_json() == {"error": "조회에 실패했습니다. 잠시 후 다시 시도해 주세요."}


def test_admin_has_no_write_endpoints(app):
    admin_rules = [r for r in app.url_map.iter_rules() if r.endpoint.startswith("admin.")]
    assert admin_rules
    for rule in admin_rules:
        assert rule.methods - {"GET", "HEAD", "OPTIONS"} == set(), rule
