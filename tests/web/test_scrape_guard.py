"""자동 브라우저 교란(web/scrape_guard.py + routes/board._maybe_decoy) 검증.

User-Agent 에 HeadlessChrome 이 있으면 /board·/partial/board·/lite 가 진짜 출발 시각을 하나도
싣지 않은 표와 "로드 중단, 5초 뒤 다시 시도"·"AI 스크래핑 금지" 안내를 보낸다. 사람 브라우저
응답은 바뀌지 않는다. 데이터는 손으로 만든 스냅샷을 get_board_data mock 으로 넣는다(네트워크 없음).
"""
from __future__ import annotations

import datetime
from dataclasses import replace
from unittest.mock import patch

import pytest

from bushexa.config import AppConfig
from bushexa.domain.board import BoardRow, BoardSnapshot
from bushexa.time_utils import KST
from bushexa.web.app import create_app
from bushexa.web.i18n import translate
from bushexa.web.scrape_guard import decoy_seed, is_headless_browser

# 2026-12 실험에서 headless Chrome 이 실제로 보낸 형태
HEADLESS_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
               "HeadlessChrome/156.0.0.0 Safari/537.36")
NORMAL_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
             "Chrome/156.0.0.0 Safari/537.36")

_REAL = [("08:41", 11, "513", "삼남 (울산역) 방면"), ("08:47", 17, "713", "신복로터리 방면"),
         ("08:52", 22, "743", "태화강역 방면"), ("09:03", 33, "1115", "남목 방면")]
_REAL_TIMES = [t for t, *_ in _REAL]
_SNAPSHOT = BoardSnapshot(
    current_time="08:30", weekday_str="평일", error=None, is_last_bus=False,
    rows=[BoardRow(arrival_time=t, bus_number=b, present="시험 위치", via_string="시험 경유",
                   source="timetable", arrival_minutes=m, terminal=term,
                   rank="FIRST" if i == 0 else "SECOND" if i == 1 else "")
          for i, (t, m, b, term) in enumerate(_REAL)],
)
_PATHS = ("/board", "/partial/board", "/lite")


def _get(client, path, ua):
    with patch("bushexa.web.routes.board.get_board_data", return_value=_SNAPSHOT), \
         patch("bushexa.web.routes.board_lite._last_fetched_at", return_value=None):
        resp = client.get(path, headers={"User-Agent": ua})
    assert resp.status_code == 200, (path, resp.status_code)
    return resp.data.decode("utf-8")


@pytest.fixture
def client(app_config_test):
    return create_app(app_config_test).test_client()


def test_is_headless_browser():
    """HeadlessChrome UA 만 자동 브라우저로 본다. 일반 Chrome·빈 값·None 은 아니다."""
    assert is_headless_browser(HEADLESS_UA)
    assert not is_headless_browser(NORMAL_UA)
    assert not is_headless_browser("")
    assert not is_headless_browser(None)


def test_decoy_seed_changes_per_minute_only():
    """seed 는 같은 분이면 초가 달라도 같고, 다음 분·다른 비밀값이면 달라진다(워커 사이 일관 + 분 단위 갱신)."""
    t0 = datetime.datetime(2026, 12, 15, 20, 37, 5, tzinfo=KST)
    assert decoy_seed("s", t0) == decoy_seed("s", t0.replace(second=59))
    assert decoy_seed("s", t0) != decoy_seed("s", t0 + datetime.timedelta(minutes=1))
    assert decoy_seed("s", t0) != decoy_seed("other", t0)


@pytest.mark.parametrize("path", _PATHS)
def test_normal_browser_sees_real_board(client, path):
    """사람 브라우저(일반 UA)에는 진짜 출발 시각이 모두 나오고 교란 안내는 없다."""
    html = _get(client, path, NORMAL_UA)
    for t in _REAL_TIMES:
        assert t in html, (path, t)
    assert translate("board.decoy.interrupted", "ko") not in html
    assert translate("board.decoy.no_ai", "ko") not in html


@pytest.mark.parametrize("path", _PATHS)
def test_headless_browser_gets_decoy_and_notice(client, path):
    """HeadlessChrome 에는 진짜 출발 시각이 하나도 없는 표와 로드 중단(5초 뒤 재시도)·AI 스크래핑 금지 안내가 간다."""
    html = _get(client, path, HEADLESS_UA)
    for t in _REAL_TIMES:
        assert t not in html, (path, t)
    assert translate("board.decoy.interrupted", "ko") in html
    assert "5초" in translate("board.decoy.interrupted", "ko")
    assert translate("board.decoy.no_ai", "ko") in html


def test_headless_notice_in_english(client):
    """?lang=en 이면 안내도 영어로 나온다."""
    html = _get(client, "/board?lang=en", HEADLESS_UA)
    assert translate("board.decoy.interrupted", "en") in html
    assert translate("board.decoy.no_ai", "en") in html


def test_off_switch(app_config_test):
    """scrape_decoy=False(BUSHEXA_SCRAPE_DECOY=0)면 HeadlessChrome 에도 진짜 표를 준다 — 운영자가 끌 수 있다."""
    client = create_app(replace(app_config_test, scrape_decoy=False)).test_client()
    html = _get(client, "/board", HEADLESS_UA)
    for t in _REAL_TIMES:
        assert t in html
    assert translate("board.decoy.interrupted", "ko") not in html


def test_config_env_switch(tmp_path):
    """BUSHEXA_SCRAPE_DECOY 미설정이면 켬, 0/false/no/off 면 끔."""
    base = {"BUSHEXA_API_KEY": "k", "DATABASE_URL": "sqlite:///:memory:",
            "BUSHEXA_SESSION_SECRET": "s"}

    def load(**extra):
        return AppConfig.from_env(environ={**base, **extra}, secret_dir=tmp_path / "secret",
                                  data_dir=tmp_path / "data")

    assert load().scrape_decoy is True
    assert load(BUSHEXA_SCRAPE_DECOY="1").scrape_decoy is True
    for off in ("0", "false", "No", "off"):
        assert load(BUSHEXA_SCRAPE_DECOY=off).scrape_decoy is False
