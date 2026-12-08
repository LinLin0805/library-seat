"""작업 1: UI-01 로그인, 역할별 이동, 서버 권한 검사 (테스트 8 ①)."""

from werkzeug.security import check_password_hash

from app.db import get_db


def test_login_page_hides_password_input(client):
    response = client.get("/login")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'name="login_id"' in html
    assert 'name="password" type="password"' in html


def test_student_login_redirects_to_ui02(client, login):
    response = login("student1")
    assert response.status_code == 302
    assert response.headers["Location"] == "/seats"

    page = client.get("/seats")
    assert page.status_code == 200
    assert 'data-screen="UI-02"' in page.get_data(as_text=True)


def test_admin_login_redirects_to_ui05(client, login):
    response = login("admin1")
    assert response.status_code == 302
    assert response.headers["Location"] == "/admin/seats"

    page = client.get("/admin/seats")
    assert page.status_code == 200
    assert 'data-screen="UI-05"' in page.get_data(as_text=True)


def test_wrong_password_is_rejected(client, login):
    response = login("student1", password="wrong-password")
    html = response.get_data(as_text=True)
    assert response.status_code == 401
    assert "아이디 또는 비밀번호를 확인해 주세요." in html
    assert client.get("/seats").status_code == 302  # 세션이 만들어지지 않았다


def test_unknown_login_id_gets_same_message(login):
    response = login("nobody", password="whatever-password")
    assert response.status_code == 401
    assert "아이디 또는 비밀번호를 확인해 주세요." in response.get_data(as_text=True)


def test_empty_fields_are_rejected(client):
    response = client.post("/login", data={"login_id": "", "password": ""})
    assert response.status_code == 400
    assert "아이디와 비밀번호를 입력해 주세요." in response.get_data(as_text=True)


def test_anonymous_user_is_sent_to_login(client):
    for path in ("/", "/seats", "/admin/seats"):
        response = client.get(path)
        assert response.status_code == 302
        assert response.headers["Location"] == "/login"


def test_student_cannot_open_admin_page(client, login):
    """테스트 8 ①: 학생이 관리자 화면 주소로 직접 접근하면 서버가 차단한다."""
    login("student1")
    response = client.get("/admin/seats")
    html = response.get_data(as_text=True)
    assert response.status_code == 403
    assert "접근 권한이 없습니다" in html
    assert 'data-screen="UI-05"' not in html


def test_admin_cannot_open_student_page(client, login):
    login("admin1")
    assert client.get("/seats").status_code == 403


def test_logged_in_user_visiting_login_goes_home(client, login):
    login("admin1")
    response = client.get("/login")
    assert response.status_code == 302
    assert response.headers["Location"] == "/admin/seats"


def test_logout_clears_session(client, login):
    login("student1")
    response = client.post("/logout")
    assert response.headers["Location"] == "/login"
    assert client.get("/seats").status_code == 302


def test_passwords_are_stored_as_hashes(app, passwords):
    with app.app_context():
        rows = get_db().execute("SELECT login_id, password_hash, role FROM Users").fetchall()
    assert {row["login_id"] for row in rows} == {"student1", "student2", "admin1"}
    for row in rows:
        plain = passwords["admin" if row["role"] == "ADMIN" else "student"]
        assert plain not in row["password_hash"]
        assert check_password_hash(row["password_hash"], plain)
