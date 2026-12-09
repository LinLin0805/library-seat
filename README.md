# library-seat

대학교 도서관 좌석 예약 및 이용 관리 시스템 (Flask + SQLite)

## 로컬 실행

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m app.local_setup
.venv\Scripts\flask --app app seed
.venv\Scripts\flask --app app run
```

테스트: `.venv\Scripts\python -m pytest`

## Render 배포 (deploy-render 브랜치)

`render.yaml`로 무료 웹 서비스를 만든다.

- 시작 명령: `flask --app app seed` 후 `gunicorn "app:create_app()"`
- 환경 변수
  - `SECRET_KEY`: Render가 자동 생성
  - `FLASK_SESSION_COOKIE_SECURE=true`: HTTPS에서만 세션 쿠키 전송
  - `SEED_STUDENT_PASSWORD`, `SEED_ADMIN_PASSWORD`: 테스트 계정 비밀번호(8자 이상), Render 화면에서 입력
- 무료 인스턴스 제한: 디스크가 유지되지 않으므로 재시작·재배포·유휴(15분) 후 예약 데이터가 초기화되고, 좌석과 테스트 계정은 다시 만들어진다.
