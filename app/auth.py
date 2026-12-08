"""UI-01 로그인, 세션, 역할별 이동과 서버 권한 검사 (02-spec D-05, NFR-02)."""

import functools

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .db import get_db

bp = Blueprint("auth", __name__)

# 로그인 후 역할별 첫 화면: 학생 → UI-02, 관리자 → UI-05
ROLE_HOME = {"USER": "student.seats", "ADMIN": "admin.seats"}

LOGIN_FAILED_MESSAGE = "아이디 또는 비밀번호를 확인해 주세요."
LOGIN_EMPTY_MESSAGE = "아이디와 비밀번호를 입력해 주세요."

# 없는 아이디로 로그인할 때도 해시 비교를 수행해 응답 시간 차이를 줄인다.
_DUMMY_HASH = generate_password_hash("not-a-real-password")


@bp.before_app_request
def load_logged_in_user():
    user_id = session.get("user_id")
    g.user = None
    if user_id is not None:
        g.user = get_db().execute(
            "SELECT user_id, login_id, role FROM Users WHERE user_id = ?", (user_id,)
        ).fetchone()
        if g.user is None:
            session.clear()


def role_required(role):
    """로그인과 역할을 서버에서 확인한다. 미로그인은 로그인 화면으로, 역할이 다르면 403."""

    def decorator(view):
        @functools.wraps(view)
        def wrapped(**kwargs):
            if g.user is None:
                return redirect(url_for("auth.login"))
            if g.user["role"] != role:
                abort(403)
            return view(**kwargs)

        return wrapped

    return decorator


def home_url(user) -> str:
    return url_for(ROLE_HOME[user["role"]])


@bp.route("/")
def index():
    if g.user is None:
        return redirect(url_for("auth.login"))
    return redirect(home_url(g.user))


@bp.route("/login", methods=("GET", "POST"))
def login():
    if request.method == "GET" and g.user is not None:
        return redirect(home_url(g.user))

    login_id = ""
    status = 200
    if request.method == "POST":
        login_id = request.form.get("login_id", "").strip()
        password = request.form.get("password", "")
        if not login_id or not password:
            flash(LOGIN_EMPTY_MESSAGE)
            status = 400
        else:
            user = get_db().execute(
                "SELECT user_id, password_hash, role FROM Users WHERE login_id = ?", (login_id,)
            ).fetchone()
            password_hash = user["password_hash"] if user else _DUMMY_HASH
            if user is not None and check_password_hash(password_hash, password):
                session.clear()
                session["user_id"] = user["user_id"]
                return redirect(home_url(user))
            if user is None:
                check_password_hash(password_hash, password)
            flash(LOGIN_FAILED_MESSAGE)
            status = 401

    return render_template("auth/login.html", login_id=login_id), status


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
