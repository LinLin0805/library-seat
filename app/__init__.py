"""대학교 도서관 좌석 예약 및 이용 관리 시스템 (Flask 앱 팩토리)."""

import os

from flask import Flask, render_template

MISSING_SECRET_MESSAGE = (
    "SECRET_KEY가 설정되지 않았습니다. "
    "`python -m app.local_setup`으로 instance/config.py를 만든 뒤 다시 실행해 주세요."
)


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        DATABASE=os.path.join(app.instance_path, "library.sqlite"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )

    if test_config is None:
        # 비밀 설정은 Git에서 제외된 instance/config.py 또는 환경 변수에서만 읽는다.
        app.config.from_pyfile("config.py", silent=True)
        # 배포 환경 설정: FLASK_ 접두사 환경 변수 (예: FLASK_SESSION_COOKIE_SECURE=true)
        app.config.from_prefixed_env()
        if os.environ.get("SECRET_KEY"):
            app.config["SECRET_KEY"] = os.environ["SECRET_KEY"]
        # 브라우저 확인용 별도 DB를 쓸 때만 지정한다 (예: instance/demo.sqlite).
        if os.environ.get("LIBRARY_DATABASE"):
            app.config["DATABASE"] = os.path.abspath(os.environ["LIBRARY_DATABASE"])
    else:
        app.config.from_mapping(test_config)

    if not app.config.get("SECRET_KEY"):
        raise RuntimeError(MISSING_SECRET_MESSAGE)

    os.makedirs(app.instance_path, exist_ok=True)

    from . import admin, auth, clock, db, demo, scheduler, student

    db.init_app(app)
    demo.init_app(app)
    clock.init_app(app)
    scheduler.init_app(app)
    app.register_blueprint(auth.bp)
    app.register_blueprint(student.bp)
    app.register_blueprint(admin.bp)

    @app.errorhandler(403)
    def forbidden(_error):
        return render_template("errors/403.html"), 403

    return app
