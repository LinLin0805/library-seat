"""작업 5: 반복 No-show 예약 제한 (02-spec 8장 테스트 7, R-16, R-70~R-76, D-03, D-07, D-08)."""

from datetime import timedelta

import pytest

from app.clock import to_db
from app.db import get_db
from app.reservation_state import ReservationError
from app.reservations import (
    MSG_NOT_FUTURE,
    MSG_RESTRICTED_PREFIX,
    check_in,
    process_timeouts,
)
from app.restrictions import apply_after_no_show

from test_reservations import at, insert_reservation, reserve
from test_timeouts import run_together
from test_usage import post


def add_past_no_show(app, user_id, occurred_text, seat="A-12"):
    """이미 처리된 No-show 이력을 직접 넣는다 (테스트 7 사전 조건, 제한 판단은 하지 않음)."""
    occurred = at(occurred_text)
    start = occurred - timedelta(minutes=15)
    with app.app_context():
        db = get_db()
        rid = db.execute(
            "INSERT INTO Reservations (user_id, seat_id, start_at, end_at, status, cancelled_at, cancel_reason) "
            "VALUES (?, ?, ?, ?, 'CANCELLED', ?, 'NO_SHOW')",
            (user_id, seat, to_db(start), to_db(start + timedelta(minutes=20)), to_db(occurred)),
        ).lastrowid
        return db.execute(
            "INSERT INTO NoShowRecords (reservation_id, user_id, occurred_at) VALUES (?, ?, ?)",
            (rid, user_id, to_db(occurred)),
        ).lastrowid


def pending(app, user_id, day, start, end, seat="A-01"):
    """체크인하지 않을 예약 (예약 시점은 2026-11-01)."""
    return insert_reservation(app, user_id, seat, start, end, day=day, now="2026-11-01 08:00:00")


def run_at(app, when):
    with app.app_context():
        return process_timeouts(get_db(), at(when))


def restriction_rows(app, user_id="U-001"):
    with app.app_context():
        return get_db().execute(
            "SELECT r.*, n.occurred_at AS trigger_occurred_at FROM ReservationRestrictions r "
            "JOIN NoShowRecords n ON n.no_show_id = r.trigger_no_show_id "
            "WHERE r.user_id = ? ORDER BY r.restriction_id",
            (user_id,),
        ).fetchall()


def no_show_of(app, rid):
    with app.app_context():
        return get_db().execute("SELECT * FROM NoShowRecords WHERE reservation_id = ?", (rid,)).fetchone()


def t(text):
    return to_db(at(text))


# --- 테스트 7: 30일 경계와 세 번째 No-show의 예약 제한 ------------------------------

def setup_test_7(app, first_occurred):
    add_past_no_show(app, "U-001", first_occurred)
    add_past_no_show(app, "U-001", "2026-12-15 10:15:00")
    return pending(app, "U-001", "2026-12-31", "10:00", "12:00")


@pytest.mark.parametrize(
    ("case", "first", "count", "restricted"),
    [("7-A", "2026-12-01 10:15:00", 3, True), ("7-B", "2026-12-01 10:14:59", 2, False)],
)
def test_7_1_boundary_and_restriction(app, case, first, count, restricted):
    rid = setup_test_7(app, first)
    # ① 12-31 10:20:00 정기 실행으로 자동 취소
    assert run_at(app, "2026-12-31 10:20:00")["NO_SHOW"] == 1, case
    record = no_show_of(app, rid)
    assert record["occurred_at"] == t("2026-12-31 10:15:00"), case
    with app.app_context():
        from app.restrictions import count_recent_no_shows

        assert count_recent_no_shows(get_db(), "U-001", at("2026-12-31 10:15:00")) == count, case
    rows = restriction_rows(app)
    if restricted:
        assert len(rows) == 1, case
        assert rows[0]["trigger_no_show_id"] == record["no_show_id"], case
        assert rows[0]["start_at"] == t("2026-12-31 10:15:00"), case
        assert rows[0]["end_at"] == t("2027-01-07 10:15:00"), case
    else:
        assert rows == [], case


@pytest.mark.parametrize(
    ("case", "now", "allowed"),
    [
        ("②", "2026-12-31 10:30:00", False),
        ("③", "2027-01-07 10:14:59", False),  # 제한 종료 1초 전
        ("④", "2027-01-07 10:15:00", True),  # 정확한 종료 시각: 해제
    ],
)
def test_7_new_reservation_during_and_after_restriction(client, login, fixed_clock, app, case, now, allowed):
    setup_test_7(app, "2026-12-01 10:15:00")
    run_at(app, "2026-12-31 10:20:00")
    login("student1")
    fixed_clock.set(at(now))

    html = reserve(client, "A-02", "12:00", "12:20", day="2027-01-07").get_data(as_text=True)
    status = client.get("/my/restriction").get_data(as_text=True)
    if allowed:
        assert "예약이 완료되었습니다." in html, case
        assert MSG_RESTRICTED_PREFIX not in html, case
        assert "현재 적용 중인 예약 제한이 없습니다." in status, case
    else:
        assert MSG_RESTRICTED_PREFIX in html, case
        assert "2027-01-07 10:15:00" in html, case
        assert "예약 제한 중" in status, case
        assert '<span data-field="restriction-end">2027-01-07 10:15:00</span>' in status, case
        with app.app_context():
            saved = get_db().execute(
                "SELECT COUNT(*) FROM Reservations WHERE seat_id = 'A-02'"
            ).fetchone()[0]
        assert saved == 0, case


def test_7b_no_restriction_allows_reservation(client, login, fixed_clock, app):
    setup_test_7(app, "2026-12-01 10:14:59")
    run_at(app, "2026-12-31 10:20:00")
    login("student1")
    fixed_clock.set(at("2026-12-31 10:30:00"))
    assert "예약이 완료되었습니다." in reserve(
        client, "A-02", "12:00", "12:20", day="2027-01-07"
    ).get_data(as_text=True)
    assert "현재 적용 중인 예약 제한이 없습니다." in client.get("/my/restriction").get_data(as_text=True)


# --- 처리 경로·지연·중복 ---------------------------------------------------------

def test_request_path_creates_restriction_too(client, login, fixed_clock, app):
    """기한이 지난 체크인 요청(D-06)으로 처리돼도 같은 트랜잭션에서 제한을 판단한다."""
    rid = setup_test_7(app, "2026-12-01 10:15:00")
    login("student1")
    fixed_clock.set(at("2026-12-31 10:15:00"))
    assert "체크인 가능 시간이 지났습니다." in post(client, rid, "check-in")
    [row] = restriction_rows(app)
    assert (row["start_at"], row["end_at"]) == (t("2026-12-31 10:15:00"), t("2027-01-07 10:15:00"))


def test_delayed_processing_uses_occurred_at(app):
    """정기 실행이 크게 늦어져도 횟수 산정과 제한 시작은 occurred_at 기준이다."""
    setup_test_7(app, "2026-12-01 10:15:00")
    # 7일 제한이 이미 끝났을 시각에 처리: 그래도 제한 기록은 occurred_at 기준으로 남는다
    run_at(app, "2027-01-09 09:00:00")
    [row] = restriction_rows(app)
    assert (row["start_at"], row["end_at"]) == (t("2026-12-31 10:15:00"), t("2027-01-07 10:15:00"))


def test_same_no_show_reprocessing_does_not_duplicate(app):
    setup_test_7(app, "2026-12-01 10:15:00")
    for when in ("2026-12-31 10:20:00", "2026-12-31 10:21:00", "2027-01-01 00:00:00"):
        run_at(app, when)
    [row] = restriction_rows(app)
    with app.app_context():
        db = get_db()
        # 같은 No-show로 제한 판단을 다시 실행해도 새 제한을 만들지 않는다 (R-76)
        assert apply_after_no_show(db, row["trigger_no_show_id"]) is None
        count = db.execute("SELECT COUNT(*) FROM NoShowRecords WHERE user_id = 'U-001'").fetchone()[0]
    assert len(restriction_rows(app)) == 1
    assert count == 3


@pytest.mark.parametrize("repeat", range(5))
def test_concurrent_processing_creates_one_restriction(app, repeat):
    rid = setup_test_7(app, "2026-12-01 10:15:00")
    now = at("2026-12-31 10:15:00")
    run_together(
        app,
        lambda db: process_timeouts(db, now),
        lambda db: process_timeouts(db, now),
        lambda db: check_in(db, "U-001", rid, now),
    )
    assert len(restriction_rows(app)) == 1
    assert no_show_of(app, rid) is not None


# --- 제한 중 No-show, 4회째 이후, 재적용 ------------------------------------------

def test_no_show_during_restriction_does_not_extend(app):
    """R-72, R-73: 제한 중 발생한 No-show는 이력만 남기고 제한을 연장하지 않는다."""
    setup_test_7(app, "2026-12-01 10:15:00")
    run_at(app, "2026-12-31 10:20:00")
    fourth = pending(app, "U-001", "2027-01-03", "10:00", "12:00", seat="A-03")
    run_at(app, "2027-01-03 10:15:00")
    assert no_show_of(app, fourth)["occurred_at"] == t("2027-01-03 10:15:00")
    [row] = restriction_rows(app)
    assert row["end_at"] == t("2027-01-07 10:15:00")


def test_fourth_no_show_after_restriction_ends_does_not_restrict(app):
    """R-73: 제한이 끝난 뒤라도 30일 안 횟수가 4회째이면 새 제한을 만들지 않는다."""
    for day in ("2026-12-10", "2026-12-12"):
        add_past_no_show(app, "U-001", f"{day} 10:15:00")
    third = pending(app, "U-001", "2026-12-14", "10:00", "12:00")
    run_at(app, "2026-12-14 10:15:00")
    fourth = pending(app, "U-001", "2026-12-25", "10:00", "12:00", seat="A-03")
    run_at(app, "2026-12-25 10:15:00")
    assert no_show_of(app, third) and no_show_of(app, fourth)
    rows = restriction_rows(app)
    assert len(rows) == 1
    assert rows[0]["end_at"] == t("2026-12-21 10:15:00")


def test_new_restriction_after_old_records_leave_window(app):
    """R-74: 이전 기록이 30일 범위에서 빠진 뒤 다시 2 → 3이 되면 새 제한."""
    setup_test_7(app, "2026-12-01 10:15:00")
    run_at(app, "2026-12-31 10:20:00")  # 첫 제한: 12-31 ~ 01-07
    nxt = pending(app, "U-001", "2027-01-08", "10:00", "12:00", seat="A-03")
    run_at(app, "2027-01-08 10:15:00")
    # 범위 [12-09 10:15, 01-08 10:15]: 12-15, 12-31, 01-08 → 3회, 01-08 시점에 유효 제한 없음
    rows = restriction_rows(app)
    assert len(rows) == 2
    assert rows[1]["trigger_no_show_id"] == no_show_of(app, nxt)["no_show_id"]
    assert (rows[1]["start_at"], rows[1]["end_at"]) == (t("2027-01-08 10:15:00"), t("2027-01-15 10:15:00"))


def test_valid_restriction_at_occurred_at_blocks_new_one_even_if_processed_late(app):
    """D-08: count가 3이어도 occurred_at 시점에 유효한 제한이 있으면 만들지 않는다.
    처리가 그 제한의 종료 뒤로 늦어져도 판단 기준은 occurred_at이다."""
    add_past_no_show(app, "U-001", "2026-11-12 10:15:00")  # T − 29일
    add_past_no_show(app, "U-001", "2026-12-10 10:15:00")  # T − 1일
    third = pending(app, "U-001", "2026-12-11", "10:00", "12:00")
    run_at(app, "2026-12-11 10:15:00")  # T: 제한 12-11 ~ 12-18
    late = pending(app, "U-001", "2026-12-13", "10:00", "12:00", seat="A-03")
    # 범위 [11-13 10:15, 12-13 10:15]: 12-10, 12-11, 12-13 → 3회. 처리는 제한 종료 뒤인 12-20
    run_at(app, "2026-12-20 09:00:00")
    assert no_show_of(app, third) and no_show_of(app, late)
    rows = restriction_rows(app)
    assert len(rows) == 1
    assert rows[0]["end_at"] == t("2026-12-18 10:15:00")


def test_out_of_order_request_processes_earlier_no_show_first(client, login, fixed_clock, app):
    """늦게 시작한 예약에 먼저 요청이 와도 같은 학생의 더 이른 No-show를 먼저 처리한다."""
    add_past_no_show(app, "U-001", "2026-12-20 10:15:00")
    early = pending(app, "U-001", "2026-12-31", "10:00", "10:30")
    late = pending(app, "U-001", "2026-12-31", "11:00", "12:00", seat="A-03")
    login("student1")
    fixed_clock.set(at("2026-12-31 11:20:00"))
    assert "체크인 가능 시간이 지났습니다." in post(client, late, "check-in")
    assert no_show_of(app, early)["occurred_at"] == t("2026-12-31 10:15:00")
    [row] = restriction_rows(app)
    assert row["trigger_no_show_id"] == no_show_of(app, late)["no_show_id"]
    assert row["start_at"] == t("2026-12-31 11:15:00")


# --- 제한 중 기존 예약과 거부 순서 ----------------------------------------------------

def test_existing_reservation_usable_during_restriction(client, login, fixed_clock, app):
    """R-43: 제한 중에도 기존 예약은 체크인·체크아웃할 수 있다."""
    existing = pending(app, "U-001", "2027-01-02", "10:00", "12:00", seat="A-05")
    setup_test_7(app, "2026-12-01 10:15:00")
    run_at(app, "2026-12-31 10:20:00")
    login("student1")
    fixed_clock.set(at("2027-01-02 10:05:00"))
    assert "체크인했습니다." in post(client, existing, "check-in")
    fixed_clock.set(at("2027-01-02 11:00:00"))
    assert "체크아웃했습니다." in post(client, existing, "check-out")
    # 좌석 조회도 가능하다
    assert client.get("/seats?date=2027-01-03&start=10:00&end=11:00").status_code == 200


def test_restriction_check_order(client, login, fixed_clock, app):
    """D-10: 현재 시각 이후(6) → 예약 제한(R-16) → 좌석·본인 겹침(7, 8)."""
    setup_test_7(app, "2026-12-01 10:15:00")
    run_at(app, "2026-12-31 10:20:00")
    insert_reservation(app, "U-002", "A-04", "12:00", "13:00", day="2027-01-02", now="2026-12-20 08:00:00")
    login("student1")
    fixed_clock.set(at("2026-12-31 10:30:00"))
    # 과거 시간대: 6번 사유가 먼저
    html = reserve(client, "A-04", "10:00", "10:20", day="2026-12-31").get_data(as_text=True)
    assert MSG_NOT_FUTURE in html and MSG_RESTRICTED_PREFIX not in html
    # 이미 예약된 좌석: 제한 사유가 먼저
    html = reserve(client, "A-04", "12:00", "13:00", day="2027-01-02").get_data(as_text=True)
    assert MSG_RESTRICTED_PREFIX in html and "이미 예약되어 있습니다" not in html


def test_restriction_is_per_student(client, login, fixed_clock, app):
    setup_test_7(app, "2026-12-01 10:15:00")
    run_at(app, "2026-12-31 10:20:00")
    login("student2")
    fixed_clock.set(at("2026-12-31 10:30:00"))
    assert "현재 적용 중인 예약 제한이 없습니다." in client.get("/my/restriction").get_data(as_text=True)
    assert "예약이 완료되었습니다." in reserve(
        client, "A-02", "12:00", "12:20", day="2027-01-07"
    ).get_data(as_text=True)


def test_ui04_requires_student_and_reports_load_error(client, login, fixed_clock, app, monkeypatch):
    assert client.get("/my/restriction").status_code == 302
    login("admin1")
    assert client.get("/my/restriction").status_code == 403
    client.post("/logout")

    import sqlite3

    from app import restrictions

    def broken(*_args, **_kwargs):
        raise sqlite3.OperationalError("db down")

    login("student1")
    monkeypatch.setattr(restrictions, "active_restriction", broken)
    html = client.get("/my/restriction").get_data(as_text=True)
    assert "예약 제한 상태를 불러오지 못했습니다." in html
    assert "현재 적용 중인 예약 제한이 없습니다." not in html


def test_demo_command_refuses_default_db(tmp_path):
    import secrets

    from app import create_app

    app = create_app({"SECRET_KEY": secrets.token_hex(16)})  # DATABASE = 기본 instance/library.sqlite
    result = app.test_cli_runner().invoke(args=["demo-restriction"])
    assert result.exit_code != 0
    assert "기본 DB" in result.output


def test_demo_command_creates_restriction_in_separate_db(app, client, login, fixed_clock):
    fixed_clock.set(at("2026-12-15 09:00:00"))
    result = app.test_cli_runner().invoke(args=["demo-restriction", "--minutes", "3"])
    assert result.exit_code == 0, result.output
    [row] = restriction_rows(app)
    assert row["end_at"] == t("2026-12-15 09:03:00")
    login("student1")
    fixed_clock.set(at("2026-12-15 09:02:59"))
    assert "예약 제한 중" in client.get("/my/restriction").get_data(as_text=True)
    fixed_clock.set(at("2026-12-15 09:03:00"))
    assert "현재 적용 중인 예약 제한이 없습니다." in client.get("/my/restriction").get_data(as_text=True)
    # 두 번 실행하지 않는다
    assert app.test_cli_runner().invoke(args=["demo-restriction"]).exit_code != 0


def test_direct_service_rejects_when_restricted(app):
    setup_test_7(app, "2026-12-01 10:15:00")
    run_at(app, "2026-12-31 10:20:00")
    from app.reservations import create_reservation, parse_slot

    with app.app_context():
        with pytest.raises(ReservationError, match="2027-01-07 10:15:00"):
            create_reservation(
                get_db(), "U-001", "A-02", parse_slot("2027-01-07", "12:00", "12:20"), at("2027-01-07 10:14:59")
            )
