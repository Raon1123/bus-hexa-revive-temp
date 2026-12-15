"""Central logging configuration.

Provides :func:`setup_logging`, used by the CLI and the web app factory, plus
:class:`KSTFormatter` which renders timestamps in Asia/Seoul (KST) regardless of
the host timezone. KST is mandatory because every operational log line is
correlated against bus timetables that are themselves in KST.
"""

from __future__ import annotations

import logging
import logging.config
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from pathlib import Path

from bushexa.redact import redact_secrets  # PM-016: 기록 시점 시크릿 가림
from bushexa.time_utils import KST  # ADR-008: KST 단일 출처

LOG_FORMAT = "%(asctime)s [%(name)s] %(levelname)s: %(message)s"

_LOGGER_NAMES = ("bushexa", "bushexa.crawler", "bushexa.web")


class KSTFormatter(logging.Formatter):
    """Formatter whose ``asctime`` is rendered in KST with a ``+09:00`` offset.

    Every rendered line (message, exception traceback, stack info) is passed
    through :func:`bushexa.redact.redact_secrets` so that API keys embedded in
    request URLs (``serviceKey=...``) never reach console or log files (PM-016).
    All handlers configured by :func:`setup_logging` use this formatter, which
    also covers third-party loggers (urllib3, requests) that propagate to root.
    """

    def format(self, record: logging.LogRecord) -> str:
        return redact_secrets(super().format(record))

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=KST)
        if datefmt:
            return dt.strftime(datefmt)
        return dt.isoformat(timespec="seconds")


def setup_logging(
    level: str = "INFO",
    log_dir: Path | None = None,
    filename: str = "bushexa.log",
) -> None:
    """Configure console (and optionally rotating-file) logging in KST.

    Args:
        level: Root/handler log level name (e.g. ``"INFO"``, ``"DEBUG"``).
        log_dir: If given, also write a rotating log file (10 MB x 5 backups)
            into this directory.
        filename: Name of the log file written inside *log_dir*.  Defaults to
            ``"bushexa.log"`` (the web-app default).  Pass a role-specific name
            for daemon processes (e.g. ``"bushexa-crawl.log"``) so that each
            process writes to its own file — sharing one RotatingFileHandler
            across processes causes rotation-race issues, and the admin log
            view (``LOG_SOURCES``) expects per-role filenames.
    """
    handlers: dict[str, dict] = {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "kst",
            "level": level,
        }
    }
    if log_dir is not None:
        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers["file"] = {
            "class": "logging.handlers.RotatingFileHandler",
            "formatter": "kst",
            "level": level,
            "filename": str(log_dir / filename),
            "maxBytes": 10 * 1024 * 1024,
            "backupCount": 5,
            "encoding": "utf-8",
        }

    handler_names = list(handlers)
    config = {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "kst": {
                "()": "bushexa.logging_setup.KSTFormatter",
                "format": LOG_FORMAT,
            }
        },
        "handlers": handlers,
        "loggers": {
            name: {"level": level, "handlers": handler_names, "propagate": False}
            for name in _LOGGER_NAMES
        },
        "root": {"level": level, "handlers": handler_names},
    }
    logging.config.dictConfig(config)


# ── 접근 로그 파일 (gunicorn 접근 로그 → log_dir/access-YYYY-MM-DD.log) ─────────────

ACCESS_LOG_PREFIX = "access-"
ACCESS_LOG_FORMAT = "%(asctime)s %(message)s"
HEALTHCHECK_PATH = "/lite"
_LOOPBACK = frozenset({"127.0.0.1", "::1"})


class DailyAccessFileHandler(logging.Handler):
    """접근 로그를 KST 날짜별 파일(<log_dir>/access-YYYY-MM-DD.log)에 덧붙여 쓴다.

    gunicorn 워커 여러 개가 같은 파일에 쓴다. RotatingFileHandler 처럼 파일 이름을 바꾸는 회전은
    다른 워커가 연 파일을 옮겨 버리므로 쓰지 않는다. 날짜가 바뀌면 프로세스마다 새 이름의 파일을
    덧붙이기(append) 모드로 열고, keep_days 일보다 오래된 파일은 지운다(이미 지워졌으면 넘어간다).
    한 줄을 write 한 번으로 쓰므로 여러 프로세스의 줄이 섞이지 않는다.
    로그 핸들러라 fileio 규칙의 예외다(setup_logging 의 RotatingFileHandler 와 같다).
    close() 뒤에도 다음 기록 때 파일을 다시 연다 — 워커의 create_app 이 setup_logging(dictConfig)으로
    기존 핸들러를 모두 닫기 때문이다.
    """

    def __init__(self, log_dir: Path, keep_days: int) -> None:
        super().__init__()
        self.log_dir = Path(log_dir)
        self.keep_days = keep_days
        self._day: date | None = None
        self._stream = None

    def path_for(self, day: date) -> Path:
        return self.log_dir / f"{ACCESS_LOG_PREFIX}{day.isoformat()}.log"

    def emit(self, record: logging.LogRecord) -> None:
        try:
            day = datetime.fromtimestamp(record.created, tz=KST).date()
            if self._stream is None or day != self._day:
                self._open(day)
            self._stream.write(self.format(record) + "\n")
            self._stream.flush()
        except Exception:  # noqa: BLE001 — 로그 실패가 요청을 막으면 안 된다
            self.handleError(record)

    def _open(self, day: date) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._stream = open(self.path_for(day), "a", encoding="utf-8")
        self._day = day
        self._prune(day)

    def _prune(self, today: date) -> None:
        cutoff = today - timedelta(days=self.keep_days)
        for p in self.log_dir.glob(f"{ACCESS_LOG_PREFIX}*.log"):
            try:
                day = date.fromisoformat(p.stem[len(ACCESS_LOG_PREFIX):])
            except ValueError:
                continue
            if day <= cutoff:
                p.unlink(missing_ok=True)

    def close(self) -> None:
        self.acquire()
        try:
            if self._stream is not None:
                self._stream.close()
                self._stream = None
        finally:
            self.release()
        super().close()


class SkipHealthcheck(logging.Filter):
    """컨테이너 healthcheck(docker/compose.yaml: 15초마다 curl http://localhost:8000/lite)를 파일에서 뺀다.

    gunicorn 접근 로그 레코드의 args 는 원자 사전이다(h=주소, U=경로, a=User-Agent). 주소가 루프백이고
    경로가 /lite 이고 User-Agent 가 curl/ 로 시작할 때만 뺀다. 셋 중 하나라도 다르면 남긴다
    (밖에서 온 curl 요청은 남는다). 하루 약 5,760줄이 빠진다. 컨테이너 stdout 에는 그대로 나간다.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        atoms = record.args
        if not isinstance(atoms, Mapping):
            return True
        try:
            addr, path, agent = atoms["h"], atoms["U"], str(atoms["a"])
        except Exception:  # noqa: BLE001 — 형식을 모르면 남긴다
            return True
        return not (addr in _LOOPBACK and path == HEALTHCHECK_PATH and agent.startswith("curl/"))


def attach_access_file(
    logger: logging.Logger, log_dir: Path, keep_days: int,
) -> DailyAccessFileHandler | None:
    """gunicorn 접근 로그 logger 에 날짜별 파일 기록을 더한다(기존 stdout 핸들러는 그대로).

    keep_days 가 0 이하면 아무것도 하지 않는다. 다시 부르면 이전 파일 핸들러를 바꾼다(중복 없음).
    """
    for old in [h for h in logger.handlers if isinstance(h, DailyAccessFileHandler)]:
        logger.removeHandler(old)
        old.close()
    if keep_days <= 0:
        return None
    handler = DailyAccessFileHandler(log_dir, keep_days)
    handler.setFormatter(KSTFormatter(ACCESS_LOG_FORMAT))
    handler.addFilter(SkipHealthcheck())
    logger.addHandler(handler)
    return handler
