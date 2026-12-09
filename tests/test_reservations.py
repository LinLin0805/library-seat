"""작업 2: 좌석 조회·예약·취소 (02-spec 8장 테스트 1 ①②, 2, 3, 4와 동시 예약)."""

import threading
from datetime import datetime

import pytest

from app.clock import KST
from app.db import get_db
from app.reservation_state import ReservationError
from app.reservations import (
    MSG_NOT_FUTURE,
    MSG_OUTSIDE_HOURS,
    MSG_SEAT_TAKEN,
    MSG_TIME_UNIT,
    MSG_TOO_LONG,
    MSG_TOO_SHORT,
    MSG_USER_OVERLAP,
    create_reservation,
    parse_slot,
)

DAY = "2026-12-15"


def at(text: str) -> datetime:
    """'2026-12-15 09:00:00' 형식의 Asia/Seoul 시각."""
    return datetime.fromisoformat(text).replace(tzinfo=KST)


def reserve(client, seat, start, end, day=DAY):
    return client.post(
        "/seats/reserve",
        data={"seat_id": seat, "date": day, "start": start, "end": end},
        follow_redirects=True,
    )


def reservations(app, **where):
    sql = "SELECT * FROM Reservations"
    if where:
        sql += " WHERE " + " AND ".join(f"{key} = :{key}" for key in where)
    with app.app_context():
        return get_db().execute(sql + " ORDER BY reservation_id", where).fetchall()


def insert_reservation(app, user_id, seat_id, start, end, day=DAY, now="2026-12-14 08:00:00"):
    """다른 학생의 예약 등 사전 조건을 서비스 계층으로 만든다."""
    with app.app_context():
        return create_reservation(
            get_db(), user_id, seat_id, parse_slot(day, start, end), at(now)
        )


def seat_link(html, seat_id):
    marker = f'data-seat="{seat_id}"'
    index = html.index(marker)
    return html[index : html.index(">", index)]


# --- 테스트 1 ①②: 정상 흐름 (조회 → 예약) -----------------------------------

def test_1_query_then_reserve(client, login, fixed_clock, app):
    fixed_clock.set(at("2026-12-14 20:00:00"))
    login("student1")

    # ① 12-15 10:00~12:00 조회: A-01은 선택 시간대에 예약 가능
    page = client.get(f"/seats?date={DAY}&start=10:00&end=12:00&seat=A-01")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert 'data-available="yes"' in seat_link(html, "A-01")
    assert '<span data-field="slot-available">예약 가능</span>' in html

    # ② A-01 10:00~12:00 예약 성공
    result = reserve(client, "A-01", "10:00", "12:00")
    assert "예약이 완료되었습니다." in result.get_data(as_text=True)
    rows = reservations(app, seat_id="A-01")
    assert len(rows) == 1
    assert rows[0]["user_id"] == "U-001"
    assert rows[0]["start_at"] == "2026-12-15T10:00:00+09:00"
    assert rows[0]["end_at"] == "2026-12-15T12:00:00+09:00"
    assert rows[0]["status"] == "CONFIRMED"

    # 예약 후 같은 시간대 조회에서는 A-01이 예약 불가로 바뀐다
    html = client.get(f"/seats?date={DAY}&start=10:00&end=12:00").get_data(as_text=True)
    assert 'data-available="no"' in seat_link(html, "A-01")


# --- 테스트 2: 같은 좌석 겹침과 [시작, 종료) 연속 예약 ------------------------

def test_2_same_seat_overlap_and_back_to_back(client, login, fixed_clock, app):
    insert_reservation(app, "U-002", "A-01", "14:00", "16:00")
    fixed_clock.set(at("2026-12-15 09:00:00"))
    login("student1")

    # ① 15:00~17:00: 기존 좌석 예약과 겹쳐 거부
    assert MSG_SEAT_TAKEN in reserve(client, "A-01", "15:00", "17:00").get_data(as_text=True)
    # ② 16:00~18:00: 허용
    assert "예약이 완료되었습니다." in reserve(client, "A-01", "16:00", "18:00").get_data(as_text=True)
    # ③ 12:00~14:00: 허용
    assert "예약이 완료되었습니다." in reserve(client, "A-01", "12:00", "14:00").get_data(as_text=True)

    mine = [(r["start_at"][11:16], r["end_at"][11:16]) for r in reservations(app, user_id="U-001")]
    assert mine == [("16:00", "18:00"), ("12:00", "14:00")]


# --- 테스트 3: 같은 학생의 다른 좌석 시간 겹침 -------------------------------

def test_3_same_student_overlap_on_other_seat(client, login, fixed_clock, app):
    insert_reservation(app, "U-001", "A-01", "10:00", "12:00")
    fixed_clock.set(at("2026-12-15 08:00:00"))
    login("student1")

    # ① A-02 11:00~13:00: 본인의 기존 예약과 겹쳐 거부
    assert MSG_USER_OVERLAP in reserve(client, "A-02", "11:00", "13:00").get_data(as_text=True)
    # ② A-02 12:00~14:00: 허용
    assert "예약이 완료되었습니다." in reserve(client, "A-02", "12:00", "14:00").get_data(as_text=True)

    # ③ A-01 예약을 직접 취소한 뒤 A-02 10:00~12:00 예약 성공
    a01 = reservations(app, user_id="U-001", seat_id="A-01")[0]
    cancelled = client.post(
        f"/my/reservations/{a01['reservation_id']}/cancel", follow_redirects=True
    )
    assert "예약을 취소했습니다." in cancelled.get_data(as_text=True)
    a01 = reservations(app, reservation_id=a01["reservation_id"])[0]
    assert (a01["status"], a01["cancel_reason"]) == ("CANCELLED", "USER_CANCEL")
    assert a01["cancelled_at"] == "2026-12-15T08:00:00+09:00"
    assert "예약이 완료되었습니다." in reserve(client, "A-02", "10:00", "12:00").get_data(as_text=True)


# --- 테스트 4: 운영 시간, 10분 단위, 최소 20분, 최대 4시간 --------------------

@pytest.mark.parametrize(
    ("case", "start", "end", "expected"),
    [
        ("①", "07:50", "08:30", MSG_OUTSIDE_HOURS),
        ("②", "08:00", "08:20", None),
        ("③", "21:40", "22:00", None),
        ("④", "21:50", "22:10", MSG_OUTSIDE_HOURS),
        ("⑤", "09:07", "09:37", MSG_TIME_UNIT),
        ("⑥", "09:20", "09:30", MSG_TOO_SHORT),
        ("⑦", "09:20", "09:40", None),
        ("⑧", "09:20", "13:20", None),
        ("⑨", "09:20", "13:30", MSG_TOO_LONG),
    ],
)
def test_4_time_rules(client, login, fixed_clock, app, case, start, end, expected):
    fixed_clock.set(at("2026-12-14 20:00:00"))
    login("student1")
    html = reserve(client, "A-05", start, end).get_data(as_text=True)
    saved = reservations(app, seat_id="A-05")
    if expected is None:
        assert "예약이 완료되었습니다." in html, case
        assert len(saved) == 1, case
    else:
        assert expected in html, case
        assert saved == [], case


# --- 추가 규칙 ----------------------------------------------------------------

def test_start_must_be_after_server_time(client, login, fixed_clock, app):
    """D-04: 시작 시각이 현재와 같거나 지났으면 거부."""
    fixed_clock.set(at("2026-12-15 10:00:00"))
    login("student1")
    assert MSG_NOT_FUTURE in reserve(client, "A-01", "10:00", "11:00").get_data(as_text=True)
    assert MSG_NOT_FUTURE in reserve(client, "A-01", "09:50", "11:00").get_data(as_text=True)
    assert "예약이 완료되었습니다." in reserve(client, "A-01", "10:10", "11:00").get_data(as_text=True)


def test_first_failing_rule_is_reported(client, login, fixed_clock):
    """여러 조건을 위반하면 정해진 순서의 첫 사유만 안내한다 (10분 단위 → 길이)."""
    fixed_clock.set(at("2026-12-14 20:00:00"))
    login("student1")
    html = reserve(client, "A-01", "09:07", "09:15").get_data(as_text=True)
    assert MSG_TIME_UNIT in html
    assert MSG_TOO_SHORT not in html


def test_expired_unchecked_reservation_does_not_block(client, login, fixed_clock, app):
    """D-06: 체크인 기한이 지난 미체크인 예약은 점유·좌석 상태 계산에서 제외."""
    insert_reservation(app, "U-002", "A-01", "14:00", "16:00")
    login("student1")

    fixed_clock.set(at("2026-12-15 14:14:59"))
    html = client.get(f"/seats?date={DAY}&start=14:20&end=16:00&seat=A-01").get_data(as_text=True)
    assert 'data-available="no"' in seat_link(html, "A-01")
    assert '<span data-field="current-status">예약 중</span>' in html

    fixed_clock.set(at("2026-12-15 14:15:00"))
    html = client.get(f"/seats?date={DAY}&start=14:20&end=16:00&seat=A-01").get_data(as_text=True)
    assert 'data-available="yes"' in seat_link(html, "A-01")
    assert '<span data-field="current-status">예약 가능</span>' in html


def test_future_reservation_keeps_current_status_available(client, login, fixed_clock, app):
    """3.1: 미래 시간대에 예약이 있어도 현재 유효한 예약이 없으면 현재 상태는 예약 가능."""
    insert_reservation(app, "U-002", "A-01", "14:00", "16:00")
    fixed_clock.set(at("2026-12-15 09:00:00"))
    login("student1")
    html = client.get(f"/seats?date={DAY}&start=14:00&end=15:00&seat=A-01").get_data(as_text=True)
    assert '<span data-field="current-status">예약 가능</span>' in html
    assert '<span data-field="slot-available">예약 불가</span>' in html
    assert "예약하기" not in html


def test_seat_page_guides_before_query(client, login, fixed_clock):
    login("student1")
    html = client.get("/seats").get_data(as_text=True)
    assert 'data-result="guide"' in html
    assert "예약하기" not in html


# --- 취소 규칙 -------------------------------------------------------------------

def test_cancel_boundary_and_states(client, login, fixed_clock, app):
    """D-01: S + 15분 직전까지 취소 가능. 이미 취소된 예약은 다시 취소할 수 없다."""
    rid = insert_reservation(app, "U-001", "A-01", "14:00", "16:00")
    login("student1")

    fixed_clock.set(at("2026-12-15 14:14:59"))
    html = client.get("/my/reservations").get_data(as_text=True)
    assert "체크인 전" in html and "예약 취소" in html
    assert "예약을 취소했습니다." in client.post(
        f"/my/reservations/{rid}/cancel", follow_redirects=True
    ).get_data(as_text=True)

    again = client.post(f"/my/reservations/{rid}/cancel", follow_redirects=True)
    assert "이미 취소된 예약입니다." in again.get_data(as_text=True)


def test_cancel_after_deadline_is_rejected(client, login, fixed_clock, app):
    """D-06: 기한이 지난 취소 요청은 거부한다. 시간 초과 처리(NO_SHOW)는 작업 4에서 함께 실행된다."""
    rid = insert_reservation(app, "U-001", "A-01", "14:00", "16:00")
    login("student1")
    fixed_clock.set(at("2026-12-15 14:15:00"))
    html = client.get("/my/reservations").get_data(as_text=True)
    assert "체크인 시간 만료" in html and "예약 취소" not in html
    response = client.post(f"/my/reservations/{rid}/cancel", follow_redirects=True)
    assert "체크인 가능 시간이 지났습니다." in response.get_data(as_text=True)
    assert reservations(app, reservation_id=rid)[0]["cancel_reason"] == "NO_SHOW"


def test_student_cannot_cancel_others_reservation(client, login, fixed_clock, app):
    """R-30, NFR-03: 다른 학생의 예약은 취소할 수 없고 목록에도 보이지 않는다."""
    rid = insert_reservation(app, "U-002", "A-03", "14:00", "16:00")
    fixed_clock.set(at("2026-12-15 09:00:00"))
    login("student1")
    response = client.post(f"/my/reservations/{rid}/cancel", follow_redirects=True)
    assert "취소할 예약이 없습니다." in response.get_data(as_text=True)
    assert reservations(app, reservation_id=rid)[0]["status"] == "CONFIRMED"
    assert f'data-reservation="{rid}"' not in client.get("/my/reservations").get_data(as_text=True)


def test_reservation_pages_require_student(client, login):
    assert client.get("/my/reservations").status_code == 302
    login("admin1")
    assert client.get("/my/reservations").status_code == 403
    assert client.post("/seats/reserve", data={}).status_code == 403


# --- 동시 예약 (NFR-05) -----------------------------------------------------------

def test_concurrent_requests_save_only_one(app):
    """같은 좌석·시간대에 두 학생이 동시에 요청해도 한 건만 저장된다."""
    slot = parse_slot(DAY, "10:00", "12:00")
    now = at("2026-12-14 20:00:00")
    barrier = threading.Barrier(2)
    results = {}

    def attempt(user_id):
        with app.app_context():
            barrier.wait()
            try:
                results[user_id] = create_reservation(get_db(), user_id, "A-07", slot, now)
            except ReservationError as error:
                results[user_id] = str(error)

    threads = [threading.Thread(target=attempt, args=(uid,)) for uid in ("U-001", "U-002")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    saved = reservations(app, seat_id="A-07")
    assert len(saved) == 1
    outcomes = sorted(type(value).__name__ for value in results.values())
    assert outcomes == ["int", "str"]
    assert MSG_SEAT_TAKEN in [value for value in results.values() if isinstance(value, str)]


def seat_anchor(html, seat_id):
    """배치도에서 좌석 링크 전체(<a ...>표시</a>)."""
    start = html.rindex("<a", 0, html.index(f'data-seat="{seat_id}"'))
    return html[start : html.index("</a>", start)]


def test_selected_unavailable_seat_keeps_unavailable_mark(client, login, fixed_clock, app):
    """UI-02 ②: 예약 불가 좌석을 선택해도 배치도는 × 예약 불가를 유지하고, 선택은 테두리로 구분한다."""
    insert_reservation(app, "U-002", "A-01", "10:00", "12:00")
    fixed_clock.set(at("2026-12-14 20:00:00"))
    login("student1")

    html = client.get(f"/seats?date={DAY}&start=10:00&end=12:00&seat=A-01").get_data(as_text=True)
    anchor = seat_anchor(html, "A-01")
    assert 'class="seat unavailable picked"' in anchor
    assert 'data-available="no"' in anchor and 'aria-current="true"' in anchor
    assert "× A-01" in anchor and "✓" not in anchor
    assert '<span data-field="slot-available">예약 불가</span>' in html
    assert "예약하기</button>" not in html

    # 예약 가능한 좌석을 선택하면 기존 표시(✓ 선택됨)를 그대로 쓴다
    html = client.get(f"/seats?date={DAY}&start=10:00&end=12:00&seat=A-02").get_data(as_text=True)
    anchor = seat_anchor(html, "A-02")
    assert 'class="seat selected"' in anchor and "✓ A-02" in anchor
    assert 'aria-current="true"' in anchor
    unselected = seat_anchor(html, "A-01")
    assert 'class="seat unavailable"' in unselected and "aria-current" not in unselected
    assert "예약하기</button>" in html
