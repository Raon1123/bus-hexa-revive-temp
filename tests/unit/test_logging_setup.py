"""Unit tests for logging_setup (P0 / W5)."""

from __future__ import annotations

import logging
import logging.handlers

import pytest

from bushexa.logging_setup import KSTFormatter, setup_logging


def test_kst_timestamp():
    """A formatted record's timestamp is rendered in KST: given a record at a
    fixed epoch, the formatted asctime must carry the '+09:00' offset regardless
    of the host machine's timezone."""
    fmt = KSTFormatter("%(asctime)s %(message)s")
    record = logging.LogRecord(
        name="bushexa", level=logging.INFO, pathname=__file__, lineno=1,
        msg="hello", args=None, exc_info=None,
    )
    record.created = 1_717_200_000  # fixed epoch
    out = fmt.format(record)
    assert "+09:00" in out


def test_setup_logging_is_idempotent_and_emits():
    """setup_logging() can be called twice without error and the configured
    'bushexa' logger then emits a record. The record is captured via a handler
    we attach directly, because the bushexa logger sets propagate=False by
    design (which makes pytest's caplog, a root-logger handler, miss it)."""
    setup_logging(level="DEBUG")
    setup_logging(level="INFO")  # idempotent: reconfiguring must not raise

    logger = logging.getLogger("bushexa")
    seen: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record)

    handler = _Capture()
    logger.addHandler(handler)
    try:
        logger.info("startup ok")
    finally:
        logger.removeHandler(handler)

    assert any("startup ok" in r.getMessage() for r in seen)


def test_setup_logging_writes_file(tmp_path):
    """When a log_dir is supplied, setup_logging() creates bushexa.log there and
    a subsequent log call results in a non-empty file on disk."""
    setup_logging(level="INFO", log_dir=tmp_path)
    logging.getLogger("bushexa").info("to file")
    for handler in logging.getLogger("bushexa").handlers:
        handler.flush()
    log_file = tmp_path / "bushexa.log"
    assert log_file.exists() and log_file.stat().st_size > 0


def test_setup_logging_custom_filename(tmp_path):
    """When filename='bushexa-crawl.log' is supplied, that file is created (not
    bushexa.log) and the emitted record contains the message text and '+09:00'
    KST offset from KSTFormatter.

    The RotatingFileHandler is explicitly closed after the test to avoid leaving
    an open file handle on the tmp_path, which would interfere with cleanup on
    some platforms.
    """
    setup_logging(level="INFO", log_dir=tmp_path, filename="bushexa-crawl.log")
    logger = logging.getLogger("bushexa")
    logger.info("crawl-daemon started")
    # Flush and close all file handlers to ensure the write is complete.
    handlers_to_close = []
    for handler in logger.handlers:
        handler.flush()
        if isinstance(handler, logging.handlers.RotatingFileHandler):
            handlers_to_close.append(handler)
    for handler in handlers_to_close:
        handler.close()
        logger.removeHandler(handler)

    crawl_log = tmp_path / "bushexa-crawl.log"
    default_log = tmp_path / "bushexa.log"

    assert crawl_log.exists(), "bushexa-crawl.log should be created"
    assert not default_log.exists(), "bushexa.log should NOT be created for filename='bushexa-crawl.log'"

    content = crawl_log.read_text(encoding="utf-8")
    assert "crawl-daemon started" in content
    assert "+09:00" in content


def test_log_file_never_contains_service_key(tmp_path):
    """API 요청 URL에 담긴 serviceKey 가 로그 파일에 기록되지 않는다 (PM-016).

    세 경로를 모두 막는지 본다: bushexa 로거의 메시지 인자(requests 예외 문자열),
    root 로 전파되는 서드파티 로거(urllib3 DEBUG 요청 줄), 예외 트레이스백(logger.exception).
    """
    secret = "AbCd%2BSecretKey%3D%3D"
    url = f"/UlsanAPI/getBusArrivalInfo.xo?serviceKey={secret}&pageNo=1&stopid=196020808"
    setup_logging(level="DEBUG", log_dir=tmp_path, filename="bushexa-arrival.log")
    try:
        logging.getLogger("bushexa.api_clients.ulsan_bis").error(
            "울산 도착정보 호출 실패 stop_id=%s: %s", "196020808",
            f"HTTPConnectionPool(host='openapi.its.ulsan.kr', port=80): Read timed out. (url: {url})")
        logging.getLogger("urllib3.connectionpool").debug('"GET %s HTTP/1.1" 200 2500', url)
        try:
            raise RuntimeError(f"Max retries exceeded with url: {url}")
        except RuntimeError:
            logging.getLogger("bushexa.crawler").exception("사이클 실패")
    finally:
        closing = []
        for name in ("bushexa", "bushexa.crawler", ""):
            for handler in logging.getLogger(name).handlers:
                handler.flush()
                if isinstance(handler, logging.handlers.RotatingFileHandler):
                    closing.append(handler)
        for handler in set(closing):
            handler.close()

    text = (tmp_path / "bushexa-arrival.log").read_text(encoding="utf-8")
    assert secret not in text
    assert text.count("serviceKey=***") >= 3  # 세 경로 모두 기록은 되되 값만 가려짐
    assert "stopid=196020808" in text          # 진단에 필요한 다른 파라미터는 보존


# ── 접근 로그 파일 (attach_access_file) ─────────────────────────────────


def _kst_ts(*args) -> float:
    from bushexa.time_utils import KST
    import datetime as _dt
    return _dt.datetime(*args, tzinfo=KST).timestamp()


def _access_record(created: float, addr="203.0.113.5", path="/board", ua="Mozilla/5.0") -> logging.LogRecord:
    """gunicorn 접근 로그와 같은 모양(args = 원자 사전)의 레코드."""
    atoms = {"h": addr, "r": f"GET {path} HTTP/1.1", "U": path, "a": ua}
    rec = logging.LogRecord("gunicorn.access", logging.INFO, __file__, 1,
                            '%(h)s "%(r)s" "%(a)s"', (atoms,), None)
    rec.created = created
    return rec


def test_access_file_is_per_kst_day(tmp_path):
    """접근 로그는 KST 날짜별 파일에 KST 시각과 함께 쌓이고, KST 자정을 넘기면 새 파일로 간다."""
    from bushexa.logging_setup import ACCESS_LOG_FORMAT, DailyAccessFileHandler

    handler = DailyAccessFileHandler(tmp_path, keep_days=14)
    handler.setFormatter(KSTFormatter(ACCESS_LOG_FORMAT))
    handler.handle(_access_record(_kst_ts(2026, 12, 15, 23, 59), path="/board", ua="Claude-User/1.0"))
    handler.handle(_access_record(_kst_ts(2026, 12, 16, 0, 1), path="/ktx"))
    handler.close()
    day1 = (tmp_path / "access-2026-12-15.log").read_text(encoding="utf-8")
    day2 = (tmp_path / "access-2026-12-16.log").read_text(encoding="utf-8")
    assert day1.startswith("2026-12-15T23:59:00+09:00 203.0.113.5")
    assert '"GET /board HTTP/1.1" "Claude-User/1.0"' in day1
    assert "/ktx" in day2 and "/ktx" not in day1


def test_access_file_prunes_days_past_retention(tmp_path):
    """보관 일수(14)를 넘긴 날짜 파일만 지운다. 날짜가 아닌 이름과 다른 로그 파일은 그대로 둔다."""
    from bushexa.logging_setup import ACCESS_LOG_FORMAT, DailyAccessFileHandler

    for name in ("access-2026-12-01.log", "access-2026-12-02.log", "access-2026-12-03.log",
                 "access-notes.log", "bushexa.log"):
        (tmp_path / name).write_text("x\n", encoding="utf-8")
    handler = DailyAccessFileHandler(tmp_path, keep_days=14)
    handler.setFormatter(KSTFormatter(ACCESS_LOG_FORMAT))
    handler.handle(_access_record(_kst_ts(2026, 12, 16, 9, 0)))
    handler.close()
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ["access-2026-12-03.log", "access-2026-12-16.log", "access-notes.log", "bushexa.log"]


@pytest.mark.parametrize("addr, path, ua, kept", [
    ("127.0.0.1", "/lite", "curl/7.88.1", False),   # 컨테이너 healthcheck
    ("::1", "/lite", "curl/7.88.1", False),
    ("203.0.113.5", "/lite", "curl/8.16.0", True),  # 밖에서 온 curl 은 남긴다
    ("127.0.0.1", "/board", "curl/7.88.1", True),
    ("127.0.0.1", "/lite", "Mozilla/5.0", True),
])
def test_skip_healthcheck_needs_loopback_lite_and_curl(addr, path, ua, kept):
    """healthcheck 는 루프백 주소·/lite·curl UA 가 모두 맞을 때만 빠지고, 하나라도 다르면 남는다."""
    from bushexa.logging_setup import SkipHealthcheck

    assert SkipHealthcheck().filter(_access_record(0, addr=addr, path=path, ua=ua)) is kept


def test_skip_healthcheck_keeps_unknown_records():
    """원자 사전이 아닌 레코드(형식을 모르는 줄)는 남긴다."""
    from bushexa.logging_setup import SkipHealthcheck

    rec = logging.LogRecord("gunicorn.access", logging.INFO, __file__, 1, "plain %s", ("x",), None)
    assert SkipHealthcheck().filter(rec) is True


def test_attach_access_file_survives_setup_logging_and_does_not_duplicate(tmp_path):
    """두 번 붙여도 파일 핸들러는 하나이고, 워커의 create_app 이 setup_logging(dictConfig)으로 핸들러를
    닫아도 다음 줄은 다시 열어 쓴다. 보관 일수 0 이면 파일 핸들러를 떼고 붙이지 않는다."""
    from bushexa.logging_setup import DailyAccessFileHandler, attach_access_file

    logger = logging.getLogger("test.gunicorn.access")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        attach_access_file(logger, tmp_path, 14)
        attach_access_file(logger, tmp_path, 14)
        assert sum(isinstance(h, DailyAccessFileHandler) for h in logger.handlers) == 1
        setup_logging(level="INFO")
        logger.info('%(h)s "%(r)s" "%(a)s"', {"h": "203.0.113.9", "r": "GET /x HTTP/1.1", "U": "/x", "a": "ua"})
        written = "".join(p.read_text(encoding="utf-8") for p in tmp_path.glob("access-*.log"))
        assert "203.0.113.9" in written
        assert attach_access_file(logger, tmp_path, 0) is None
        assert not any(isinstance(h, DailyAccessFileHandler) for h in logger.handlers)
    finally:
        for h in list(logger.handlers):
            logger.removeHandler(h)
            h.close()


def test_access_log_days_from_env(tmp_path):
    """BUSHEXA_ACCESS_LOG_DAYS 미설정이면 14일, 정수면 그 값(0 = 파일 안 씀), 정수가 아니면 부팅 때 ConfigError."""
    from bushexa.config import AppConfig, ConfigError

    base = {"BUSHEXA_API_KEY": "k", "DATABASE_URL": "sqlite:///:memory:", "BUSHEXA_SESSION_SECRET": "s"}

    def load(**extra):
        return AppConfig.from_env(environ={**base, **extra}, secret_dir=tmp_path / "secret",
                                  data_dir=tmp_path / "data")

    assert load().access_log_days == 14
    assert load(BUSHEXA_ACCESS_LOG_DAYS="30").access_log_days == 30
    assert load(BUSHEXA_ACCESS_LOG_DAYS="0").access_log_days == 0
    with pytest.raises(ConfigError):
        load(BUSHEXA_ACCESS_LOG_DAYS="two weeks")
