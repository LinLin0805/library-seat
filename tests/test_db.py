"""작업 1: 6개 테이블, 좌석·계정 초기 데이터, seed 명령."""

import sqlite3

import pytest

from app.db import SEAT_LAYOUT, get_db, init_db, seed_db

TABLES = {
    "Users",
    "Seats",
    "Reservations",
    "SeatUsages",
    "NoShowRecords",
    "ReservationRestrictions",
}


def test_six_tables_exist(app):
    with app.app_context():
        rows = get_db().execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    assert {row["name"] for row in rows} == TABLES


def test_seats_a01_to_a12_in_3_by_4_layout(app):
    assert len(SEAT_LAYOUT) == 3
    assert all(len(row) == 4 for row in SEAT_LAYOUT)
    assert SEAT_LAYOUT[0][0] == "A-01" and SEAT_LAYOUT[2][3] == "A-12"
    with app.app_context():
        seats = [row["seat_id"] for row in get_db().execute("SELECT seat_id FROM Seats ORDER BY seat_id")]
    assert seats == [f"A-{n:02d}" for n in range(1, 13)]


def test_seed_users_and_roles(app):
    with app.app_context():
        rows = get_db().execute("SELECT user_id, login_id, role FROM Users ORDER BY user_id").fetchall()
    assert [tuple(row) for row in rows] == [
        ("A-001", "admin1", "ADMIN"),
        ("U-001", "student1", "USER"),
        ("U-002", "student2", "USER"),
    ]


def test_seed_is_idempotent_and_keeps_existing_passwords(app, passwords):
    with app.app_context():
        before = get_db().execute("SELECT password_hash FROM Users ORDER BY user_id").fetchall()
        init_db()
        result = seed_db("another-password-1", "another-password-2")
        after = get_db().execute("SELECT password_hash FROM Users ORDER BY user_id").fetchall()
        seat_count = get_db().execute("SELECT COUNT(*) FROM Seats").fetchone()[0]
    assert result == {"seats": 0, "users": []}
    assert [tuple(r) for r in before] == [tuple(r) for r in after]
    assert seat_count == 12


def test_seed_rejects_short_password(app):
    with app.app_context(), pytest.raises(ValueError):
        seed_db("short", "long-enough-password")


def test_foreign_keys_are_enforced(app):
    with app.app_context():
        db = get_db()
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO Reservations (user_id, seat_id, start_at, end_at, status) "
                "VALUES ('U-999', 'A-01', '2026-12-15T10:00:00+09:00', '2026-12-15T12:00:00+09:00', 'CONFIRMED')"
            )


def test_one_usage_per_reservation(app):
    with app.app_context():
        db = get_db()
        cursor = db.execute(
            "INSERT INTO Reservations (user_id, seat_id, start_at, end_at, status) "
            "VALUES ('U-001', 'A-01', '2026-12-15T10:00:00+09:00', '2026-12-15T12:00:00+09:00', 'CONFIRMED')"
        )
        reservation_id = cursor.lastrowid
        db.execute(
            "INSERT INTO SeatUsages (reservation_id, check_in_at) VALUES (?, '2026-12-15T10:05:00+09:00')",
            (reservation_id,),
        )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO SeatUsages (reservation_id, check_in_at) VALUES (?, '2026-12-15T10:06:00+09:00')",
                (reservation_id,),
            )


def test_cancelled_reservation_requires_reason(app):
    with app.app_context():
        with pytest.raises(sqlite3.IntegrityError):
            get_db().execute(
                "INSERT INTO Reservations (user_id, seat_id, start_at, end_at, status, cancelled_at) "
                "VALUES ('U-001', 'A-01', '2026-12-15T10:00:00+09:00', '2026-12-15T12:00:00+09:00', "
                "'CANCELLED', '2026-12-15T09:00:00+09:00')"
            )


def test_seed_cli_reads_passwords_from_environment(app):
    runner = app.test_cli_runner()
    result = runner.invoke(
        args=["seed"],
        env={"SEED_STUDENT_PASSWORD": "cli-student-pass", "SEED_ADMIN_PASSWORD": "cli-admin-pass"},
    )
    assert result.exit_code == 0
    assert "좌석 0개 추가" in result.output  # 이미 시드된 DB


def test_init_db_cli(app):
    result = app.test_cli_runner().invoke(args=["init-db"])
    assert result.exit_code == 0
    assert "DB 테이블을 준비했습니다." in result.output
