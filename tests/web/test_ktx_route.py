"""/ktx 라우트 검증 — 데이터 없음·철도+프로필 있음·영문·다른 페이지 링크(파일만 읽고 네트워크 없음)."""
from __future__ import annotations

import re

import pytest

from bushexa.config import AppConfig
from bushexa.fileio import atomic_write_json
from bushexa.time_utils import KST, KSTClock, get_weekday
from bushexa.web.app import create_app


@pytest.fixture
def client(tmp_path, tmp_sqlite_db):
    config = AppConfig(
        api_key="k", database_url=f"sqlite:///{tmp_sqlite_db}", session_secret="s",
        manager_password_path=tmp_path / "pw.txt", data_dir=tmp_path / "data",
        tz=KST, log_level="DEBUG", log_dir=tmp_path / "logs",
    )
    app = create_app(config)
    app.config["TESTING"] = True
    return app.test_client(), tmp_path / "data"


def _profile():
    stats = {"n": 20, "p10": 1.0, "p50": 1.0, "p90": 1.0}   # 모든 구간 1분 — 시간표 첫차면 어떤 열차든 닿는다
    legs = ("deokha_unist", "unist_station", "deokha_station", "samnam_station", "station_unist")
    return {"version": 1, "period": ["2026-01-22", "2026-06-01"],
            "legs": {k: {"by_day": {d: {"all": stats, "hours": {}} for d in "012"}} for k in legs}}


def _store(pair, day):
    train = {"no": "00069", "grade": "KTX-산천(A-type)", "dep": f"{day}T23:40:00+09:00",
             "arr": f"{day}T23:58:00+09:00"}
    return {"version": 1, "metro": {}, "trains": {"pairs": {pair: {"dates": {day: {"trains": [train]}}}}}}


def test_ktx_page_without_rail_data_says_so(client):
    """열차 시간표가 없어도 200이고 '받지 못했습니다' 안내, 사이드바 항목이 활성화된다."""
    c, _ = client
    resp = c.get("/ktx")
    html = resp.data.decode()
    assert resp.status_code == 200
    assert "KTX 연계표" in html and "열차 시간표를 아직 받지 못했습니다" in html
    assert re.search(r'nav-link active"\s+href="/ktx"', html)


def test_ktx_outbound_renders_timetable_sheet_with_train_number(client):
    """오늘 울산→부산 열차와 프로필이 있으면 열차번호(앞 0 제거)·버스행 뒤 열차행 순서로 보인다."""
    c, data_dir = client
    today = KSTClock().now().date()
    atomic_write_json(data_dir / "rail_timetable.json", _store("NATH13717-NAT014445", today.isoformat()))
    atomic_write_json(data_dir / "ktx_leg_profile.json", _profile())
    day = get_weekday(today, set())
    html = c.get(f"/ktx?dir=out&to=busan&day={day}").data.decode()
    assert ">69<" in html and "KTX-산천" in html and "(A-type)" not in html
    assert html.index("513 덕하 발") < html.index("UNIST(경유) 탑승") < html.index("울산 발") < html.index("부산 착")
    assert "23:40" in html and "2026-01-22" in html


def test_ktx_inbound_puts_train_rows_above_bus_rows(client):
    """오는 편은 출발역 발·울산 착(열차)이 위, 513 울산역 발·UNIST 착(버스)이 아래다."""
    c, data_dir = client
    today = KSTClock().now().date()
    store = _store("NAT010000-NATH13717", today.isoformat())
    store["trains"]["pairs"]["NAT010000-NATH13717"]["dates"][today.isoformat()]["trains"][0].update(
        dep=f"{today.isoformat()}T05:00:00+09:00", arr=f"{today.isoformat()}T07:00:00+09:00")
    atomic_write_json(data_dir / "rail_timetable.json", store)
    atomic_write_json(data_dir / "ktx_leg_profile.json", _profile())
    day = get_weekday(today, set())
    html = c.get(f"/ktx?dir=in&to=seoul&day={day}").data.decode()
    assert html.index("서울 발") < html.index("울산 착") < html.index("513 울산역 발") < html.index("UNIST(경유) 착")


def test_ktx_page_missing_profile_and_bad_params(client):
    """프로필이 없으면 안내 문구, 잘못된 쿼리는 기본값(가는 편·부산)으로 200."""
    c, data_dir = client
    today = KSTClock().now().date()
    atomic_write_json(data_dir / "rail_timetable.json", _store("NATH13717-NAT014445", today.isoformat()))
    html = c.get(f"/ktx?dir=zz&to=tokyo&day={get_weekday(today, set())}").data.decode()
    assert "구간 소요 자료" in html
    assert c.get("/ktx?day=9").status_code == 200


def test_ktx_english_has_no_raw_keys_and_linked_from_busan_seoul(client):
    """?lang=en 에서 ktx.* 키가 노출되지 않고, /busan·/seoul 에서 연계표로 가는 링크가 있다."""
    c, _ = client
    html = c.get("/ktx?lang=en&dir=in").data.decode()
    assert "KTX" in html and "ktx." not in html.replace("css/ktx.css", "")
    assert "/ktx?dir=out&amp;to=busan" in c.get("/busan").data.decode()
    assert "/ktx?dir=in&amp;to=seoul" in c.get("/seoul").data.decode()


def test_ktx_transfer_minimum_query_params_are_validated(client):
    """ts·tj 쿼리는 0~30 분만 받고, 그 밖·숫자 아님은 기본 5분. 폼에 현재 값이 채워진다."""
    c, _ = client
    html = c.get("/ktx?ts=12&tj=3").data.decode()
    assert 'name="ts" min="0" max="30" value="12"' in html and 'name="tj" min="0" max="30" value="3"' in html
    html = c.get("/ktx?ts=99&tj=abc").data.decode()
    assert 'name="ts" min="0" max="30" value="5"' in html and 'name="tj" min="0" max="30" value="5"' in html


def test_ktx_page_lists_other_buses_via_ulsan_station_in_both_languages(client):
    """울산역 경유 다른 버스(523·318·314·413·543)의 기점 시각표 구역이 ko·en 모두 날 키 없이 나온다."""
    c, _data = client
    for suffix in ("", "?lang=en"):
        html = c.get("/ktx" + suffix).get_data(as_text=True)
        assert 'id="via-buses"' in html
        for no in ("523", "318", "314", "413", "543"):
            assert f"<summary>{no}" in html
        assert "ktx.via." not in html


def test_leg_spread_rows_show_min_median_max_and_blank_for_old_profile():
    """프로필에 min·max 가 있으면 가장 빠른·중앙값·가장 늦은 값을 돌려주고, 옛 프로필이면 그 칸만 None 이다."""
    from bushexa.services.ktx_connections import leg_spread_rows
    new = {"legs": {"unist_station": {"by_day": {"0": {"all": {"n": 9, "min": 12.0, "p10": 14.0, "p50": 16.0, "p90": 19.0, "max": 30.0}}}}}}
    old = {"legs": {"unist_station": {"by_day": {"0": {"all": {"n": 9, "p10": 14.0, "p50": 16.0, "p90": 19.0}}}}}}
    assert leg_spread_rows(new, 0) == [{"key": "unist_station", "n": 9, "min": 12.0, "p10": 14.0, "p50": 16.0, "p90": 19.0, "max": 30.0, "few": True}]
    assert leg_spread_rows(old, 0)[0]["min"] is None and leg_spread_rows(old, 0)[0]["p50"] == 16.0
    assert leg_spread_rows(new, 1) == [] and leg_spread_rows(None, 0) == []


def test_leg_spread_rows_mark_few_samples_below_threshold():
    """#21 표기 규칙: 요일구분 표본이 KTX_LEG_SPREAD_MIN_N 미만이면 few=True, 그 이상이면 False(경계값 포함)."""
    from bushexa.data.constants import KTX_LEG_SPREAD_MIN_N
    from bushexa.services.ktx_connections import leg_spread_rows

    def rows(n):
        stats = {"n": n, "min": 10.0, "p10": 11.0, "p50": 12.0, "p90": 13.0, "max": 40.0}
        return leg_spread_rows({"legs": {"unist_station": {"by_day": {"0": {"all": stats}}}}}, 0)

    assert rows(KTX_LEG_SPREAD_MIN_N - 1)[0]["few"] is True
    assert rows(KTX_LEG_SPREAD_MIN_N)[0]["few"] is False


def test_ktx_page_hides_extremes_for_few_samples(client):
    """표본이 적은 구간은 가장 빠른·가장 늦은 값과 10% 지점을 숨기고(–) 안내를 붙인다. 표본이 충분하면 그대로 보인다. ko·en 모두."""
    from bushexa.data.constants import KTX_LEG_SPREAD_MIN_N
    from bushexa.web.i18n import translate
    c, data = client
    profile = _profile()

    def put(n):
        stats = {"n": n, "min": 3.7, "p10": 9.1, "p50": 15.0, "p90": 21.3, "max": 88.8}
        profile["legs"]["unist_station"]["by_day"] = {d: {"all": stats, "hours": {}} for d in "012"}
        atomic_write_json(data / "ktx_leg_profile.json", profile)

    put(KTX_LEG_SPREAD_MIN_N - 1)
    for lang in ("ko", "en"):
        html = c.get(f"/ktx?lang={lang}").get_data(as_text=True)
        assert "88.8" not in html and "3.7" not in html and "21.3" not in html
        assert translate("ktx.spread.few", lang, n=KTX_LEG_SPREAD_MIN_N) in html
    put(KTX_LEG_SPREAD_MIN_N)
    html = c.get("/ktx?lang=ko").get_data(as_text=True)
    assert "88.8" in html and "3.7" in html and "9.1~21.3" in html
    assert translate("ktx.spread.few", "ko", n=KTX_LEG_SPREAD_MIN_N) not in html


def test_ktx_page_shows_spread_table_when_profile_present(client):
    """프로필이 있으면 구간 소요 분포 표가 ko·en 모두 날 키 없이 나온다."""
    c, data = client
    atomic_write_json(data / "ktx_leg_profile.json", _profile())
    for suffix in ("", "?lang=en"):
        html = c.get("/ktx" + suffix).get_data(as_text=True)
        assert 'id="leg-spread"' in html
        assert "ktx.spread." not in html and "ktx.leg." not in html


def _full_profile():
    """모든 구간 10분(표본 20) — 환승 상대가 모두 계산에 들어간다."""
    from bushexa.data.constants import KTX_LEGS
    stats = {"n": 20, "p10": 10.0, "p50": 10.0, "p90": 10.0}
    return {"version": 1, "period": ["2026-01-22", "2026-06-01"],
            "legs": {k: {"by_day": {d: {"all": stats, "hours": {}} for d in "012"}} for k in KTX_LEGS}}


def _row(html, label):
    """② 안(진목회관 환승) 구간에서 행 이름이 ``label`` 인 행의 칸들."""
    part = html[html.index('class="ktx-opt"><th scope="row">② '):]
    return re.search(rf'<th scope="row">{re.escape(label)}</th>(.*?)</tr>', part, re.S).group(1)


def _bus_numbers(cells):
    return set(re.findall(r'<small class="ktx-busno">(\d+)</small>', cells))


def _put_train(data_dir, pair, dep, arr):
    today = KSTClock().now().date().isoformat()
    store = _store(pair, today)
    store["trains"]["pairs"][pair]["dates"][today]["trains"][0].update(
        dep=f"{today}T{dep}:00+09:00", arr=f"{today}T{arr}:00+09:00")
    atomic_write_json(data_dir / "rail_timetable.json", store)


@pytest.mark.parametrize("direction, pair, train, feeder_rows, trunk_rows", [
    ("out", "NATH13717-NAT014445", ("12:00", "12:20"),
     ("UNIST 발 (버스)", "진목회관 착 · 길 건너기"), ("진목회관 발", "울산역 착")),
    ("in", "NAT014445-NATH13717", ("11:40", "12:00"),
     ("진목회관 발", "UNIST(경유) 착"), ("울산역 발", "진목회관 착 · 길 건너기")),
])
def test_transfer_option_shows_both_bus_numbers_in_every_bus_cell(
        client, direction, pair, train, feeder_rows, trunk_rows):
    """② 안의 모든 버스 시각 칸에 그 버스 번호가 붙는다 — 진목회관↔울산역 버스와 UNIST 버스 둘 다."""
    c, data_dir = client
    _put_train(data_dir, pair, *train)
    atomic_write_json(data_dir / "ktx_leg_profile.json", _full_profile())
    html = c.get(f"/ktx?dir={direction}&to=busan").data.decode()
    assert "② 진목회관 환승" in html
    for label in feeder_rows:
        nos = _bus_numbers(_row(html, label))
        assert nos and nos <= {"513", "713", "743", "753", "1413"}, label
    for label in trunk_rows:
        nos = _bus_numbers(_row(html, label))
        assert nos and nos <= {"5001", "523", "318", "314", "327", "413", "543"}, label
    assert "아직 계산에 넣지 않은 버스" not in html


def test_ktx_page_names_buses_still_waiting_for_records(client):
    """통과 기록이 모자란 버스는 번호를 적어 알린다(ko·en). 근사로 넣은 327 오는 편은 빠진 목록에 없다."""
    import json
    from pathlib import Path

    c, data_dir = client
    _put_train(data_dir, "NAT014445-NATH13717", "11:40", "12:00")
    repo = Path(__file__).resolve().parents[1] / "fixtures" / "ktx" / "leg_profile_before_passages.json"
    atomic_write_json(data_dir / "ktx_leg_profile.json", json.loads(repo.read_text(encoding="utf-8")))
    for lang, head in (("ko", "아직 계산에 넣지 않은 버스"), ("en", "Not included yet")):
        html = c.get(f"/ktx?dir=in&to=busan&lang={lang}").data.decode()
        line = re.search(rf'<p class="busan-note ktx-excluded">[^<]*{head}[^<]*</p>', html).group(0)
        for no in ("314", "318", "413", "523", "543", "1413"):
            assert no in line
        assert "327" not in line and "5001" not in line
        assert "ktx.excluded" not in html and "ktx.origin." not in html


def test_via_section_hides_directions_skipping_unist(client):
    """UNIST 에 서지 않는 방향(통도사·석남사·양우내안애 출발)은 하단 시간표에 없고 327 은 양방향이 있다.
    방향 번호 가정 문구는 없다."""
    c, _ = client
    html = c.get("/ktx").data.decode()
    via = html[html.index('id="via-buses"'):]
    for gone in ("통도사 출발", "석남사 출발", "양우내안애 출발"):
        assert gone not in via
    block = via[via.index("<summary>327"):]
    block = block[:block.index("</details>")]
    assert "삼남 출발" in block and "명촌 출발" in block
    assert "덕하 (양우내안애행) 출발" in via and "짝지은 것" not in via
    en = c.get("/ktx?lang=en").data.decode()
    en_via = en[en.index('id="via-buses"'):en.index("</section>", en.index('id="via-buses"'))]
    assert "From Myeongchon · To Samnam" in en_via
    assert not re.search("[가-힣]", en_via), re.findall("[가-힣]+", en_via)


def test_via_note_says_loop_buses_skip_unist_on_the_way_back(client):
    """오는 편 화면 안내: 413·543 순환은 울산역에서 돌아올 때 UNIST 에 서지 않고, 석남사↔울산역 413 편은
    진목회관에 서지 않는다(TAGO 경유정류소). 순환을 타면 UNIST입구에 내린다고 오해하지 않게 한다."""
    c, _ = client
    ko = c.get("/ktx?dir=in").get_data(as_text=True)
    assert "울산역에서 돌아올 때는 서지 않아 진목회관에서 갈아탑니다" in ko
    assert "울산역↔석남사만 다니는 413 편은 진목회관에 서지 않습니다" in ko
    en = c.get("/ktx?dir=in&lang=en").get_data(as_text=True)
    assert "coming back from the station they do not, so change at Jinmok Hall" in en
    assert "between Ulsan Station and Seoknamsa do not stop at Jinmok Hall" in en


def test_ktx_page_says_which_trips_of_a_bus_are_missing(client):
    """한 번호의 일부 편만 소요를 모르면 그 기점만 '출발 편만'으로 적는다(413 석남사 출발, ko·en)."""
    c, data_dir = client
    _put_train(data_dir, "NAT014445-NATH13717", "11:40", "12:00")
    profile = _full_profile()
    del profile["legs"]["t413_seoknamsa_station"]
    atomic_write_json(data_dir / "ktx_leg_profile.json", profile)
    for lang, expected in (("ko", "413(석남사 출발 편만)"), ("en", "413 (only trips from Seoknamsa)")):
        html = c.get(f"/ktx?dir=in&to=busan&lang={lang}").data.decode()
        line = re.search(r'<p class="busan-note ktx-excluded">([^<]*)</p>', html).group(1)
        assert line.split(": ", 1)[1] == expected
