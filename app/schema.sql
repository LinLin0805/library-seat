-- 대학교 도서관 좌석 예약 및 이용 관리 시스템: 6개 테이블 (design.pdf 7.5)
-- 시각은 Asia/Seoul 기준 ISO 8601 문자열로 저장한다 (예: 2026-12-15T14:00:00+09:00).
-- 형식이 같으므로 문자열 비교가 시각 비교와 일치한다.
-- 좌석 상태는 저장하지 않고 예약·이용 정보와 현재 시각으로 계산한다 (design.pdf 7.5.1).

-- Users: 설계의 user_id, role에 로그인 정보(login_id, password_hash)를 추가 (02-spec D-05)
CREATE TABLE IF NOT EXISTS Users (
    user_id       TEXT PRIMARY KEY,
    login_id      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('USER', 'ADMIN'))
);

CREATE TABLE IF NOT EXISTS Seats (
    seat_id TEXT PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS Reservations (
    reservation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        TEXT NOT NULL REFERENCES Users (user_id),
    seat_id        TEXT NOT NULL REFERENCES Seats (seat_id),
    start_at       TEXT NOT NULL,
    end_at         TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('CONFIRMED', 'CANCELLED')),
    cancelled_at   TEXT,
    cancel_reason  TEXT CHECK (cancel_reason IN ('USER_CANCEL', 'NO_SHOW')),
    CHECK (start_at < end_at),
    CHECK (
        (status = 'CONFIRMED' AND cancelled_at IS NULL AND cancel_reason IS NULL)
        OR (status = 'CANCELLED' AND cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)
    )
);
CREATE INDEX IF NOT EXISTS idx_reservations_seat_time ON Reservations (seat_id, start_at, end_at);
CREATE INDEX IF NOT EXISTS idx_reservations_user_time ON Reservations (user_id, start_at, end_at);

CREATE TABLE IF NOT EXISTS SeatUsages (
    usage_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER NOT NULL UNIQUE REFERENCES Reservations (reservation_id),
    check_in_at    TEXT NOT NULL,
    check_out_at   TEXT,
    end_type       TEXT CHECK (end_type IN ('MANUAL', 'AUTO')),
    CHECK ((check_out_at IS NULL) = (end_type IS NULL))
);

CREATE TABLE IF NOT EXISTS NoShowRecords (
    no_show_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER NOT NULL UNIQUE REFERENCES Reservations (reservation_id),
    user_id        TEXT NOT NULL REFERENCES Users (user_id),
    occurred_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_no_show_user_time ON NoShowRecords (user_id, occurred_at);

CREATE TABLE IF NOT EXISTS ReservationRestrictions (
    restriction_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id            TEXT NOT NULL REFERENCES Users (user_id),
    trigger_no_show_id INTEGER NOT NULL UNIQUE REFERENCES NoShowRecords (no_show_id),
    start_at           TEXT NOT NULL,
    end_at             TEXT NOT NULL,
    CHECK (start_at < end_at)
);
CREATE INDEX IF NOT EXISTS idx_restrictions_user_time ON ReservationRestrictions (user_id, start_at, end_at);
