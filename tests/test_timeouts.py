"""작업 4: 시간 초과 처리 (02-spec 8장 테스트 5 ⑤⑥, 6 ②③과 동시·반복·지연 처리).

정기 작업은 테스트에서 자동으로 시작하지 않는다. process_timeouts()를 주입한 시각으로 직접 호출한다.
"""

import secrets
import threading
import time
from datetime import datetime, timedelta

import pytest

from app import create_app, scheduler
from app.clock import KST, to_db
from app.db import get_db, init_db, seed_db
from app.reservation_state import (
    MSG_ALREADY_CANCELLED,
    MSG_ALREADY_COMPLETED,
    MSG_CHECK_IN_EXPIRED,
    ReservationError,
)
from app.reservations import check_in, check_out, process_timeouts

from test_reservations import DAY, at, insert_reservation, reservations, seat_link
from test_usage import post, usages


def no_show_rows(app, rid=None):
    sql = "SELECT * FROM NoShowRecords"
    params = ()
    if rid is not None:
        sql += " WHERE reservation_id = ?"
        params = (rid,)
    with app.app_context():
        return get_db().execute(sql, params).fetchall()


def run_timeouts(app, now_text):
    with app.app_context():
        return process_timeouts(get_db(), at(f"{DAY} {now_text}"))


def checked_in_reservation(app, client, login, fixed_clock, seat="A-01"):
    """U-001의 10:00~12:00 예약을 10:05:00에 체크인한 상태 (테스트 6 사전 조건)."""
    rid = insert_reservation(app, "U-001", seat, "10:00", "12:00")
    login("student1")
    fixed_clock.set(at(f"{DAY} 10:05:00"))
    assert "체크인했습니다." in post(client, rid, "check-in")
    return rid


def assert_no_show(app, rid, occurred="14:15:00"):
    row = reservations(app, reservation_id=rid)[0]
    assert (row["status"], row["cancel_reason"]) == ("CANCELLED", "NO_SHOW")
    assert row["cancelled_at"] == f"{DAY}T{occurred}+09:00"
    records = no_show_rows(app, rid)
    assert len(records) == 1
    assert records[0]["occurred_at"] == f"{DAY}T{occurred}+09:00"
    assert records[0]["user_id"] == row["user_id"]
    assert usages(app, rid) == []


def assert_single_usage(app, rid, end_type, check_out):
    rows = usages(app, rid)
    assert len(rows) == 1
    assert rows[0]["end_type"] == end_type
    assert rows[0]["check_out_at"] == f"{DAY}T{check_out}+09:00"


# --- 테스트 5 ⑤⑥: 14:15:00 체크인·직접 취소 -----------------------------------

@pytest.mark.parametrize(("case", "action"), [("⑤", "check-in"), ("⑥", "cancel")])
def test_5_request_at_deadline_runs_timeout_first(client, login, fixed_clock, app, case, action):
    rid = insert_reservation(app, "U-001", "A-01", "14:00", "16:00")
    login("student1")
    fixed_clock.set(at(f"{DAY} 14:15:00"))

    html = post(client, rid, action)
    # 요청 거부와 안내
    assert MSG_CHECK_IN_EXPIRED in html, case
    # 예약 상태: NO_SHOW 자동 취소 / No-show 1건, occurred_at 14:15:00
    assert_no_show(app, rid)
    # A-01 14:20~16:00 예약 가능
    page = client.get(f"/seats?date={DAY}&start=14:20&end=16:00&seat=A-01").get_data(as_text=True)
    assert 'data-available="yes"' in seat_link(page, "A-01"), case
    assert '<span data-field="slot-available">예약 가능</span>' in page, case

    # UI-03: 미체크인 자동 취소로 표시, 같은 요청을 반복해도 No-show는 1건
    listing = client.get("/my/reservations").get_data(as_text=True)
    assert "미체크인 자동 취소 (No-show)" in listing, case
    assert MSG_ALREADY_CANCELLED in post(client, rid, action), case
    assert len(no_show_rows(app, rid)) == 1, case


# --- 테스트 6 ②③: 예약 종료 시각의 체크아웃 요청 -----------------------------------

def test_6_2_checkout_at_end_time_is_auto(client, login, fixed_clock, app):
    rid = checked_in_reservation(app, client, login, fixed_clock)
    fixed_clock.set(at(f"{DAY} 12:00:00"))
    html = post(client, rid, "check-out")
    assert "자동으로 이용을 종료했습니다." in html
    assert_single_usage(app, rid, "AUTO", "12:00:00")


def test_6_3_checkout_after_auto_end_keeps_record(client, login, fixed_clock, app):
    rid = checked_in_reservation(app, client, login, fixed_clock)
    # 12:00:00 자동 종료 처리
    assert run_timeouts(app, "12:00:00") == {"NO_SHOW": 0, "AUTO_END": 1}
    assert_single_usage(app, rid, "AUTO", "12:00:00")
    # 12:00:30 체크아웃 재요청: 처리하지 않음
    fixed_clock.set(at(f"{DAY} 12:00:30"))
    assert MSG_ALREADY_COMPLETED in post(client, rid, "check-out")
    assert_single_usage(app, rid, "AUTO", "12:00:00")
    listing = client.get("/my/reservations").get_data(as_text=True)
    assert "이용 완료" in listing and "자동 종료" in listing


# --- 정기 작업: 경계, 지연, 반복 ------------------------------------------------

def test_periodic_job_boundaries(app):
    pending = insert_reservation(app, "U-001", "A-01", "14:00", "16:00")
    in_use = insert_reservation(app, "U-002", "A-02", "10:00", "12:00")
    with app.app_context():
        check_in(get_db(), "U-002", in_use, at(f"{DAY} 10:05:00"))

    # 직전 시각에는 아무것도 처리하지 않는다
    assert run_timeouts(app, "11:59:59") == {"NO_SHOW": 0, "AUTO_END": 0}
    assert run_timeouts(app, "14:14:59") == {"NO_SHOW": 0, "AUTO_END": 1}
    assert no_show_rows(app) == []
    # S + 15분 정각에 NO_SHOW
    assert run_timeouts(app, "14:15:00") == {"NO_SHOW": 1, "AUTO_END": 0}
    assert_no_show(app, pending)
    assert_single_usage(app, in_use, "AUTO", "12:00:00")


def test_delayed_job_uses_reference_times(app):
    """정기 실행이 늦어져도 occurred_at·cancelled_at = S + 15분, check_out_at = E."""
    pending = insert_reservation(app, "U-001", "A-01", "14:00", "16:00")
    in_use = insert_reservation(app, "U-002", "A-02", "10:00", "12:00")
    with app.app_context():
        check_in(get_db(), "U-002", in_use, at(f"{DAY} 10:05:00"))

    assert run_timeouts(app, "17:43:21") == {"NO_SHOW": 1, "AUTO_END": 1}
    assert_no_show(app, pending, occurred="14:15:00")
    assert_single_usage(app, in_use, "AUTO", "12:00:00")


def test_repeated_job_does_not_duplicate(app):
    pending = insert_reservation(app, "U-001", "A-01", "14:00", "16:00")
    in_use = insert_reservation(app, "U-002", "A-02", "10:00", "12:00")
    with app.app_context():
        check_in(get_db(), "U-002", in_use, at(f"{DAY} 10:05:00"))

    assert run_timeouts(app, "14:15:00") == {"NO_SHOW": 1, "AUTO_END": 1}
    for later in ("14:16:00", "15:00:00", "23:59:59"):
        assert run_timeouts(app, later) == {"NO_SHOW": 0, "AUTO_END": 0}
    assert_no_show(app, pending)
    assert_single_usage(app, in_use, "AUTO", "12:00:00")


def test_job_skips_user_cancel_checked_in_and_completed(client, login, fixed_clock, app):
    """직접 취소·수동 체크아웃 결과는 정기 작업이 바꾸지 않는다."""
    cancelled = insert_reservation(app, "U-001", "A-01", "14:00", "16:00")
    manual = checked_in_reservation(app, client, login, fixed_clock, seat="A-02")
    fixed_clock.set(at(f"{DAY} 11:00:00"))
    post(client, cancelled, "cancel")
    post(client, manual, "check-out")

    assert run_timeouts(app, "18:00:00") == {"NO_SHOW": 0, "AUTO_END": 0}
    row = reservations(app, reservation_id=cancelled)[0]
    assert row["cancel_reason"] == "USER_CANCEL" and no_show_rows(app) == []
    assert_single_usage(app, manual, "MANUAL", "11:00:00")


def test_request_after_job_sees_processed_result(client, login, fixed_clock, app):
    rid = insert_reservation(app, "U-001", "A-01", "14:00", "16:00")
    run_timeouts(app, "14:15:00")
    login("student1")
    fixed_clock.set(at(f"{DAY} 14:16:00"))
    assert MSG_ALREADY_CANCELLED in post(client, rid, "check-in")
    assert MSG_ALREADY_CANCELLED in post(client, rid, "cancel")
    assert_no_show(app, rid)


# --- UI-03 표시 (D-06, R-54) ----------------------------------------------------------

def test_ui03_labels_before_processing(client, login, fixed_clock, app):
    rid = checked_in_reservation(app, client, login, fixed_clock)
    fixed_clock.set(at(f"{DAY} 12:00:00"))
    html = client.get("/my/reservations").get_data(as_text=True)
    assert '<span class="badge" data-field="status">이용 시간 종료</span>' in html
    assert '<span class="badge" data-field="status">이용 중</span>' not in html
    assert ">체크아웃</button>" not in html
    # 좌석 배치도에서도 이용 중이 아니다
    page = client.get(f"/seats?date={DAY}&start=12:00&end=12:20&seat=A-01").get_data(as_text=True)
    assert '<span data-field="current-status">예약 가능</span>' in page
    assert usages(app, rid)[0]["check_out_at"] is None  # 화면 조회는 데이터를 바꾸지 않는다


# --- 동시 실행 -----------------------------------------------------------------------

def run_together(app, *calls):
    """calls를 동시에 시작한다. 각 결과(반환값 또는 ReservationError 문구)를 돌려준다."""
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def worker(index, func):
        with app.app_context():
            barrier.wait()
            try:
                results[index] = func(get_db())
            except ReservationError as error:
                results[index] = str(error)

    threads = [threading.Thread(target=worker, args=(i, f)) for i, f in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results


@pytest.mark.parametrize("repeat", range(5))
def test_concurrent_job_and_check_in_request(app, repeat):
    rid = insert_reservation(app, "U-001", "A-01", "14:00", "16:00")
    now = at(f"{DAY} 14:15:00")
    results = run_together(
        app,
        lambda db: process_timeouts(db, now),
        lambda db: process_timeouts(db, now),
        lambda db: check_in(db, "U-001", rid, now),
    )
    assert results[2] in (MSG_CHECK_IN_EXPIRED, MSG_ALREADY_CANCELLED)
    assert results[0]["NO_SHOW"] + results[1]["NO_SHOW"] <= 1
    assert_no_show(app, rid)


@pytest.mark.parametrize("repeat", range(5))
def test_concurrent_check_in_before_deadline_and_job(app, repeat):
    """14:14:59 체크인과 14:15:00 정기 작업이 겹쳐도 체크인과 No-show가 함께 반영되지 않는다."""
    rid = insert_reservation(app, "U-001", "A-01", "14:00", "16:00")
    run_together(
        app,
        lambda db: check_in(db, "U-001", rid, at(f"{DAY} 14:14:59")),
        lambda db: process_timeouts(db, at(f"{DAY} 14:15:00")),
    )
    checked_in = len(usages(app, rid))
    no_shows = len(no_show_rows(app, rid))
    assert checked_in + no_shows == 1


@pytest.mark.parametrize("repeat", range(5))
def test_concurrent_job_and_check_out_request(client, login, fixed_clock, app, repeat):
    rid = checked_in_reservation(app, client, login, fixed_clock)
    results = run_together(
        app,
        lambda db: process_timeouts(db, at(f"{DAY} 12:00:00")),
        lambda db: check_out(db, "U-001", rid, at(f"{DAY} 12:00:00")),
        lambda db: check_out(db, "U-001", rid, at(f"{DAY} 12:00:30")),
    )
    assert results.count(MSG_ALREADY_COMPLETED) >= 1
    assert_single_usage(app, rid, "AUTO", "12:00:00")


@pytest.mark.parametrize("repeat", range(5))
def test_manual_check_out_and_job_do_not_overwrite(client, login, fixed_clock, app, repeat):
    """11:59:59 수동 체크아웃과 12:00:00 정기 작업이 겹치면 먼저 저장된 결과가 유지된다."""
    rid = checked_in_reservation(app, client, login, fixed_clock)
    run_together(
        app,
        lambda db: check_out(db, "U-001", rid, at(f"{DAY} 11:59:59")),
        lambda db: process_timeouts(db, at(f"{DAY} 12:00:00")),
    )
    [usage] = usages(app, rid)
    assert (usage["end_type"], usage["check_out_at"]) in {
        ("MANUAL", f"{DAY}T11:59:59+09:00"),
        ("AUTO", f"{DAY}T12:00:00+09:00"),
    }


# --- 정기 실행 기능 -----------------------------------------------------------------

def test_scheduler_does_not_start_in_tests(app, client):
    assert scheduler.start(app) is None
    client.get("/login")
    assert all(t.name != "timeout-scheduler" for t in threading.enumerate())


def test_scheduler_runs_periodically_outside_tests(tmp_path):
    """테스트 모드가 아닌 앱에서는 첫 요청 뒤 주기적으로 처리한다 (주기만 짧게 설정)."""
    app = create_app(
        {
            "SECRET_KEY": secrets.token_hex(16),
            "DATABASE": str(tmp_path / "scheduler.sqlite"),
            "TIMEOUT_INTERVAL_SECONDS": 0.05,
        }
    )
    assert not app.testing
    start = (datetime.now(KST) - timedelta(hours=1)).replace(microsecond=0)
    with app.app_context():
        init_db()
        seed_db(secrets.token_urlsafe(12), secrets.token_urlsafe(12))
        # 시스템 시각 기준으로 이미 기한이 지난 예약을 직접 넣는다.
        get_db().execute(
            "INSERT INTO Reservations (user_id, seat_id, start_at, end_at, status) "
            "VALUES ('U-001', 'A-01', ?, ?, 'CONFIRMED')",
            (to_db(start), to_db(start + timedelta(minutes=30))),
        )

    app.test_client().get("/login")  # 첫 요청에서 정기 실행 스레드가 시작된다
    state = app.extensions["timeout_scheduler"]
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with app.app_context():
                row = get_db().execute("SELECT occurred_at FROM NoShowRecords").fetchone()
            if row is not None:
                break
            time.sleep(0.05)
        assert row is not None
        assert row["occurred_at"] == to_db(start + timedelta(minutes=15))
        assert scheduler.start(app) is state["thread"]  # 두 번째 요청에서 새 스레드를 만들지 않는다
    finally:
        state["stop"].set()
        state["thread"].join(timeout=5)
