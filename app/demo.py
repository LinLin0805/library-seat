"""브라우저 확인용 데모 데이터 (로컬 전용 CLI).

`flask --app app demo-restriction`은 student1에게 No-show 3건을 만들어
곧 끝나는 예약 제한을 실제 제한 판단 로직(apply_after_no_show)으로 생성한다.
기본 DB(instance/library.sqlite)에서는 실행을 거부하므로, 환경 변수
LIBRARY_DATABASE로 별도 DB 파일을 지정했을 때만 동작한다.
"""

import os
from datetime import timedelta

import click
from flask import current_app
from flask.cli import with_appcontext

from . import clock
from .db import get_db, write_transaction
from .restrictions import RESTRICTION_PERIOD, apply_after_no_show

DEMO_USER = "U-001"
DEMO_SEAT = "A-12"


def _is_default_db() -> bool:
    default = os.path.join(current_app.instance_path, "library.sqlite")
    return os.path.normcase(os.path.abspath(current_app.config["DATABASE"])) == os.path.normcase(
        os.path.abspath(default)
    )


def _insert_no_show(db, occurred):
    start = occurred - timedelta(minutes=15)
    rid = db.execute(
        "INSERT INTO Reservations (user_id, seat_id, start_at, end_at, status, cancelled_at, cancel_reason) "
        "VALUES (?, ?, ?, ?, 'CANCELLED', ?, 'NO_SHOW')",
        (DEMO_USER, DEMO_SEAT, clock.to_db(start), clock.to_db(start + timedelta(minutes=20)), clock.to_db(occurred)),
    ).lastrowid
    return db.execute(
        "INSERT INTO NoShowRecords (reservation_id, user_id, occurred_at) VALUES (?, ?, ?)",
        (rid, DEMO_USER, clock.to_db(occurred)),
    ).lastrowid


@click.command("demo-restriction")
@click.option("--minutes", default=3, show_default=True, type=click.IntRange(1, 60 * 24),
              help="지금부터 몇 분 뒤에 제한이 끝나게 할지")
@with_appcontext
def demo_restriction_command(minutes):
    """student1에게 곧 끝나는 예약 제한을 만든다 (별도 DB 전용)."""
    if _is_default_db():
        raise click.ClickException(
            "기본 DB(instance/library.sqlite)에서는 실행하지 않습니다. "
            "LIBRARY_DATABASE 환경 변수로 별도 DB 파일을 지정해 주세요."
        )
    db = get_db()
    if db.execute("SELECT 1 FROM Users WHERE user_id = ?", (DEMO_USER,)).fetchone() is None:
        raise click.ClickException("student1 계정이 없습니다. 먼저 `flask --app app seed`를 실행해 주세요.")
    if db.execute("SELECT 1 FROM NoShowRecords WHERE user_id = ?", (DEMO_USER,)).fetchone():
        raise click.ClickException("이 DB에는 이미 student1의 No-show가 있습니다. 데모 DB 파일을 지우고 다시 만들어 주세요.")

    now = clock.now().replace(microsecond=0)
    # 세 번째 No-show의 occurred_at + 7일 = 지금 + minutes 가 되도록 만든다.
    third = now + timedelta(minutes=minutes) - RESTRICTION_PERIOD
    with write_transaction(db):
        _insert_no_show(db, third - timedelta(days=2))
        _insert_no_show(db, third - timedelta(days=1))
        trigger = _insert_no_show(db, third)
        restriction_id = apply_after_no_show(db, trigger)
    if restriction_id is None:
        raise click.ClickException("제한이 생성되지 않았습니다.")
    row = db.execute("SELECT * FROM ReservationRestrictions WHERE restriction_id = ?", (restriction_id,)).fetchone()
    click.echo(f"student1 No-show 3건과 예약 제한을 만들었습니다: {row['start_at']} ~ {row['end_at']}")


def init_app(app) -> None:
    app.cli.add_command(demo_restriction_command)
