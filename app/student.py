"""학생 화면. 작업 1에서는 UI-02 임시 화면만 둔다 (실제 화면은 03-todo 작업 2)."""

from flask import Blueprint, render_template

from .auth import role_required

bp = Blueprint("student", __name__)


@bp.route("/seats")
@role_required("USER")
def seats():
    return render_template("student/seats.html")
