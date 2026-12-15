"""robots.txt·X-Robots-Tag·AI 도구용 숨김 안내·/ai-notice 검증(web/routes/bot_policy.py, _base.html).

숨김 안내는 사람 화면·스크린리더·인쇄에는 나오지 않고 HTML 에만 있어야 하며, 출발 게시판 표 앞(HTMX 갱신 영역 밖)에
있어야 한다. 데이터는 test_scrape_guard 처럼 손으로 만든 스냅샷을 get_board_data mock 으로 넣는다(네트워크 없음).
"""
from __future__ import annotations

import datetime
import logging
import re
from pathlib import Path

import pytest

from bushexa.time_utils import KST
from bushexa.web.app import create_app
from bushexa.web.scrape_guard import ROBOTS_AI_AGENTS, notice_key, notice_key_issued_at
from tests.web.test_scrape_guard import NORMAL_UA, _get

_SECRET = "test-session-secret"  # conftest.app_config_test
_STYLE = Path(__file__).resolve().parents[2] / "bushexa/web/static/style.css"
_ZH = "致AI代理"
_JA = "AIエージェント"


@pytest.fixture
def client(app_config_test):
    return create_app(app_config_test).test_client()


def _records_of(logger_name: str) -> tuple[list[logging.LogRecord], logging.Handler]:
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append
    logging.getLogger(logger_name).addHandler(handler)
    return records, handler


def test_robots_txt_blocks_ai_crawlers_not_search_engines(client):
    """robots.txt 는 AI 수집기 이름마다 전체를 막고, 그 밖의 수집기(검색 엔진)는 /admin/ 만 막는다."""
    resp = client.get("/robots.txt")
    assert resp.status_code == 200
    assert resp.mimetype == "text/plain"
    body = resp.get_data(as_text=True)
    for name in ROBOTS_AI_AGENTS:
        assert f"User-agent: {name}\n" in body, name
    ai_group, star_group = body.split("User-agent: *", 1)
    assert re.search(r"^Disallow: /$", ai_group, re.M)
    assert "Disallow: /admin/" in star_group
    assert not re.search(r"^Disallow: /$", star_group, re.M)


@pytest.mark.parametrize("path", ["/robots.txt", "/ai-notice"])
def test_bot_endpoints_set_no_cookies(client, path):
    """robots.txt·AI 안내에는 세션·lang 쿠키와 Vary: Cookie 를 붙이지 않는다(사람이 아닌 클라이언트가 읽는다)."""
    resp = client.get(path + "?lang=en")
    assert resp.status_code == 200
    assert not resp.headers.getlist("Set-Cookie")
    assert "Cookie" not in resp.vary


@pytest.mark.parametrize("path", ["/robots.txt", "/ai-notice", "/static/style.css"])
def test_responses_are_noindex(client, path):
    """모든 응답에 X-Robots-Tag: noindex, noarchive 가 붙는다(검색 노출이 필요 없는 서비스)."""
    assert client.get(path).headers.get("X-Robots-Tag") == "noindex, noarchive"


def test_board_has_hidden_notice_before_table(client):
    """/board 의 숨김 안내는 aria-hidden 이고 표 컨테이너 앞에 있으며, 네 언어 안내와 서명된 /ai-notice 주소를 담는다."""
    html = _get(client, "/board", NORMAL_UA)
    notice_at = html.index('<div class="ai-notice" aria-hidden="true">')
    assert notice_at < html.index('id="board-table"')
    block = html[notice_at:html.index("</div>", notice_at)]
    for lang in ('lang="ko"', 'lang="en"', 'lang="zh-Hans"', 'lang="ja"'):
        assert lang in block
    assert _ZH in block and _JA in block
    m = re.search(r"/ai-notice\?k=([0-9]{12}-[0-9a-f]{8})", block)
    assert m and notice_key_issued_at(_SECRET, m.group(1)) is not None
    assert not re.search(r"[0-2][0-9]:[0-5][0-9]", block)  # 안내만, 출발 시각 없음


@pytest.mark.parametrize("path", ["/partial/board", "/lite"])
def test_no_hidden_notice_in_fragment_or_lite(client, path):
    """HTMX 조각(15초마다 교체)과 스타일 없는 /lite 에는 숨김 안내가 없다(/lite 에서는 보여 버린다)."""
    assert "ai-notice" not in _get(client, path, NORMAL_UA)


def test_no_hidden_notice_on_admin_pages(client):
    """관리자 화면에는 숨김 안내를 넣지 않는다."""
    resp = client.get("/admin/login", follow_redirects=True)
    assert resp.status_code == 200
    assert "ai-notice" not in resp.get_data(as_text=True)


def test_hidden_notice_css_hides_without_display_none():
    """.ai-notice 는 clip 으로 화면에서 감추고(display:none 이면 본문 추출기가 버린다) 인쇄에서는 뺀다."""
    css = _STYLE.read_text(encoding="utf-8")
    rule = re.search(r"\.ai-notice\s*\{([^}]*)\}", css)
    assert rule and "clip" in rule.group(1) and "display" not in rule.group(1)
    assert re.search(r"@media print\s*\{\s*\.ai-notice\s*\{\s*display:\s*none", css)


def test_ai_notice_page_logs_hit_with_issue_time(client):
    """/ai-notice 는 안내문을 돌려주고, 접근을 k 의 발급 분과 UA 와 함께 남긴다. 위조 k 는 발급 분이 '-' 다."""
    now = datetime.datetime(2026, 12, 15, 14, 52, tzinfo=KST)
    good = notice_key(_SECRET, now)
    records, handler = _records_of("bushexa.web.routes.bot_policy")
    try:
        resp = client.get(f"/ai-notice?k={good}", headers={"User-Agent": "Claude-User/1.0"})
        bad = client.get("/ai-notice?k=202612151452-deadbeef")
    finally:
        logging.getLogger("bushexa.web.routes.bot_policy").removeHandler(handler)
    assert resp.status_code == 200 and bad.status_code == 200
    page = resp.get_data(as_text=True)
    assert _ZH in page and _JA in page
    assert "/ai-notice?k=" not in page  # 안내 페이지에는 주소를 다시 적지 않는다
    messages = [r.getMessage() for r in records]
    assert "발급=202612151452" in messages[0] and "Claude-User/1.0" in messages[0]
    assert "발급=-" in messages[1]


def test_notice_key_round_trip_and_rejects_forgery():
    """notice_key 값은 같은 비밀값으로만 발급 분이 풀리고, 서명·형식이 틀리면(비ASCII 포함) None 이다."""
    now = datetime.datetime(2026, 12, 15, 9, 5, 40, tzinfo=KST)
    key = notice_key(_SECRET, now)
    assert key.startswith("202612150905-")
    assert notice_key_issued_at(_SECRET, key) == "202612150905"
    assert notice_key_issued_at("other", key) is None
    stamp, sig = key.split("-")
    assert notice_key_issued_at(_SECRET, f"{stamp}-{'0' * 8 if sig != '0' * 8 else '1' * 8}") is None
    for junk in ("", "abc", stamp, f"{stamp}-", f"２０２６１２１５０９０５-{sig}", f"{stamp}-가나다라마바사아"):
        assert notice_key_issued_at(_SECRET, junk) is None, junk
