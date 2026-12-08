"""작업 3: 체크인·체크아웃 (02-spec 8장 테스트 1 전체, 5 ①~④, 6 ①과 중복 방지)."""

import threading

import pytest

from app.db import get_db
from app.reservation_state import (
    MSG_ALREADY_CANCELLED,
    MSG_ALREADY_CHECKED_IN,
    MSG_ALREADY_COMPLETED,
    MSG_CHECK_IN_EXPIRED,
    MSG_CHECK_OUT_AFTER_END,
    MSG_NOT_CHECKED_IN,
    ReservationError,
)
from app.reservations import MSG_NO_TARGET, check_in

from test_reservations import DAY, at, insert_reservation, reservations, reserve, seat_link


def post(client, rid, action):
    return client.post(f"/my/reservations/{rid}/{action}", follow_redirects=True).get_data(as_text=True)


def usages(app, rid):
    with app.app_context():
        return get_db().execute(
            "SELECT * FROM SeatUsages WHERE reservation_id = ? ORDER BY usage_id", (rid,)
        ).fetchall()


def no_shows(app, rid):
    with app.app_context():
        return get_db().execute(
            "SELECT COUNT(*) FROM NoShowRecords WHERE reservation_id = ?", (rid,)
        ).fetchone()[0]


def seat_detail(client, seat, start, end):
    return client.get(f"/seats?date={DAY}&start={start}&end={end}&seat={seat}").get_data(as_text=True)


# --- 테스트 1: 정상 흐름 (조회 → 예약 → 체크인 → 체크아웃) ------------------------

def test_1_full_flow(client, login, fixed_clock, app):
    login("student1")

    # ① 12-14 20:00에 12-15 10:00~12:00 조회: A-01 예약 가능
    fixed_clock.set(at("2026-12-14 20:00:00"))
    html = seat_detail(client, "A-01", "10:00", "12:00")
    assert 'data-available="yes"' in seat_link(html, "A-01")

    # ② A-01 10:00~12:00 예약 성공
    assert "예약이 완료되었습니다." in reserve(client, "A-01", "10:00", "12:00").get_data(as_text=True)
    rid = reservations(app, seat_id="A-01")[0]["reservation_id"]

    # ③ 10:05:00 체크인 성공, 현재 상태 "이용 중"
    fixed_clock.set(at("2026-12-15 10:05:00"))
    html = client.get("/my/reservations").get_data(as_text=True)
    assert ">체크인</button>" in html
    assert "체크인했습니다." in post(client, rid, "check-in")
    [usage] = usages(app, rid)
    assert usage["check_in_at"] == "2026-12-15T10:05:00+09:00"
    assert usage["check_out_at"] is None and usage["end_type"] is None
    html = seat_detail(client, "A-01", "10:00", "12:00")
    assert '<span data-field="current-status">이용 중</span>' in html
    page = client.get("/my/reservations").get_data(as_text=True)
    assert '<span class="badge" data-field="status">이용 중</span>' in page
    assert ">체크아웃</button>" in page and ">체크인</button>" not in page

    # ④ 11:30:00 수동 체크아웃 성공 (MANUAL, 11:30:00)
    fixed_clock.set(at("2026-12-15 11:30:00"))
    assert "체크아웃했습니다." in post(client, rid, "check-out")
    [usage] = usages(app, rid)
    assert usage["end_type"] == "MANUAL"
    assert usage["check_out_at"] == "2026-12-15T11:30:00+09:00"
    assert reservations(app, reservation_id=rid)[0]["status"] == "CONFIRMED"

    # ⑤ 11:30:00에 현재 상태 "예약 가능", 11:40~12:00도 예약 가능
    html = seat_detail(client, "A-01", "11:40", "12:00")
    assert '<span data-field="current-status">예약 가능</span>' in html
    assert 'data-available="yes"' in seat_link(html, "A-01")
    assert '<span data-field="slot-available">예약 가능</span>' in html
    page = client.get("/my/reservations").get_data(as_text=True)
    assert '<span class="badge" data-field="status">이용 완료</span>' in page
    assert "수동 체크아웃" in page and ">체크아웃</button>" not in page

    # 남은 시간대는 실제로 다시 예약할 수 있다 (다른 학생)
    client.post("/logout")
    login("student2")
    assert "예약이 완료되었습니다." in reserve(client, "A-01", "11:40", "12:00").get_data(as_text=True)


# --- 테스트 5 ①~④: 체크인과 직접 취소의 15분 경계 -------------------------------

@pytest.mark.parametrize(
    ("case", "now", "action", "ok"),
    [
        ("①", "13:59:59", "check-in", False),
        ("②", "14:00:00", "check-in", True),
        ("③", "14:14:59", "check-in", True),
        ("④", "14:14:59", "cancel", True),
    ],
)
def test_5_boundary(client, login, fixed_clock, app, case, now, action, ok):
    rid = insert_reservation(app, "U-001", "A-01", "14:00", "16:00")
    login("student1")
    fixed_clock.set(at(f"{DAY} {now}"))
    html = post(client, rid, action)
    row = reservations(app, reservation_id=rid)[0]

    if action == "check-in" and ok:
        assert "체크인했습니다." in html, case
        [usage] = usages(app, rid)
        assert usage["check_in_at"] == f"{DAY}T{now}+09:00", case
        assert row["status"] == "CONFIRMED", case
    elif action == "check-in":
        # ① 시작 전 거부: 사유와 예약 시간을 안내하고 기록을 만들지 않는다
        assert "예약 시작 시각 전에는 체크인할 수 없습니다." in html, case
        assert "2026-12-15 14:00~16:00" in html, case
        assert usages(app, rid) == [], case
        assert row["status"] == "CONFIRMED", case
    else:
        # ④ 직접 취소 성공 (USER_CANCEL), No-show 0건
        assert "예약을 취소했습니다." in html, case
        assert (row["status"], row["cancel_reason"]) == ("CANCELLED", "USER_CANCEL"), case
        assert row["cancelled_at"] == f"{DAY}T{now}+09:00", case
        assert usages(app, rid) == [], case
    assert no_shows(app, rid) == 0, case


# --- 테스트 6 ①: 예약 종료 직전의 수동 체크아웃 ------------------------------------

def test_6_checkout_just_before_end(client, login, fixed_clock, app):
    rid = insert_reservation(app, "U-001", "A-01", "10:00", "12:00")
    login("student1")
    fixed_clock.set(at(f"{DAY} 10:05:00"))
    assert "체크인했습니다." in post(client, rid, "check-in")

    fixed_clock.set(at(f"{DAY} 11:59:59"))
    assert "체크아웃했습니다." in post(client, rid, "check-out")
    rows = usages(app, rid)
    assert len(rows) == 1
    assert rows[0]["end_type"] == "MANUAL"
    assert rows[0]["check_out_at"] == f"{DAY}T11:59:59+09:00"


# --- 중복 요청과 상태별 거부 ---------------------------------------------------------

def test_duplicate_check_in_and_check_out_keep_single_record(client, login, fixed_clock, app):
    """R-42, R-53: 중복 체크인·체크아웃은 기록을 늘리거나 종료 시각을 바꾸지 않는다."""
    rid = insert_reservation(app, "U-001", "A-01", "10:00", "12:00")
    login("student1")

    fixed_clock.set(at(f"{DAY} 10:05:00"))
    post(client, rid, "check-in")
    fixed_clock.set(at(f"{DAY} 10:06:00"))
    assert MSG_ALREADY_CHECKED_IN in post(client, rid, "check-in")
    assert [u["check_in_at"] for u in usages(app, rid)] == [f"{DAY}T10:05:00+09:00"]

    fixed_clock.set(at(f"{DAY} 11:00:00"))
    post(client, rid, "check-out")
    fixed_clock.set(at(f"{DAY} 11:10:00"))
    assert MSG_ALREADY_COMPLETED in post(client, rid, "check-out")
    assert MSG_ALREADY_COMPLETED in post(client, rid, "check-in")
    rows = usages(app, rid)
    assert len(rows) == 1
    assert (rows[0]["check_out_at"], rows[0]["end_type"]) == (f"{DAY}T11:00:00+09:00", "MANUAL")


def test_checkout_requires_check_in_and_cancel_is_blocked_while_in_use(client, login, fixed_clock, app):
    rid = insert_reservation(app, "U-001", "A-01", "10:00", "12:00")
    login("student1")
    fixed_clock.set(at(f"{DAY} 10:01:00"))
    assert MSG_NOT_CHECKED_IN in post(client, rid, "check-out")
    assert usages(app, rid) == []

    post(client, rid, "check-in")
    # 이용 중에는 취소 대신 체크아웃을 안내한다 (R-34)
    assert "체크아웃해 주세요." in post(client, rid, "cancel")
    assert reservations(app, reservation_id=rid)[0]["status"] == "CONFIRMED"


def test_cancelled_reservation_cannot_check_in(client, login, fixed_clock, app):
    rid = insert_reservation(app, "U-001", "A-01", "10:00", "12:00")
    login("student1")
    fixed_clock.set(at(f"{DAY} 09:00:00"))
    post(client, rid, "cancel")
    fixed_clock.set(at(f"{DAY} 10:01:00"))
    assert MSG_ALREADY_CANCELLED in post(client, rid, "check-in")
    assert usages(app, rid) == []


def test_check_in_after_deadline_is_rejected_without_record(client, login, fixed_clock, app):
    """14:15:00 체크인은 거부한다. 자동 취소·No-show(테스트 5 ⑤)는 작업 4에서 추가한다."""
    rid = insert_reservation(app, "U-001", "A-01", "14:00", "16:00")
    login("student1")
    fixed_clock.set(at(f"{DAY} 14:15:00"))
    assert MSG_CHECK_IN_EXPIRED in post(client, rid, "check-in")
    assert usages(app, rid) == []


def test_checkout_at_end_time_does_not_write_manual(client, login, fixed_clock, app):
    """12:00:00 체크아웃은 MANUAL로 기록하지 않는다. AUTO 처리(테스트 6 ②)는 작업 4에서 추가한다."""
    rid = insert_reservation(app, "U-001", "A-01", "10:00", "12:00")
    login("student1")
    fixed_clock.set(at(f"{DAY} 10:05:00"))
    post(client, rid, "check-in")
    fixed_clock.set(at(f"{DAY} 12:00:00"))
    assert MSG_CHECK_OUT_AFTER_END in post(client, rid, "check-out")
    [usage] = usages(app, rid)
    assert usage["check_out_at"] is None and usage["end_type"] is None


def test_cannot_check_in_or_out_others_reservation(client, login, fixed_clock, app):
    """NFR-03: 다른 학생의 예약은 체크인·체크아웃할 수 없다."""
    rid = insert_reservation(app, "U-002", "A-03", "10:00", "12:00")
    login("student1")
    fixed_clock.set(at(f"{DAY} 10:05:00"))
    assert MSG_NO_TARGET in post(client, rid, "check-in")
    assert MSG_NO_TARGET in post(client, rid, "check-out")
    assert usages(app, rid) == []


def test_usage_endpoints_require_student(client, login):
    assert client.post("/my/reservations/1/check-in").status_code == 302
    login("admin1")
    assert client.post("/my/reservations/1/check-in").status_code == 403
    assert client.post("/my/reservations/1/check-out").status_code == 403


def test_concurrent_check_in_creates_one_usage(app):
    """같은 예약에 체크인이 동시에 와도 이용 기록은 1건이다."""
    rid = insert_reservation(app, "U-001", "A-08", "10:00", "12:00")
    now = at(f"{DAY} 10:05:00")
    barrier = threading.Barrier(2)
    results = []

    def attempt():
        with app.app_context():
            barrier.wait()
            try:
                check_in(get_db(), "U-001", rid, now)
                results.append("ok")
            except ReservationError as error:
                results.append(str(error))

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(results) == sorted(["ok", MSG_ALREADY_CHECKED_IN])
    assert len(usages(app, rid)) == 1
