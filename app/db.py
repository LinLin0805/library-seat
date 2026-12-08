"""SQLite 연결, 스키마 생성, 초기 데이터(좌석·테스트 계정)."""

import sqlite3
from contextlib import contextmanager

import click
from flask import current_app, g
from flask.cli import with_appcontext
from werkzeug.security import generate_password_hash

# 고정 좌석 배치도: 팀 설계에 확정 배치가 없어 A-01~A-12를 3행 4열로 둔다 (03-todo 작업 1).
SEAT_ROWS = 3
SEAT_COLS = 4
SEAT_LAYOUT = [
    [f"A-{row * SEAT_COLS + col + 1:02d}" for col in range(SEAT_COLS)]
    for row in range(SEAT_ROWS)
]

# 테스트용 계정. 비밀번호는 코드에 두지 않고 seed 명령 실행 시 입력받는다.
SEED_USERS = [
    # (user_id, login_id, role, 비밀번호 종류)
    ("U-001", "student1", "USER", "student"),
    ("U-002", "student2", "USER", "student"),
    ("A-001", "admin1", "ADMIN", "admin"),
]

MIN_PASSWORD_LENGTH = 8


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        # isolation_level=None: 트랜잭션을 write_transaction()으로 직접 제어한다.
        g.db = sqlite3.connect(current_app.config["DATABASE"], timeout=10, isolation_level=None)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@contextmanager
def write_transaction(db: sqlite3.Connection):
    """BEGIN IMMEDIATE로 쓰기 잠금을 먼저 잡는다.

    검사와 저장 사이에 다른 요청이 끼어들지 못하므로, 동시에 같은 좌석을
    예약해도 한 건만 저장된다(NFR-05). 예외가 나면 모두 되돌린다.
    """
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def close_db(_error=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db() -> None:
    """테이블이 없으면 만든다. 기존 데이터는 지우지 않는다."""
    db = get_db()
    with current_app.open_resource("schema.sql") as schema:
        db.executescript(schema.read().decode("utf-8"))


def seed_db(student_password: str, admin_password: str) -> dict:
    """좌석과 테스트 계정을 넣는다. 이미 있는 좌석·계정은 건드리지 않는다."""
    for password in (student_password, admin_password):
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"비밀번호는 {MIN_PASSWORD_LENGTH}자 이상이어야 합니다.")

    passwords = {"student": student_password, "admin": admin_password}
    added_seats = 0
    added_users = []
    with write_transaction(get_db()) as db:
        for seat_id in (seat for row in SEAT_LAYOUT for seat in row):
            cursor = db.execute("INSERT OR IGNORE INTO Seats (seat_id) VALUES (?)", (seat_id,))
            added_seats += cursor.rowcount

        for user_id, login_id, role, kind in SEED_USERS:
            exists = db.execute(
                "SELECT 1 FROM Users WHERE user_id = ? OR login_id = ?", (user_id, login_id)
            ).fetchone()
            if exists:
                continue
            db.execute(
                "INSERT INTO Users (user_id, login_id, password_hash, role) VALUES (?, ?, ?, ?)",
                (user_id, login_id, generate_password_hash(passwords[kind]), role),
            )
            added_users.append(login_id)

    return {"seats": added_seats, "users": added_users}


@click.command("init-db")
@with_appcontext
def init_db_command():
    """테이블을 만든다(기존 데이터 유지)."""
    init_db()
    click.echo("DB 테이블을 준비했습니다.")


@click.command("seed")
@click.option(
    "--student-password",
    envvar="SEED_STUDENT_PASSWORD",
    prompt="학생 테스트 계정 비밀번호",
    hide_input=True,
    confirmation_prompt=True,
    help="student1, student2 계정 비밀번호 (환경 변수 SEED_STUDENT_PASSWORD로도 지정)",
)
@click.option(
    "--admin-password",
    envvar="SEED_ADMIN_PASSWORD",
    prompt="관리자 테스트 계정 비밀번호",
    hide_input=True,
    confirmation_prompt=True,
    help="admin1 계정 비밀번호 (환경 변수 SEED_ADMIN_PASSWORD로도 지정)",
)
@with_appcontext
def seed_command(student_password, admin_password):
    """좌석 A-01~A-12와 테스트 계정을 넣는다."""
    init_db()
    try:
        result = seed_db(student_password, admin_password)
    except ValueError as error:
        raise click.ClickException(str(error)) from error
    users = ", ".join(result["users"]) or "없음 (이미 있음)"
    click.echo(f"좌석 {result['seats']}개 추가, 계정 추가: {users}")


def init_app(app) -> None:
    app.teardown_appcontext(close_db)
    app.cli.add_command(init_db_command)
    app.cli.add_command(seed_command)
