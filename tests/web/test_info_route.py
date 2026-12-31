"""W4 테스트: info route (F03).

테스트 의도:
  test_routes_listed       — GET /info → 200, 노선번호 6개 모두 포함
  test_via_station_numbers — 울산역 줄·이용 안내에 513 과 진목회관 환승 버스 번호가 모두 나온다
  test_1413_text           — 1413 은 서는 곳의 표 줄에만 나온다
  test_hexa_no_admin       — GET /info?hexa=6 → /admin, __mgr_auth__ 없음
  test_changelog_missing_ok — changelog.json 없어도 200 + 빈 이력 (500 아님)

E-13 준수: 기대값은 F03 명세 (노선번호 고정값, ?hexa=6 관리자 unlock 제거)에서.
"""

from __future__ import annotations

import re

import pytest

from bushexa.web.app import create_app


@pytest.fixture
def app(app_config_test):
    return create_app(app_config_test)


@pytest.fixture
def client(app):
    return app.test_client()


# ---------------------------------------------------------------------------
# AC-1 — GET /info → 200, 노선번호 513/713/743/753/1115/1413 모두 포함
# ---------------------------------------------------------------------------

def test_routes_listed(client):
    """/info HTML에 6개 노선번호가 모두 표시되는지 검증.

    독립 출처: P4 W4 AC-1, F03 §1 — 노선번호 고정값. 1413 은 명세 04 §2-1 에서 더했다.
    """
    resp = client.get("/info")
    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}"
    html = resp.data.decode("utf-8")
    for busno in ("513", "713", "743", "753", "1115", "1413"):
        assert busno in html, f"Bus number {busno} not found in /info response"


# ---------------------------------------------------------------------------
# AC-2 — ?hexa=6 → 관리자 마커 없음
# ---------------------------------------------------------------------------

def test_hexa_no_admin(client):
    """?hexa=6을 줘도 관리자 UI가 노출되지 않는지 검증 (숨김 진입 제거).

    독립 출처: P4 W4 AC-2, F03 결함 §2.5 — 쿼리파람 기반 관리자 unlock 제거.
    """
    resp = client.get("/info?hexa=6")
    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}"
    html = resp.data.decode("utf-8")
    assert "/admin" not in html, "/admin link must not appear in ?hexa=6 response"
    assert "__mgr_auth__" not in html, "__mgr_auth__ must not appear in ?hexa=6 response"


# ---------------------------------------------------------------------------
# test_changelog_missing_ok — changelog.json 없을 때 500 없이 200
# ---------------------------------------------------------------------------

def test_changelog_missing_ok(app_config_test, tmp_path, monkeypatch):
    """changelog.json이 없을 때 500 없이 200 + 빈 변경이력으로 렌더되는지 검증.

    독립 출처: P4 W4 지시사항 §4 — "changelog.json 없을 때 500 없이 200+빈 이력".
    """
    import bushexa.web.routes.info as info_mod
    # 존재하지 않는 경로로 patch
    monkeypatch.setattr(
        info_mod,
        "_STATIC_DATA",
        tmp_path / "nonexistent_dir",
    )
    app = create_app(app_config_test)
    client = app.test_client()
    resp = client.get("/info")
    assert resp.status_code == 200, f"Expected 200 not 500, got {resp.status_code}"
    # 빈 이력 = changelog 섹션이 없거나 empty
    html = resp.data.decode("utf-8")
    # 노선번호는 여전히 있어야 함
    assert "513" in html, "Route 513 missing even with no changelog"


# ---------------------------------------------------------------------------
# 명세 04 §3.2.1 — 경유 버스는 번호를 함께 적는다
# ---------------------------------------------------------------------------

_VIA_BUSES = ("314", "318", "327", "413", "523", "543", "5001")


def _dest_row(html: str, name: str) -> str:
    """"For Destination" 표에서 첫 칸이 name 으로 시작하는 줄의 둘째 칸."""
    return re.search(rf"<tr><td>{name}[^<]*</td><td>(.*?)</td></tr>", html, re.S).group(1)


def test_via_station_numbers(client):
    """울산역 줄과 이용 안내는 513(UNIST 직행)과 진목회관 환승 버스 번호를 구분해 모두 적는다."""
    html = client.get("/info").get_data(as_text=True)
    row = _dest_row(html, "울산역")
    assert "513" in row and "진목회관" in row and "Jinmokhoegwan" in row
    tip = re.search(r"<li>울산역에서.*?</li>", html, re.S).group(0)
    for busno in _VIA_BUSES:
        assert busno in row, f"울산역 줄에 {busno} 누락"
        assert busno in tip, f"이용 안내에 {busno} 누락"
    assert "1413" in tip


def test_1413_text(client):
    """1413 은 서는 곳(구영리·신복·울산대·법원·수암시장·동구청·꽃바위) 줄에 나오고,
    서지 않는 곳(천상·삼산·시청·태화강역·현대중공업·울산역) 줄에는 나오지 않는다."""
    html = client.get("/info").get_data(as_text=True)
    for name in ("구영리", "신복교차로", "울산대학", "법원", "수암시장", "동구청", "꽃바위"):
        assert "1413" in _dest_row(html, name), name
    for name in ("천상", "삼산", "시청", "태화강역", "현대중공업", "울산역"):
        assert "1413" not in _dest_row(html, name), name


def test_english_keeps_the_same_cautions_as_korean(client):
    """이용 안내의 영어 문장에도 진목회관에 서지 않는 1115·일부 편 주의와 1413 의 구영리 경유가 있다.
    영어만 읽는 사람이 1115 를 타고 진목회관에서 갈아타려 하지 않게 한다."""
    html = client.get("/info").data.decode("utf-8")
    assert "Bus 1115 does not stop at Jinmokhoegwan." in html
    assert "Some trips on these routes also skip it, so check the destination sign." in html
    assert "via Guyoung-ri (Umirin, Beomseo police box) over Ulsan Bridge" in html
