"""관리자 화면. 작업 1에서는 UI-05 임시 화면만 둔다 (실제 화면은 03-todo 작업 6)."""

from flask import Blueprint, render_template

from .auth import role_required

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.route("/seats")
@role_required("ADMIN")
def seats():
    return render_template("admin/seats.html")
