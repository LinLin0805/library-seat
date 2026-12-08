"""정기 실행 기능: 서버가 켜져 있는 동안 일정 주기로 시간 초과 처리를 실행한다.

- 주기: TIMEOUT_INTERVAL_SECONDS (기본 60초)
- 대상: 체크인 기한(S + 15분)이 지난 미체크인 예약, 예약 종료 시각이 지난 이용
- 테스트(TESTING)에서는 자동으로 시작하지 않는다. 테스트는 process_timeouts()를
  주입한 시각으로 직접 호출해 검증한다.

스레드는 첫 요청이 들어올 때 한 번 시작한다. 그래서 `flask init-db`, `flask seed` 같은
CLI 명령이나 디버그 리로더의 감시 프로세스에서는 실행되지 않는다.
"""

import threading

from flask import current_app

from . import clock
from .db import get_db
from .reservations import process_timeouts

DEFAULT_INTERVAL_SECONDS = 60

_EXTENSION_KEY = "timeout_scheduler"


def run_once(app) -> dict[str, int]:
    """한 번 실행한다. 서버 시각은 clock.now()를 쓴다."""
    with app.app_context():
        return process_timeouts(get_db(), clock.now())


def _loop(app, stop: threading.Event, interval: float) -> None:
    while not stop.is_set():
        try:
            counts = run_once(app)
            if any(counts.values()):
                app.logger.info("시간 초과 처리: %s", counts)
        except Exception:  # 한 번 실패해도 다음 주기에 다시 시도한다.
            app.logger.exception("시간 초과 처리 중 오류가 발생했습니다.")
        stop.wait(interval)


def start(app) -> threading.Thread | None:
    """정기 실행 스레드를 시작한다. 이미 시작했거나 비활성 설정이면 아무것도 하지 않는다."""
    if app.testing or not app.config.get("TIMEOUT_SCHEDULER_ENABLED", True):
        return None
    state = app.extensions.setdefault(_EXTENSION_KEY, {"lock": threading.Lock(), "thread": None})
    with state["lock"]:
        if state["thread"] is not None:
            return state["thread"]
        stop = threading.Event()
        interval = float(app.config.get("TIMEOUT_INTERVAL_SECONDS", DEFAULT_INTERVAL_SECONDS))
        thread = threading.Thread(
            target=_loop, args=(app, stop, interval), name="timeout-scheduler", daemon=True
        )
        state.update(thread=thread, stop=stop)
        thread.start()
        return thread


def init_app(app) -> None:
    app.config.setdefault("TIMEOUT_INTERVAL_SECONDS", DEFAULT_INTERVAL_SECONDS)
    app.config.setdefault("TIMEOUT_SCHEDULER_ENABLED", True)

    @app.before_request
    def _ensure_scheduler_started():
        start(current_app._get_current_object())
